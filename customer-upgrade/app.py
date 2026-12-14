"""Loopback-only web UI for the PLC CAN firmware upgrader."""

import argparse
import base64
import binascii
from contextlib import closing, nullcontext
import csv
from datetime import datetime
import errno
import gzip
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
from shlex import quote
import stat
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import time
import webbrowser
import zipfile

import paramiko
from canloader.firmware import parse_firmware
from canloader.params import type_size
from canloader.telemetry import ADSC_INDICES
from canloader.work_state import work_state_frame
from debug_login import load_debug_login
from live_data import CanFeed, index_fields
from template_parser import TemplateError, parse_template


ASSETS = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
RELEASE_FILES = ("release.tar.gz", "dependencies.tar.gz", "dependencies.json")
MAX_REQUEST = 5 * 1024 * 1024
MAX_TEMPLATE = 4 * 1024 * 1024
MAX_CAPTURE = 64 * 1024 * 1024
MAX_TEMPLATE_REQUEST = 4 * ((MAX_TEMPLATE + 2) // 3) + 1024
PROGRESS = re.compile(r"\bProgress (\d+)%, retries=(\d+), elapsed=([\d.]+)s")
DEVICE_STATUS = re.compile(r"\b(Discovered|Before upgrade|Before reset|After reset): net=(\d+), addr=(\d+).*?\bboot=([^,\s]+), app=([^,\s]+)")
DRIVER_INSTALL_REQUIRED = 3
REMOTE = "/opt/canloader"
UPGRADE_LOG = re.compile(r"upgrade-(?:[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}-[0-9]{2}(?:_[0-9]+)?|latest|previous)\.log")
MAX_LOG = 16 * 1024 * 1024
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "PLC-BMS-Data-Console"
MEASUREMENT_GROUPS = {"adsc": ("first", "other"), "cvow": ("afe",)}


def measurement_rules(data, *, legacy=False):
    if not isinstance(data, dict):
        raise ValueError("无效的异常规则。")
    rules = {}
    for name, groups in MEASUREMENT_GROUPS.items():
        source = data.get(name, {})
        if not isinstance(source, dict):
            raise ValueError("无效的异常规则。")
        rules[name] = {}
        for group in groups:
            rule = source.get(group, {"operator": "lt", "threshold": None})
            if legacy and isinstance(rule, list) and len(rule) == 2:
                lower, upper = rule
                # A legacy range with both sides set requires a new choice of direction.
                if lower is None and upper is not None:
                    rule = {"operator": "gt", "threshold": upper}
                else:
                    rule = {"operator": "lt", "threshold": lower if upper is None else None}
            if not isinstance(rule, dict) or rule.get("operator") not in ("lt", "gt") or "threshold" not in rule:
                raise ValueError("请选择有效的比较条件。")
            threshold = rule["threshold"]
            if threshold is not None and (type(threshold) not in (int, float) or not math.isfinite(threshold)):
                raise ValueError("阈值必须是有效数字。")
            rules[name][group] = {"operator": rule["operator"], "threshold": threshold}
    return rules


def load_measurement_rules():
    try:
        return measurement_rules(
            json.loads((STATE_DIR / "measurement-rules.json").read_text(encoding="utf-8")), legacy=True,
        )
    except (OSError, ValueError, OverflowError):
        return measurement_rules({})

CLEAR_UPGRADE_LOGS = """
from contextlib import ExitStack
import fcntl
from pathlib import Path
import re
import sys

root = Path(sys.argv[1])
pattern = re.compile(sys.argv[2])
if not root.exists():
    sys.exit(0)
with ExitStack() as stack:
    for name in ("web-upgrade.lock", "upgrade.lock"):
        lock = stack.enter_context((root / name).open("a+b"))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(75)
    for path in root.iterdir():
        if pattern.fullmatch(path.name) and not path.is_symlink() and path.is_file():
            path.unlink(missing_ok=True)
"""


class Job:
    def __init__(self, *, net=None, discover=False, install=False):
        self.net = net
        self.discover = discover
        self.install = install
        self.reader_command = None
        self.folder = None
        self.lock = Lock()
        self.cancel_requested = Event()
        self.lines = []
        self.devices = {}
        self.transfers = {}
        self.values = dict(state="running", progress=None, retries=0, elapsed=0)

    def record(self, line, **values):
        with self.lock:
            self.lines.append(line)
            if progress := PROGRESS.search(line):
                percent, retries, elapsed = progress.groups()
                self.values.update(progress=int(percent), retries=int(retries), elapsed=float(elapsed))
            if device := DEVICE_STATUS.search(line):
                phase, net, address, boot, app = device.groups()
                key = (int(net), int(address))
                self.devices[key] = dict(net=key[0], address=key[1], boot=boot, app=app, phase=phase)
            self.values.update(values)

    def request_cancel(self):
        with self.lock:
            if self.values["state"] != "running":
                return False
            self.cancel_requested.set()
            self.values["state"] = "cancelling"
            self.lines.append("Cancellation requested. Waiting for the PLC.")
            return True

    def snapshot(self, start=0):
        with self.lock:
            return dict(self.values, net=self.net, lines=self.lines[start:], next=len(self.lines),
                        devices=[self.devices[key] for key in sorted(self.devices)],
                        transfers=[value.copy() for value in self.transfers.values()])

    def transfer(self, kind, **values):
        with self.lock:
            self.transfers.setdefault(kind, {"kind": kind, "sent": 0, "speed": 0}).update(values)


class RememberHostKey(paramiko.MissingHostKeyPolicy):
    def missing_host_key(self, client, hostname, key):
        if client.get_host_keys().lookup(hostname):
            raise paramiko.SSHException("The PLC SSH host key type has changed.")
        client.get_host_keys().add(hostname, key.get_name(), key)


def connect(address, password):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    known = STATE_DIR / "known_hosts"
    client = paramiko.SSHClient()
    if known.exists():
        client.load_host_keys(str(known))
    client.set_missing_host_key_policy(RememberHostKey())
    try:
        client.connect(address, username="admin", password=password, timeout=8, banner_timeout=8,
                       auth_timeout=8, allow_agent=False, look_for_keys=False)
        client.save_host_keys(str(known))
        client.get_transport().set_keepalive(15)
        return client
    except Exception:
        client.close()
        raise


class DeviceConnection:
    def __init__(self, address, password):
        self.address = address
        self.password = password
        self.client = None
        self.state = "connecting"
        self.error = ""

    def connected(self):
        transport = self.client.get_transport() if self.client else None
        return bool(transport and transport.is_active() and transport.is_authenticated())

    def open(self):
        try:
            self.client = connect(self.address, self.password)
            self.state = "connected"
        except paramiko.AuthenticationException:
            self.error = "PLC login failed. Check the SSH password for the admin account."
        except paramiko.BadHostKeyException:
            self.error = "The PLC SSH host key has changed. Verify the device identity."
        except Exception as exc:
            self.error = f"SSH connection failed: {exc}"
        if self.error:
            self.state = "failed"
            self.password = ""

    def reconnect(self):
        self.state = "reconnecting"
        if self.client is not None:
            self.client.close()
        self.client = connect(self.address, self.password)
        self.state = "connected"
        return self.client

    def snapshot(self):
        state = "dropped" if self.state == "connected" and not self.connected() else self.state
        return dict(state=state, address=self.address, error=self.error)

    def close(self):
        if self.client:
            self.client.close()
        self.password = ""


class TransferCancelled(Exception):
    pass


def recent_upgrade_logs(files):
    try:
        entries = files.listdir_attr(REMOTE)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return []
        raise
    logs = [entry for entry in entries
            if UPGRADE_LOG.fullmatch(entry.filename) and stat.S_ISREG(entry.st_mode or 0)]
    return sorted(logs, key=lambda entry: (entry.st_mtime or 0, entry.filename), reverse=True)[:2]


def upload_and_start(client, folder, firmware, password, job, release_hash=None):
    def upload(local, kind):
        started = time.monotonic()

        def tick(sent, total):
            job.transfer(kind, total=total, sent=sent, state="uploading", speed=sent / max(0.05, time.monotonic() - started))
            if job.cancel_requested.is_set():
                raise TransferCancelled()

        uploaded.append(local.name)
        files.put(str(local), f"{folder}/{local.name}", callback=tick)
        job.transfer(kind, state="uploaded")

    with client.open_sftp() as files:
        files.get_channel().settimeout(30)
        for path in (REMOTE, REMOTE + "/jobs"):
            try:
                files.mkdir(path, 0o750)
            except OSError:
                files.stat(path)
        files.mkdir(folder, 0o700)
        uploaded = []
        try:
            for path in (ASSETS / "device_job.py", ASSETS / "dependencies.json"):
                name = path.name
                files.put(str(path), f"{folder}/{name}")
                uploaded.append(name)
            if release_hash is None:
                probe = f"python3 -B {quote(folder + '/device_job.py')} --probe-deps"
                _, stdout, stderr = client.exec_command(probe, timeout=20)
                result = stdout.read().strip()
                if result == b"CANLOADER_DEPS_PRESENT":
                    job.transfer("dependencies", state="reused")
                    job.record("Verified and reused Python dependencies on the PLC.")
                elif result == b"CANLOADER_DEPS_NEEDED":
                    upload(ASSETS / "dependencies.tar.gz", "dependencies")
                else:
                    raise RuntimeError("Could not verify the upgrade dependencies on the PLC. " + stderr.read().decode(errors="replace"))
                upload(ASSETS / "release.tar.gz", "release")
            if firmware is not None:
                upload(firmware, "firmware")
            if job.cancel_requested.is_set():
                raise TransferCancelled()
        except TransferCancelled:
            for name in uploaded:
                files.remove(f"{folder}/{name}")
            files.rmdir(folder)
            return None

    command = f"nohup python3 -B -u {quote(folder + '/device_job.py')}"
    if job.discover:
        command += " --discover --install" if job.install else " --discover"
    elif job.net is not None:
        command += f" --net {job.net}"
    if release_hash is not None and not job.discover:
        command += f" --release {release_hash}"
    stdin, stdout, stderr = client.exec_command(command, timeout=15)
    try:
        stdin.write(password + "\n")
        stdin.flush()
        stdin.channel.shutdown_write()
        if not stdout.read().startswith(b"PLC_JOB_STARTED "):
            raise RuntimeError("The PLC did not confirm the job start. " + stderr.read().decode(errors="replace"))
    except (OSError, EOFError, paramiko.SSHException):
        return False
    return True


def monitor(job, address, password, folder, device=None):
    start = 0
    partial = b""
    deadline = time.monotonic() + 90
    idle_deadline = time.monotonic() + 480
    cancel_sent = False
    reconnect = False
    while True:
        try:
            if device is None:
                session = closing(connect(address, password))
            else:
                session = nullcontext(device.reconnect() if reconnect or not device.connected() else device.client)
            with session as client, client.open_sftp() as files:
                files.get_channel().settimeout(10)
                while True:
                    if job.cancel_requested.is_set() and not cancel_sent:
                        with files.open(folder + "/cancel", "w"):
                            pass
                        cancel_sent = True
                    try:
                        with files.open(folder + "/output.log") as output:
                            output.seek(start)
                            chunk = output.read()
                            start += len(chunk)
                    except FileNotFoundError:
                        chunk = b""
                    records = (partial + chunk).split(b"\n")
                    if chunk:
                        idle_deadline = time.monotonic() + 480
                    partial = records.pop()
                    for line in records:
                        job.record(line.decode("utf-8", errors="replace"))
                    try:
                        with files.open(folder + "/exit") as result:
                            code = int(result.read())
                    except FileNotFoundError:
                        if time.monotonic() >= idle_deadline:
                            job.record(f"The PLC stopped reporting progress. The result is unconfirmed. Device log: {folder}/output.log", state="unknown")
                            return
                        deadline = time.monotonic() + 90
                        time.sleep(0.2 if job.discover else 0.8)
                        continue
                    # Read once more because the exit file can appear after the last log read.
                    with files.open(folder + "/output.log") as output:
                        output.seek(start)
                        tail = partial + output.read()
                    for line in tail.splitlines():
                        job.record(line.decode("utf-8", errors="replace"))
                    if job.discover:
                        if code == 0:
                            job.record("Device query complete.", state="success")
                        elif code == DRIVER_INSTALL_REQUIRED:
                            job.record("The CAN driver needs to be installed before querying.", state="install-required")
                        else:
                            job.record(f"Device query failed (exit code {code}).", state="failed")
                    elif code == 130:
                        job.record("PLC upgrade cancelled.", state="cancelled")
                    elif code == 0:
                        job.record("Upgrade complete.", state="success")
                    else:
                        job.record(f"Upgrade failed (exit code {code}).", state="failed")
                    return
        except (OSError, EOFError, paramiko.SSHException):
            reconnect = True
            if device is not None:
                device.state = "reconnecting"
            if time.monotonic() >= deadline:
                if device is not None:
                    device.state = "dropped"
                job.record(f"Lost contact with the PLC. The result is unconfirmed. Device log: {folder}/output.log", state="unknown")
                return
            job.record("SSH connection lost. Reconnecting.")
            time.sleep(2)


def run_upgrade(job, device, name=None, source=None):
    folder = f"{REMOTE}/jobs/{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(6)}"
    try:
        with TemporaryDirectory() as temporary:
            packed = None
            if not job.discover:
                firmware = Path(temporary) / name
                firmware.write_bytes(source.encode("ascii"))
                image = parse_firmware(firmware)
                packed = firmware.with_suffix(firmware.suffix + ".gz")
                packed.write_bytes(gzip.compress(firmware.read_bytes(), mtime=0))
                job.record(f"Validated {image.section_count} firmware sections for PLC {device.address}.")
            if job.cancel_requested.is_set():
                job.record("Cancelled before upload.", state="cancelled")
                return
            if not all((ASSETS / name).is_file() for name in RELEASE_FILES):
                raise RuntimeError("The package is missing the compiled CAN driver or Canloader dependencies.")
            if job.discover:
                job.folder = folder
                with (ASSETS / "release.tar.gz").open("rb") as archive:
                    release = hashlib.file_digest(archive, "sha256").hexdigest()
                job.reader_command = f"python3 -B {quote(folder + '/device_job.py')} --read-can {release}"
                job.transfer("release", total=(ASSETS / "release.tar.gz").stat().st_size, state="pending")
                job.transfer("dependencies", total=(ASSETS / "dependencies.tar.gz").stat().st_size, state="pending")
            else:
                with (ASSETS / "release.tar.gz").open("rb") as archive:
                    release = hashlib.file_digest(archive, "sha256").hexdigest()
            if packed is not None:
                job.transfer("firmware", total=packed.stat().st_size, original=firmware.stat().st_size, state="pending")
            if not device.connected():
                raise RuntimeError("SSH is disconnected. Reconnect to the PLC before upgrading.")
            job.record("Preparing the CAN device query over SSH." if job.discover
                       else f"Uploading the HEX firmware for Net {job.net or 0} over SSH.")
            started = upload_and_start(device.client, folder, packed, device.password, job,
                                       None if job.discover else release)
            if started is None:
                job.record("Cancelled before the PLC started the upgrade.", state="cancelled")
                return
            job.record("The PLC accepted the job. Monitoring progress." if started else "SSH disconnected during startup. Checking the upgrade status on the PLC.")
            monitor(job, device.address, device.password, folder, device=device)
    except paramiko.AuthenticationException:
        job.record("PLC login failed. Check the SSH password for the admin account.", state="failed")
    except paramiko.BadHostKeyException:
        job.record("The PLC SSH host key has changed. Have an engineer verify the device identity.", state="failed")
    except Exception as exc:
        job.record(f"Could not finish the upgrade: {exc}", state="failed")


def project_data_root():
    base = Path(sys.executable).resolve().parent.parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    return base / "data"


def storage_page_name(value, used):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(value or "未分类")).strip() or "未分类"
    candidate = name
    index = 2
    while candidate in used:
        candidate = f"{name}_{index}"
        index += 1
    used.add(candidate)
    return candidate


