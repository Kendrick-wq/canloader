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
AUP_FUN = 3
UPD_FUN = 6
REQ_FUN = 8
ARQ_FUN = 9
CON_FUN = 10
SADDR = 200
M_INDEX_REQUEST = 0x0B
M_INDEX_STATUS = 0x0C
M_INDEX_QUERY = 0x0D
M_INDEX_DATA = 0x0E
ENTER_CONFIG = b"\xC1\x00\xFF\x00"
CONFIG_IDLE = b"\xC1\x00\x01"
READ_READY = b"\xC1\x00\x03"
CONFIG_TIMEOUT = 3.0
READ_OVERHEAD = 5  # Address and data length, followed by the two-byte CRC.


def modbus_crc(data: bytes) -> int:
    crc = 0xFFFF
    for value in data:
        crc ^= value
        for _ in range(8):
            if crc & 1:
                crc ^= 0xA001
            crc >>= 1
    return crc


def parameter_crc(data: bytes) -> int:
    """Use the BCMU parameter protocol's XOR-before-shift CRC."""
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
        base = int(raw_segment.get("base_address", items[0].address))
        if items[0].address != base:
            raise ValueError(f"segment {raw_segment.get('segment')}: base address does not match first item")
        if action == "write":
            if any(item.size != segment_size for item in items):
                raise ValueError(f"segment {raw_segment.get('segment')}: parameter types have different sizes")
            for previous, current in zip(items, items[1:]):
                if current.address - previous.address != segment_size:
                    raise ValueError(f"segment {raw_segment.get('segment')}: addresses are not contiguous")
        segments.append(Segment(int(raw_segment["segment"]), base, segment_size, items))
    segments.sort(key=lambda segment: segment.segment)
    if not segments:
        raise ValueError("job contains no segments")
    return cluster, action, segments, bool(data.get("config_ready", False))


def read_blocks(items: list[Item]):
    """Split a logical segment into homogeneous, contiguous CAN read blocks."""
    block = []
    size = 0
    for item in items:
        if block and (item.size != block[-1].size or item.address != block[-1].address + block[-1].size
                      or size + item.size + READ_OVERHEAD > 0xFF):
            yield block, size
            block = []
            size = 0
        block.append(item)
        size += item.size
    if block:
        yield block, size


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

    def is_reply(self, frame: CanFrame) -> bool:
        source = (frame.can_id >> 16) & 0xFF
        destination = (frame.can_id >> 8) & 0xFF
        return (frame.extended and not frame.remote and source == self.cluster
                and destination in {SADDR, 0xFF})

    def receive(self, mindex: int, predicate: Callable[[bytes], bool] | None,
                timeout: float | None = None, expected: int | None = None) -> list[bytes]:
        if self.dry_run:
            return []
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        result: list[bytes] = []
        while time.monotonic() < deadline:
            for frame in self.can.drain_frames():
                if not self.is_reply(frame) or (frame.can_id & 0xFF) != mindex:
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

    def request_ready(self, request: bytes, status: bytes) -> tuple[bool, bool]:
        self.can.drain_frames()
        self.send(RUP_FUN, M_INDEX_REQUEST, request)
        deadline = time.monotonic() + CONFIG_TIMEOUT
        acknowledged = False
        ready = False
        while (remaining := deadline - time.monotonic()) > 0:
            frame = self.can.wait_for_frame(remaining)
            if frame is None:
                break
            if not self.is_reply(frame):
                continue
            function = (frame.can_id >> 25) & 0xF
            mindex = frame.can_id & 0xFF
            if (not acknowledged and function == AUP_FUN and mindex == M_INDEX_REQUEST
                    and frame.data.startswith(request)):
                acknowledged = True
                deadline = time.monotonic() + CONFIG_TIMEOUT
            elif (function in {UPD_FUN, ARQ_FUN} and mindex in {M_INDEX_STATUS, M_INDEX_QUERY}
                    and frame.data.startswith(status)):
                ready = True
            if acknowledged and ready:
                break
        return acknowledged, ready

    def enter_config(self) -> None:
        if self.dry_run:
            self.send(RUP_FUN, M_INDEX_REQUEST, ENTER_CONFIG)
            return
        acknowledged, ready = self.request_ready(ENTER_CONFIG, CONFIG_IDLE)
        if not acknowledged:
            raise TimeoutError("BCMU did not acknowledge parameter configuration mode")
        if not ready:
            raise TimeoutError("BCMU did not report parameter configuration idle")

    def exit_config(self) -> None:
        self.send(RUP_FUN, M_INDEX_REQUEST, bytes((0xC1, 0x00, 0x00, 0xFF)))
        self.receive(M_INDEX_REQUEST, lambda data: data[:4] == b"\xC1\x00\x00\xFF", timeout=3.0)

    def read_segment(self, base: int, size: int) -> bytes:
        total = size + READ_OVERHEAD
        if not 0 <= base < 0x10000 or not 1 <= size or total > 0xFF or base + size > 0x10000:
            raise ValueError("invalid BCMU parameter segment range")
        header = base.to_bytes(2, "little") + bytes((size,))
        acknowledged, ready = self.request_ready(b"\xC3\x01\x01\x00" + header + b"\x00", READ_READY)
        if not acknowledged or not ready:
            detail = "did not acknowledge the read request" if not acknowledged else "did not report ready to read"
            raise TimeoutError(f"BCMU {detail} at address {base}")

        self.send(REQ_FUN, M_INDEX_QUERY, bytes((0xE0, 0, total)))
        payload = bytearray()
        idle = False
        deadline = time.monotonic() + CONFIG_TIMEOUT
        while (remaining := deadline - time.monotonic()) > 0:
            frame = self.can.wait_for_frame(remaining)
            if frame is None:
                break
            if not self.is_reply(frame):
                continue
            function = (frame.can_id >> 25) & 0xF
            mindex = frame.can_id & 0xFF
            if (frame.data.startswith(b"\xC1") and function in {UPD_FUN, ARQ_FUN}
                    and mindex in {M_INDEX_STATUS, M_INDEX_QUERY}):
                if len(payload) == total and frame.data.startswith(CONFIG_IDLE):
                    idle = True
                    break
                continue
            query_reply = function == ARQ_FUN and mindex == M_INDEX_QUERY
            data_reply = function in {UPD_FUN, ARQ_FUN} and mindex == M_INDEX_DATA
            if not (query_reply or data_reply) or len(frame.data) < 3:
                continue

            length = frame.data[0] & 0x1F
            position = frame.data[1]
            chunk = frame.data[2:]
            end = position + length
            if not 1 <= length <= 6 or length != len(chunk) or end > total:
                raise ValueError(f"invalid BCMU read frame at offset {position}")
            if position == len(payload):
                payload.extend(chunk)
                deadline = time.monotonic() + CONFIG_TIMEOUT
            elif end > len(payload) or payload[position:end] != chunk:
                raise ValueError(f"unexpected BCMU read frame at offset {position}")
            if query_reply:
                self.send(CON_FUN, M_INDEX_QUERY, frame.data)
        if len(payload) != total:
            raise TimeoutError(f"BCMU returned {len(payload)} of {total} read bytes at address {base}")
        if payload[:3] != header:
            raise ValueError(f"BCMU read response address or length does not match address {base}")
        if parameter_crc(payload[:-2]) != int.from_bytes(payload[-2:], "little"):
            raise ValueError(f"BCMU read CRC does not match at address {base}")
        if not idle:
            raise TimeoutError(f"BCMU did not return to idle after reading address {base}")
        return bytes(payload[3:-2])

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


