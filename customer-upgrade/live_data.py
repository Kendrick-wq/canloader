"""Decode CAN telemetry using the imported workbook and cache the latest values."""

from decimal import Decimal
import json
import logging
from math import isfinite
import re
from threading import Event, Lock, Thread
import time

from canloader.telemetry import ADSC_INDICES, telemetry_key
from canloader.telemetry_cache import OVERVIEW_MAINS, TELEMETRY_STALE_SECONDS


INTEGER_TYPE = re.compile(r"([USiI])(8|16|32|64)(?:R)?", re.I)
SUB_INDEX = re.compile(r"(\d+)(?:\s*[-–~～]\s*(\d+))?")
UNIT = re.compile(r"单位\s*[:：]\s*(?:(\d+(?:\.\d+)?)\s*)?([^\s，。；;,）)(（]+)", re.I)
MAX_BATCH_LINE = 1024 * 1024
SUMMARY_FIELDS = frozenset({"80:3", "80:0", "80:1", "93:0", "93:15", "80:5", "50:1", "80:13"})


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


class OverviewCache:
    def __init__(self):
        self.values = {}
        self.seen_clusters = {}
        self.lock = Lock()

    def update(self, index, frames, now):
        entries = []
        sources = {}
        for can_id, data, *metadata in frames:
            # New readers include CAN reception age. Older readers omit it.
            age = metadata[0] if metadata else 0
            seen = now - max(0, age)
            if can_id & 255 in OVERVIEW_MAINS:
                payload = bytes.fromhex(data)
                key = telemetry_key(can_id, payload)
                if key is None:
                    continue
                sources[key[0]] = max(seen, sources.get(key[0], seen))
                decoded = decode_frame(index, can_id, payload)
                if decoded is not None:
                    entries.append((*decoded, seen))
        with self.lock:
            for address, seen in sources.items():
                self.seen_clusters[address] = max(seen, self.seen_clusters.get(address, seen))
            for address, values, seen in entries:
                fields = self.values.setdefault(address, {})
                for key, value in values.items():
                    if key not in fields or seen >= fields[key][1]:
                        fields[key] = (value, seen)

    def snapshot(self, address, now):
        with self.lock:
            return {key: {"text": value} for key, (value, seen) in self.values.get(address, {}).items()
                    if now - seen < TELEMETRY_STALE_SECONDS}

    def clusters(self, now):
        with self.lock:
            return {address for address, seen in self.seen_clusters.items() if now - seen < TELEMETRY_STALE_SECONDS}

    def summary(self, now):
        with self.lock:
            return {
                address: {key: value for key, (value, seen) in self.values.get(address, {}).items()
                          if key in SUMMARY_FIELDS and now - seen < TELEMETRY_STALE_SECONDS}
                for address, seen in self.seen_clusters.items() if now - seen < TELEMETRY_STALE_SECONDS
            }