def split_value_unit(value):
    text = str(value if value is not None else "").strip()
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*([A-Za-z%℃Ωμµ][A-Za-z0-9/%℃Ωμµ]*)", text)
    return (match.group(1), match.group(2)) if match else (text, "")


class StorageSession:
    def __init__(self, template_data, cluster):
        self.root = project_data_root()
        self.root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = f"{stamp}_第{cluster - 79}簇"
        folder = self.root / base
        index = 2
        while folder.exists():
            folder = self.root / f"{base}_{index}"
            index += 1
        folder.mkdir(parents=True)
        self.folder = folder
        self.rows = 0
        self.started = False
        self.writers = []
        self.files = []
        self.pages = []
        used = set()
        for main in template_data.get("mainIndices", []):
            page = main.get("page") or "未分类"
            if page not in [item[0] for item in self.pages]:
                columns = []
                for candidate in template_data.get("mainIndices", []):
                    if (candidate.get("page") or "未分类") != page:
                        continue
                    for field in candidate.get("fields", []):
                        sub = str(field.get("sub", ""))
                        count = 0
                        match = re.fullmatch(r"(\d+)\s*[-–~～]\s*(\d+)", sub)
                        if match:
                            count = int(match.group(2)) - int(match.group(1)) + 1
                        if count > 1:
                            start = int(match.group(1))
                            for offset in range(count):
                                columns.append((f"{candidate['index']}:{start + offset}",
                                                f"{field.get('name', '')} [{start + offset}]"))
                        elif re.fullmatch(r"\d+", sub):
                            columns.append((f"{candidate['index']}:{sub}", field.get("name", "")))
                self.pages.append((page, columns))
        for page, columns in self.pages:
            filename = f"{storage_page_name(page, used)}.csv"
            path = folder / filename
            handle = path.open("w", encoding="utf-8-sig", newline="")
            self.files.append(handle)
            self.writers.append((csv.writer(handle), columns))

    def write(self, timestamp, values):
        if not self.writers:
            return
        if not self.started:
            for writer, columns in self.writers:
                labels = []
                for key, label in columns:
                    _, unit = split_value_unit(values.get(key, ""))
                    labels.append(f"{label} ({unit})" if unit else label)
                writer.writerow(["时间", *labels])
            self.started = True
        for writer, columns in self.writers:
            writer.writerow([timestamp, *[split_value_unit(values.get(key, ""))[0] for key, _ in columns]])
        self.rows += 1

    def close(self):
        if not self.started:
            for writer, columns in self.writers:
                writer.writerow(["时间", *[label for _, label in columns]])
            self.started = True
        for handle in self.files:
            try:
                handle.flush()
                handle.close()
            except OSError:
                pass
        self.files.clear()
        self.writers.clear()

    def status(self):
        return {"folder": str(self.folder), "rows": self.rows,
                "files": [path.name for path in sorted(self.folder.glob("*.csv"))]}


