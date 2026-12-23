"""Local operator passwords and short-lived administrator sessions."""

import hashlib
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from threading import Lock
import time


PASSWORD_ROUNDS = 600_000
SESSION_SECONDS = 8 * 60 * 60


def valid_password(value):
    return isinstance(value, str) and 1 <= len(value) <= 128 and value.isprintable()


def password_digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ROUNDS)


class OperatorAccess:
    def __init__(self, path: Path):
        self.path = path
        self.lock = Lock()
        self.token = ""
        self.expires = 0
        self.failures = 0
        self.retry_at = 0

    def authorized(self, token):
        with self.lock:
            return self._authorized(token)

    def _authorized(self, token):
        return bool(self.token and time.monotonic() < self.expires
                    and secrets.compare_digest(token.encode("utf-8"), self.token.encode("ascii")))

    def _matches(self, password):
        try:
            stored = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return secrets.compare_digest(password.encode("utf-8"), b"admin")
        record = json.loads(stored)
        salt = bytes.fromhex(record["salt"])
        digest = bytes.fromhex(record["digest"])
        if len(salt) != 16 or len(digest) != 32:
            raise ValueError("无效的管理员密码记录。")
        return secrets.compare_digest(password_digest(password, salt), digest)

    def _verify(self, password):
        if time.monotonic() < self.retry_at:
            return 429
        if not self._matches(password):
            self.failures += 1
            if self.failures >= 5:
                self.retry_at = time.monotonic() + 30
                self.failures = 0
            return 401
        self.failures = 0
        return 200

    def _new_session(self):
        self.token = secrets.token_urlsafe(32)
        self.expires = time.monotonic() + SESSION_SECONDS
        return self.token

    def login(self, password):
        with self.lock:
            status = self._verify(password)
            return status, self._new_session() if status == 200 else ""

    def logout(self, token):
        with self.lock:
            if self._authorized(token):
                self.token = ""

    def change_password(self, token, current, password):
        with self.lock:
            if not self._authorized(token):
                return 403, ""
            status = self._verify(current)
            if status != 200:
                return status, ""
            salt = secrets.token_bytes(16)
            record = {"salt": salt.hex(), "digest": password_digest(password, salt).hex()}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=self.path.parent) as directory:
                pending = Path(directory) / self.path.name
                pending.write_text(json.dumps(record), encoding="utf-8")
                pending.replace(self.path)
            return 200, self._new_session()
