"""Capture raw CAN frames on the PLC and write a compressed ZIP archive."""

import argparse
import csv
from itertools import count
import json
import logging
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryFile
import time
import zipfile

ROOT = Path("/opt/canloader")
MAX_SECONDS = 60
MAX_FRAMES = 500000
MAX_BYTES = 8 * 1024 * 1024
CAPTURE_RESERVE_BYTES = 32 * 1024 * 1024
CAPTURE_LIMIT = 2
CAPTURE_ARCHIVE = re.compile(r"capture-[0-9]{8}-[0-9]{6}(?:_[0-9]+)?\.zip")


def rotate_captures(folder, *, newest=None):
    archives = sorted(
        (path for path in folder.iterdir()
         if CAPTURE_ARCHIVE.fullmatch(path.name) and not path.is_symlink() and path.is_file() and path != newest),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
        reverse=True,
    )
    keep = CAPTURE_LIMIT if newest is None else CAPTURE_LIMIT - 1
    archives = [path for path in archives if not remove_oversized_capture(path)]
    for path in archives[keep:]:
        path.unlink(missing_ok=True)


def remove_oversized_capture(path):
    if path.stat().st_size <= MAX_BYTES:
        return False
    path.unlink()
    return True


def capture_path(folder):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for number in count(1):
        suffix = "" if number == 1 else f"_{number}"
        path = folder / f"capture-{stamp}{suffix}.zip"
        if not path.exists() and not path.is_symlink():
            return path


def capture_frames(folder, seconds, can):
    zip_path = capture_path(folder)
    pending = folder / ".capture.zip.tmp"
    frames = 0
    try:
        can.start()
        if getattr(can, "wait_receive_all", None):
            can.wait_receive_all()
        started = time.monotonic()
        with TemporaryFile(mode="w+", dir=folder, encoding="utf-8", newline="") as output:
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
                    frames += 1
                    if frames >= MAX_FRAMES or output.tell() >= MAX_BYTES:
                        raise RuntimeError("Capture size limit reached.")
                time.sleep(0.02)
            output.seek(0)
            pending.unlink(missing_ok=True)
            with zipfile.ZipFile(pending, "x", compression=zipfile.ZIP_DEFLATED) as archive:
                with archive.open("frames.csv", "w") as destination:
                    shutil.copyfileobj(output.buffer, destination)
        if pending.stat().st_size > MAX_BYTES:
            raise RuntimeError("抓包 ZIP 超过 8 MiB 上限。")
        pending.replace(zip_path)
        rotate_captures(folder, newest=zip_path)
        return {"ok": True, "path": str(zip_path), "frames": frames, "bytes": zip_path.stat().st_size}
    finally:
        pending.unlink(missing_ok=True)
        can.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "captures")
    args = parser.parse_args()
    seconds = max(0.5, min(MAX_SECONDS, args.seconds))
    try:
        import fcntl

        from .plc_gds import PlcGdsCan

        folder = args.output_dir
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / ".capture.lock").open("ab") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("A CAN capture is already running on this PLC.") from exc
            (folder / ".capture.zip.tmp").unlink(missing_ok=True)
            rotate_captures(folder)
            if shutil.disk_usage(folder).free < CAPTURE_RESERVE_BYTES + 2 * MAX_BYTES:
                raise RuntimeError("PLC 剩余空间不足 48 MiB，已停止抓包。")
            prefix = os.environ.get("CANLOADER_PLC_PREFIX", "Arp.Plc.Eclr/main12.")
            result = capture_frames(folder, seconds, PlcGdsCan(logging.getLogger(__name__), prefix=prefix))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), flush=True)
        return 1
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
