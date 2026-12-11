"""Run a BCMU parameter job on the PLC from a JSON task file.

This is a Python port of the CAN request framing used by the existing
BCParmSender/BCParamHandle reference implementation. The script is deliberately
kept independent from the web UI so it can be uploaded to the PLC and run as a
local job.

Job JSON:
{
  "cluster": 80,
  "action": "write" | "read",
  "segments": [
    {
      "segment": 1,
      "base_address": 880,
      "type_size": 2,
      "items": [
        {"address": 880, "type": "U16R", "value": "21044"},
        {"address": 882, "type": "U16R", "value": "0"}
      ]
    }
  ]
}

The result file has a matching segment/item structure with `readback`,
`match` and per-segment status.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import time
from typing import Any, Callable

from .models import CanFrame


RUP_FUN = 2
REQ_FUN = 8
SADDR = 200
M_INDEX_REQUEST = 0x0B
M_INDEX_STATUS = 0x0C
M_INDEX_QUERY = 0x0D
M_INDEX_DATA = 0x0E


def modbus_crc(data: bytes) -> int:
    crc = 0xFFFF
    for value in data:
        crc ^= value
        for _ in range(8):
            if crc & 1:
                crc ^= 0xA001
            crc >>= 1
    return crc


def type_size(type_name: str, fallback: int | None = None) -> int:
    name = str(type_name or "").upper()
    if name.startswith(("U8", "S8", "I8")):
        return 1
    if name.startswith(("U16", "S16", "I16")):
        return 2
    if name.startswith(("U32", "S32", "I32")):
        return 4
    if fallback in (1, 2, 4):
        return int(fallback)
    raise ValueError(f"unsupported parameter type: {type_name!r}")


def encode_value(value: Any, type_name: str, size: int) -> bytes:
    number = int(str(value), 0) if isinstance(value, str) else int(value)
    signed = str(type_name or "").upper().startswith(("S", "I"))
    return number.to_bytes(size, "big", signed=signed)


@dataclass
class Item:
    address: int
    type_name: str
    size: int
    value: Any = None


@dataclass
class Segment:
    segment: int
    base_address: int
    type_size: int
    items: list[Item] = field(default_factory=list)


def load_job(path: Path) -> tuple[int, str, list[Segment], bool]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cluster = int(data.get("cluster", 80))
    action = str(data.get("action", "write")).lower()
    if action not in {"read", "write", "enter", "exit"}:
        raise ValueError("action must be 'read', 'write', 'enter' or 'exit'")
    if action in {"enter", "exit"}:
        return cluster, action, [], False
    segments = []
    for raw_segment in data.get("segments", []):
        items = []
        for raw_item in raw_segment.get("items", []):
            size = type_size(raw_item.get("type"), raw_segment.get("type_size"))
            items.append(Item(int(raw_item["address"]), str(raw_item.get("type", "")), size,
                              raw_item.get("value")))
        if not items:
            continue
        items.sort(key=lambda item: item.address)
        segment_size = int(raw_segment.get("type_size") or items[0].size)
        base = int(raw_segment.get("base_address") or items[0].address)
        if items[0].address != base:
            raise ValueError(f"segment {raw_segment.get('segment')}: base address does not match first item")
        for previous, current in zip(items, items[1:]):
            if current.address - previous.address != segment_size:
                raise ValueError(f"segment {raw_segment.get('segment')}: addresses are not contiguous")
        segments.append(Segment(int(raw_segment["segment"]), base, segment_size, items))
    segments.sort(key=lambda segment: segment.segment)
    if not segments:
        raise ValueError("job contains no segments")
    return cluster, action, segments, bool(data.get("config_ready", False))


class ParamChannel:
    def __init__(self, cluster: int, prefix: str, timeout: float, dry_run: bool = False):
        self.cluster = int(cluster)
        self.prefix = prefix
        self.timeout = float(timeout)
        self.dry_run = dry_run
        self.can = None
        if not dry_run:
            from .plc_gds import PlcGdsCan
            self.can = PlcGdsCan(logging.getLogger("bcmu-params"), prefix=prefix)
            self.can.start()

    def close(self) -> None:
        if self.can is not None:
            self.can.close()

    def frame_id(self, function: int, mindex: int) -> int:
        return ((function & 0xF) << 25) | ((SADDR & 0xFF) << 16) | ((self.cluster & 0xFF) << 8) | (mindex & 0xFF)

    def send(self, function: int, mindex: int, data: bytes) -> None:
        frame = CanFrame(self.frame_id(function, mindex), bytes(data), extended=True)
        if self.dry_run:
            print(f"TX {frame.can_id:08X} {frame.data.hex().upper()}")
            return
        self.can.send(frame, timeout=max(1.0, self.timeout))

    def receive(self, mindex: int, predicate: Callable[[bytes], bool] | None,
                timeout: float | None = None, expected: int | None = None) -> list[bytes]:
        if self.dry_run:
            return []
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        result: list[bytes] = []
        while time.monotonic() < deadline:
            for frame in self.can.drain_frames():
                if not frame.extended or (frame.can_id & 0xFF) != mindex:
                    continue
                if ((frame.can_id >> 8) & 0xFF) not in {self.cluster, 0xFF}:
                    continue
                if predicate is None or predicate(frame.data):
                    result.append(frame.data)
            if result and (expected is None or sum(max(0, len(data) - 2) for data in result) >= expected):
                return result
            time.sleep(0.02)
        return result

    def request(self, data: bytes) -> None:
        self.send(RUP_FUN, M_INDEX_REQUEST, data)
        time.sleep(0.01)

    def enter_config(self) -> None:
        self.send(RUP_FUN, M_INDEX_REQUEST, bytes((0xC1, 0x00, 0xFF, 0x00)))
        ack = self.receive(M_INDEX_REQUEST, lambda data: data[:4] == b"\xC1\x00\xFF\x00", timeout=1.0)
        if not ack:
            raise TimeoutError("BCMU did not acknowledge parameter configuration mode")
        status = self.receive(M_INDEX_STATUS, lambda data: data[:3] == b"\xC1\x00\x01", timeout=1.0)
        if not status:
            raise TimeoutError("BCMU did not report parameter configuration idle")

    def exit_config(self) -> None:
        self.send(RUP_FUN, M_INDEX_REQUEST, bytes((0xC1, 0x00, 0x00, 0xFF)))
        self.receive(M_INDEX_REQUEST, lambda data: data[:4] == b"\xC1\x00\x00\xFF", timeout=1.0)

    def query(self, size: int) -> list[bytes]:
        code = {4: 0x09, 2: 0x07, 1: 0x06}[size]
        self.send(REQ_FUN, M_INDEX_QUERY, bytes((0xE0, 0x00, code)))
        return self.receive(M_INDEX_DATA, None)

    def read_one(self, address: int, size: int) -> int:
        self.request(bytes((0xC3, 0x01, 0x01, 0x00, address & 0xFF, (address >> 8) & 0xFF, size, 0x00)))
        frames = self.query(size)
        payload = b"".join(frame[2:] for frame in frames)
        if len(payload) < 3 + size:
            frames = self.receive(M_INDEX_DATA, None, expected=3 + size)
            payload = b"".join(frame[2:] for frame in frames)
        if len(payload) < 3 + size:
            raise TimeoutError(f"no read response for address {address}")
        raw = payload[3:3 + size]
        return int.from_bytes(raw, "big", signed=False)

    def write_segment(self, base: int, raw: bytes) -> None:
        nbytes = len(raw)
        crc = modbus_crc(bytes((base & 0xFF, (base >> 8) & 0xFF, nbytes)) + raw)
        packet = raw + bytes((crc & 0xFF, crc >> 8))
        self.request(bytes((0xC3, 0x01, 0x02, 0x00, base & 0xFF, (base >> 8) & 0xFF, nbytes, 0x00)))
        frames = build_write_frames(base, nbytes, packet)
        for data in frames:
            self.send(RUP_FUN, M_INDEX_DATA, data)
            time.sleep(0.004)
        self.receive(M_INDEX_STATUS, lambda data: data[:3] == b"\xC1\x00\x06", timeout=1.0)


def build_write_frames(base: int, nbytes: int, packet: bytes) -> list[bytes]:
    """Port the write-frame layout from BCParmSender::InterdivterRead."""
    data = packet
    low, high = base & 0xFF, (base >> 8) & 0xFF
    first = bytes((0x46, 0x00, low, high, nbytes, data[0] if len(data) > 0 else 0,
                   data[1] if len(data) > 1 else 0, data[2] if len(data) > 2 else 0))
    if nbytes in (2, 4, 6):
        frames = [first]
        if nbytes == 4:
            frames.append(bytes((0x83, 0x06, data[3], data[4], data[5])))
        elif nbytes == 6:
            frames.append(bytes((0x85, 0x06, data[3], data[4], data[5], data[6], data[7])))
        else:
            frames.append(bytes((0x81, 0x06, data[nbytes], data[nbytes + 1])))
        return frames
    if nbytes in (8, 10, 12):
        frames = [first, bytes((0x06, 0x06, *data[3:9]))]
        if nbytes == 8:
            frames.append(bytes((0x81, 0x0C, data[9])))
        elif nbytes == 10:
            frames.append(bytes((0x83, 0x0C, data[9], data[10], data[11])))
        else:
            frames.append(bytes((0x85, 0x0C, *data[9:12], data[12], data[13])))
        return frames
    if nbytes in (14, 16, 18):
        frames = [first, bytes((0x06, 0x06, *data[3:9]))]
        if nbytes == 14:
            frames.append(bytes((0x06, 0x0C, *data[9:14], data[14])))
            frames.append(bytes((0x81, 0x12, data[15])))
        elif nbytes == 16:
            frames.append(bytes((0x06, 0x0C, *data[9:15])))
            frames.append(bytes((0x83, 0x12, data[15], data[16], data[17])))
        else:
            frames.append(bytes((0x06, 0x0C, *data[9:15])))
            frames.append(bytes((0x06, 0x12, *data[15:18], data[18], data[19])))
        return frames
    if nbytes in (20, 22):
        frames = [first, bytes((0x06, 0x06, *data[3:9])), bytes((0x06, 0x0C, *data[9:15]))]
        if nbytes == 20:
            frames.append(bytes((0x06, 0x12, *data[15:20], data[20])))
            frames.append(bytes((0x81, 0x18, data[21])))
        else:
            frames.append(bytes((0x06, 0x12, *data[15:21])))
            frames.append(bytes((0x83, 0x18, data[21], data[22], data[23])))
        return frames
    if nbytes == 24:
        return [
            first,
            bytes((0x06, 0x06, *data[3:9])),
            bytes((0x06, 0x0C, *data[9:15])),
            bytes((0x06, 0x12, *data[15:21])),
            bytes((0x83, 0x18, data[21], data[22], data[23], data[24], data[25])),
        ]
    if nbytes == 28:
        return [
            first,
            bytes((0x06, 0x06, *data[3:9])),
            bytes((0x06, 0x0C, *data[9:15])),
            bytes((0x06, 0x12, *data[15:21])),
            bytes((0x06, 0x18, *data[21:27])),
            bytes((0x83, 0x1E, data[27], data[28], data[29])),
        ]
    raise ValueError(f"unsupported parameter segment length: {nbytes} bytes")


def run(job_path: Path, result_path: Path, prefix: str, timeout: float, dry_run: bool) -> dict[str, Any]:
    cluster, action, segments, config_ready = load_job(job_path)
    channel = ParamChannel(cluster, prefix, timeout, dry_run)
    result: dict[str, Any] = {"cluster": cluster, "action": action, "state": "running", "segments": []}
    try:
        if action in {"enter", "exit"}:
            if not dry_run:
                if action == "enter":
                    channel.enter_config()
                else:
                    channel.exit_config()
            result["state"] = "completed"
            result["config"] = "entered" if action == "enter" else "exited"
        else:
            if not dry_run and not config_ready:
                channel.enter_config()
            for segment in segments:
                result_segment = {"segment": segment.segment, "state": "completed", "items": []}
                if action == "write":
                    raw = b"".join(encode_value(item.value, item.type_name, item.size) for item in segment.items)
                    channel.write_segment(segment.base_address, raw)
                if dry_run:
                    result_segment["items"] = [
                        {"address": item.address, "readback": None, "actual": item.value,
                         "match": None} for item in segment.items
                    ]
                    result["segments"].append(result_segment)
                    continue
                for item in segment.items:
                    try:
                        readback = channel.read_one(item.address, item.size)
                        actual = None if item.value is None else int(str(item.value), 0)
                        result_segment["items"].append({
                            "address": item.address,
                            "readback": readback,
                            "actual": actual,
                            "match": actual is None or actual == readback,
                        })
                    except Exception as exc:
                        result_segment["state"] = "failed"
                        result_segment["error"] = str(exc)
                        result_segment["items"].append({"address": item.address, "error": str(exc)})
                        break
                result["segments"].append(result_segment)
        result["state"] = "failed" if any(item["state"] != "completed" for item in result["segments"]) else "completed"
    except Exception as exc:
        result["state"] = "failed"
        result["error"] = str(exc)
    finally:
        try:
            if not dry_run and action not in {"enter", "exit"} and not config_ready:
                channel.exit_config()
        except Exception:
            pass
        channel.close()
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--prefix", default="Arp.Plc.Eclr/main12.")
    parser.add_argument("--timeout", type=float, default=1.5)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    result = run(args.job, args.result, args.prefix, args.timeout, args.dry_run)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result["state"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