def run(job_path: Path, result_path: Path, prefix: str, timeout: float, dry_run: bool,
        progress: Callable[[int, int, int], None] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"state": "running", "segments": []}
    channel = None
    try:
        cluster, action, segments, config_ready = load_job(job_path)
        result.update(cluster=cluster, action=action)
        channel = ParamChannel(cluster, prefix, timeout, dry_run)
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
            for count, segment in enumerate(segments, 1):
                result_segment = {"segment": segment.segment, "state": "completed", "items": []}
                result["segments"].append(result_segment)
                try:
                    if action == "write":
                        raw = b"".join(encode_value(item.value, item.type_name, item.size) for item in segment.items)
                        channel.write_segment(segment.base_address, raw)
                    if dry_run:
                        result_segment["items"] = [
                            {"address": item.address, "readback": None, "actual": item.value,
                             "match": None} for item in segment.items
                        ]
                        continue
                    for block, size in read_blocks(segment.items):
                        base = block[0].address
                        values = channel.read_segment(base, size)
                        for item in block:
                            offset = item.address - base
                            signed = item.type_name.upper().startswith(("S", "I"))
                            readback = int.from_bytes(values[offset:offset + item.size], "big", signed=signed)
                            try:
                                raw_actual = str(item.value).strip()
                                actual = int(raw_actual, 0 if raw_actual.lower().lstrip("+-").startswith("0x") else 10)
                            except ValueError:
                                actual = None
                            result_segment["items"].append({
                                "address": item.address,
                                "readback": readback,
                                "actual": actual,
                                "match": None if actual is None else actual == readback,
                            })
                except Exception as exc:
                    result_segment.update(state="failed", error=str(exc))
                    raise RuntimeError(f"segment {segment.segment}: {exc}") from exc
                if progress is not None and action == "read":
                    progress(count, len(segments), segment.segment)
        result["state"] = "completed"
    except Exception as exc:
        result["state"] = "failed"
        result["error"] = str(exc)
    finally:
        if channel is not None:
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
    def report_progress(completed, total, segment):
        print(f"PARAM_PROGRESS {completed} {total} {segment}", flush=True)

    result = run(args.job, args.result, args.prefix, args.timeout, args.dry_run, report_progress)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result["state"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
