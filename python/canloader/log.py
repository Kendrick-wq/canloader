"""Small thread-safe file and console logger."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from threading import Lock


class LoaderLog:
    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "canloader.log"
        self._lock = Lock()

    def write(self, level: str, message: str) -> None:
        timestamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        clean_message = message.replace("\n", " | ")
        line = f"{timestamp},{level},{clean_message}"
        with self._lock:
            with self.path.open("a", encoding="utf-8") as output:
                output.write(line)
                output.write("\n")
        print(line, flush=True)

    def info(self, message: str) -> None:
        self.write("INFO", message)

    def warning(self, message: str) -> None:
        self.write("WARN", message)

    def error(self, message: str) -> None:
        self.write("ERROR", message)