class ParamJob:
    def __init__(self, client, job_id, job, command):
        self.client = client
        self.job_id = job_id
        self.job = job
        self.command = command
        self.state = "starting"
        self.error = ""
        self.result = None
        self.progress = None
        self.channel = None
        self.cancelled = Event()
        Thread(target=self.run, daemon=True, name="bcmu-params").start()

    def run(self):
        folder = f"{REMOTE}/params/{self.job_id}"
        try:
            with self.client.open_sftp() as files:
                try:
                    files.mkdir(f"{REMOTE}/params", 0o750)
                except OSError:
                    pass
                try:
                    files.mkdir(folder, 0o700)
                except OSError:
                    pass
                with files.open(f"{folder}/job.json", "w") as target:
                    target.write(json.dumps(self.job, ensure_ascii=False).encode())
            stdin, stdout, stderr = self.client.exec_command(self.command, timeout=600)
            self.channel = stdout.channel
            self.state = "running"
            for line in stdout:
                if isinstance(line, bytes):
                    line = line.decode(errors="replace")
                if match := re.fullmatch(r"PARAM_PROGRESS (\d+) (\d+) (\d+)\s*", line):
                    completed, total, segment = map(int, match.groups())
                    self.progress = {"completed": completed, "total": total, "segment": segment}
            error = stderr.read().decode(errors="replace").strip()
            with self.client.open_sftp() as files:
                try:
                    with files.open(f"{folder}/result.json", "rb") as source:
                        self.result = json.loads(source.read().decode(errors="replace"))
                except OSError:
                    if not self.cancelled.is_set():
                        raise RuntimeError(error or "PLC parameter job returned no result.")
            if self.cancelled.is_set():
                self.state = "cancelled"
            elif self.result and self.result.get("state") in {"completed", "failed"}:
                self.state = self.result["state"]
            else:
                self.state = "failed"
                self.error = self.result.get("error", "") if self.result else ""
        except Exception as exc:
            self.state = "cancelled" if self.cancelled.is_set() else "failed"
            self.error = str(exc)
        finally:
            if self.channel:
                self.channel.close()

    def snapshot(self):
        return {"job_id": self.job_id, "state": self.state, "error": self.error,
                "progress": self.progress, "result": self.result}

    def cancel(self):
        self.cancelled.set()
        if self.channel:
            self.channel.close()
        self.state = "cancelled"


