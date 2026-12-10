"""Capture raw CAN frames on the PLC and write a compressed ZIP archive."""

import argparse
import csv
import gzip
import json
import logging
from pathlib import Path
import time
import zipfile

from .plc_gds import PlcGdsCan, PlcGdsError


ROOT = Path("/opt/canloader")
MAX_SECONDS = 60
MAX_FRAMES = 500000
MAX_BYTES = 64 * 1024 * 1024


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "captures")
    args = parser.parse_args()
    seconds = max(0.5, min(MAX_SECONDS, args.seconds))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    wall_started = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(wall_started))
    stem = f"capture-{stamp}"
    csv_path = args.output_dir / f"{stem}.csv.gz"
    zip_path = args.output_dir / f"{stem}.zip"
    can = PlcGdsCan(logging.getLogger(__name__))
    count = 0
    started = time.monotonic()
    try:
        can.start()
        with gzip.open(csv_path, "wt", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(["timestamp_s", "can_id", "extended", "remote", "dlc", "data"])
            while time.monotonic() - started < seconds:
                for frame in can.drain_frames():
                    writer.writerow([
                        f"{time.monotonic() - started:.6f}",
                        f"{frame.can_id:08X}",
                        int(frame.extended),
                        int(frame.remote),
                        len(frame.data),
                        frame.data.hex().upper(),
                    ])
                    count += 1
                    if count >= MAX_FRAMES or output.tell() >= MAX_BYTES:
                        raise RuntimeError("Capture size limit reached.")
                time.sleep(0.02)
        metadata = {
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(wall_started)),
            "duration_s": round(time.monotonic() - started, 3),
            "frames": count,
            "can_ready": bool(can.status.rx_ready),
            "bus_off": bool(can.status.rx_bus_off),
            "overrun": bool(can.status.rx_overrun),
        }
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(csv_path, "frames.csv")
            archive.writestr("metadata.json", json.dumps(metadata, ensure_ascii=False, indent=2))
        csv_path.unlink(missing_ok=True)
        print(json.dumps({"ok": True, "path": str(zip_path), "frames": count,
                          "bytes": zip_path.stat().st_size, "metadata": metadata}), flush=True)
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc), "frames": count}), flush=True)
        return 1
    finally:
        can.close()


if __name__ == "__main__":
    raise SystemExit(main())
