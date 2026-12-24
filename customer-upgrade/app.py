"""Loopback-only web UI for the PLC CAN firmware upgrader."""

import argparse
import base64
import binascii
from contextlib import closing, nullcontext, suppress
import csv
from datetime import datetime
import errno
from functools import lru_cache
import gzip
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
from shlex import quote
from plc_environment import (detect_environment, project_signature,
                             read_environment, select_driver, select_runtime)
import socket
import stat
import sys
import tarfile
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import time
import webbrowser
import zipfile

import paramiko
from plc_address import open_socket, parse_endpoint
from canloader.capture import CAPTURE_ARCHIVE, CAPTURE_LIMIT
from canloader.firmware import parse_firmware
from canloader.log import UPGRADE_LOG_LIMIT
from canloader.params import type_size
from canloader import telemetry_cache
from canloader.telemetry import ADSC_INDICES
from canloader.work_state import work_state_frame
from debug_login import load_debug_login
from live_data import INTEGER_TYPE, CanFeed, OverviewCache, decode_frame, index_fields
from operator_access import OperatorAccess, valid_password
from template_parser import TemplateError, parse_template


ASSETS = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
RELEASE_FILES = ("release.tar.gz", "dependencies.tar.gz", "dependencies.json")
MAX_REQUEST = 5 * 1024 * 1024
MAX_TEMPLATE = 4 * 1024 * 1024
MAX_CAPTURE = 64 * 1024 * 1024
MAX_TEMPLATE_REQUEST = 4 * ((MAX_TEMPLATE + 2) // 3) + 1024
PROGRESS = re.compile(r"\bProgress (\d+)%, retries=(\d+), elapsed=([\d.]+)s")
DEVICE_STATUS = re.compile(r"\b(Discovered|Device status|Before upgrade|Before reset|After reset): net=(\d+), addr=(\d+).*?\brun_model=(\d+), run_state=(\d+), boot=([^,\s]+), app=([^,\s]+)")
DRIVER_INSTALL_REQUIRED = 3
REMOTE = "/opt/canloader"
UPGRADE_LOG = re.compile(r"upgrade-(?:[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}-[0-9]{2}(?:_[0-9]+)?|latest|previous)\.log")
TASK_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{12}(?:-(upgrade|environment))?")
TASK_LOG = re.compile(rf"task-{TASK_ID.pattern}\.log")
CAPTURE_DOWNLOAD = re.compile(rf"/capture/download/({CAPTURE_ARCHIVE.pattern})")
MAX_LOG = 16 * 1024 * 1024
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "PLC-BMS-Data-Console"
MEASUREMENT_GROUPS = {"adsc": ("first", "other"), "cvow": ("afe",)}
DEFAULT_MEASUREMENT_RULES = {
    "adsc": {"first": {"operator": "lt", "threshold": 1500},
             "other": {"operator": "lt", "threshold": 20}},
    "cvow": {"afe": {"operator": "gt", "threshold": 1400}},
}
ENVIRONMENT_TRANSFERS = (
    ("job_script", "device_job.py"), ("manifest", "dependencies.json"),
    ("release", "release.tar.gz"), ("dependencies", "dependencies.tar.gz"),
)
ENVIRONMENT_PHASES = {"dependencies", "runtime", "driver", "discovery", "prepared"}
MEGA_COUPLERS = {
    "21": ("bess1", "Arp.Plc.Eclr/main12."),
    "22": ("bess2", "Arp.Plc.Eclr/main13."),
    "23": ("bess3", "Arp.Plc.Eclr/main14."),
    "24": ("bess4", "Arp.Plc.Eclr/main15."),
}
DEFAULT_CAN_PREFIX = "Arp.Plc.Eclr/main12."
MEGA_OVERVIEW_PROJECTS = {"MegaPower-PN-24-Overview", "MegaPower-PN-24-UpgradeFilter"}


@lru_cache(maxsize=4)
def environment_sizes(assets, deps=None, archive=None):
    totals = {kind: (archive if archive and kind == "release" else ((deps if deps and name.startswith("dependencies.") else assets) / name)).stat().st_size for kind, name in ENVIRONMENT_TRANSFERS}
    return {"maxUpload": sum(totals.values()), "transfers": totals}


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
            rule = source.get(group, DEFAULT_MEASUREMENT_RULES[name][group])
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

class Job:
    def __init__(self, *, net=None, discover=False, install=False, prepare=False, expected_project=None):
        self.net = net
        self.discover = discover
        self.install = install
        self.prepare = prepare
        self.expected_project = expected_project
        self.reader_command = None
        self.folder = None
        self.lock = Lock()
        self.cancel_requested = Event()
        self.lines = []
        self.devices = {}
        self.device_misses = {}
        self.transfers = {}
        self.values = dict(state="running", progress=None, retries=0, elapsed=0)
        self.deployment_id = secrets.token_hex(8) if discover else None

    def record(self, line, **values):
        with self.lock:
            self.lines.append(line)
            if self.discover and line.startswith("ENV_STAGE "):
                phase = line.removeprefix("ENV_STAGE ").strip()
                if phase in ENVIRONMENT_PHASES:
                    self.values["environmentPhase"] = phase
            if progress := PROGRESS.search(line):
                percent, retries, elapsed = progress.groups()
                self.values.update(progress=int(percent), retries=int(retries), elapsed=float(elapsed))
            if stage := re.search(r"\bBCMU_STAGE (transmit|flashing|checking|verified)$", line.rstrip()):
                if self.net == 0 and not self.discover:
                    self.values["bcmuStage"] = stage[1]
            if device := DEVICE_STATUS.search(line):
                phase, net, address, model, state, boot, app = device.groups()
                key = (int(net), int(address))
                if phase == "Device status":
                    phase = self.devices.get(key, {}).get("phase", phase)
                self.devices[key] = dict(net=key[0], address=key[1], boot=boot, app=app, phase=phase,
                                         runModel=int(model), runState=int(state), responding=True)
            self.values.update(values)

    def refresh_devices(self, readings):
        with self.lock:
            fresh = {(d["net"], d["address"]): dict(d, responding=True) for d in readings}
            missed = {key: self.device_misses.get(key, 0) + 1 for key in self.devices if key not in fresh}
            for key, count in missed.items():
                if count < 3:
                    fresh[key] = dict(self.devices[key], responding=False)
            self.devices = fresh
            self.device_misses = {key: count for key, count in missed.items() if key in fresh}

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
    host, port = parse_endpoint(address)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    known = STATE_DIR / "known_hosts"
    client = paramiko.SSHClient()
    if known.exists():
        client.load_host_keys(str(known))
    client.set_missing_host_key_policy(RememberHostKey())
    sock = open_socket(host, port)
    try:
        client.connect(host, port=port, sock=sock, username="admin", password=password, timeout=8, banner_timeout=8,
                       auth_timeout=8, allow_agent=False, look_for_keys=False)
        client.save_host_keys(str(known))
        client.get_transport().set_keepalive(15)
        return client
    except Exception:
        client.close()
        sock.close()
        raise


class DeviceConnection:
    def __init__(self, address, password, project="hyper", bus=None):
        self.project = project
        self.bus = bus
        self.address = address
        self.password = password
        self.client = None
        self.profile = None
        self.profile_lock = Lock()
        self.state = "connecting"
        self.error = ""
        self.pms_mode = False
        self.program_name = ""
        self.mega_stations = None

    def read_station_count(self):
        if self.project != "mega":
            return
        try:
            with self.client.open_sftp() as files:
                files.get_channel().settimeout(4)
                with files.open("/opt/plcnext/projects/PCWE/Plc/Gds/PCWE.gds.config", "rb") as source:
                    mappings = source.read()
                fourth = any(name in mappings for name in (
                    b"Arp.Plc.Eclr/main15.CanInputPD", b"arrInputPD_BSMU4",
                ))
                self.mega_stations = 4 if fourth else 3
                if not fourth:
                    try:
                        files.stat("/opt/plcnext/projects/PCWE/Io/Arp.Io.PnC/device-aruid-4.tic")
                    except FileNotFoundError:
                        pass
                    else:
                        self.mega_stations = 4
        except (OSError, EOFError, paramiko.SSHException):
            self.mega_stations = None

    def selected_coupler(self):
        if self.bus not in MEGA_COUPLERS:
            raise RuntimeError("请先选择一个耦合器。")
        return MEGA_COUPLERS[self.bus]

    def reader_command(self, command, *, wait=3):
        if self.project != "mega":
            return command
        self.selected_coupler()
        # A previous SSH channel may take a control tick to notice EOF.
        # Lock the existing directory without creating files on the PLC.
        return f"flock -E 75 -w {wait} {quote(REMOTE + '/runtime')} env {command}"

    @property
    def pms_station_arg(self):
        if self.project != "mega":
            return ""
        return " --station " + self.selected_coupler()[0]

    @property
    def can_prefix(self):
        if self.project == "mega":
            return self.selected_coupler()[1]
        return DEFAULT_CAN_PREFIX

    def environment(self, refresh=False):
        with self.profile_lock:
            client = self.client
            if refresh or not self.profile or self.profile[0] is not client:
                self.profile = None
                self.profile = (client, detect_environment(client, ASSETS, project=self.project, stations=self.mega_stations or 3))
            return self.profile[1]

    def connected(self):
        transport = self.client.get_transport() if self.client else None
        return bool(transport and transport.is_active() and transport.is_authenticated())

    def open(self):
        try:
            self.client = connect(self.address, self.password)
            try:
                self.program_name = active_project_name(self.client)
            except Exception:
                self.program_name = ""
            self.pms_mode = self.program_name.lower().startswith("pms")
            self.read_station_count()
            self.state = "connected"
        except paramiko.AuthenticationException:
            self.error = "PLC login failed. Check the SSH password for the admin account."
        except paramiko.BadHostKeyException:
            self.error = "The PLC SSH host key has changed. Verify the device identity."
        except socket.gaierror:
            self.error = "无法解析到可用的 PLC IPv4 地址，请检查主机名和 DNS 设置。"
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
        try:
            self.program_name = active_project_name(self.client)
        except Exception:
            self.program_name = ""
        self.pms_mode = self.program_name.lower().startswith("pms")
        self.read_station_count()
        return self.client

    def snapshot(self):
        state = "dropped" if self.state == "connected" and not self.connected() else self.state
        return dict(state=state, address=self.address, error=self.error, project=self.project, bus=self.bus,
                    pms_mode=self.pms_mode, program_name=self.program_name, stations=self.mega_stations)

    def close(self):
        if self.client:
            self.client.close()
        self.password = ""


class TransferCancelled(Exception):
    pass


def directory_entries(files, folder):
    try:
        return files.listdir_attr(folder)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return []
        raise


def active_project_name(client):
    with client.open_sftp() as files:
        with files.open("/opt/plcnext/projects/PCWE/PCWE.software-package-manifest.json", "rb") as source:
            data = json.loads(source.read().decode(errors="replace"))
    return str(data.get("identification", {}).get("name", ""))


def is_pms_project(client):
    try:
        return active_project_name(client).lower().startswith("pms")
    except Exception:
        return False


def ensure_pms_reader(device, *, telemetry=True):
    """Upload the small Python 3.10 grpc runtime and PMS GDS reader."""
    grpc_dir = f"{REMOTE}/runtime/pms_grpc310"
    with device.client.open_sftp() as files:
        for path in (REMOTE, f"{REMOTE}/runtime"):
            try:
                files.mkdir(path, 0o750)
            except OSError:
                pass
        need_grpc = True
        try:
            files.stat(f"{grpc_dir}/grpc/__init__.py")
            need_grpc = False
        except OSError:
            pass
        if need_grpc:
            files.put(str(ASSETS / "pms_grpc_cp310.whl"), f"{REMOTE}/runtime/pms_grpc_cp310.whl")
            _, stdout, stderr = device.client.exec_command(
                f"rm -rf {quote(grpc_dir)}; mkdir -p {quote(grpc_dir)}; "
                f"cd {quote(grpc_dir)}; python3 -m zipfile -e {quote(REMOTE + '/runtime/pms_grpc_cp310.whl')} .",
                timeout=30)
            if stdout.channel.recv_exit_status() != 0:
                raise RuntimeError("PMS GDS runtime extraction failed: " + stderr.read().decode(errors="replace"))
        need_stubs = True
        try:
            files.stat(f"{grpc_dir}/Plc/Gds/IDataAccessService_pb2_grpc.py")
            files.stat(f"{grpc_dir}/google/protobuf/__init__.py")
            files.stat(f"{grpc_dir}/ArpTypes_pb2.py")
            need_stubs = False
        except OSError:
            pass
        if need_stubs:
            files.put(str(ASSETS / "pms_stubs.tar.gz"), f"{REMOTE}/runtime/pms_stubs.tar.gz")
            _, stdout, stderr = device.client.exec_command(
                f"tar -xzf {quote(REMOTE + '/runtime/pms_stubs.tar.gz')} -C {quote(grpc_dir)}",
                timeout=30)
            if stdout.channel.recv_exit_status() != 0:
                raise RuntimeError("PMS GDS stubs extraction failed: " + stderr.read().decode(errors="replace"))
        files.put(str(ASSETS / "pms_reader.py"), f"{REMOTE}/runtime/pms_reader.py")
        if telemetry:
            files.put(str(ASSETS / "telemetry_cache.py" if getattr(sys, "frozen", False) else Path(telemetry_cache.__file__)), f"{REMOTE}/runtime/telemetry_cache.py")
    return grpc_dir, grpc_dir


def recent_upgrade_logs(files):
    logs = []
    jobs = f"{REMOTE}/jobs"
    for entry in directory_entries(files, jobs):
        match = TASK_ID.fullmatch(entry.filename)
        if not match or not stat.S_ISDIR(entry.st_mode or 0):
            continue
        path = f"{jobs}/{entry.filename}/output.log"
        try:
            completed = files.lstat(f"{jobs}/{entry.filename}/exit")
            output = files.lstat(path)
            if not stat.S_ISREG(completed.st_mode or 0) or not stat.S_ISREG(output.st_mode or 0):
                continue
            kind = match[1]
            if kind is None:
                with files.open(path, "rb") as source:
                    start = source.read(4096)
                kind = "environment" if b"ENV_STAGE " in start or b"Discovered: net=" in start else "upgrade"
        except FileNotFoundError:
            continue
        logs.append((completed.st_mtime or 0, f"task-{entry.filename}.log", path, output.st_size, kind))
    logs.extend(
        (entry.st_mtime or 0, entry.filename, f"{REMOTE}/{entry.filename}", entry.st_size, "upgrade")
        for entry in directory_entries(files, REMOTE)
        if UPGRADE_LOG.fullmatch(entry.filename) and stat.S_ISREG(entry.st_mode or 0)
    )
    limits = {"upgrade": UPGRADE_LOG_LIMIT, "environment": 2}
    retained = {}
    for _, name, path, size, kind in sorted(logs, reverse=True):
        if limits[kind]:
            retained[name] = (path, size, kind)
            limits[kind] -= 1
    return retained


def recent_captures(files):
    entries = [
        entry for entry in directory_entries(files, f"{REMOTE}/captures")
        if CAPTURE_ARCHIVE.fullmatch(entry.filename) and stat.S_ISREG(entry.st_mode or 0)
    ]
    return sorted(entries, key=lambda entry: (entry.st_mtime or 0, entry.filename), reverse=True)[:CAPTURE_LIMIT]


def upload_and_start(client, folder, firmware, password, job, release_hash=None, deps=None, archive=None):
    deps = deps or ASSETS
    def upload(local, kind, remote_name=None):
        started = time.monotonic()

        def tick(sent, total):
            job.transfer(kind, total=total, sent=sent, state="uploading", speed=sent / max(0.05, time.monotonic() - started))
            if job.cancel_requested.is_set():
                raise TransferCancelled()

        filename = remote_name or local.name
        uploaded.append(filename)
        files.put(str(local), f"{folder}/{filename}", callback=tick)
        job.transfer(kind, sent=local.stat().st_size, state="uploaded")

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
            for kind, name in ENVIRONMENT_TRANSFERS[:2]:
                if job.discover:
                    upload((deps if name == "dependencies.json" else ASSETS) / name, kind)
                else:
                    uploaded.append(name)
                    files.put(str((deps if name == "dependencies.json" else ASSETS) / name), f"{folder}/{name}")
            if release_hash is None:
                probe = f"python3 -B {quote(folder + '/device_job.py')} --probe-deps"
                _, stdout, stderr = client.exec_command(probe, timeout=20)
                result = stdout.read().strip()
                if result == b"CANLOADER_DEPS_PRESENT":
                    job.transfer("dependencies", state="reused")
                    job.record("Verified and reused Python dependencies on the PLC.")
                elif result == b"CANLOADER_DEPS_NEEDED":
                    job.transfer("dependencies", state="pending")
                    upload(deps / "dependencies.tar.gz", "dependencies")
                else:
                    raise RuntimeError("Could not verify the upgrade dependencies on the PLC. " + stderr.read().decode(errors="replace"))
                upload(archive or ASSETS / "release.tar.gz", "release", "release.tar.gz")
            if firmware is not None:
                upload(firmware, "firmware")
            if job.cancel_requested.is_set():
                raise TransferCancelled()
        except (TransferCancelled, OSError, EOFError, paramiko.SSHException, RuntimeError) as exc:
            for name in uploaded:
                with suppress(OSError, EOFError, paramiko.SSHException):
                    files.remove(f"{folder}/{name}")
            with suppress(OSError, EOFError, paramiko.SSHException):
                files.rmdir(folder)
            if isinstance(exc, TransferCancelled):
                return None
            raise

    command = f"nohup python3 -B -u {quote(folder + '/device_job.py')}"
    if getattr(job, "prefix", None):
        command += " --prefix " + quote(job.prefix)
    if job.expected_project is not None:
        command += " --expected-project " + quote(job.expected_project)
    if job.discover:
        command += " --discover --prepare" if job.prepare else (
            " --discover --install" if job.install else " --discover")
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
                        command = f"python3 -B {quote(folder + '/device_job.py')} --request-cancel"
                        _, response, errors = client.exec_command(command, timeout=10)
                        with response, errors:
                            if response.channel.recv_exit_status():
                                raise OSError(errors.read().decode(errors="replace"))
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
                            job.record("Environment prepared." if job.prepare else "Device query complete.",
                                       state="success")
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
    kind = "environment" if job.discover else "upgrade"
    folder = f"{REMOTE}/jobs/{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(6)}-{kind}"
    job.prefix = device.can_prefix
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
            if job.prepare:
                info = read_environment(device.client)
                deps, platform_label = select_runtime(info, ASSETS, device.project)
            elif job.expected_project is not None:
                deps, platform_label, _ = detect_environment(device.client, ASSETS, allow_mismatch=True, project=device.project, stations=device.mega_stations or 3)
            else:
                deps, platform_label, _ = device.environment(refresh=True)
            job.record(platform_label)
            archive, _ = select_driver(ASSETS, device.project, device.mega_stations or 3)
            release = hashlib.sha256(archive.read_bytes()).hexdigest()
            if job.discover:
                job.folder = folder
                job.prefix = device.can_prefix
                if not job.prepare:
                    job.reader_command = (f"python3 -B {quote(REMOTE + '/runtime/device_job.py')} "
                                          f"--read-can {release} --prefix {quote(device.can_prefix)}")
                for kind, total in environment_sizes(ASSETS, deps, archive)["transfers"].items():
                    job.transfer(kind, total=total, state="checking" if kind == "dependencies" else "pending")
            if packed is not None:
                job.transfer("firmware", total=packed.stat().st_size, original=firmware.stat().st_size, state="pending")
            if not device.connected():
                raise RuntimeError("SSH is disconnected. Reconnect to the PLC before upgrading.")
            job.record("Preparing the CAN device query over SSH." if job.discover
                       else f"Uploading the HEX firmware for Net {job.net or 0} over SSH.")
            started = upload_and_start(device.client, folder, packed, device.password, job,
                                       None if job.discover else release, deps, archive)
            if started is None:
                job.record("Cancelled before the PLC started the upgrade.", state="cancelled")
                return
            job.record("The PLC accepted the job. Monitoring progress." if started else "SSH disconnected during startup. Checking the upgrade status on the PLC.",
                       **({"environmentPhase": "starting"} if job.discover else {}))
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
    def __init__(self, template_data, cluster, language="zh"):
        self.english = language == "en"
        self.root = project_data_root()
        self.root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = f"{stamp}_Cluster-{cluster - 79}" if self.english else f"{stamp}_第{cluster - 79}簇"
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
        def page_label(main):
            return (self.english and main.get("pageEn")) or main.get("page") or "未分类"

        for main in template_data.get("mainIndices", []):
            page = page_label(main)
            if page not in [item[0] for item in self.pages]:
                columns = []
                for candidate in template_data.get("mainIndices", []):
                    if page_label(candidate) != page:
                        continue
                    for field in candidate.get("fields", []):
                        label = (self.english and field.get("nameEn")) or field.get("name", "")
                        sub = str(field.get("sub", ""))
                        count = 0
                        match = re.fullmatch(r"(\d+)\s*[-–~～]\s*(\d+)", sub)
                        if match:
                            count = int(match.group(2)) - int(match.group(1)) + 1
                        if count > 1:
                            start = int(match.group(1))
                            for offset in range(count):
                                columns.append((f"{candidate['index']}:{start + offset}",
                                                f"{label} [{start + offset}]"))
                        elif re.fullmatch(r"\d+", sub):
                            columns.append((f"{candidate['index']}:{sub}", label))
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
                writer.writerow(["Time" if self.english else "时间", *labels])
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
                    if "rx_after" in self.result:
                        logging.info("Parameter job %s %s RX before=%s filtered=%s after=%s restored=%s", self.job_id,
                                     self.result.get("prefix"), self.result.get("rx_before"),
                                     self.result.get("rx_filtered"), self.result["rx_after"],
                                     self.result.get("filter_restored"))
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


class MaintenanceJob:
    """Switch between the PMS project and our CAN driver project."""

    def __init__(self, server, device, action):
        self.server = server
        self.device = device
        self.action = action
        self.state = "starting"
        self.phase = "checking"
        self.error = ""
        self.restored = False
        self.recovery_deadline = None
        self.switched = False
        self.stage = f"{REMOTE}/runtime/maintenance-stage"
        self.backup = "/opt/plcnext/projects/.canloader-pms-backup"
        self.failed = "/opt/plcnext/projects/.canloader-failed-maintenance"
        self.current_backup = "/opt/plcnext/projects/.canloader-current-maintenance"
        Thread(target=self.run, daemon=True, name="can-maintenance").start()

    def snapshot(self):
        return {"action": self.action, "state": self.state, "phase": self.phase,
                "error": self.error, "restored": self.restored}

    def command(self, command, *, password=False, timeout=30):
        stdin, stdout, stderr = self.device.client.exec_command(command, timeout=timeout)
        if password:
            stdin.write(self.device.password + "\n")
            stdin.flush()
            stdin.channel.shutdown_write()
        output = stdout.read().decode(errors="replace")
        error = stderr.read().decode(errors="replace")
        code = stdout.channel.recv_exit_status()
        return code, output, error

    def recover_ssh(self):
        # Keep the same web session, credentials, project and selected coupler.
        self.phase = "reconnecting"
        device = self.device
        device.state = "reconnecting"
        if self.recovery_deadline is None:
            self.recovery_deadline = time.monotonic() + 60
        logging.warning("Maintenance %s: SSH interrupted; reconnecting", self.action)
        while self.server.device is device and time.monotonic() < self.recovery_deadline:
            try:
                client = connect(device.address, device.password)
                if self.server.device is not device or time.monotonic() >= self.recovery_deadline:
                    client.close()
                    break
                old, device.client = device.client, client
                if old is not None:
                    old.close()
                device.state = "connected"
                device.error = ""
                logging.info("Maintenance %s: SSH restored", self.action)
                return
            except (paramiko.AuthenticationException, paramiko.BadHostKeyException):
                device.state = "dropped"
                raise
            except (OSError, EOFError, paramiko.SSHException) as exc:
                logging.warning("Maintenance SSH retry: %s", exc)
                time.sleep(min(2, max(0, self.recovery_deadline - time.monotonic())))
        device.state = "dropped"
        device.error = "SSH reconnect failed. Please reconnect manually."
        raise RuntimeError(device.error)

    def runtime_transition(self, start):
        # A lost command response does not mean the action failed. Never replay it.
        action = "start" if start else "stop"
        try:
            code, _, error = self.command("sudo -S -p '' /etc/init.d/plcnext " + action,
                                          password=True, timeout=120)
            if code == -1:
                self.recover_ssh()
            elif code and error:
                logging.warning("Runtime %s: %s", action, error[:180])
        except (OSError, EOFError, paramiko.SSHException):
            self.recover_ssh()
        deadline = time.monotonic() + (120 if start else 90)
        while time.monotonic() < deadline:
            self.phase = "starting" if start else "stopping"
            try:
                probe = ("test -S /run/plcnext/grpc.sock && test -d /opt/plcnext/projects/PCWE"
                         if start else "ps -ef | grep '[A]rp.System.Application'")
                code, output, _ = self.command(probe, timeout=5)
                if code == -1 or not self.device.connected():
                    self.recover_ssh()
                    continue
                if (start and code == 0) or (not start and code == 1 and not output.strip()):
                    time.sleep(0.5)
                    return
            except (OSError, EOFError, paramiko.SSHException):
                self.recover_ssh()
            time.sleep(0.5)
        raise RuntimeError("PLC Runtime " + action + " timed out")

    def stop_runtime(self):
        self.runtime_transition(False)

    def start_runtime(self):
        self.runtime_transition(True)

    def verify_switch(self):
        # LAN can reset several seconds AFTER Runtime reports Running.
        pms = self.action == "exit"
        if not pms:
            _, expected = select_driver(ASSETS, self.device.project, self.device.mega_stations or 3)
        stable_after = time.monotonic() + 15
        while True:
            self.phase = "verifying"
            try:
                if not self.device.connected() or self.command("true", timeout=4)[0] != 0:
                    raise EOFError("SSH probe failed")
                if time.monotonic() < stable_after:
                    time.sleep(1)
                    continue
                name = active_project_name(self.device.client)
                if not (name.lower().startswith("pms") if pms else name == expected):
                    raise RuntimeError("Unexpected PLC project: " + name)
                self.device.pms_mode = pms
                self.device.program_name = name
                self.server.stop_can_feed()
                self.server.viewer_reader = None
                self.server.discovery = None
                self.server.start_viewer_reader()
                if not self.device.connected():
                    raise EOFError("SSH lost during reader initialization")
                logging.info("Maintenance %s verified: %s", self.action, name)
                return
            except (paramiko.AuthenticationException, paramiko.BadHostKeyException):
                raise
            except (OSError, EOFError, paramiko.SSHException, RuntimeError) as exc:
                if isinstance(exc, RuntimeError) and self.device.connected():
                    raise
                if isinstance(exc, FileNotFoundError) and self.device.connected():
                    raise
            self.recover_ssh()
            stable_after = max(stable_after, time.monotonic() + 2)

    def move(self, source, target):
        code, output, error = self.command(
            f"rm -rf {quote(target)}; mv {quote(source)} {quote(target)}", timeout=60
        )
        if code != 0:
            raise RuntimeError(f"无法移动 PMS 工程目录: {error.strip() or output.strip()}")

    def upload_tree(self, source, target):
        with self.device.client.open_sftp() as files:
            try:
                files.mkdir(target, 0o750)
            except OSError:
                pass
            for path in sorted(Path(source).rglob("*")):
                relative = path.relative_to(source).as_posix()
                remote = f"{target}/{relative}"
                if path.is_dir():
                    try:
                        files.mkdir(remote, 0o750)
                    except OSError:
                        pass
                else:
                    files.put(str(path), remote)

    def upload_driver(self):
        self.command(f"rm -rf {quote(self.stage)}", timeout=30)
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            with tarfile.open(select_driver(ASSETS, self.device.project, self.device.mega_stations or 3)[0]) as archive:
                archive.extractall(root)
            package = root / "PCWE"
            if not package.is_dir():
                raise RuntimeError("release 包缺少 PCWE 工程。")
            self.upload_tree(package, self.stage)

    def restore_after_failure(self):
        try:
            self.stop_runtime()
            if self.command(f"test -d {quote(self.backup)}")[0] == 0:
                self.command(f"test -d /opt/plcnext/projects/PCWE && "
                             f"mv /opt/plcnext/projects/PCWE {quote(self.failed)}", timeout=60)
                self.move(self.backup, "/opt/plcnext/projects/PCWE")
            self.start_runtime()
            self.device.pms_mode = True
            try:
                self.device.program_name = active_project_name(self.device.client)
            except Exception:
                pass
            self.restored = True
        except Exception as restore_error:
            self.error += "；恢复 PMS 失败: " + str(restore_error)

    def run(self):
        self.state = "running"
        try:
            if self.action == "enter":
                self.enter()
            elif self.action == "exit":
                self.exit_pms()
            else:
                raise RuntimeError("未知维护操作。")
            self.state = "completed"
            self.phase = "completed"
        except Exception as exc:
            self.error = str(exc)
            logging.exception("Maintenance %s failed at %s", self.action, self.phase)
            if (self.action == "enter" and self.switched and self.device.connected()
                    and self.phase != "reconnecting"):
                self.phase = "restoring"
                self.restore_after_failure()
            self.state = "failed"
            self.phase = "failed"

    def enter(self):
        self.phase = "checking"
        if not self.device.pms_mode or not active_project_name(self.device.client).lower().startswith("pms"):
            raise RuntimeError("当前不是 PMS 工程，不能执行切换。")
        preflight = self.server.environment_status(prepare_runtime=True, target="can")
        if not preflight.get("prepared"):
            raise RuntimeError(
                "CAN 维护环境尚未部署，请先在只读监控模式下检测并部署运行环境。"
            )
        if self.command(f"test -e {quote(self.backup)}")[0] == 0:
            raise RuntimeError("已存在 PMS 工程备份，请先恢复 PMS 或清理旧备份。")
        self.phase = "backing-up"
        self.move("/opt/plcnext/projects/PCWE", self.backup)
        self.switched = True
        self.phase = "stopping"
        self.stop_runtime()
        self.phase = "deploying"
        self.upload_driver()
        self.move(self.stage, "/opt/plcnext/projects/PCWE")
        self.phase = "starting"
        self.start_runtime()
        self.verify_switch()

    def exit_pms(self):
        self.phase = "checking"
        if self.command(f"test -d {quote(self.backup)}")[0] != 0:
            raise RuntimeError("找不到 PMS 工程备份。")
        self.phase = "stopping"
        self.stop_runtime()
        self.phase = "restoring"
        self.command(f"test -d /opt/plcnext/projects/PCWE && "
                     f"mv /opt/plcnext/projects/PCWE {quote(self.current_backup)}", timeout=60)
        self.move(self.backup, "/opt/plcnext/projects/PCWE")
        self.phase = "starting"
        self.start_runtime()
        self.verify_switch()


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
        self.operator = OperatorAccess(STATE_DIR / "operator-password.json")
        self.viewer_reader = None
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
        self.maintenance_job = None
        self.parameter_busy = False
        self.work_state_in_progress = False
        self.device_refreshing = False
        self.lock = Lock()

    def busy(self, *, for_viewer=False):
        return (self.capture is not None and self.capture.state in {"starting", "running"}
                or self.param_job is not None and self.param_job.state in {"starting", "running"}
                or self.maintenance_job is not None and self.maintenance_job.state in {"starting", "running"}
                or self.parameter_busy and not (for_viewer and self.work_state_in_progress)
                or self.device_refreshing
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

    def start_maintenance(self, action):
        if action not in {"enter", "exit"}:
            raise ValueError("未知维护操作。")
        with self.lock:
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            device = self.device
            if not device or not device.connected():
                raise RuntimeError("请先连接 PLC。")
            if action == "enter" and not device.pms_mode:
                raise RuntimeError("当前不是 PMS 监控模式。")
            self.stop_can_feed()
            self.stop_capture()
            self.stop_param_job()
            self.maintenance_job = MaintenanceJob(self, device, action)
            return self.maintenance_job.snapshot()

    def maintenance_status(self):
        with self.lock:
            if self.maintenance_job is None:
                return {"state": "idle"}
            return self.maintenance_job.snapshot()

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

    def check_station(self, device, bus):
        if device is None or self.device is not device or not device.connected():
            raise RuntimeError("PLC 连接已变化，请重试。")
        if device.project == "mega" and (bus not in MEGA_COUPLERS or bus != device.bus):
            raise RuntimeError("耦合器已变化，请重新选择目标站。")

    def start_params(self, job):
        device = self.device
        if device is not None and device.pms_mode:
            raise RuntimeError("当前为 PMS 监控模式，请先进入 CAN 维护模式再配置参数。")
        status = self.environment_status()
        if not status["ready"]:
            raise RuntimeError("运行环境缺少" + "、".join(status["missing"]))
        with self.lock:
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            self.check_station(device, job.get("bus"))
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
                       f"--params {job_id} --release {status['release']} --prefix {quote(device.can_prefix)}")
            if device.project == "mega":
                command = device.reader_command(command)
            self.param_job = ParamJob(device.client, job_id, job, command)
            return self.param_job.snapshot()

    def params_status(self):
        with self.lock:
            if self.param_job is None:
                return {"state": "idle"}
            return self.param_job.snapshot()

    def start_storage(self, cluster, language="zh"):
        with self.lock:
            if not self.template_data:
                raise RuntimeError("请先加载 Excel 模板。")
            if self.storage_session is not None:
                self.storage_session.close()
            self.storage_session = StorageSession(self.template_data, int(cluster), language)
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

    def active_query(self, main, length, address=80, bus=None):
        device = self.device
        if device is not None and device.pms_mode:
            raise RuntimeError("当前为 PMS 监控模式，不能发送主动查询。")
        status = self.environment_status()
        if not status["ready"]:
            raise RuntimeError("运行环境缺少" + "、".join(status["missing"]))
        with self.lock:
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            self.check_station(device, bus)
            if self.can_feed is not None and self.can_feed.cluster is not None and (
                self.can_feed.cluster != address or not self.can_feed.filter_ready
            ):
                raise RuntimeError("正在切换电池簇，请等实时接收就绪后再查询。")
            command = (f"python3 -B {quote(REMOTE + '/runtime/device_job.py')} "
                       f"--query {main},0,{length},{int(address)} --release {status['release']} "
                       f"--prefix {quote(device.can_prefix)}")
            measurement = main in ADSC_INDICES
            _, stdout, stderr = device.client.exec_command(command, timeout=60 if measurement else 15)
            if measurement:
                deadline = time.monotonic() + 60
                channel = stdout.channel
                while not channel.exit_status_ready():
                    if time.monotonic() >= deadline:
                        channel.close()
                        raise RuntimeError("ADSC 查询超过等待时间。")
                    if self.can_feed is not None:
                        self.can_feed.keepalive()
                    time.sleep(1)
            output = stdout.read().decode(errors="replace")
            error = stderr.read().decode(errors="replace")
            match = re.search(r"^QUERY_SENT(?: (\d+)(?: (\d+) (\d+))?)?$", output, re.M)
            if not match:
                raise RuntimeError(error.strip() or output.strip() or "主动查询未发送成功。")
            result = {"state": "sent", "main": main, "length": int(match[1]) if match[1] else length}
            if match[2]:
                result.update(cellsPerBmu=int(match[2]), totalCells=int(match[3]))
            snapshot_line = next((line for line in output.splitlines() if line.startswith("QUERY_SNAPSHOT ")), None)
            if main in ADSC_INDICES and snapshot_line is not None:
                snapshot = json.loads(snapshot_line.removeprefix("QUERY_SNAPSHOT "))
                values = {}
                for can_id, payload in snapshot["frames"]:
                    decoded = decode_frame(self.template_index or {}, can_id, bytes.fromhex(payload))
                    if decoded is not None and decoded[0] == address:
                        values.update((key, {"text": text}) for key, text in decoded[1].items())
                cvow_values = [value["text"] for key, value in values.items() if key.startswith("162:")]
                result.update(values=values, missing=snapshot["missing"], attempts=snapshot["attempts"],
                              banks=snapshot["banks"], cvowFrames=snapshot["cvowFrames"],
                              cvowValid=sum(value != "—" for value in cvow_values))
            return result

    def collect_pms_window(self, data):
        address, main, token = data["address"], data["main"], data["token"]
        if (type(address) is not int or not 80 <= address <= 88
                or type(main) is not int or not 0 <= main <= 255):
            raise ValueError("Invalid window selection.")
        with self.lock:
            device = self.device
            self.check_station(device, data.get("bus"))
            if not device.pms_mode or self.busy():
                raise RuntimeError("PMS monitoring must be connected and idle.")
            if token != self.template_token:
                raise RuntimeError("The Excel template changed. Select the data again.")
            index = self.template_index
            fields = index.get(main, {})
            widths = {}
            for sub, field in fields.items():
                kind = INTEGER_TYPE.fullmatch(field["type"])
                if kind and field.get("access") == "RO":
                    widths[sub] = int(kind[2]) // 8
            if not widths:
                raise ValueError("This index has no supported read-only fields.")
            self.parameter_busy = self.work_state_in_progress = True
        try:
            grpc_dir, dependencies = ensure_pms_reader(device, telemetry=False)
            request = json.dumps({"address": address, "main": main, "widths": widths}, separators=(",", ":"))
            command = (f"PYTHONPATH={quote(grpc_dir + ':' + dependencies)} python3 -B -u "
                       f"{quote(REMOTE + '/runtime/pms_reader.py')}{device.pms_station_arg} "
                       f"--collect-window {quote(request)}")
            _, stdout, stderr = device.client.exec_command(command, timeout=105)
            output, error = stdout.read(), stderr.read()
            if stdout.channel.recv_exit_status() != 0:
                raise RuntimeError(error.decode(errors="replace").strip() or "PLC collection failed.")
            reply = json.loads(output)
            values = {}
            for can_id, payload in reply["frames"]:
                decoded = decode_frame(index, can_id, bytes.fromhex(payload))
                if decoded and decoded[0] == address:
                    values.update({k: {"text": v} for k, v in decoded[1].items()})
            expected = reply.get("subs", sorted(widths))
            return {"values": values, "expected": len(expected), "received": len(values),
                    "missing": [sub for sub in expected if f"{main}:{sub}" not in values]}
        finally:
            with self.lock:
                self.parameter_busy = self.work_state_in_progress = False

    def send_work_state(self, action, address, bus=None):
        frame = None if action == "limit-status" else work_state_frame(action, address)
        device = self.device
        if device is not None and device.pms_mode:
            raise RuntimeError("当前为 PMS 监控模式，不能发送工作状态指令。")
        status = self.environment_status()
        if not status["ready"]:
            raise RuntimeError("运行环境缺少" + "、".join(status["missing"]))
        with self.lock:
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            self.check_station(device, bus)
            self.work_state_in_progress = True
            self.parameter_busy = True
        try:
            destination = 255 if frame is None else (frame.can_id >> 8) & 0xFF
            command = (f"python3 -B {quote(REMOTE + '/runtime/device_job.py')} "
                       f"--work-state {quote(action)} --destination {destination} --release {status['release']} "
                       f"--prefix {quote(device.can_prefix)}")
            _, stdout, stderr = device.client.exec_command(command, timeout=20)
            output = stdout.read().decode(errors="replace")
            error = stderr.read().decode(errors="replace")
            if action != "software-reset":
                for line in reversed(output.splitlines()):
                    if line.startswith("{"):
                        result = json.loads(line)
                        if isinstance(result, dict) and "limits" in result:
                            return result
                raise RuntimeError(error.strip() or "PLC 未返回限制状态，请检测运行环境后重试。")
            if "WORK_STATE_SENT" not in output.splitlines():
                raise RuntimeError(error.strip() or "CAN 模块未确认接收指令。")
            return {"state": "sent", "action": action, "address": address}
        finally:
            with self.lock:
                self.parameter_busy = False
                self.work_state_in_progress = False

    def stop_capture(self):
        if self.capture is not None:
            self.capture.cancel()
            self.capture = None

    def monitor_environment_status(self, *, prepare_runtime=True):
        """Check the dependencies required by the read-only PMS GDS reader."""
        device = self.device
        archive, _ = select_driver(ASSETS, device.project, device.mega_stations or 3)
        info = read_environment(device.client)
        deps, platform_label = select_runtime(info, ASSETS, device.project)
        deps_hash = hashlib.sha256((deps / "dependencies.json").read_bytes()).hexdigest()
        missing = []
        with device.client.open_sftp() as files:
            if prepare_runtime:
                for path in (REMOTE, f"{REMOTE}/runtime"):
                    try:
                        files.mkdir(path, 0o750)
                    except OSError:
                        pass
            try:
                files.stat(f"{REMOTE}/dependencies/{deps_hash}/Plc")
            except OSError:
                missing.append("PMS GDS 依赖")
        prepared = not missing
        return {
            "mode": "pms",
            "preflight": True,
            "driver": "PMS CAN",
            "platform": platform_label,
            "runtime": info["runtime"],
            "prepared": prepared,
            "ready": prepared,
            "missing": missing,
            "deployable": not prepared,
            "sizes": {"maxUpload": environment_sizes(ASSETS, deps, archive)["maxUpload"]},
            "release": "",
            "dependencies": deps_hash,
        }

    def can_environment_status(self, *, prepare_runtime=True):
        """Preflight the CAN runtime/dependencies without touching the active PMS project."""
        device = self.device
        archive, driver_name = select_driver(ASSETS, device.project, device.mega_stations or 3)
        release_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
        info = read_environment(device.client)
        deps, platform_label = select_runtime(info, ASSETS, device.project)
        deps_hash = hashlib.sha256((deps / "dependencies.json").read_bytes()).hexdigest()
        missing = []
        with device.client.open_sftp() as files:
            if prepare_runtime:
                for path in (REMOTE, f"{REMOTE}/runtime"):
                    try:
                        files.mkdir(path, 0o750)
                    except OSError:
                        pass
            try:
                files.stat(f"{REMOTE}/releases/{release_hash}/python/canloader/telemetry.py")
            except OSError:
                missing.append("CAN 运行库")
            try:
                native = next(k for k in json.loads((deps / "dependencies.json").read_bytes()) if k.endswith(".so"))
                files.stat(f"{REMOTE}/dependencies/{deps_hash}/{native}")
            except OSError:
                missing.append("Python 依赖")
            if prepare_runtime:
                files.put(str(ASSETS / "device_job.py"), f"{REMOTE}/runtime/device_job.py")
                files.put(str(deps / "dependencies.json"), f"{REMOTE}/runtime/dependencies.json")
        prepared = not missing
        return {
            "mode": "prepare",
            "preflight": True,
            "driver": driver_name,
            "platform": platform_label,
            "runtime": info["runtime"],
            "driverReady": False,
            "prepared": prepared,
            "ready": prepared,
            "missing": missing,
            "deployable": not prepared,
            "sizes": {"maxUpload": environment_sizes(ASSETS, deps, archive)["maxUpload"]},
            "release": release_hash,
            "dependencies": deps_hash,
        }

    def environment_status(self, *, prepare_runtime=True, target=None):
        if not self.device or not self.device.connected():
            raise RuntimeError("请先连接 PLC。")
        device = self.device
        if device.pms_mode:
            if target == "can":
                return self.can_environment_status(prepare_runtime=prepare_runtime)
            return {"ready": True, "missing": [], "mode": "pms", "driver": "PMS CAN",
                    "platform": "PMS GDS process image", "release": ""}
        archive, driver_name = select_driver(ASSETS, device.project, device.mega_stations or 3)
        release_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
        if prepare_runtime:
            deps, platform_label, active = device.environment()
        else:
            deps, platform_label, active = detect_environment(device.client, ASSETS, allow_mismatch=True, project=device.project, stations=device.mega_stations or 3)
        deps_hash = hashlib.sha256((deps / "dependencies.json").read_bytes()).hexdigest()
        missing = [] if active else ["CAN driver"]
        with device.client.open_sftp() as files:
            if prepare_runtime:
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
                native = next(k for k in json.loads((deps / "dependencies.json").read_bytes()) if k.endswith(".so"))
                files.stat(f"{REMOTE}/dependencies/{deps_hash}/{native}")
            except OSError:
                missing.append("Python 依赖")
            if prepare_runtime:
                files.put(str(ASSETS / "device_job.py"), f"{REMOTE}/runtime/device_job.py")
                files.put(str(deps / "dependencies.json"), f"{REMOTE}/runtime/dependencies.json")
        return {"driver": driver_name, "platform": platform_label,
                "driverReady": active, "driverMatch": active, "deployable": bool(missing),
                "sizes": {"maxUpload": environment_sizes(ASSETS, deps, archive)["maxUpload"]},
                "ready": not missing, "missing": missing, "release": release_hash, "dependencies": deps_hash}

    def start_viewer_reader(self):
        device = self.device
        if not device or not device.connected():
            raise RuntimeError("请先连接 PLC。")
        bus = device.bus
        if device.project == "mega":
            device.selected_coupler()
        if device.pms_mode:
            grpc_dir, dependencies = ensure_pms_reader(device)
            with self.lock:
                if self.device is not device or device.bus != bus or not device.connected():
                    raise RuntimeError("PLC 连接已变化，请重试。")
                self.viewer_reader = (device, f"PYTHONPATH={quote(grpc_dir + ':' + dependencies)} "
                                              f"python3 -B -u {quote(REMOTE + '/runtime/pms_reader.py')}{device.pms_station_arg}")
            return
        status = self.environment_status(prepare_runtime=False)
        if not status["ready"]:
            raise RuntimeError("PLC 缺少采集运行环境，请由管理员部署后再查看。")
        paths = (f"{REMOTE}/releases/{status['release']}/python", f"{REMOTE}/dependencies/{status['dependencies']}")
        command = (f"CANLOADER_PLC_PREFIX={quote(device.can_prefix)} "
                   f"PYTHONPATH={quote(':'.join(paths))} python3 -B -u -m canloader.telemetry")
        with self.lock:
            if self.device is not device or device.bus != bus or not device.connected():
                raise RuntimeError("PLC 连接已变化，请重试。")
            self.viewer_reader = (device, command)

    def deploy_environment(self):
        with self.lock:
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            device = self.device
            if not device or not device.connected():
                raise RuntimeError("请先连接 PLC。")
            if device.pms_mode:
                status = self.can_environment_status(prepare_runtime=True)
                if status.get("prepared"):
                    raise RuntimeError("CAN 运行环境已经就绪，无需重复部署。")
                job = self.discovery = Job(discover=True, prepare=True)
                self.job = None
                Thread(target=run_upgrade, args=(job, device), daemon=True).start()
                return {"state": "deploying", "id": job.deployment_id, "prepare": True}
            info = read_environment(device.client)
            if info["entry"] not in {"", "Default", "PCWE"} or (info["project"] and info["entry"] != "PCWE"):
                raise RuntimeError("Unsupported active PLC project layout.")
            status = self.environment_status(prepare_runtime=False)
            if not status.get("deployable"):
                raise RuntimeError("No compatible CAN driver deployment is available for this PLC.")
            signature = project_signature(info["entry"], info["project"])
            job = self.discovery = Job(discover=True, install=True, expected_project=signature)
            self.stop_capture()
            self.stop_can_feed()
            self.viewer_reader = None
            self.job = None
            Thread(target=run_upgrade, args=(job, device), daemon=True).start()
            return {"state": "deploying", "id": job.deployment_id}

    def start_capture(self, seconds, *, prepare_runtime=True):
        device = self.device
        if not device or not device.connected():
            raise RuntimeError("请先连接 PLC。")
        bus = device.bus
        if device.pms_mode:
            grpc_dir, dependencies = ensure_pms_reader(device)
            with self.lock:
                if self.device is not device or device.bus != bus or not device.connected():
                    raise RuntimeError("请先连接 PLC。")
                if self.busy():
                    raise RuntimeError("PLC 正在执行其他操作。")
                self.stop_can_feed()
                command = (f"PYTHONPATH={quote(grpc_dir + ':' + dependencies)} python3 -B -u "
                           f"{quote(REMOTE + '/runtime/pms_reader.py')}{self.device.pms_station_arg} --capture {int(seconds)}")
                self.capture = CaptureJob(device.client, device.reader_command(command), seconds)
                return self.capture.snapshot()
        status = self.environment_status() if prepare_runtime else self.environment_status(prepare_runtime=False)
        if not status["ready"]:
            raise RuntimeError("运行环境缺少" + "、".join(status["missing"]) + "，请先下载依赖。")
        with self.lock:
            if self.device is not device or device.bus != bus or not device.connected():
                raise RuntimeError("请先连接 PLC。")
            if self.busy():
                raise RuntimeError("PLC 正在执行其他操作。")
            self.stop_can_feed()
            command = (f"python3 -B {quote(REMOTE + '/runtime/device_job.py')} "
                       f"--capture {int(seconds)} --prefix {quote(device.can_prefix)}")
            self.capture = CaptureJob(device.client, device.reader_command(command), seconds)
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

    def capture_archives(self):
        with self.lock:
            device = self.device
            if not device or not device.connected():
                raise RuntimeError("请先连接 PLC。")
        with device.client.open_sftp() as files:
            files.get_channel().settimeout(15)
            return [{"name": entry.filename, "size": entry.st_size} for entry in recent_captures(files)]

    def download_capture(self, name=None):
        with self.lock:
            device = self.device
            if not device or not device.connected():
                raise RuntimeError("请先连接 PLC。")
            if name is None:
                capture = self.capture
                if capture is None or capture.state != "completed" or not capture.path:
                    raise RuntimeError("采集文件尚未生成。")
                name = Path(capture.path).name
        with device.client.open_sftp() as files:
            files.get_channel().settimeout(15)
            if name not in {entry.filename for entry in recent_captures(files)}:
                raise FileNotFoundError()
            with files.open(f"{REMOTE}/captures/{name}", "rb") as source:
                content = source.read(MAX_CAPTURE + 1)
        if len(content) > MAX_CAPTURE:
            raise RuntimeError("采集文件超过下载大小限制。")
        return content, name

    def stop_can_feed(self):
        if self.can_feed is not None:
            self.can_feed.close()
            self.can_feed = None

    def can_data(self, address, token, *, administrator=True, interval=5, bus=None, view="detail"):
        with self.lock:
            if self.template_token != token:
                return {"state": "template-required"}
            if not self.device or not self.device.connected():
                self.stop_can_feed()
                return {"state": "disconnected"}
            if self.device.project == "mega" and (not bus or bus != self.device.bus):
                return {"state": "station-changed"}
            if self.busy(for_viewer=True):
                return {"state": "paused"}
            scan = self.discovery
            if scan and scan.snapshot()["state"] == "failed" and not self.device.pms_mode:
                failure = next((line for line in reversed(scan.snapshot()["lines"])
                                if ",ERROR," in line or line.startswith("ERROR ")), "")
                if "diag=0xC414" in failure:
                    return {"state": "can-tx-timeout", "station": self.device.bus}
            command = (scan.reader_command if administrator and not self.device.pms_mode
                       and scan and scan.snapshot()["state"] == "success" else None)
            if not command and self.viewer_reader and self.viewer_reader[0] is self.device:
                command = self.viewer_reader[1]
            if not command:
                return {"state": "query-required"}
            feed = self.can_feed
            filtered = not view.startswith("command") and self.device.project == "mega" and not self.device.pms_mode and (
                select_driver(ASSETS, "mega")[1] in MEGA_OVERVIEW_PROJECTS
            )
            cluster = address if filtered else None
            overview = None
            if filtered:
                scope = (self.device, self.device.bus, token)
                cache = getattr(self, "overview_cache", None)
                if cache is None or cache[0] != scope:
                    cache = self.overview_cache = (scope, OverviewCache())
                overview = cache[1]
            if feed is None or feed.overview is not overview or feed.interval != interval or feed.stopped.is_set() or (
                    feed.retry_after is not None and feed.retry_after <= time.monotonic()):
                self.stop_can_feed()
                if cluster is not None:
                    command = f"CANLOADER_VIEW_CLUSTER={cluster} " + command
                feed = self.can_feed = CanFeed(self.device.client, self.device.reader_command(command, wait=25 if filtered else 3),
                                               self.template_index, interval, cluster, overview)
            return feed.snapshot(address, overview_only=view != "detail", summary=view in {"summary", "command-summary"})


class Handler(BaseHTTPRequestHandler):
    VIEWER_GET = {"/measurement-rules", "/capture/status", "/capture/archives", "/capture/download", "/environment",
                  "/storage/status", "/deployment-package"}
    VIEWER_POST = {
        "/operator/login", "/operator/logout", "/operator/password", "/viewer/start",
        "/measurement-rules", "/import-template", "/capture/start", "/capture/cancel",
        "/storage/start", "/storage/row", "/storage/stop", "/can-data/stop",
        "/export-csv", "/connect", "/disconnect", "/query", "/coupler", "/collect-window",
    }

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

    def operator_request(self):
        token = self.headers.get("X-Operator-Token", "")
        if self.path == "/operator/logout":
            self.server.operator.logout(token)
            return self.send_json(200, {"level": 1})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            password = data["password"]
            if not valid_password(password):
                raise ValueError()
            if self.path == "/operator/password":
                current = data["current"]
                if not valid_password(current):
                    raise ValueError()
        except (KeyError, TypeError, ValueError):
            return self.send_json(400, {"error": "请输入有效的密码。"})
        try:
            if self.path == "/operator/login":
                status, token = self.server.operator.login(password)
            else:
                status, token = self.server.operator.change_password(token, current, password)
        except (OSError, ValueError, KeyError, TypeError):
            return self.send_json(500, {"error": "无法读取或保存管理员密码。"})
        if status != 200:
            return self.send_json(status, {"error": {
                401: "管理员密码错误。", 403: "请先登录为管理员。", 429: "密码尝试次数过多，请稍后重试。",
            }[status]})
        return self.send_json(200, {"level": 2, "token": token})

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            return self.send_error(403)
        if self.path == "/":
            page = (ASSETS / "index.html").read_text(encoding="utf-8")
            filtered = select_driver(ASSETS, "mega")[1] in MEGA_OVERVIEW_PROJECTS
            page = page.replace("__MEGA_FILTERED__", "yes" if filtered else "no")
            address = self.server.debug_login[0] if self.server.debug_login else ""
            page = page.replace("__UPGRADE_TOKEN__", self.server.token).replace("__DEBUG_PLC_ADDRESS__", address)
            return self.send_data(200, page.encode(), "text/html; charset=utf-8")
        if not self.permitted():
            return self.send_error(403)
        admin = self.server.operator.authorized(self.headers.get("X-Operator-Token", ""))
        data_poll = re.fullmatch(r"/can-data\?(8[0-8])&([0-9a-f]{32})(?:&interval=(1|2|5|10|30))?(?:&bus=(2[1234]))?(?:&view=(overview|detail|summary|command|command-summary))?", self.path)
        status_poll = re.fullmatch(r"/status\?(\d{1,8})", self.path)
        capture_download = CAPTURE_DOWNLOAD.fullmatch(self.path)
        if not admin and self.path not in self.VIEWER_GET and not data_poll and not status_poll and not capture_download:
            return self.send_json(403, {"error": "请先登录为管理员。"})
        if self.path == "/measurement-rules":
            return self.send_json(200, load_measurement_rules())
        if data_poll:
            return self.send_json(200, self.server.can_data(int(data_poll[1]), data_poll[2], administrator=admin,
                                                           interval=int(data_poll[3] or 5), bus=data_poll[4],
                                                           view=data_poll[5] or "detail"))
        if self.path == "/capture/status":
            return self.send_json(200, self.server.capture_status())
        if self.path == "/deployment-package":
            device = self.server.device
            profile = device.profile if device else None
            project = device.project if device else "hyper"
            archive, _ = select_driver(ASSETS, project, (device.mega_stations or 3) if device else 3)
            deps = profile[1][0] if profile else None
            return self.send_json(200, environment_sizes(ASSETS, deps, archive))
        if self.path in ("/environment", "/environment?target=can"):
            try:
                target = "can" if self.path.endswith("target=can") else None
                status = self.server.environment_status(prepare_runtime=False, target=target)
                return self.send_json(200, status)
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/storage/status":
            return self.send_json(200, self.server.storage_status())
        if self.path == "/params/status":
            return self.send_json(200, self.server.params_status())
        if self.path == "/maintenance/status":
            return self.send_json(200, self.server.maintenance_status())
        if self.path == "/capture/archives":
            try:
                return self.send_json(200, {"archives": self.server.capture_archives()})
            except (RuntimeError, OSError, EOFError, paramiko.SSHException) as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/capture/download" or capture_download:
            try:
                content, name = self.server.download_capture(capture_download[1] if capture_download else None)
            except FileNotFoundError:
                return self.send_json(404, {"error": "采集文件已轮换，请刷新列表。"})
            except (RuntimeError, OSError, EOFError, paramiko.SSHException) as exc:
                return self.send_json(409, {"error": str(exc)})
            return self.send_data(200, content, "application/zip", attachment=name)
        if status_poll:
            job = self.server.job
            device = self.server.device
            result = job.snapshot(int(status_poll[1])) if job else {"state": "idle"}
            if not admin:
                result = {"state": result["state"]}
            result["accessLevel"] = 2 if admin else 1
            inquiry = self.server.discovery
            if inquiry:
                scan = inquiry.snapshot()
                result["discovery"] = {"state": scan["state"], "devices": scan["devices"],
                                       "message": next((line for line in reversed(scan["lines"])
                                                        if line.startswith("ERROR ") or ",ERROR," in line
                                                        or line.startswith("Could not finish")), "")}
                if admin:
                    result["discovery"]["deployment"] = {
                        "id": inquiry.deployment_id,
                        "phase": scan.get("environmentPhase", "upload"),
                        "transfers": scan["transfers"],
                    }
            else:
                result["discovery"] = {"state": "idle", "devices": []}
            result["connection"] = device.snapshot() if device else {"state": "disconnected"}
            result["maintenance"] = self.server.maintenance_status()
            return self.send_json(200, result)
        if self.path == "/upgrade-logs":
            return self.get_upgrade_logs()
        if self.path.startswith("/upgrade-logs/"):
            name = self.path.removeprefix("/upgrade-logs/")
            if UPGRADE_LOG.fullmatch(name) or TASK_LOG.fullmatch(name):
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
                if name in logs:
                    with files.open(logs[name][0], "rb") as source:
                        content = source.read(MAX_LOG + 1)
                else:
                    content = None
        except FileNotFoundError:
            return self.send_json(404, {"error": "The log has been rotated. Refresh the list."})
        except (OSError, EOFError, paramiko.SSHException):
            return self.send_json(502, {"error": "Could not read PLC logs. Check the connection and try again."})
        if name is None:
            return self.send_json(200, {"logs": [
                {"name": filename, "size": size, "kind": kind} for filename, (_, size, kind) in logs.items()
            ]})
        if content is None:
            return self.send_json(404, {"error": "The log has been rotated. Refresh the list."})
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
                self.server.environment_status()
                command = f"python3 -B {quote(REMOTE + '/runtime/device_job.py')} --clear-history"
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
        admin = self.server.operator.authorized(self.headers.get("X-Operator-Token", ""))
        if not admin and self.path not in self.VIEWER_POST:
            return self.send_json(403, {"error": "请先登录为管理员。"})
        if self.path in {"/operator/login", "/operator/logout", "/operator/password"}:
            return self.operator_request()
        if self.path == "/viewer/start":
            try:
                self.server.start_viewer_reader()
                return self.send_json(200, {"state": "ready"})
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/discover/refresh":
            return self.refresh_discovery()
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
                return self.send_json(202, self.server.start_capture(seconds, prepare_runtime=admin))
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
                return self.send_json(200, self.server.start_storage(int(data.get("cluster", 80)), data.get("language")))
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
        if self.path in {"/maintenance/enter", "/maintenance/exit"}:
            try:
                action = "enter" if self.path.endswith("/enter") else "exit"
                return self.send_json(202, self.server.start_maintenance(action))
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/work-state":
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 1024:
                    raise ValueError("Invalid BCMU work-state request.")
                data = json.loads(self.rfile.read(size))
                action, address = data["action"], data["address"]
                if action != "limit-status" or address is not None:
                    work_state_frame(action, address)
            except (KeyError, TypeError, ValueError):
                return self.send_json(400, {"error": "请选择有效的 BCMU 指令和目标。"})
            try:
                return self.send_json(200, self.server.send_work_state(action, address, data.get("bus")))
            except Exception as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/collect-window":
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 1024:
                    raise ValueError("Invalid collection request length.")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("Invalid collection request.")
                return self.send_json(200, self.server.collect_pms_window(data))
            except (KeyError, TypeError, ValueError, RuntimeError, OSError, EOFError, paramiko.SSHException) as exc:
                return self.send_json(409, {"error": str(exc)})
        if self.path == "/query":
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 1024:
                    raise ValueError
                data = json.loads(self.rfile.read(size))
                main, length, address = data["main"], data.get("length", 1), data.get("address", 80)
                if (any(type(value) is not int for value in (main, length, address))
                        or not 80 <= address <= 88 or not 1 <= length <= 255):
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                return self.send_json(400, {"error": "Invalid query parameters."})
            if main not in (72, 75, 96, 97, *ADSC_INDICES):
                return self.send_json(403, {"error": "This index does not support active queries."})
            try:
                return self.send_json(200, self.server.active_query(main, length, address, data.get("bus")))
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
                self.server.viewer_reader = None
            return self.send_json(200, {"state": "disconnected"})
        if self.path not in {"/connect", "/start", "/discover", "/coupler"}:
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
        if self.path == "/coupler":
            return self.change_coupler(data)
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

    def change_coupler(self, data):
        bus = str(data.get("bus") or "")
        if bus not in MEGA_COUPLERS:
            return self.send_json(400, {"error": "请选择站点 21、22、23 或 24。"})
        with self.server.lock:
            device = self.server.device
            if not device or not device.connected():
                return self.send_json(409, {"error": "Connect to the Mega Power PLC first."})
            if device.project != "mega":
                return self.send_json(409, {"error": "Coupler selection is available for Mega Power only."})
            if self.server.busy():
                return self.send_json(409, {"error": "Wait for the current operation to finish before switching couplers."})
            if bus == "24" and device.mega_stations == 3:
                return self.send_json(409, {"error": "当前 PLC 工程没有配置 BESS4（站 24）。"})
            if bus == "24" and not device.pms_mode:
                try:
                    with device.client.open_sftp() as files:
                        files.get_channel().settimeout(4)
                        with files.open("/opt/plcnext/projects/PCWE/Plc/Gds/PCWE.gds.config", "rb") as source:
                            gds = source.read()
                except (OSError, EOFError, paramiko.SSHException):
                    return self.send_json(409, {"error": "无法确认站 24 的 PLC 映射，请选择其他站点。"})
                if b"Arp.Plc.Eclr/main15.CanInputPD" not in gds:
                    return self.send_json(409, {"error": "当前 PLC 工程没有配置 BESS4（站 24）。"})
            if device.bus != bus:
                self.server.stop_capture()
                self.server.stop_param_job()
                self.server.stop_can_feed()
                device.bus = bus
                device.profile = None
                self.server.discovery = None
                self.server.viewer_reader = None
                self.server.job = None
            result = device.snapshot()
        return self.send_json(200, result)

    def refresh_discovery(self):
        with self.server.lock:
            device = self.server.device
            scan = self.server.discovery
            if (self.server.busy() or not scan or scan.snapshot()["state"] != "success"
                    or not scan.reader_command or not device or not device.connected() or device.pms_mode
                    or self.server.can_feed is not None):
                return self.send_json(200, {"state": "paused"})
            archive, _ = select_driver(ASSETS, device.project, device.mega_stations or 3)
            release = hashlib.sha256(archive.read_bytes()).hexdigest()
            command = device.reader_command(
                f"python3 -B {quote(REMOTE + '/runtime/device_job.py')} "
                f"--refresh-devices {release} --prefix {quote(device.can_prefix)}", wait=0)
            self.server.device_refreshing = True
        try:
            _, output, error = device.client.exec_command(command, timeout=12)
            result = output.read()
            details = error.read()
            code = output.channel.recv_exit_status()
            if code:
                raise RuntimeError(details.decode(errors="replace").strip() or f"PLC 查询退出码 {code}")
            readings = json.loads(result)
            with self.server.lock:
                if self.server.device is device and self.server.discovery is scan:
                    scan.refresh_devices(readings)
            return self.send_json(200, {"state": "success"})
        except Exception as exc:
            logging.warning("Device refresh skipped: %s", exc)
            return self.send_json(200, {"state": "unavailable"})
        finally:
            with self.server.lock:
                self.server.device_refreshing = False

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
        return self.send_json(202, {"state": "running", "id": job.deployment_id})

    def connect_device(self, data):
        try:
            host, port = parse_endpoint(data["address"])
            address = host if port == 22 else f"{host}:{port}"
            project = data.get("project", "hyper")
            bus = None
            if project not in ("mega", "hyper"):
                raise ValueError()
            if project == "mega":
                requested_bus = data.get("bus")
                bus = str(requested_bus) if requested_bus not in (None, "") else None
                if bus is not None and bus not in MEGA_COUPLERS:
                    raise ValueError()
            elif data.get("bus"):
                raise ValueError()
            password = data["password"]
            saved = self.server.debug_login if project == "hyper" else None
            if password == "" and saved and address == saved[0]:
                password = saved[1]
            if not password or len(password) > 256 or not password.isprintable():
                raise ValueError()
        except (AttributeError, KeyError, ValueError, TypeError):
            return self.send_json(400, {"error": "请输入有效的 PLC 地址和密码。可选 SSH 端口范围为 1–65535。"})
        with self.server.lock:
            previous = self.server.device
            if self.server.busy() or (previous and previous.state == "connecting"):
                return self.send_json(409, {"error": "A connection or upgrade is already in progress."})
            if previous:
                self.server.stop_capture()
                self.server.stop_param_job()
                self.server.stop_can_feed()
                previous.close()
            self.server.device = device = DeviceConnection(address, password, project, bus)
            self.server.discovery = None
            self.server.viewer_reader = None
            self.server.job = None
            Thread(target=device.open, daemon=True).start()
        self.send_json(202, {"state": "connecting", "address": address, "project": project, "bus": bus})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--startup-check", action="store_true", help="Verify startup without opening a browser or connecting to a PLC.")
    args = parser.parse_args()
    if getattr(sys, "frozen", False) or args.startup_check:
        logging.info("Checking application and PLC release files.")
        for name in ("index.html", "device_job.py", "mega-3152-bess.tar.gz", "mega-3152-bess-4.tar.gz", *RELEASE_FILES):
            path = ASSETS / name
            with path.open("rb") as source:
                if not source.read(1):
                    raise RuntimeError(f"Application file is empty: {path}")
        logging.info("Application and PLC release files are readable.")
        for project in ("hyper", "mega"):
            select_driver(ASSETS, project)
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
