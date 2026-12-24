"""Runs on the PLC. Input consists of one password line on the SSH channel."""

import argparse
from contextlib import contextmanager
import errno
import fcntl
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tarfile
from threading import Thread
import time


ROOT = Path("/opt/canloader")
PROJECTS = Path("/opt/plcnext/projects")
MEGA = os.uname().machine == "armv7l"
if MEGA:
    os.environ["CANLOADER_GDS_TRANSPORT"] = "http2"
    os.environ["PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION"] = "python"
FIRMWARE_VERSIONS = {"Arpversion: 24.0.9.163", "Arpversion: 26.0.5.107"}


def firmware_supported(version):
    """Accept the 24.0.8.x / 24.0.9.163 2024.0 LTS lines plus the old 26.0.5 build."""
    lines = set(version.splitlines())
    if FIRMWARE_VERSIONS & lines:
        return True
    return any(line == "Arpversion: 24.0.8" or line.startswith("Arpversion: 24.0.8.") for line in lines)
DRIVER_INSTALL_REQUIRED = 3
JOB_NAME = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{12}(?:-(upgrade|environment))?")
LEGACY_LOG = re.compile(r"upgrade-(?:\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(?:_\d+)?|latest|previous)\.log")
JOB_FILES = {"device_job.py", "dependencies.json", "output.log", "exit"}
MAX_LOG_BYTES = 2 * 1024 * 1024
JOB_LIMITS = {"upgrade": 5, "environment": 2}
STALE_JOB_SECONDS = 24 * 60 * 60
PARAM_HISTORY_LIMIT = 5
MIN_JOB_FREE_BYTES = 32 * 1024 * 1024
LOG_GAP = b"\n[Older output omitted. The end of this log is recorded when the job finishes.]\n"


class DriverInstallRequired(RuntimeError):
    pass


LIMIT_BITS = {"release-charge-limit": (2, False), "restore-charge-limit": (2, True),
              "release-discharge-limit": (1, False), "restore-discharge-limit": (1, True)}


def sample_limit_states(can, seconds):
    """Read fresh BCMU OD 108/2 reports from the selected CAN bus."""
    states = {}
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        frame = can.wait_for_frame(min(0.2, max(0, deadline - time.monotonic())))
        if frame is None or not frame.extended or frame.remote:
            continue
        can_id, data = frame.can_id, frame.data
        address = (can_id >> 16) & 255
        if (not 80 <= address <= 88 or can_id & 0x1F00FFFF != 0x0C00FF6C
                or len(data) < 4 or (len(data) - 2) % 2):
            continue
        count, start = data[0] & 7, data[1]
        if count * 2 != len(data) - 2 or not start <= 2 < start + count:
            continue
        offset = 2 + 2 * (2 - start)
        value = int.from_bytes(data[offset:offset + 2], "little")
        if value != 0xFFFF:
            states[address] = value
    return states


def limit_command(can, action, address, frame):
    before = sample_limit_states(can, 4)
    if action == "limit-status":
        return {"state": "observed", "limits": before}
    bit, enabled = LIMIT_BITS[action]
    targets = sorted(before) if address is None else [address]
    if not targets or any(target not in before for target in targets):
        return {"state": "unavailable", "limits": before, "confirmed": [], "missing": targets}
    if all(bool(before[target] & bit) == enabled for target in targets):
        return {"state": "already", "limits": before, "confirmed": targets}
    can.send(frame, timeout=3.0)
    can.drain_frames()
    after = sample_limit_states(can, 6)
    missing = [target for target in targets if target not in after]
    unmatched = [target for target in targets if target in after and bool(after[target] & bit) != enabled]
    confirmed = [target for target in targets if target not in missing and target not in unmatched]
    return {"state": "unconfirmed" if missing or unmatched else "confirmed",
            "limits": after, "confirmed": confirmed, "missing": missing, "unmatched": unmatched}


