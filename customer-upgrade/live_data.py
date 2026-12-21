"""Decode CAN telemetry using the imported workbook and cache the latest values."""

from decimal import Decimal
import json
import logging
from math import isfinite
import re
from threading import Event, Lock, Thread
import time

from canloader.telemetry import ADSC_INDICES, telemetry_key


INTEGER_TYPE = re.compile(r"([USiI])(8|16|32|64)(?:R)?", re.I)
SUB_INDEX = re.compile(r"(\d+)(?:\s*[-–~～]\s*(\d+))?")
UNIT = re.compile(r"单位\s*[:：]\s*(?:(\d+(?:\.\d+)?)\s*)?([^\s，。；;,）)(（]+)", re.I)
MAX_BATCH_LINE = 1024 * 1024


def index_fields(workbook):
    by_main = {}
    for main in workbook["mainIndices"]:
        if not main["index"].isdigit() or int(main["index"]) > 255:
            continue
        fields = by_main.setdefault(int(main["index"]), {})
        for field in main["fields"]:
            sub = SUB_INDEX.fullmatch(field["sub"])
            if sub:
                start, end = int(sub[1]), int(sub[2] or sub[1])
                for number in range(start, min(255, end) + 1):
                    fields.setdefault(number, field)
    return by_main


def format_value(field, data):
    raw = int.from_bytes(data, "little")
    display = field.get("format")
    if display == 16:
        return f"0x{raw:0{2 * len(data)}X}"
    if display == 2:
        return f"0b{raw:0{8 * len(data)}b}"
    value = int.from_bytes(data, "little", signed=field["type"].upper().startswith(("S", "I")))
    unit_match = UNIT.search(field.get("description", ""))
    scale, offset = field.get("scale"), field.get("offset")
    if not isinstance(scale, (int, float)) or not isfinite(scale):
        scale = unit_match[1] if unit_match and unit_match[1] else 1
    if not isinstance(offset, (int, float)) or not isfinite(offset):
        offset = 0
    value = value * Decimal(str(scale)) + Decimal(str(offset))
    text = format(value, "f")
    return f"{text} {unit_match[2]}" if unit_match else text


def decode_frame(index, can_id, payload):
    key = telemetry_key(can_id, payload)
    if key is None:
        return None
    address, main, start, count = key
    fields = index.get(main, {})
    offset = 2
    decoded = {}
    for sub in range(start, start + count):
        field = fields.get(sub)
        kind = INTEGER_TYPE.fullmatch(field["type"]) if field else None
        if not kind:
            break
        end = offset + int(kind[2]) // 8
        if end > len(payload):
            return None
        data = payload[offset:end]
        if len(data) == 2 and main in (*ADSC_INDICES, 162):
            raw = int.from_bytes(data, "little")
            # Firmware initializes both arrays with 0xFFFF and reserves 0x7FFF for unavailable CVOW.
            unavailable = raw == 0xFFFF or (main == 162 and raw == 0x7FFF)
            measurement = int.from_bytes(data, "little", signed=main == 162)
            decoded[f"{main}:{sub}"] = "—" if unavailable else f"{measurement} mV"
        else:
            decoded[f"{main}:{sub}"] = format_value(field, data)
        offset = end
    return (address, decoded) if decoded else None


class CanFeed:
    def __init__(self, client, command, index, interval=5):
        if interval not in (1, 2, 5, 10, 30):
            raise ValueError("Invalid refresh interval")
        self.interval = int(interval)
        command = f"CANLOADER_REFRESH={self.interval} " + command
        self.client = client
        self.index = index
        self.lock = Lock()
        self.stopped = Event()
        self.channel = None
        self.last_request = time.monotonic()
        self.last_batch = None
        self.retry_after = None
        self.state = "starting"
        self.error = ""
        self.values = {}
        self.measurement_reset_at = {}
        Thread(target=self.run, args=(command,), daemon=True, name="can-data-stream").start()

    def close(self):
        self.stopped.set()
        with self.lock:
            channel = self.channel
            self.values.clear()
        if channel is not None:
            channel.close()

    def snapshot(self, address):
        now = time.monotonic()
        with self.lock:
            self.last_request = now
            if self.channel and not self.channel.closed:
                try:
                    self.channel.sendall(b".")
                except OSError:
                    self.stopped.set()
                    self.values.clear()
                    return {"state": "disconnected"}
            result = {"state": self.state, "error": self.error, "clusters": sorted(self.values),
                      "values": {key: {"text": text}
                                 for key, (text, received) in self.values.get(address, {}).items()}}
        return result

    def clear_measurements(self, address, mains):
        with self.lock:
            cutoffs = dict.fromkeys(map(str, mains), time.monotonic())
            self.measurement_reset_at.setdefault(address, {}).update(cutoffs)
            values = self.values.get(address, {})
            for key in tuple(values):
                if key.partition(":")[0] in cutoffs:
                    del values[key]

    def read_batches(self, stdout, stderr):
        while not self.stopped.is_set():
            line = stdout.readline(MAX_BATCH_LINE)
            if not line or len(line) >= MAX_BATCH_LINE:
                if not line:
                    detail = stderr.read(2048).decode(errors="replace").strip()
                    if detail:
                        logging.warning("PLC CAN reader: %s", detail)
                raise RuntimeError("PLC 采集进程已退出或返回了无效数据。")
            yield json.loads(line)

    def run(self, command):
        channel = None
        try:
            stdin, stdout, stderr = self.client.exec_command(command, timeout=self.interval + 15)
            channel = stdout.channel
            batches = self.read_batches(stdout, stderr)
            with self.lock:
                self.channel = channel
                if self.stopped.is_set():
                    return
            for batch in batches:
                if self.stopped.is_set():
                    break
                if batch.get("error"):
                    raise RuntimeError(batch["error"])
                updated = []
                now = time.monotonic()
                for can_id, data in batch["frames"]:
                    result = decode_frame(self.index, can_id, bytes.fromhex(data))
                    if result is not None:
                        updated.append(result)
                with self.lock:
                    if now - self.last_request > 2 * self.interval + 15:
                        self.stopped.set()
                        break
                    for address, main, start, count in batch.get("expired", []):
                        fields = self.values.get(address, {})
                        for sub in range(start, start + count):
                            fields.pop(f"{main}:{sub}", None)
                        if not fields:
                            self.values.pop(address, None)
                    self.last_batch = now
                    self.state = "ready" if batch["ready"] else "unavailable"
                    for address, values in updated:
                        cutoffs = self.measurement_reset_at.get(address, {})
                        self.values.setdefault(address, {}).update(
                            (key, (text, now)) for key, text in values.items()
                            if now >= cutoffs.get(key.partition(":")[0], 0))
        except Exception as exc:
            if not self.stopped.is_set():
                logging.warning("CAN data stream stopped: %s", exc)
                with self.lock:
                    self.state = "failed"
                    self.error = str(exc)
                    self.retry_after = time.monotonic() + 6
        finally:
            with self.lock:
                self.values.clear()
                self.channel = None
            if channel is not None:
                channel.close()
