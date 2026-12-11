"""Portable Windows entry point with startup logging before app imports."""

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import sys


def main():
    folder = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "PLC-BMS-Data-Console"
    log_path = folder / "startup.log"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(log_path, maxBytes=256 * 1024, backupCount=1, encoding="utf-8")
    except OSError as exc:
        print(f"Could not write the startup log: {exc}", file=sys.stderr)
        handler = logging.StreamHandler()
        log_path = None
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[handler],
    )
    logging.info("Starting PLC BMS Data Console. OS: %s; architecture: %s; Python: %s.",
                 platform.platform(), platform.machine(), platform.python_version())
    try:
        logging.info("Loading application and SSH libraries.")
        from app import main as run_application
        logging.info("Application and SSH libraries loaded.")
        run_application()
    except Exception:
        logging.exception("Startup or local server failed.")
        if log_path:
            print(f"PLC BMS Data Console failed. See {log_path}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
