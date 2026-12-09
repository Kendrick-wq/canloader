"""Small thread-safe file and console logger."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import re
from threading import Lock


class LoaderLog:
    def __init__(self, directory: str | Path, filename: str = "canloader.log") -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / filename
        self._lock = Lock()

    def write(self, level: str, message: str) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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


@contextmanager
def upgrade_log(directory: Path):
    """Rotate upgrade logs while reserving this directory for one upgrade."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "upgrade.lock").open("a+b") as lock_file:
        try:
            if os.name == "nt":
                import msvcrt

                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError(f"Could not lock upgrade logs in {directory}: {exc}") from exc

        migrated_latest = migrate_upgrade_logs(directory)
        prior_logs = sorted(
            path for path in directory.glob("upgrade-*.log")
            if re.fullmatch(r"upgrade-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(?:_\d+)?\.log", path.name)
        )
        lock_file.seek(0)
        last_name = lock_file.read().decode("ascii", errors="replace").strip()
        previous = next((path for path in prior_logs if path.name == last_name), None)
        if previous is None and prior_logs:
            previous = migrated_latest or prior_logs[-1]

        current = _available_log_path(directory, datetime.now())
        current.touch(exist_ok=False)
        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(current.name.encode("ascii"))
        lock_file.flush()
        for path in prior_logs:
            if path != previous:
                path.unlink()
        log = LoaderLog(directory, current.name)
        yield log


def migrate_upgrade_logs(directory: Path) -> Path | None:
    """Name legacy log slots using the timestamp of their first record."""
    latest = None
    for name in ("upgrade-previous.log", "upgrade-latest.log"):
        old = directory / name
        if not old.is_file():
            continue
        with old.open(encoding="utf-8") as history:
            first_timestamp = history.readline().split(",", 1)[0]
        try:
            started_at = datetime.fromisoformat(first_timestamp)
        except ValueError:
            started_at = datetime.fromtimestamp(old.stat().st_mtime)
        latest = _available_log_path(directory, started_at)
        old.rename(latest)
    return latest


def _available_log_path(directory: Path, started_at: datetime) -> Path:
    stem = started_at.strftime("upgrade-%Y-%m-%d_%H-%M-%S")
    path = directory / f"{stem}.log"
    suffix = 1
    while path.exists():
        suffix += 1
        path = directory / f"{stem}_{suffix}.log"
    return path