@contextmanager
def exclusive(path):
    with path.open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("An upgrade is already running on the PLC. Wait for it to finish.") from exc
        yield lock


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(256 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def unpack_runtime(archive_path, target):
    """Extract only ordinary files and directories into a new, private staging area."""
    target.mkdir(mode=0o700)
    with tarfile.open(archive_path) as archive:
        for member in archive:
            relative = Path(member.name)
            if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                raise RuntimeError("Invalid package path.")
            dest = target / relative
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                dest.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, dest.open("xb") as output:
                    shutil.copyfileobj(source, output)
                dest.chmod(member.mode & 0o755)
            else:
                raise RuntimeError("Unsupported package entry.")


def check_imports(release, dependencies):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(release / "python"), str(dependencies))))
    result = subprocess.run(
        [sys.executable, "-B", "-s", "-c", "import canloader.plc_gds, canloader.params"],
        env=env, cwd=ROOT, capture_output=True, text=True, timeout=20,
    )
    if result.returncode:
        raise RuntimeError(f"PLC Python {sys.version.split()[0]} dependency check failed: "
                           + (result.stderr or result.stdout)[-600:])


@contextmanager
def history_lock(root):
    with (root / "job-history.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def completed_jobs(jobs):
    if not jobs.is_dir() or jobs.is_symlink():
        return []
    completed = []
    for folder in jobs.iterdir():
        status = folder / "exit"
        if (JOB_NAME.fullmatch(folder.name) and not folder.is_symlink() and folder.is_dir()
                and not status.is_symlink() and status.is_file()):
            completed.append((status.stat().st_mtime_ns, folder))
    return [folder for _, folder in sorted(completed, reverse=True)]


def remove_artifact(path):
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path)


def job_kind(folder):
    kind = JOB_NAME.fullmatch(folder.name)[1]
    if kind:
        return kind
    log = folder / "output.log"
    if log.is_file() and not log.is_symlink():
        with log.open("rb") as source:
            start = source.read(4096)
        if b"ENV_STAGE " in start or b"Discovered: net=" in start:
            return "environment"
    return "upgrade"


def prune_abandoned_jobs(jobs, current):
    cutoff = time.time() - STALE_JOB_SECONDS
    with history_lock(jobs):
        for folder in jobs.iterdir():
            if (folder != current and JOB_NAME.fullmatch(folder.name) and not folder.is_symlink()
                    and folder.is_dir() and not (folder / "exit").exists()
                    and folder.stat().st_mtime < cutoff):
                shutil.rmtree(folder)


def prune_parameter_jobs(root, current):
    cutoff = time.time() - STALE_JOB_SECONDS
    completed = []
    for folder in root.iterdir():
        if (folder == current or not re.fullmatch(r"[0-9a-f]{16,32}", folder.name)
                or folder.is_symlink() or not folder.is_dir()):
            continue
        result = folder / "result.json"
        if not result.is_symlink() and result.is_file():
            completed.append((result.stat().st_mtime_ns, folder))
        elif folder.stat().st_mtime < cutoff:
            shutil.rmtree(folder)
    for _, folder in sorted(completed, reverse=True)[PARAM_HISTORY_LIMIT - 1:]:
        shutil.rmtree(folder)


def finish_job(job, code):
    with history_lock(job.parent):
        for path in job.iterdir():
            if path.name not in JOB_FILES:
                remove_artifact(path)
        result = job / "exit.tmp"
        result.write_text(str(code), encoding="ascii")
        result.replace(job / "exit")
        remaining = JOB_LIMITS.copy()
        for folder in completed_jobs(job.parent):
            kind = job_kind(folder)
            if remaining[kind] == 0:
                shutil.rmtree(folder)
                continue
            remaining[kind] -= 1
            for path in folder.iterdir():
                if path.name not in JOB_FILES:
                    remove_artifact(path)
            log = folder / "output.log"
            if not log.is_symlink() and log.is_file() and log.stat().st_size > MAX_LOG_BYTES:
                limited = folder / "output.tmp"
                with log.open("rb") as source, limited.open("wb") as output:
                    copy_job_log(source, output)
                limited.replace(log)


def clear_history():
    with exclusive(ROOT / "web-upgrade.lock"), exclusive(ROOT / "upgrade.lock"):
        jobs = ROOT / "jobs"
        if jobs.is_dir() and not jobs.is_symlink():
            with history_lock(jobs):
                for folder in completed_jobs(jobs):
                    shutil.rmtree(folder)
        for path in ROOT.iterdir():
            if LEGACY_LOG.fullmatch(path.name) and not path.is_symlink() and path.is_file():
                path.unlink()


