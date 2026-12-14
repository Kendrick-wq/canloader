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
import time


ROOT = Path("/opt/canloader")
PROJECTS = Path("/opt/plcnext/projects")
FIRMWARE_VERSION = "Arpversion: 26.0.5.107"
DRIVER_INSTALL_REQUIRED = 3


class DriverInstallRequired(RuntimeError):
    pass


@contextmanager
def exclusive(path):
    with path.open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("An upgrade is already running on the PLC. Wait for it to finish.") from exc
        yield lock


def fingerprint(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def dependency_manifest(job):
    manifest = job / "dependencies.json"
    expected = json.loads(manifest.read_text(encoding="ascii"))
    if not isinstance(expected, dict) or not expected or any(
        Path(name).is_absolute() or ".." in Path(name).parts for name in expected
    ):
        raise RuntimeError("Invalid upgrade dependency manifest.")
    return ROOT / "dependencies" / fingerprint(manifest), expected


def verify_dependencies(folder, expected):
    return bool(expected) and folder.is_dir() and all(
        (folder / name).is_file() and fingerprint(folder / name) == digest
        for name, digest in expected.items()
    )


def find_dependencies(job):
    cache, expected = dependency_manifest(job)
    choices = (cache, Path("/opt/plcnext/canlog/deps"), *(ROOT / "releases").glob("*/deps"))
    return next((path for path in choices if verify_dependencies(path, expected)), None)


def matches_driver(installed, packaged):
    expected = {path.relative_to(packaged) for path in packaged.rglob("*") if path.is_file()}
    active = {path.relative_to(installed) for path in installed.rglob("*") if path.is_file()}
    return bool(expected) and active == expected and all(
        not (installed / path).is_symlink() and fingerprint(installed / path) == fingerprint(packaged / path)
        for path in expected
    )


def run_loader(release, dependencies, firmware=None, *, net=None, discover=False):
    command = [sys.executable, "-B", "-u", "-m", "canloader", "--storage-dir", str(ROOT),
               "--deps", str(dependencies)]
    command.extend(["--firmware", str(firmware)] if firmware else ["--discover" if discover else "--check"])
    if net is not None:
        command.extend(["--net", str(net)])
    env = dict(os.environ, PYTHONPATH=str(release / "python"), PYTHONIOENCODING="utf-8")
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


def wait_for_can(release, dependencies):
    until = time.monotonic() + 75
    while time.monotonic() < until:
        if Path("/run/plcnext/grpc.sock").is_socket() and run_loader(release, dependencies) == 0:
            return
        time.sleep(2)
    raise RuntimeError("The CAN interface is not ready.")


def provision_driver(release, dependencies, password, job_id, *, install=True, check_running=True):
    packaged = release / "PCWE"
    installed = PROJECTS / "PCWE"
    current = PROJECTS / "current"
    if current.exists() and not current.is_symlink():
        raise RuntimeError("The PLC uses a different project entry point. Ask an engineer to verify the CAN interface.")
    previous = os.readlink(current) if current.is_symlink() else None
    if previous not in {None, "Default", "PCWE"} or installed.is_symlink():
        raise RuntimeError("Another PLC project is installed. Ask an engineer to verify the CAN interface.")

    if previous == "PCWE" and matches_driver(installed, packaged):
        print("Verified that the active CAN driver matches the uploaded package.")
        if check_running:
            wait_for_can(release, dependencies)
        return
    if installed.exists() and (not installed.is_dir() or any(installed.iterdir())):
        raise RuntimeError("A different PCWE project is already installed. An engineer must integrate the CAN interface first.")
    if not install:
        raise DriverInstallRequired("Install the CAN driver before querying devices.")

    def service(action):
        subprocess.run(["sudo", "-S", "-p", "", "/bin/systemctl", action, "plcnext"],
                       input=password + "\n", text=True, check=True, timeout=110)

    backup = PROJECTS / f".canloader-backup-{job_id}"
    staging = PROJECTS / f".canloader-stage-{job_id}"
    shutil.copytree(packaged, staging)
    switched = False
    print("Installing the CAN driver. PLC Runtime will restart.")
    try:
        service("stop")
        if installed.exists():
            installed.rename(backup)
        staging.rename(installed)
        switched = True
        if previous != "PCWE":
            staging.symlink_to("PCWE")
            staging.replace(current)
        service("start")
        wait_for_can(release, dependencies)
    except Exception:
        print("Could not deploy the CAN driver. Restoring the original PLC project.")
        # Stop and start are retried manually if systemd reports that access is denied.
        try:
            service("stop")
        finally:
            if switched:
                installed.rename(PROJECTS / f".canloader-failed-{job_id}")
            if backup.exists():
                backup.rename(installed)
            if previous != "PCWE" and current.is_symlink() and os.readlink(current) == "PCWE":
                if previous is None:
                    current.unlink()
                else:
                    current.unlink()
                    current.symlink_to(previous)
            service("start")
        raise


def upgrade(job, password, *, net=None, discover=False, install=False, release_digest=None):
    version = Path("/etc/plcnext/arpversion").read_text()
    if (FIRMWARE_VERSION not in version.splitlines()
            or os.uname().machine != "x86_64" or sys.version_info[:2] != (3, 12)
            or "Yocto_AXCF3152-" not in version):
        raise RuntimeError("The CAN driver requires an AXC F 3152 running PLCnext Runtime 26.0.5.107.")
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
            if cancel_before_flashing(job / "cancel"):
                return 130
            dependencies = find_dependencies(job)
            if dependencies is None and (job / "dependencies.tar.gz").is_file():
                print("Extracting and verifying Python dependencies.")
                cache, expected = dependency_manifest(job)
                temporary_deps = job / "deps"
                with tarfile.open(job / "dependencies.tar.gz") as archive:
                    archive.extractall(temporary_deps, filter="data")
                if not verify_dependencies(temporary_deps, expected):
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
            if not release_digest and not release.is_dir():
                release.parent.mkdir(exist_ok=True)
                temporary = job / "release"
                temporary.mkdir()
                with tarfile.open(payload) as archive:
                    archive.extractall(temporary, filter="data")
                temporary.rename(release)
            payload.unlink(missing_ok=True)
            if cancel_before_flashing(job / "cancel"):
                return 130
            provision_driver(release, dependencies, password, job.name,
                             install=not discover or install, check_running=not discover)
            if discover:
                return run_loader(release, dependencies, discover=True)
        if cancel_before_flashing(job / "cancel"):
            return 130
        with gzip.open(packed_image, "rb") as source, image.open("xb") as output:
            shutil.copyfileobj(source, output)
        print(f"Starting firmware upgrade: {image.name}")
        return run_loader(release, dependencies, image, net=net)


def start_worker(job, arguments):
    password = sys.stdin.readline().encode("utf-8")
    fifo = job / "credential"
    os.mkfifo(fifo, 0o600)
    unit = "canloader-" + job.name
    try:
        subprocess.run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={unit}",
                        "--property=Type=exec", sys.executable, "-B", "-u",
                        str(Path(sys.argv[0]).resolve()), "--worker", *arguments], check=True, timeout=8)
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
        subprocess.run(["systemctl", "--user", "stop", unit], check=False, timeout=5)
        fifo.unlink(missing_ok=True)
        raise
    print(f"PLC_JOB_STARTED {unit}")