class CaptureJob:
    @staticmethod
    def text(value):
        return value.decode("utf-8", errors="replace") if isinstance(value, (bytes, bytearray)) else str(value)

    def __init__(self, client, command, seconds):
        self.client = client
        self.command = command
        self.seconds = seconds
        self.started_at = time.monotonic()
        self.state = "starting"
        self.frames = 0
        self.bytes = 0
        self.path = None
        self.error = ""
        self.channel = None
        self.cancelled = Event()
        Thread(target=self.run, daemon=True, name="can-capture").start()

    def run(self):
        try:
            stdin, stdout, stderr = self.client.exec_command(self.command, timeout=self.seconds + 20)
            self.channel = stdout.channel
            self.state = "running"
            line = self.text(stdout.readline(65536)).strip()
            if not line:
                detail = self.text(stderr.read(2048)).strip()
                raise RuntimeError(detail or "PLC capture returned no result.")
            result = json.loads(line)
            if not result.get("ok"):
                raise RuntimeError(result.get("error") or "PLC capture failed.")
            self.path = result["path"]
            self.frames = int(result.get("frames") or 0)
            self.bytes = int(result.get("bytes") or 0)
            self.state = "completed"
        except Exception as exc:
            if not self.cancelled.is_set():
                self.state = "failed"
                self.error = str(exc)
            else:
                self.state = "cancelled"
        finally:
            if self.channel:
                self.channel.close()

    def snapshot(self):
        elapsed = min(self.seconds, time.monotonic() - self.started_at)
        return {"state": self.state, "seconds": self.seconds, "elapsed": round(elapsed, 1),
                "frames": self.frames, "bytes": self.bytes, "error": self.error}

    def cancel(self):
        self.cancelled.set()
        if self.channel:
            self.channel.close()
        self.state = "cancelled"


class LocalServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.token = secrets.token_urlsafe(32)
        self.debug_login = load_debug_login(STATE_DIR / "debug-login.json")
        self.job = None
        self.discovery = None
        self.device = None
        self.template_token = None
        self.template_index = None
        self.template_data = None
        self.can_feed = None
        self.capture = None
        self.storage_session = None
        self.param_job = None
        self.parameter_busy = False
        self.lock = Lock()

    def busy(self):
        return (self.capture is not None and self.capture.state in {"starting", "running"}
                or self.param_job is not None and self.param_job.state in {"starting", "running"}
                or self.parameter_busy
                or self.job is not None and self.job.snapshot()["state"] in {"running", "cancelling", "unknown"}
                or self.discovery is not None and self.discovery.snapshot()["state"] == "running")

    def server_close(self):
        self.stop_can_feed()
        self.stop_capture()
        self.stop_param_job()
        self.stop_storage()
        if self.device:
            self.device.close()
        super().server_close()

    def stop_param_job(self):
        if self.param_job is not None:
            self.param_job.cancel()
            self.param_job = None

    def template_write_segment(self, token, segment):
        if not isinstance(token, str) or not self.template_data or token != self.template_token:
            raise ValueError("模板已变化，请重新加载模板后再下载。")
        rows = sorted(
            (row for row in self.template_data["parameters"] if row["segment"] == segment),
            key=lambda row: int(row["address"]),
        )
        if not rows:
            raise ValueError("当前模板中没有所选参数段。")
        return {
            "segment": segment, "base_address": int(rows[0]["address"]),
            "type_size": type_size(rows[0]["type"], 2),
            "items": [
                {"address": int(row["address"]), "type": row["type"], "value": row["initial"]}
                for row in rows
            ],
        }

    def start_params(self, job):
        device = self.device
        status = self.environment_status()
        if not status["ready"]:
            raise RuntimeError("运行环境缺少" + "、".join(status["missing"]))
        with self.lock:
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            if device is None or self.device is not device or not device.connected():
                raise RuntimeError("PLC 连接已变化，请重试。")
            if str(job.get("action", "write")).lower() == "write":
                requested = job["segments"][0]
                if not isinstance(requested, dict) or type(requested.get("segment")) is not int:
                    raise ValueError("请选择有效的模板参数段。")
                segment = self.template_write_segment(job.get("template_token"), requested["segment"])
                job = {
                    "cluster": job.get("cluster", 80), "action": "write", "segments": [segment],
                    "config_ready": job.get("config_ready", False),
                }
            self.stop_can_feed()
            job_id = secrets.token_hex(12)
            command = (f"python3 -B {quote(REMOTE + '/runtime/device_job.py')} "
                       f"--params {job_id} --release {status['release']}")
            self.param_job = ParamJob(device.client, job_id, job, command)
            return self.param_job.snapshot()

    def params_status(self):
        with self.lock:
            if self.param_job is None:
                return {"state": "idle"}
            return self.param_job.snapshot()

    def start_storage(self, cluster):
        with self.lock:
            if not self.template_data:
                raise RuntimeError("请先加载 Excel 模板。")
            if self.storage_session is not None:
                self.storage_session.close()
            self.storage_session = StorageSession(self.template_data, int(cluster))
            return self.storage_session.status()

    def storage_row(self, timestamp, values):
        with self.lock:
            if self.storage_session is None:
                raise RuntimeError("数据存储尚未开始。")
            self.storage_session.write(str(timestamp), values)
            return self.storage_session.status()

    def stop_storage(self):
        with self.lock:
            return self._stop_storage()

    def _stop_storage(self):
        session = self.storage_session
        if session is None:
            return {"state": "idle"}
        session.close()
        result = session.status()
        self.storage_session = None
        return result

    def storage_status(self):
        with self.lock:
            if self.storage_session is None:
                return {"state": "idle"}
            return self.storage_session.status()

    def active_query(self, main, length, address=80):
        device = self.device
        status = self.environment_status()
        if not status["ready"]:
            raise RuntimeError("运行环境缺少" + "、".join(status["missing"]))
        with self.lock:
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            if device is None or self.device is not device or not device.connected():
                raise RuntimeError("PLC 连接已变化，请重试。")
            command = (f"python3 -B {quote(REMOTE + '/runtime/device_job.py')} "
                       f"--query {main},0,{length},{int(address)} --release {status['release']}")
            if main in ADSC_INDICES and self.can_feed is not None:
                self.can_feed.clear_measurements(address, (main, 162))
            _, stdout, stderr = device.client.exec_command(command, timeout=15)
            output = stdout.read().decode(errors="replace")
            error = stderr.read().decode(errors="replace")
            match = re.search(r"^QUERY_SENT(?: (\d+)(?: (\d+) (\d+))?)?$", output, re.M)
            if not match:
                raise RuntimeError(error.strip() or output.strip() or "主动查询未发送成功。")
            result = {"state": "sent", "main": main, "length": int(match[1]) if match[1] else length}
            if match[2]:
                result.update(cellsPerBmu=int(match[2]), totalCells=int(match[3]))
            return result

    def send_work_state(self, action, address):
        frame = work_state_frame(action, address)
        device = self.device
        status = self.environment_status()
        if not status["ready"]:
            raise RuntimeError("运行环境缺少" + "、".join(status["missing"]))
        with self.lock:
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            if device is None or self.device is not device or not device.connected():
                raise RuntimeError("PLC 连接已变化，请重试。")
            self.parameter_busy = True
        try:
            destination = (frame.can_id >> 8) & 0xFF
            command = (f"python3 -B {quote(REMOTE + '/runtime/device_job.py')} "
                       f"--work-state {quote(action)} --destination {destination} --release {status['release']}")
            _, stdout, stderr = device.client.exec_command(command, timeout=20)
            output = stdout.read().decode(errors="replace")
            error = stderr.read().decode(errors="replace")
            if "WORK_STATE_SENT" not in output.splitlines():
                raise RuntimeError(error.strip() or "CAN 模块未确认接收指令。")
            return {"state": "sent", "action": action, "address": address}
        finally:
            with self.lock:
                self.parameter_busy = False

    def stop_capture(self):
        if self.capture is not None:
            self.capture.cancel()
            self.capture = None

    def environment_status(self):
        if not self.device or not self.device.connected():
            raise RuntimeError("请先连接 PLC。")
        release_hash = hashlib.sha256((ASSETS / "release.tar.gz").read_bytes()).hexdigest()
        deps_hash = hashlib.sha256((ASSETS / "dependencies.json").read_bytes()).hexdigest()
        missing = []
        with self.device.client.open_sftp() as files:
            for path in (REMOTE, f"{REMOTE}/runtime"):
                try:
                    files.mkdir(path, 0o750)
                except OSError:
                    pass
            try:
                files.stat(f"{REMOTE}/releases/{release_hash}/python/canloader/capture.py")
            except OSError:
                missing.append("CAN 运行库")
            try:
                files.stat(f"{REMOTE}/dependencies/{deps_hash}/grpc")
            except OSError:
                missing.append("Python 依赖")
            files.put(str(ASSETS / "device_job.py"), f"{REMOTE}/runtime/device_job.py")
            files.put(str(ASSETS / "dependencies.json"), f"{REMOTE}/runtime/dependencies.json")
        return {"ready": not missing, "missing": missing, "release": release_hash, "dependencies": deps_hash}

    def deploy_environment(self):
        with self.lock:
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            device = self.device
            if not device or not device.connected():
                raise RuntimeError("请先连接 PLC。")
            job = self.discovery = Job(discover=True, install=False)
            self.stop_capture()
            self.stop_can_feed()
            self.job = None
            Thread(target=run_upgrade, args=(job, device), daemon=True).start()
            return {"state": "deploying"}

    def start_capture(self, seconds):
        status = self.environment_status()
        if not status["ready"]:
            raise RuntimeError("运行环境缺少" + "、".join(status["missing"]) + "，请先下载依赖。")
        with self.lock:
            if not self.device or not self.device.connected():
                raise RuntimeError("请先连接 PLC。")
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            self.stop_can_feed()
            command = f"python3 -B {quote(REMOTE + '/runtime/device_job.py')} --capture {int(seconds)}"
            self.capture = CaptureJob(self.device.client, command, seconds)
            return self.capture.snapshot()

    def capture_status(self):
        with self.lock:
            if self.capture is None:
                return {"state": "idle"}
            return self.capture.snapshot()

    def cancel_capture(self):
        with self.lock:
            self.stop_capture()
            return {"state": "cancelled"}

    def download_capture(self):
        with self.lock:
            capture = self.capture
            if capture is None or capture.state != "completed" or not capture.path:
                raise RuntimeError("采集文件尚未生成。")
            path = capture.path
        with self.device.client.open_sftp() as files:
            with files.open(path, "rb") as source:
                content = source.read(MAX_CAPTURE)
        return content, Path(path).name

    def stop_can_feed(self):
        if self.can_feed is not None:
            self.can_feed.close()
            self.can_feed = None

    def can_data(self, address, token):
        with self.lock:
            if self.template_token != token:
                return {"state": "template-required"}
            if not self.device or not self.device.connected():
                self.stop_can_feed()
                return {"state": "disconnected"}
            if self.busy():
                return {"state": "paused"}
            scan = self.discovery
            if not scan or scan.snapshot()["state"] != "success" or not scan.reader_command:
                return {"state": "query-required"}
            feed = self.can_feed
            if feed is None or feed.stopped.is_set() or (
                    feed.retry_after is not None and feed.retry_after <= time.monotonic()):
                self.stop_can_feed()
                feed = self.can_feed = CanFeed(self.device.client, scan.reader_command, self.template_index)
            return feed.snapshot(address)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_data(self, code, content, content_type="application/json; charset=utf-8", *, attachment=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        if attachment is not None:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, code, value):
        self.send_data(code, json.dumps(value, ensure_ascii=False).encode())

    def permitted(self):
        return (self.headers.get("Host") == self.server.host and
                self.headers.get("X-Upgrade-Token") == self.server.token and
                self.headers.get("Origin", f"http://{self.server.host}") == f"http://{self.server.host}")

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            return self.send_error(403)
        if self.path == "/":
            page = (ASSETS / "index.html").read_text(encoding="utf-8")
            address = self.server.debug_login[0] if self.server.debug_login else ""
            page = page.replace("__UPGRADE_TOKEN__", self.server.token).replace("__DEBUG_PLC_ADDRESS__", address)
            return self.send_data(200, page.encode(), "text/html; charset=utf-8")
        if not self.permitted():
            return self.send_error(403)
        if self.path == "/measurement-rules":
            return self.send_json(200, load_measurement_rules())
        if match := re.fullmatch(r"/can-data\?(8[0-8])&([0-9a-f]{32})", self.path):
            return self.send_json(200, self.server.can_data(int(match[1]), match[2]))
        if self.path == "/capture/status":
            return self.send_json(200, self.server.capture_status())
        if self.path == "/environment":
            try:
                return self.send_json(200, self.server.environment_status())
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/storage/status":
            return self.send_json(200, self.server.storage_status())
        if self.path == "/params/status":
            return self.send_json(200, self.server.params_status())
        if self.path == "/capture/download":
            try:
                content, name = self.server.download_capture()
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
            return self.send_data(200, content, "application/zip", attachment=name)
        if match := re.fullmatch(r"/status\?(\d{1,8})", self.path):
            job = self.server.job
            device = self.server.device
            result = job.snapshot(int(match[1])) if job else {"state": "idle"}
            inquiry = self.server.discovery
            if inquiry:
                scan = inquiry.snapshot()
                result["discovery"] = {"state": scan["state"], "devices": scan["devices"],
                                       "message": next((line for line in reversed(scan["lines"])
                                                        if line.startswith("ERROR ") or ",ERROR," in line
                                                        or line.startswith("Could not finish")), "")}
            else:
                result["discovery"] = {"state": "idle", "devices": []}
            result["connection"] = device.snapshot() if device else {"state": "disconnected"}
            return self.send_json(200, result)
        if self.path == "/upgrade-logs":
            return self.get_upgrade_logs()
        if self.path.startswith("/upgrade-logs/"):
            name = self.path.removeprefix("/upgrade-logs/")
            if UPGRADE_LOG.fullmatch(name):
                return self.get_upgrade_logs(name)
        self.send_error(404)

    def get_upgrade_logs(self, name=None):
        device = self.server.device
        if not device or not device.connected():
            return self.send_json(409, {"error": "Connect to a PLC first."})
        try:
            with device.client.open_sftp() as files:
                files.get_channel().settimeout(15)
                logs = recent_upgrade_logs(files)
                if name is not None and any(entry.filename == name for entry in logs):
                    with files.open(f"{REMOTE}/{name}", "rb") as source:
                        content = source.read(MAX_LOG + 1)
                else:
                    content = None
        except FileNotFoundError:
            return self.send_json(404, {"error": "The log has been rotated. Refresh the list."})
        except (OSError, EOFError, paramiko.SSHException):
            return self.send_json(502, {"error": "Could not read PLC logs. Check the connection and try again."})
        if name is None:
            return self.send_json(200, {"logs": [
                {"name": entry.filename, "size": entry.st_size} for entry in logs
            ]})
        if content is None:
            return self.send_json(404, {"error": "This log is no longer among the two most recent entries. Refresh the list."})
        if len(content) > MAX_LOG:
            return self.send_json(413, {"error": "This log exceeds 16 MiB. Download it over SSH."})
        return self.send_data(200, content, "application/octet-stream", attachment=name)

    def import_template(self):
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= MAX_TEMPLATE_REQUEST:
                return self.send_json(413, {"error": "模板文件过大。"})
            data = json.loads(self.rfile.read(size))
            name = data["name"]
            encoded = data["data"]
            if not isinstance(name, str) or not isinstance(encoded, str):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            return self.send_json(400, {"error": "模板请求格式不正确。"})
        suffix = Path(name).suffix.lower()
        if (not name or len(name) > 160 or Path(name).name != name
                or "/" in name or "\\" in name or suffix not in {".xls", ".xlsx"}):
            return self.send_json(400, {"error": "模板文件名无效，只支持 .xls 或 .xlsx。"})
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            return self.send_json(400, {"error": "模板文件内容不完整。"})
        if not raw or len(raw) > MAX_TEMPLATE:
            return self.send_json(413, {"error": "模板文件为空或超过 4 MiB。"})
        try:
            with TemporaryDirectory() as temporary:
                path = Path(temporary) / name
                path.write_bytes(raw)
                result = parse_template(path)
        except TemplateError as exc:
            return self.send_json(400, {"error": str(exc)})
        except Exception:
            logging.exception("Could not parse the uploaded template.")
            return self.send_json(400, {"error": "无法解析 Excel 模板，请检查当前状态工作表。"})
        with self.server.lock:
            job = self.server.param_job
            if job is not None and job.state in {"starting", "running"}:
                return self.send_json(409, {"error": "请等待当前参数任务结束后再加载模板。"})
            self.server._stop_storage()
            self.server.stop_can_feed()
            self.server.stop_capture()
            self.server.stop_param_job()
            self.server.template_token = result["token"] = secrets.token_hex(16)
            self.server.template_index = index_fields(result)
            self.server.template_data = result
        result["name"] = name
        return self.send_json(200, result)

    def clear_upgrade_history(self):
        with self.server.lock:
            job = self.server.job
            scan = self.server.discovery
            if (job is not None and job.snapshot()["state"] in {"running", "cancelling"}
                    or scan is not None and scan.snapshot()["state"] == "running"):
                return self.send_json(409, {"error": "Wait for the upgrade to finish before clearing logs."})
            device = self.server.device
            if not device or not device.connected():
                return self.send_json(409, {"error": "Connect to a PLC first."})
            try:
                command = f"python3 -B -c {quote(CLEAR_UPGRADE_LOGS)} {quote(REMOTE)} {quote(UPGRADE_LOG.pattern)}"
                _, output, error = device.client.exec_command(command, timeout=15)
                with output, error:
                    output.read()
                    error.read()
                    code = output.channel.recv_exit_status()
            except (OSError, EOFError, paramiko.SSHException):
                return self.send_json(502, {"error": "Could not clear PLC logs. Check the connection and try again."})
            if code == 75:
                return self.send_json(409, {"error": "An upgrade is running on the PLC. Wait for it to finish."})
            if code != 0:
                return self.send_json(502, {"error": "The PLC could not clear its upgrade logs."})
            self.server.job = None
        return self.send_json(200, {"state": "idle"})

    def do_POST(self):
        if not self.permitted():
            return self.send_error(403)
        if self.path == "/measurement-rules":
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 2048:
                    raise ValueError("无效的异常规则。")
                rules = measurement_rules(json.loads(self.rfile.read(size)))
            except (ValueError, OverflowError) as exc:
                return self.send_json(400, {"error": str(exc)})
            try:
                STATE_DIR.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=STATE_DIR) as folder:
                    pending = Path(folder) / "measurement-rules.json"
                    pending.write_text(json.dumps(rules), encoding="utf-8")
                    pending.replace(STATE_DIR / pending.name)
            except OSError:
                return self.send_json(409, {"error": "无法保存本地异常规则。"})
            return self.send_json(200, rules)
        if self.path == "/import-template":
            return self.import_template()
        if self.path == "/capture/start":
            try:
                size = int(self.headers["Content-Length"])
                data = json.loads(self.rfile.read(size))
                seconds = int(data.get("seconds", 10))
                if not 1 <= seconds <= 60:
                    return self.send_json(400, {"error": "采集时长必须为 1–60 秒。"})
                return self.send_json(202, self.server.start_capture(seconds))
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/capture/cancel":
            return self.send_json(200, self.server.cancel_capture())
        if self.path == "/environment/deploy":
            try:
                return self.send_json(202, self.server.deploy_environment())
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/storage/start":
            try:
                size = int(self.headers["Content-Length"])
                data = json.loads(self.rfile.read(size))
                return self.send_json(200, self.server.start_storage(int(data.get("cluster", 80))))
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/storage/row":
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= MAX_REQUEST:
                    return self.send_json(413, {"error": "存储数据过大。"})
                data = json.loads(self.rfile.read(size))
                values = data.get("values") or {}
                if not isinstance(values, dict):
                    raise ValueError()
                return self.send_json(200, self.server.storage_row(data.get("timestamp") or datetime.now().isoformat(sep=" "), values))
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/storage/stop":
            return self.send_json(200, self.server.stop_storage())
        if self.path == "/can-data/stop":
            with self.server.lock:
                self.server.stop_can_feed()
            return self.send_json(200, {"state": "stopped"})
        if self.path == "/params/start":
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= MAX_REQUEST:
                    return self.send_json(413, {"error": "参数任务过大。"})
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
                    raise ValueError("参数任务格式不正确。")
                if str(data.get("action", "write")).lower() == "write" and len(data["segments"]) != 1:
                    return self.send_json(400, {"error": "每次只能下载一段参数。"})
                return self.send_json(202, self.server.start_params(data))
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/params/cancel":
            self.server.stop_param_job()
            return self.send_json(200, {"state": "cancelled"})
        if self.path == "/work-state":
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 1024:
                    raise ValueError("Invalid BCMU work-state request.")
                data = json.loads(self.rfile.read(size))
                action, address = data["action"], data["address"]
                work_state_frame(action, address)
            except (KeyError, TypeError, ValueError):
                return self.send_json(400, {"error": "请选择有效的 BCMU 指令和目标。"})
            try:
                return self.send_json(200, self.server.send_work_state(action, address))
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/query":
            try:
                size = int(self.headers["Content-Length"])
                data = json.loads(self.rfile.read(size))
                return self.send_json(200, self.server.active_query(
                    int(data.get("main")), max(1, min(255, int(data.get("length", 1)))),
                    int(data.get("address", 80))))
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/export-csv":
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= MAX_REQUEST:
                    return self.send_json(413, {"error": "导出数据过大。"})
                data = json.loads(self.rfile.read(size))
                files = data.get("files")
                if not isinstance(files, list) or not 1 <= len(files) <= 20:
                    raise ValueError()
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    for item in files:
                        name = str(item.get("name") or "")
                        content = str(item.get("content") or "")
                        if not name.endswith(".csv") or Path(name).name != name or len(content.encode()) > MAX_TEMPLATE:
                            raise ValueError()
                        archive.writestr(name, content.encode("utf-8"))
                return self.send_data(200, buffer.getvalue(), "application/zip",
                                      attachment=f"parsed-data-{datetime.now():%Y%m%d-%H%M%S}.zip")
            except Exception:
                return self.send_json(400, {"error": "导出数据格式不正确。"})
        if self.path == "/clear-upgrade-history":
            return self.clear_upgrade_history()
        if self.path == "/cancel":
            with self.server.lock:
                job = self.server.job
                if not job or not job.request_cancel():
                    return self.send_json(409, {"error": "There is no active upgrade to cancel."})
            return self.send_json(202, {"state": "cancelling"})
        if self.path == "/disconnect":
            with self.server.lock:
                device = self.server.device
                if self.server.busy() or (device and device.state == "connecting"):
                    return self.send_json(409, {"error": "Wait for the current operation to finish before disconnecting."})
                if device:
                    self.server.stop_capture()
                    self.server.stop_param_job()
                    self.server.stop_can_feed()
                    device.close()
                self.server.device = None
                self.server.discovery = None
            return self.send_json(200, {"state": "disconnected"})
        if self.path not in {"/connect", "/start", "/discover"}:
            return self.send_error(404)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= MAX_REQUEST:
                return self.send_json(413, {"error": "The firmware file is too large."})
            data = json.loads(self.rfile.read(size))
        except (ValueError, TypeError, KeyError):
            return self.send_json(400, {"error": "Invalid request data."})
        if self.path == "/connect":
            return self.connect_device(data)
        if self.path == "/discover":
            return self.discover_devices(data)

        try:
            name, source, net = (data[key] for key in ("name", "source", "net"))
            if type(net) is not int or net not in {0, 1}:
                return self.send_json(400, {"error": "Select BCMU (Net 0) or BMU (Net 1)."})
            if len(name) > 120 or not re.fullmatch(r"[\w. -]+\.hex", name, re.I) or not source.isascii():
                raise ValueError()
        except (AttributeError, KeyError, ValueError, TypeError):
            return self.send_json(400, {"error": "Choose a valid HEX firmware file."})
        with self.server.lock:
            if self.server.busy():
                return self.send_json(409, {"error": "An upgrade is running or its result is still unconfirmed."})
            device = self.server.device
            if not device or not device.connected():
                return self.send_json(409, {"error": "Connect to a PLC first."})
            scan = self.server.discovery.snapshot() if self.server.discovery else None
            if not scan or scan["state"] != "success" or not any(item["net"] == net for item in scan["devices"]):
                return self.send_json(409, {"error": "Query the devices first. The selected network must have reported a device."})
            job = self.server.job = Job(net=net)
            self.server.stop_capture()
            self.server.stop_param_job()
            self.server.stop_can_feed()
            Thread(target=run_upgrade, args=(job, device, name, source), daemon=True).start()
        self.send_json(202, {"state": "running", "net": net})

    def discover_devices(self, data):
        install = isinstance(data, dict) and data.get("install") is True
        with self.server.lock:
            if self.server.busy():
                return self.send_json(409, {"error": "Wait for the active operation to finish."})
            device = self.server.device
            if not device or not device.connected():
                return self.send_json(409, {"error": "Connect to a PLC first."})
            previous = self.server.discovery
            if install and (not previous or previous.snapshot()["state"] != "install-required"):
                return self.send_json(409, {"error": "Query devices before requesting driver installation."})
            job = self.server.discovery = Job(discover=True, install=install)
            self.server.stop_capture()
            self.server.stop_param_job()
            self.server.stop_can_feed()
            self.server.job = None
            Thread(target=run_upgrade, args=(job, device), daemon=True).start()
        return self.send_json(202, {"state": "running"})

    def connect_device(self, data):
        try:
            address = ipaddress.IPv4Address(data["address"].strip())
            if address.is_loopback or address.is_multicast or address.is_unspecified or address.is_link_local:
                raise ValueError()
            password = data["password"]
            saved = self.server.debug_login
            if password == "" and saved and str(address) == saved[0]:
                password = saved[1]
            if not password or len(password) > 256 or not password.isprintable():
                raise ValueError()
        except (AttributeError, KeyError, ValueError, TypeError):
            return self.send_json(400, {"error": "Enter a valid PLC IPv4 address and password."})
        with self.server.lock:
            previous = self.server.device
            if self.server.busy() or (previous and previous.state == "connecting"):
                return self.send_json(409, {"error": "A connection or upgrade is already in progress."})
            if previous:
                self.server.stop_capture()
                self.server.stop_param_job()
                self.server.stop_can_feed()
                previous.close()
            self.server.device = device = DeviceConnection(str(address), password)
            self.server.discovery = None
            self.server.job = None
            Thread(target=device.open, daemon=True).start()
        self.send_json(202, {"state": "connecting", "address": str(address)})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--startup-check", action="store_true", help="Verify startup without opening a browser or connecting to a PLC.")
    args = parser.parse_args()
    if getattr(sys, "frozen", False) or args.startup_check:
        logging.info("Checking application and PLC release files.")
        for name in ("index.html", "device_job.py", *RELEASE_FILES):
            path = ASSETS / name
            with path.open("rb") as source:
                if not source.read(1):
                    raise RuntimeError(f"Application file is empty: {path}")
        logging.info("Application and PLC release files are readable.")
    with LocalServer() as server:
        url = f"http://{server.host}"
        logging.info("Local web server listening at %s.", url)
        if args.startup_check:
            logging.info("Startup check passed.")
            print("Startup check passed.", flush=True)
            return
        print(f"PLC BMS Data Console: {url}", flush=True)
        if not args.no_browser:
            logging.info("Requesting launch in the default browser.")
            if webbrowser.open(url):
                logging.info("Windows accepted the browser launch request.")
            else:
                logging.warning("Could not open the default browser. Open the local URL manually.")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