def copy_job_log(source, output, limit=MAX_LOG_BYTES):
    tail_limit = limit // 8
    remaining = limit - tail_limit - len(LOG_GAP)
    tail = b""
    clipped = False
    while chunk := source.read(64 * 1024):
        if remaining:
            output.write(chunk[:remaining])
            used = min(remaining, len(chunk))
            remaining -= used
            chunk = chunk[used:]
        if chunk:
            tail += chunk
            if len(tail) > tail_limit:
                if not clipped:
                    output.write(LOG_GAP)
                    clipped = True
                tail = tail[-tail_limit:]
    if clipped and b"\n" in tail:
        tail = tail.partition(b"\n")[2]
    output.write(tail)


@contextmanager
def capture_job_log(path):
    sys.stdout.flush()
    sys.stderr.flush()
    read_fd, write_fd = os.pipe()
    with path.open("wb", buffering=0) as output, os.fdopen(read_fd, "rb", buffering=0) as source:
        writer = Thread(target=copy_job_log, args=(source, output))
        stdout, stderr = os.dup(1), os.dup(2)
        writer.start()
        try:
            os.dup2(write_fd, 1)
            os.dup2(write_fd, 2)
            os.close(write_fd)
            yield
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os.dup2(stdout, 1)
            os.dup2(stderr, 2)
            os.close(stdout)
            os.close(stderr)
            writer.join()


def publish_runtime(job):
    runtime = ROOT / "runtime"
    runtime.mkdir(exist_ok=True)
    for name in ("device_job.py", "dependencies.json"):
        pending = runtime / f".{name}.{job.name}"
        shutil.copyfile(job / name, pending)
        pending.replace(runtime / name)


def dependency_manifest(job):
    manifest = job / "dependencies.json"
    expected = json.loads(manifest.read_text(encoding="ascii"))
    if not isinstance(expected, dict) or not expected or any(
        Path(name).is_absolute() or ".." in Path(name).parts for name in expected
    ):
        raise RuntimeError("Invalid upgrade dependency manifest.")
    abi = f"cpython-{sys.version_info.major}{sys.version_info.minor}"
    runtime_module = "mega_power.py" if MEGA else f"grpc/_cython/cygrpc.{abi}-x86_64-linux-gnu.so"
    if sys.implementation.name != "cpython" or sys.abiflags or runtime_module not in expected:
        raise RuntimeError(f"PLC Python ABI mismatch ({abi}). Reconnect and check the environment.")
    return ROOT / "dependencies" / fingerprint(manifest), expected


def verify_dependencies(folder, expected):
    return bool(expected) and folder.is_dir() and all(
        (folder / name).is_file() and fingerprint(folder / name) == digest
        for name, digest in expected.items()
    )


def find_dependencies(job):
    cache, expected = dependency_manifest(job)
    return cache if verify_dependencies(cache, expected) else None


def matches_driver(installed, packaged):
    expected = {path.relative_to(packaged) for path in packaged.rglob("*") if path.is_file()}
    active = {path.relative_to(installed) for path in installed.rglob("*") if path.is_file()}
    return bool(expected) and active == expected and all(
        not (installed / path).is_symlink() and fingerprint(installed / path) == fingerprint(packaged / path)
        for path in expected
    )


def run_loader(release, dependencies, firmware=None, *, net=None, discover=False,
               prefix="Arp.Plc.Eclr/main12."):
    command = [sys.executable, "-B", "-u", "-m", "canloader", "--console-log", "--storage-dir", str(ROOT),
               "--deps", str(dependencies), "--prefix", prefix]
    command.extend(["--firmware", str(firmware)] if firmware else ["--discover" if discover else "--check"])
    if net is not None:
        command.extend(["--net", str(net)])
    env = dict(os.environ, PYTHONPATH=str(release / "python"), PYTHONIOENCODING="utf-8",
               CANLOADER_PLC_PREFIX=prefix)
    if firmware is None:
        return subprocess.run(command, env=env, cwd=ROOT, check=False).returncode

    cancel = firmware.parent / "cancel"
    if cancel_before_flashing(cancel):
        return 130
    with subprocess.Popen(command, env=env, cwd=ROOT) as loader:
        while (result := loader.poll()) is None:
            if cancel.exists():
                print("Cancellation requested. Waiting for Canloader to stop safely.")
                loader.send_signal(signal.SIGINT)
                result = loader.wait()
                break
            time.sleep(0.2)
        return 130 if result == -signal.SIGINT else result


def cancel_before_flashing(cancel):
    if cancel.exists():
        print("Cancelled before flashing began.")
        return True
    return False