def run_worker(job, args):
    with (job / "output.log").open("ab", buffering=0) as output:
        os.dup2(output.fileno(), 1)
        os.dup2(output.fileno(), 2)
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    code = 1
    try:
        fifo = job / "credential"
        with fifo.open(encoding="utf-8") as source:
            password = source.readline().rstrip("\n")
        fifo.unlink()
        code = upgrade(job, password, net=args.net, discover=args.discover, install=args.install,
                       release_digest=args.release)
    except DriverInstallRequired as exc:
        print(f"ERROR {exc}")
        code = DRIVER_INSTALL_REQUIRED
    except Exception as exc:
        print(f"ERROR {exc}")
    finally:
        result = job / "exit.tmp"
        result.write_text(str(code), encoding="ascii")
        result.replace(job / "exit")
        for path in job.iterdir():
            if path.name.lower().endswith((".hex", ".hex.gz")) or path.name in {"release.tar.gz", "dependencies.tar.gz"}:
                path.unlink()


def main():
    job = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--probe-deps", action="store_true")
    parser.add_argument("--discover", action="store_true")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--net", type=int, choices=(0, 1))
    parser.add_argument("--read-can")
    parser.add_argument("--capture", type=float)
    parser.add_argument("--query", help="main,start,length,address")
    parser.add_argument("--release")
    parser.add_argument("--params")
    parser.add_argument("--work-state")
    parser.add_argument("--destination", type=int)
    args = parser.parse_args()
    if args.install and not args.discover:
        parser.error("--install requires --discover")
    if args.discover and args.net is not None:
        parser.error("--discover queries both networks")
    if args.worker:
        run_worker(job, args)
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
            dependencies = next((path for path in (ROOT / "dependencies").glob("*")
                                 if (path / "grpc").is_dir()), None)
        if dependencies is None:
            parser.error("CAN dependencies are not deployed")
        command = [sys.executable, "-B", "-u", "-m", "canloader.capture",
                   "--seconds", str(args.capture)]
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (release / "python", dependencies))),
                   PYTHONIOENCODING="utf-8")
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
            dependencies = next((path for path in (ROOT / "dependencies").glob("*")
                                 if (path / "grpc").is_dir()), None)
        if dependencies is None:
            parser.error("CAN dependencies are not deployed")
        sys.path[:0] = [str(release / "python"), str(dependencies)]
        from canloader.plc_gds import PlcGdsCan
        from canloader.telemetry import ADSC_INDICES, adsc_query_length, query_frame, read_configured_cell_layout
        layout = ""
        with exclusive(ROOT / "web-upgrade.lock"), exclusive(ROOT / "upgrade.lock"):
            can = PlcGdsCan(logging.getLogger("active-query"))
            try:
                can.start()
                if main in ADSC_INDICES:
                    per_bmu, total = read_configured_cell_layout(can, address)
                    length = adsc_query_length(main, start, length, total)
                    layout = f" {per_bmu} {total}"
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
        frame = work_state_frame(args.work_state, address)
        with exclusive(ROOT / "web-upgrade.lock"), exclusive(ROOT / "upgrade.lock"):
            can = PlcGdsCan(logging.getLogger("bcmu-work-state"))
            try:
                can.start()
                can.send(frame, timeout=3.0)
            finally:
                can.close()
        print("WORK_STATE_SENT", flush=True)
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
            dependencies = next((path for path in (ROOT / "dependencies").glob("*")
                                 if (path / "grpc").is_dir()), None)
        if dependencies is None:
            parser.error("CAN dependencies are not deployed")
        folder = ROOT / "params" / job_id
        command = [sys.executable, "-B", "-u", "-m", "canloader.params",
                   "--job", str(folder / "job.json"), "--result", str(folder / "result.json")]
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (release / "python", dependencies))),
                   PYTHONIOENCODING="utf-8")
        with exclusive(ROOT / "web-upgrade.lock") as web_lock, exclusive(ROOT / "upgrade.lock") as upgrade_lock:
            os.set_inheritable(web_lock.fileno(), True)
            os.set_inheritable(upgrade_lock.fileno(), True)
            os.execve(sys.executable, command, env)
    elif args.read_can:
        if len(args.read_can) != 64 or any(c not in "0123456789abcdef" for c in args.read_can):
            parser.error("invalid CAN runtime identifier")
        dependencies = find_dependencies(job)
        release = ROOT / "releases" / args.read_can / "python"
        if dependencies is None or not (release / "canloader/telemetry.py").is_file():
            parser.error("CAN runtime files are missing. Query devices again.")
        command = [sys.executable, "-B", "-u", "-m", "canloader.telemetry"]
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (release, dependencies))))
        os.execve(sys.executable, command, env)
    else:
        start_worker(job, sys.argv[1:])


if __name__ == "__main__":
    main()
