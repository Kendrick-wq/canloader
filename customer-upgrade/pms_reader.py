"""Read and capture CAN frames from the active PMS GDS process image.

This script runs on the PLC and is used while the PMS project is active.  It
does not touch the PMS project or deploy our own CAN runtime.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import zipfile
from pathlib import Path

import grpc
from Plc.Gds import IDataAccessService_pb2 as data_access
from Plc.Gds import IDataAccessService_pb2_grpc as data_access_grpc

INPUTS = (
    "Arp.Plc.Eclr/Main.arrInputPD_BCMU",
    "Arp.Plc.Eclr/Main.arrInputPD_ACDC",
    "Arp.Plc.Eclr/EVSE.arrInputPD1",
    "Arp.Plc.Eclr/Connector1.arrInputPD4",
    "Arp.Plc.Eclr/Connector2.arrInputPD4",
)
CAPTURE_DIR = Path("/opt/canloader/captures")


def decode_pd(raw: bytes, header: int = 6):
    """Decode packed AXL CAN IN process data into (id, extended, payload)."""
    frames = []
    offset = header
    while offset < len(raw):
        flag = raw[offset]
        num_bytes = flag >> 4
        extended = bool(flag & 1)
        if num_bytes == 0 or offset + 1 + num_bytes > len(raw):
            break
        id_bytes = 4 if extended else 2
        if num_bytes < id_bytes:
            break
        can_id = int.from_bytes(raw[offset + 1:offset + 1 + id_bytes], "little")
        payload = raw[offset + 1 + id_bytes:offset + 1 + num_bytes]
        frames.append((can_id, extended, payload))
        offset += 1 + num_bytes
    return frames


class Reader:
    def __init__(self, station=None):
        self.station = station
        self.previous_station_input = None
        self.channel = grpc.insecure_channel("unix:/run/plcnext/grpc.sock")
        self.stub = data_access_grpc.IDataAccessServiceStub(self.channel)

    def read(self, names=INPUTS):
        if self.station:
            index = self.station[-1]
            names = (f"Arp.Plc.Eclr/MainProgram.arrInputPD_BSMU{index}",
                     f"Arp.Plc.Eclr/Bess{index}_AR_Valid",
                     f"Arp.Plc.Eclr/Bess{index}_CanMaster1_SM_IOPS")
        reply = self.stub.Read(
            data_access.IDataAccessServiceReadRequest(portNames=list(names)), timeout=5
        )
        if self.station:
            items = reply._ReturnValue
            if len(items) != 3 or any(item.Error for item in items):
                self.previous_station_input = None
                raise RuntimeError(f"{self.station}: PMS GDS mapping unavailable")
            data, valid, iops = (item.Value for item in items)
            iops_good = bool(iops.Uint16Value & 0x80)
            # This customer image maps CAN IOPS only for bess1. For unmapped
            # ports require valid AR and a new, running input box.
            check_for_changes = self.station in {"bess2", "bess3", "bess4"} and iops.Uint16Value == 0
            if not valid.BoolValue or not (iops_good or check_for_changes):
                self.previous_station_input = None
                raise RuntimeError(f"{self.station}: PROFINET CAN input invalid")
            raw = bytes(e.Uint8Value & 255 for e in data.ArrayValue.ArrayElements)
            if len(raw) != 64:
                self.previous_station_input = None
                raise RuntimeError(f"{self.station}: expected 64-byte CAN input")
            previous, self.previous_station_input = self.previous_station_input, raw
            if check_for_changes and (previous is None or raw == previous or raw[0] & 3
                                      or raw[1] & 8 or not 1 <= raw[2] <= 19):
                return []
            # Bytes past the current frame count can contain old PDO data.
            return decode_pd(raw, 6)[:raw[2]]
        frames = []
        for name, item in zip(names, reply._ReturnValue):
            if item.Error != 0 or not item.Value.HasField("ArrayValue"):
                continue
            raw = bytes(element.Uint8Value & 0xFF for element in item.Value.ArrayValue.ArrayElements)
            frames.extend(decode_pd(raw, 6))
        return frames

    def close(self):
        self.channel.close()


def telemetry(reader):
    from telemetry_cache import DeltaStream
    stream = DeltaStream()
    while True:
        try:
            for can_id, extended, payload in reader.read((INPUTS[0],)):
                if extended:
                    stream.put(can_id, payload)
            if not stream.tick(True):
                return
        except BrokenPipeError:
            return
        except Exception as exc:
            print(json.dumps({"error": str(exc)}), flush=True)
            return
        time.sleep(0.05)


def capture(reader, seconds):
    CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = CAPTURE_DIR / f"capture-{stamp}.zip"
    if path.exists():
        index = 2
        while (CAPTURE_DIR / f"capture-{stamp}_{index}.zip").exists():
            index += 1
        path = CAPTURE_DIR / f"capture-{stamp}_{index}.zip"
    pending = CAPTURE_DIR / ".pms-capture.zip.tmp"
    previous = None
    count = 0
    started = time.monotonic()
    try:
        with (CAPTURE_DIR / ".pms-capture.lock").open("w") as lock:
            lock.write(str(os.getpid()))
        with zipfile.ZipFile(pending, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            with archive.open("frames.csv", "w") as destination:
                text = destination
                writer = csv.writer(_TextWriter(text))
                writer.writerow(["timestamp_s", "can_id", "extended", "remote", "dlc", "data"])
                while time.monotonic() - started < seconds:
                    current = reader.read()
                    keys = set()
                    for can_id, extended, payload in current:
                        key = (can_id, extended, payload)
                        keys.add(key)
                        if previous is not None and key in previous:
                            continue
                        writer.writerow([
                            f"{time.monotonic() - started:.6f}",
                            f"{can_id:08X}", int(extended), 0, len(payload), payload.hex().upper(),
                        ])
                        count += 1
                    previous = keys
                    time.sleep(0.02)
                    if count >= 500000:
                        raise RuntimeError("Capture size limit reached.")
        pending.replace(path)
        for old in sorted(CAPTURE_DIR.glob("capture-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)[2:]:
            old.unlink(missing_ok=True)
        return {"ok": True, "path": str(path), "frames": count, "bytes": path.stat().st_size}
    finally:
        pending.unlink(missing_ok=True)


class _TextWriter:
    """Small text adapter so csv.writer can write into a ZIP member."""

    def __init__(self, binary):
        self.binary = binary

    def write(self, text):
        self.binary.write(text.encode("utf-8"))
        return len(text)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--station", choices=("bess1", "bess2", "bess3", "bess4"))
    parser.add_argument("--capture", type=float)
    parser.add_argument("--seconds", type=float, default=0)
    args = parser.parse_args()
    reader = Reader(args.station)
    try:
        if args.capture is not None:
            seconds = max(0.5, min(60.0, args.capture))
            print(json.dumps(capture(reader, seconds), separators=(",", ":")), flush=True)
        else:
            telemetry(reader)
    finally:
        reader.close()


if __name__ == "__main__":
    main()