def wait_for_can(release, dependencies, prefix="Arp.Plc.Eclr/main12."):
    until = time.monotonic() + 75
    while time.monotonic() < until:
        if Path("/run/plcnext/grpc.sock").is_socket() and run_loader(
                release, dependencies, prefix=prefix) == 0:
            return
        time.sleep(2)
    raise RuntimeError("The CAN interface is not ready.")


def project_signature(entry, files):
    return hashlib.sha256(json.dumps([entry or "", files], sort_keys=True).encode()).hexdigest()


def active_project_signature(current, installed):
    if installed.is_symlink() or (installed.exists() and not installed.is_dir()):
        raise RuntimeError("Unsupported PCWE project directory.")
    files = {}
    for path in installed.rglob("*"):
        if path.is_symlink() or len(files) >= 64:
            raise RuntimeError("Unsupported PCWE project contents.")
        if path.is_file():
            if path.stat().st_size > 16777216:
                raise RuntimeError("PCWE project file is too large.")
            files[path.relative_to(installed).as_posix()] = fingerprint(path)
    return project_signature(os.readlink(current) if current.is_symlink() else "", files)


def provision_driver(release, dependencies, password, job_id, *, install=True, check_running=True,
                     project="hyper", expected=None, prefix="Arp.Plc.Eclr/main12."):
    packaged = release / "PCWE"
    installed = PROJECTS / "PCWE"
    current = PROJECTS / "current"
    if current.exists() and not current.is_symlink():
        raise RuntimeError("The PLC uses a different project entry point. Ask an engineer to verify the CAN interface.")
    previous = os.readlink(current) if current.is_symlink() else None
    if previous not in {None, "Default", "PCWE"} or installed.is_symlink():
        raise RuntimeError("Another PLC project is installed. Ask an engineer to verify the CAN interface.")

    fourth = Path("Io/Arp.Io.PnC/device-aruid-4.tic")
    gds = Path("Plc/Gds/PCWE.gds.config")
    has_fourth = (installed / fourth).is_file() or (
        (installed / gds).is_file()
        and b"Arp.Plc.Eclr/main15.CanInputPD" in (installed / gds).read_bytes()
    )
    package_has_fourth = (packaged / fourth).is_file()
    if project == "mega" and has_fourth and not package_has_fourth:
        raise RuntimeError("现场已配置 BESS4。请使用四站 PLC 工程包。")
    if project == "mega" and package_has_fourth and not has_fourth and installed.is_dir():
        raise RuntimeError("当前工程没有 BESS4，拒绝自动更换为四站工程。")
    if expected is not None and active_project_signature(current, installed) != expected:
        raise RuntimeError("The active PLC project changed. Recheck the environment before deploying.")
    def verify():
        wait_for_can(release, dependencies, prefix=prefix)
    if previous == "PCWE" and matches_driver(installed, packaged):
        print("Verified that the active CAN driver matches the uploaded package.")
        if check_running:
            verify()
        return
    if expected is None and installed.exists() and (not installed.is_dir() or any(installed.iterdir())):
        raise RuntimeError("A different PCWE project is already installed. An engineer must integrate the CAN interface first.")
    if not install:
        raise DriverInstallRequired("Install the CAN driver before querying devices.")

    def service(action):
        use_sysv = project == "mega" or not Path("/bin/systemctl").exists()
        command = ["/etc/init.d/plcnext", action] if use_sysv else ["/bin/systemctl", action, "plcnext"]
        result = subprocess.run(["sudo", "-S", "-p", "", *command],
                                input=password + "\n", text=True, timeout=110)
        if project == "mega" and action == "stop":
            # The SysV script on Runtime 22.0 can return 1 after stopping successfully.
            for _ in range(25):
                running = False
                for process in Path("/proc").iterdir():
                    if not process.name.isdecimal():
                        continue
                    try:
                        executable = (process / "cmdline").read_bytes().split(b"\0", 1)[0]
                    except (FileNotFoundError, ProcessLookupError, PermissionError):
                        continue
                    if executable.rsplit(b"/", 1)[-1] == b"Arp.System.Application":
                        running = True
                        break
                if not running:
                    return
                time.sleep(0.2)
            raise RuntimeError("PLC Runtime is still running after stop. The active project was not switched.")
        result.check_returncode()

    backup = PROJECTS / f".canloader-backup-{job_id}"
    staging = PROJECTS / f".canloader-stage-{job_id}"
    shutil.copytree(packaged, staging)
    switched = False
    replacing_from_copy = False
    try:
        print("Installing the CAN driver. PLC Runtime will restart.")
        service("stop")
    except Exception:
        shutil.rmtree(staging)
        raise
    try:
        if installed.exists():
            try:
                installed.rename(backup)
            except OSError as exc:
                if exc.errno != errno.EXDEV or expected is None:
                    raise
                # OverlayFS cannot rename a directory inherited from its lower layer.
                shutil.copytree(installed, backup)
                if active_project_signature(current, backup) != expected:
                    raise RuntimeError("The PLC project backup could not be verified.")
                replacing_from_copy = True
                shutil.rmtree(installed)
        staging.rename(installed)
        switched = True
        if previous != "PCWE":
            staging.symlink_to("PCWE")
            staging.replace(current)
        service("start")
        verify()
        if backup.exists():
            print(f"Previous PLC project saved at {backup}")
    except Exception:
        print("Could not deploy the CAN driver. Restoring the original PLC project.")
        # Stop and start are retried manually if systemd reports that access is denied.
        try:
            service("stop")
        finally:
            if switched:
                installed.rename(PROJECTS / f".canloader-failed-{job_id}")
            elif staging.is_dir():
                shutil.rmtree(staging)
            if replacing_from_copy and installed.exists():
                shutil.rmtree(installed)
            if backup.exists() and not installed.exists():
                backup.rename(installed)
            if previous != "PCWE" and current.is_symlink() and os.readlink(current) == "PCWE":
                if previous is None:
                    current.unlink()
                else:
                    current.unlink()
                    current.symlink_to(previous)
            service("start")
        raise


