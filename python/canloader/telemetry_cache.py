"""One bounded delta stream per SSH session and GDS instance."""
from collections import OrderedDict
import json
import os
import select
import time

TELEMETRY_STALE_SECONDS = 180

OVERVIEW_MAINS = frozenset({50, 51, 52, 53, 80, 82, 83, 84, 89, 90, 93, 245})


def telemetry_key(can_id, payload):
    address = (can_id >> 16) & 0xFF
    if not 80 <= address <= 88 or (can_id >> 8) & 0xFF != 0xFF:
        return None
    if not 3 <= len(payload) <= 8:
        return None
    count = payload[0] & 7
    if not 0 < count <= len(payload) - 2:
        return None
    return address, can_id & 0xFF, payload[1], count


class DeltaStream:
    LIMIT = 10000

    def __init__(self):
        self.cache = OrderedDict()
        self.interval = int(os.environ.get("CANLOADER_REFRESH", "5"))
        if self.interval not in (1, 2, 5, 10, 30):
            raise ValueError("Invalid refresh interval")
        self.control_at = time.monotonic()
        self.deadline = self.control_at + 1
        self.lease = self.control_at + self.interval * 2 + 15
        self.evicted = set()
        self.view_cluster = None

    def put(self, can_id, data):
        key = telemetry_key(can_id, data)
        if key is None:
            return
        old = self.cache.pop(key, None)
        if len(self.cache) >= self.LIMIT:
            removed, (_, sent, _) = self.cache.popitem(last=False)
            if sent is not None:
                self.evicted.add(removed)
        self.cache[key] = ((can_id, bytes(data)), old[1] if old else None, time.monotonic())

    def batch(self, now, ready):
        frames, expired = [], list(self.evicted)
        self.evicted.clear()
        for key, (value, sent, seen) in list(self.cache.items()):
            if now - seen >= TELEMETRY_STALE_SECONDS:
                del self.cache[key]
                if sent is not None:
                    expired.append(key)
            elif value != sent:
                frames.append([value[0], value[1].hex()])
                self.cache[key] = value, value, seen
        return dict(ready=ready, frames=frames, expired=expired)

    def tick(self, ready):
        now = time.monotonic()
        if now >= self.control_at and "CANLOADER_REFRESH" in os.environ:
            self.control_at = now + 0.2
            if select.select([0], [], [], 0)[0]:
                message = os.read(0, 256)
                if not message:
                    return False
                self.lease = now + self.interval * 2 + 15
                # One byte identifies a cluster whose measurement query was restarted.
                for byte in reversed(message):
                    if 0xD0 <= byte <= 0xD8:
                        self.view_cluster = 0x50 + byte - 0xD0
                        break
                for address in set(message) & set(range(0x50, 0x59)):
                    for key in list(self.cache):
                        if key[0] == address and key[1] in (160, 161, 162):
                            value, _, seen = self.cache[key]
                            self.cache[key] = value, None, seen
            if now >= self.lease:
                return False
        if now >= self.deadline:
            print(json.dumps(self.batch(now, ready), separators=(",", ":")), flush=True)
            self.deadline = now + self.interval
        return True