class CanFeed:
    def __init__(self, client, command, index, interval=5, cluster=None, overview=None):
        if interval not in (1, 2, 5, 10, 30):
            raise ValueError("Invalid refresh interval")
        self.interval = int(interval)
        self.cluster = cluster
        self.requested_cluster = cluster
        self.overview = overview
        self.filter_ready = False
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
        self.limit_values = {}
        self.measurement_reset_at = {}
        Thread(target=self.run, args=(command,), daemon=True, name="can-data-stream").start()

    def close(self):
        self.stopped.set()
        with self.lock:
            channel = self.channel
            self.values.clear()
            self.limit_values.clear()
        if channel is not None:
            self._stop_channel(channel)

    def _stop_channel(self, channel):
        if self.cluster is not None:
            # Keep reading until the worker exits so it can restore the CAN
            # filter, release the remote lock, and report its exit status.
            try:
                channel.shutdown_write()
                return
            except OSError:
                pass
        channel.close()

    def snapshot(self, address, *, overview_only=False, summary=False):
        now = time.monotonic()
        with self.lock:
            self.last_request = now
            if self.channel and not self.channel.closed:
                try:
                    if not summary and self.overview is not None and self.requested_cluster != address:
                        self.channel.sendall(bytes((0xD0 + address - 0x50,)))
                        self.requested_cluster = address
                        self.filter_ready = False
                        self.state = "starting"
                        self.values.clear()
                    else:
                        self.channel.sendall(b".")
                except OSError:
                    self.stopped.set()
                    self.values.clear()
                    return {"state": "disconnected"}
            result = {"state": self.state, "error": self.error, "clusters": sorted(self.values),
                      "values": {key: {"text": text}
                                 for key, (text, received) in self.values.get(address, {}).items()}}
            result["limits"] = {source: value for source, (value, _) in self.limit_values.items()}
            if summary and self.overview is None:
                # Delta batches omit unchanged values. The PLC expires fields
                # based on actual CAN reception and reports them in "expired".
                result["summary"] = {
                    source: {key: value for key, (value, _) in fields.items()
                             if key in SUMMARY_FIELDS}
                    for source, fields in self.values.items()
                    if fields.keys() & SUMMARY_FIELDS
                }
        if self.overview is not None:
            brief = self.overview.snapshot(address, now)
            result["values"] = brief if overview_only else {**brief, **result["values"]}
            result["clusters"] = sorted(set(result["clusters"]) | self.overview.clusters(now))
            if summary:
                result["summary"] = self.overview.summary(now)
        return result

    def keepalive(self):
        with self.lock:
            self.last_request = time.monotonic()
            if self.channel and not self.channel.closed:
                self.channel.sendall(b".")

    def clear_measurements(self, address, mains):
        with self.lock:
            cutoffs = dict.fromkeys(map(str, mains), time.monotonic())
            self.measurement_reset_at.setdefault(address, {}).update(cutoffs)
            values = self.values.get(address, {})
            for key in tuple(values):
                if key.partition(":")[0] in cutoffs:
                    del values[key]

    def read_batches(self, stdout, stderr):
        while True:
            line = stdout.readline(MAX_BATCH_LINE)
            if not line:
                detail = stderr.read(2048).decode(errors="replace").strip()
                channel = stdout.channel
                code = channel.recv_exit_status() if channel.exit_status_ready() else None
                transport = self.client.get_transport()
                logging.log(logging.INFO if self.stopped.is_set() else logging.WARNING,
                            "PLC CAN stream EOF cluster=%s exit=%s ssh_active=%s stderr=%s",
                            self.cluster, code, bool(transport and transport.is_active()), detail)
                if self.stopped.is_set():
                    return
                if code == 75:
                    raise RuntimeError("上一条 PLC 采集尚未释放过滤锁。")
                raise RuntimeError(f"PLC 采集通道提前结束（退出码 {code}）。")
            if len(line) >= MAX_BATCH_LINE:
                raise RuntimeError("PLC 采集数据超过单批大小限制。")
            yield json.loads(line)

    def run(self, command):
        channel = None
        try:
            stdin, stdout, stderr = self.client.exec_command(command, timeout=self.interval + 15)
            channel = stdout.channel
            batches = self.read_batches(stdout, stderr)
            with self.lock:
                self.channel = channel
                stopped = self.stopped.is_set()
            if stopped:
                self._stop_channel(channel)
            for batch in batches:
                if self.stopped.is_set():
                    continue
                if batch.get("error"):
                    raise RuntimeError(batch["error"])
                if batch.get("filter") or batch.get("first_frame"):
                    logging.info("CAN cluster stream: %s", batch.get("filter") or batch["first_frame"])
                updated = []
                limits = {}
                now = time.monotonic()
                if self.overview is not None and not self.stopped.is_set():
                    self.overview.update(self.index, batch.get("overview", ()), now)
                for can_id, data in batch["frames"]:
                    payload = bytes.fromhex(data)
                    if can_id & 0x1E00FFFF == 0x0C00FF6C and len(payload) >= 4:
                        key = telemetry_key(can_id, payload)
                        if key is not None:
                            source, _, start, count = key
                            if count * 2 == len(payload) - 2 and start <= 2 < start + count:
                                offset = 2 + 2 * (2 - start)
                                value = int.from_bytes(payload[offset:offset + 2], "little")
                                limits[source] = (value, now)
                    result = decode_frame(self.index, can_id, payload)
                    if result is not None:
                        updated.append(result)
                with self.lock:
                    if batch.get("filter"):
                        self.cluster = batch["filter"]["cluster"]
                        self.filter_ready = self.cluster == self.requested_cluster
                    if now - self.last_request > 2 * self.interval + 15:
                        self.stopped.set()
                        self._stop_channel(channel)
                        continue
                    for address, main, start, count in batch.get("expired", []):
                        if main == 108 and start <= 2 < start + count:
                            self.limit_values.pop(address, None)
                        fields = self.values.get(address, {})
                        for sub in range(start, start + count):
                            fields.pop(f"{main}:{sub}", None)
                        if not fields:
                            self.values.pop(address, None)
                    self.limit_values.update(limits)
                    self.last_batch = now
                    self.state = ("starting" if self.overview is not None and not self.filter_ready
                                  else "ready" if batch["ready"] else "unavailable")
                    for address, values in updated:
                        if self.overview is not None and (
                            not self.filter_ready or address != self.requested_cluster
                        ):
                            continue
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
                self.limit_values.clear()
                self.channel = None
            if channel is not None:
                channel.close()