def upgrade(job, password, *, net=None, discover=False, install=False, prepare=False,
            release_digest=None, expected=None, prefix="Arp.Plc.Eclr/main12."):
    version = Path("/etc/plcnext/arpversion").read_text()
    if MEGA:
        if "Arpversion: 22.0." not in version or "Yocto_AXCF2152-" not in version:
            raise RuntimeError("The CAN driver requires AXC F 2152 Runtime 22.0.")
    elif (not firmware_supported(version)
            or os.uname().machine != "x86_64"
            or "Yocto_AXCF3152-" not in version):
        raise RuntimeError(
            "The CAN driver requires an AXC F 3152 running PLCnext Runtime 24.0.8.x, 24.0.9.163 or 26.0.5.107."
        )
    if not discover:
        packed_image, = (path for path in job.iterdir() if path.name.lower().endswith(".hex.gz"))
        image = packed_image.with_suffix("")
    payload = job / "release.tar.gz"
    if release_digest:
        release = ROOT / "releases" / release_digest
        if not (release / "PCWE").is_dir():
            raise RuntimeError("The deployed CAN runtime is missing. Run the environment check again.")
    else:
        release = ROOT / "releases" / fingerprint(payload)
    with exclusive(ROOT / "web-upgrade.lock"):
        with exclusive(ROOT / "upgrade.lock"):
            prune_abandoned_jobs(job.parent, job)
            if shutil.disk_usage(ROOT).free < MIN_JOB_FREE_BYTES:
                raise RuntimeError("PLC 剩余空间不足 32 MiB，已停止作业。")
            if cancel_before_flashing(job / "cancel"):
                return 130
            if discover:
                print("ENV_STAGE dependencies")
            dependencies = find_dependencies(job)
            if dependencies is None and (job / "dependencies.tar.gz").is_file():
                print("Extracting and verifying Python dependencies.")
                cache, manifest = dependency_manifest(job)
                temporary_deps = job / "deps"
                unpack_runtime(job / "dependencies.tar.gz", temporary_deps)
                if not verify_dependencies(temporary_deps, manifest):
                    raise RuntimeError("Python dependency verification failed.")
                cache.parent.mkdir(exist_ok=True)
                if cache.exists():
                    cache.rename(job / "invalid-deps")
                temporary_deps.rename(cache)
                dependencies = cache
            elif dependencies is not None:
                print("Reused the Python dependencies already on the PLC.")
            else:
                raise RuntimeError("The deployed Python dependencies are missing. Run the environment check again.")
            (job / "dependencies.tar.gz").unlink(missing_ok=True)
            if discover:
                print("ENV_STAGE runtime")
            if not release_digest and not release.is_dir():
                release.parent.mkdir(exist_ok=True)
                temporary = job / "release"
                unpack_runtime(payload, temporary)
                check_imports(temporary, dependencies)
                temporary.rename(release)
            else:
                check_imports(release, dependencies)
            payload.unlink(missing_ok=True)
            if cancel_before_flashing(job / "cancel"):
                return 130
            if prepare:
                publish_runtime(job)
                print("ENV_STAGE prepared")
                return 0
            if discover:
                print("ENV_STAGE driver")
            provision_driver(release, dependencies, password, job.name,
                             install=not discover or install, check_running=not discover or expected is not None,
                             expected=expected, project="mega" if MEGA else "hyper", prefix=prefix)
            if discover:
                print("ENV_STAGE discovery")
                publish_runtime(job)
                return 0 if expected is not None else run_loader(
                    release, dependencies, discover=True, prefix=prefix)
        if cancel_before_flashing(job / "cancel"):
            return 130
        with gzip.open(packed_image, "rb") as source, image.open("xb") as output:
            shutil.copyfileobj(source, output)
        print(f"Starting firmware upgrade: {image.name}")
        return run_loader(release, dependencies, image, net=net, prefix=prefix)


def start_worker(job, arguments, *, detached=False):
    password = sys.stdin.readline().encode("utf-8")
    fifo = job / "credential"
    os.mkfifo(fifo, 0o600)
    unit = "canloader-" + job.name
    process = None
    use_systemd = not detached and bool(shutil.which("systemd-run")) and bool(shutil.which("systemctl"))
    try:
        command = [sys.executable, "-B", "-u", str(Path(sys.argv[0]).resolve()), "--worker", *arguments]
        if not use_systemd:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
        else:
            subprocess.run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={unit}",
                            "--property=Type=exec", *command], check=True, timeout=8)
        deadline = time.monotonic() + 5
        while True:
            try:
                writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError as exc:
                if exc.errno != errno.ENXIO or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        with os.fdopen(writer, "wb") as output:
            output.write(password)
    except Exception:
        if process is not None:
            if process.poll() is None:
                process.terminate()
        elif use_systemd:
            subprocess.run(["systemctl", "--user", "stop", unit], check=False, timeout=5)
        fifo.unlink(missing_ok=True)
        raise
    print(f"PLC_JOB_STARTED {unit}")


def run_worker(job, args):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    code = 1
    try:
        with capture_job_log(job / "output.log"):
            try:
                fifo = job / "credential"
                with fifo.open(encoding="utf-8") as source:
                    password = source.readline().rstrip("\n")
                fifo.unlink()
                code = upgrade(job, password, net=args.net, discover=args.discover, install=args.install,
                               prepare=args.prepare,
                               release_digest=args.release, expected=args.expected_project,
                               prefix=args.prefix)
            except DriverInstallRequired as exc:
                print(f"ERROR {exc}")
                code = DRIVER_INSTALL_REQUIRED
            except Exception as exc:
                print(f"ERROR {exc}")
    finally:
        finish_job(job, code)


def main():
    job = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--expected-project")
    parser.add_argument("--probe-deps", action="store_true")
    parser.add_argument("--clear-history", action="store_true")
    parser.add_argument("--request-cancel", action="store_true")
    parser.add_argument("--discover", action="store_true")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--net", type=int, choices=(0, 1))
    parser.add_argument("--read-can")
    parser.add_argument("--refresh-devices")
    parser.add_argument("--capture", type=float)
    parser.add_argument("--query", help="main,start,length,address")
    parser.add_argument("--release")
    parser.add_argument("--params")
    parser.add_argument("--work-state")
    parser.add_argument("--destination", type=int)
    parser.add_argument("--prefix", default=os.environ.get("CANLOADER_PLC_PREFIX", "Arp.Plc.Eclr/main12."))
    args = parser.parse_args()
    if args.expected_project is not None and not re.fullmatch(r"[0-9a-f]{64}", args.expected_project):
        parser.error("invalid deployment checksum")
    if args.install and not args.discover:
        parser.error("--install requires --discover")
    if args.prepare and not args.discover:
        parser.error("--prepare requires --discover")
    if args.discover and args.net is not None:
        parser.error("--discover queries both networks")
    if (args.worker or args.request_cancel
            or not (args.probe_deps or args.clear_history or args.prepare or args.capture is not None
                    or args.query or args.work_state or args.params or args.read_can or args.refresh_devices)):
        if job.parent != ROOT / "jobs" or not JOB_NAME.fullmatch(job.name):
            parser.error("expected a Canloader job directory")
    if args.worker:
        run_worker(job, args)
    elif args.request_cancel:
        with history_lock(job.parent):
            if not (job / "exit").exists():
                (job / "cancel").touch()
    elif args.clear_history:
        try:
            clear_history()
        except RuntimeError as exc:
            print(exc, file=sys.stderr)
            return 75
    elif args.probe_deps:
        print("CANLOADER_DEPS_PRESENT" if find_dependencies(job) else "CANLOADER_DEPS_NEEDED")
    elif args.capture is not None:
        if not 0 < args.capture <= 60:
            parser.error("capture duration must be between 1 and 60 seconds")
        releases = [path for path in (ROOT / "releases").glob("*")
                    if (path / "python/canloader/capture.py").is_file()]
        if not releases:
            parser.error("CAN runtime is not deployed")
        release = max(releases, key=lambda path: path.stat().st_mtime)
        dependencies = find_dependencies(job)
        if dependencies is None:
            parser.error("CAN dependencies are not deployed")
        command = [sys.executable, "-B", "-u", "-m", "canloader.capture",
                   "--seconds", str(args.capture)]
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (release / "python", dependencies))),
                   PYTHONIOENCODING="utf-8", CANLOADER_PLC_PREFIX=args.prefix)
        os.execve(sys.executable, command, env)
    elif args.query:
        try:
            main, start, length, address = map(int, args.query.split(","))
        except ValueError:
            parser.error("--query must be main,start,length,address")
        if not (0 <= main <= 255 and 0 <= start <= 255 and 1 <= length <= 255 and 80 <= address <= 88):
            parser.error("invalid active query range")
        if args.release:
            if not re.fullmatch(r"[0-9a-f]{64}", args.release):
                parser.error("invalid CAN runtime identifier")
            release = ROOT / "releases" / args.release
        else:
            releases = (path for path in (ROOT / "releases").glob("*")
                        if (path / "python/canloader/telemetry.py").is_file())
            release = max(releases, key=lambda path: path.stat().st_mtime, default=None)
        if release is None or not (release / "python/canloader/telemetry.py").is_file():
            parser.error("CAN runtime is not deployed")
        dependencies = find_dependencies(job)
        if dependencies is None:
            parser.error("CAN dependencies are not deployed")
        sys.path[:0] = [str(release / "python"), str(dependencies)]
        from canloader.plc_gds import PlcGdsCan
        from canloader.telemetry import (ADSC_INDICES, collect_adsc_reply,
                                         query_frame, read_configured_cell_layout)
        layout = ""
        with exclusive(ROOT / "web-upgrade.lock"), exclusive(ROOT / "upgrade.lock"):
            can = PlcGdsCan(logging.getLogger("active-query"), prefix=args.prefix)
            try:
                if main not in ADSC_INDICES and (release / "python/canloader/selected_history").is_file():
                    can.start(receive=False)
                else:
                    can.start()
                if main in ADSC_INDICES:
                    per_bmu, total = read_configured_cell_layout(can, address)
                    length = total
                    layout = f" {per_bmu} {total}"
                    snapshot = collect_adsc_reply(can, address, total)
                    print("QUERY_SNAPSHOT " + json.dumps(snapshot, separators=(",", ":")), flush=True)
                else:
                    can.send(query_frame(main, start, length, address), timeout=3)
                    time.sleep(0.3)
            finally:
                can.close()
        print(f"QUERY_SENT {length}{layout}", flush=True)
    elif args.work_state:
        if (not args.release or not re.fullmatch(r"[0-9a-f]{64}", args.release)
                or args.destination is None):
            parser.error("invalid CAN runtime identifier or destination")
        release = ROOT / "releases" / args.release / "python"
        dependencies = find_dependencies(job)
        if dependencies is None or not (release / "canloader/work_state.py").is_file():
            parser.error("CAN runtime is not deployed")
        sys.path[:0] = [str(release), str(dependencies)]
        from canloader.plc_gds import PlcGdsCan
        from canloader.work_state import BROADCAST, work_state_frame

        address = None if args.destination == BROADCAST else args.destination
        inspect_limits = args.work_state == "limit-status" or args.work_state in LIMIT_BITS
        frame = None if args.work_state == "limit-status" else work_state_frame(args.work_state, address)
        with exclusive(ROOT / "web-upgrade.lock"), exclusive(ROOT / "upgrade.lock"):
            can = PlcGdsCan(logging.getLogger("bcmu-work-state"), prefix=args.prefix)
            try:
                if inspect_limits:
                    can.start()
                    can.drain_frames()
                    result = limit_command(can, args.work_state, address, frame)
                else:
                    if (release / "canloader/selected_history").is_file():
                        can.start(receive=False)
                    else:
                        can.start()
                    can.send(frame, timeout=3.0)
            finally:
                can.close()
        print(json.dumps(result) if inspect_limits else "WORK_STATE_SENT", flush=True)
    elif args.params:
        job_id = args.params
        if not re.fullmatch(r"[0-9a-f]{16,32}", job_id):
            parser.error("invalid parameter job id")
        if args.release:
            if not re.fullmatch(r"[0-9a-f]{64}", args.release):
                parser.error("invalid CAN runtime identifier")
            release = ROOT / "releases" / args.release
        else:
            releases = (path for path in (ROOT / "releases").glob("*")
                        if (path / "python/canloader/params.py").is_file())
            release = max(releases, key=lambda path: path.stat().st_mtime, default=None)
        if release is None or not (release / "python/canloader/params.py").is_file():
            parser.error("CAN runtime is not deployed")
        dependencies = find_dependencies(job)
        if dependencies is None:
            parser.error("CAN dependencies are not deployed")
        folder = ROOT / "params" / job_id
        command = [sys.executable, "-B", "-u", "-m", "canloader.params",
                   "--job", str(folder / "job.json"), "--result", str(folder / "result.json"),
                   "--prefix", args.prefix]
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (release / "python", dependencies))),
                   PYTHONIOENCODING="utf-8", CANLOADER_PLC_PREFIX=args.prefix)
        with exclusive(ROOT / "web-upgrade.lock") as web_lock, exclusive(ROOT / "upgrade.lock") as upgrade_lock:
            prune_parameter_jobs(folder.parent, folder)
            if shutil.disk_usage(ROOT).free < MIN_JOB_FREE_BYTES:
                raise RuntimeError("PLC 剩余空间不足 32 MiB，已停止参数作业。")
            os.set_inheritable(web_lock.fileno(), True)
            os.set_inheritable(upgrade_lock.fileno(), True)
            os.execve(sys.executable, command, env)
    elif args.refresh_devices:
        if not re.fullmatch(r"[0-9a-f]{64}", args.refresh_devices):
            parser.error("invalid CAN runtime identifier")
        dependencies = find_dependencies(job)
        release = ROOT / "releases" / args.refresh_devices / "python"
        if dependencies is None or not (release / "canloader/loader.py").is_file():
            parser.error("CAN runtime files are missing. Query devices again.")
        sys.path[:0] = [str(release), str(dependencies)]
        from canloader.loader import discover_devices
        from canloader.plc_gds import PlcGdsCan
        with exclusive(ROOT / "web-upgrade.lock"), exclusive(ROOT / "upgrade.lock"):
            can = PlcGdsCan(logging.getLogger("device-refresh"), prefix=args.prefix)
            try:
                can.start()
                can.begin_upgrade_filter()
                devices = discover_devices(can, 3, rounds=1)
                print(json.dumps([dict(net=d.net, address=d.ecu, boot=d.boot_version_text,
                                       app=d.app_version_text, runModel=d.run_model, runState=d.run_state,
                                       phase="Discovered") for d in devices if d.net in (0, 1)]), flush=True)
            finally:
                try:
                    can.end_param_filter()
                finally:
                    can.close()
    elif args.read_can:
        if len(args.read_can) != 64 or any(c not in "0123456789abcdef" for c in args.read_can):
            parser.error("invalid CAN runtime identifier")
        dependencies = find_dependencies(job)
        release = ROOT / "releases" / args.read_can / "python"
        if dependencies is None or not (release / "canloader/telemetry.py").is_file():
            parser.error("CAN runtime files are missing. Query devices again.")
        command = [sys.executable, "-B", "-u", "-m", "canloader.telemetry"]
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (release, dependencies))),
                   CANLOADER_PLC_PREFIX=args.prefix)
        os.execve(sys.executable, command, env)
    else:
        start_worker(job, sys.argv[1:], detached=MEGA)


if __name__ == "__main__":
    raise SystemExit(main())
