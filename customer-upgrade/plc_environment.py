"""Read-only SSH preflight for the offline PLC deployment."""
import hashlib
import json
import shlex
import tarfile
from functools import lru_cache

PROBE = """
import os, sys, struct, json, hashlib
from pathlib import Path
try:
    version = Path('/etc/plcnext/arpversion').read_text(errors='replace')
except OSError:
    version = ''
try:
    libc = os.confstr('CS_GNU_LIBC_VERSION') or ''
except (ValueError, AttributeError, OSError):
    libc = ''
root = Path('/opt/plcnext/projects')
current = root / 'current'
pcwe = root / 'PCWE'
entry = os.readlink(str(current)) if current.is_symlink() else ('other' if current.exists() else '')
project = {}
if pcwe.is_symlink() or (pcwe.exists() and not pcwe.is_dir()):
    entry = 'other'
elif entry in ('', 'Default', 'PCWE') and pcwe.is_dir():
    for path in pcwe.rglob('*'):
        if path.is_symlink() or len(project) >= 64:
            entry = 'other'
            break
        if path.is_file():
            key = path.relative_to(pcwe).as_posix()
            project[key] = ''
            if entry != 'PCWE' or path.stat().st_size > 16777216:
                break
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                for block in iter(lambda: stream.read(131072), b''):
                    digest.update(block)
            project[key] = digest.hexdigest()
print('CANLOADER_ENV ' + json.dumps(dict(
    python=sys.version.split()[0], impl=sys.implementation.name, flags=getattr(sys,'abiflags',''),
    machine=os.uname().machine, bits=8*struct.calcsize('P'), libc=libc, platform=sys.platform,
    runtime=next((v.partition(': ')[2] for v in version.splitlines() if v.startswith('Arpversion: ')), '?'),
    model='AXC F 3152' if 'Yocto_AXCF3152-' in version else
          'AXC F 2152' if 'Yocto_AXCF2152-' in version else '?', entry=entry, project=project)))
"""


@lru_cache(maxsize=4)
def driver_manifest(archive):
    with tarfile.open(archive) as package:
        return {item.name[5:]: hashlib.sha256(package.extractfile(item).read()).hexdigest()
                for item in package if item.isfile() and item.name.startswith('PCWE/')}


def select_runtime(info, assets, project="hyper"):
    version = info["python"]
    label = f"{info['model']} / Runtime {info['runtime']} / {info['machine']} / {info['impl']} {version} {info['bits']}-bit / {info['libc']}"
    if project == "mega":
        deps = assets / "runtimes" / "armv7l"
        if (info["model"] != "AXC F 2152" or not info["runtime"].startswith("22.0.")
                or info["machine"] != "armv7l" or info["impl"] != "cpython"
                or tuple(map(int, version.split(".")[:2])) < (3, 8)):
            raise RuntimeError(f"{label}. Requires AXC F 2152 Runtime 22.0 and Python 3.8 or later.")
        if not all((deps / name).is_file() for name in ("dependencies.json", "dependencies.tar.gz")):
            raise RuntimeError("The AXC F 2152 dependency package is missing.")
        return deps, label
    tag = 'cp' + ''.join(version.split('.')[:2])
    if (info['impl'] != 'cpython' or info['flags'] or tag not in ('cp39','cp310','cp311','cp312','cp313')
            or info['machine'] != 'x86_64' or info['bits'] != 64 or info['platform'] != 'linux'):
        raise RuntimeError(f"{label}. Requires standard Linux x86_64 CPython 3.9 to 3.13.")
    libc = info['libc']
    if libc and (not libc.startswith('glibc ') or tuple(map(int, libc.split()[1].split('.')[:2])) < (2, 17)):
        raise RuntimeError(f"{label}. Requires glibc 2.17 or later.")
    # CanDuplex-Slot7-500k-LTS is built for Runtime 24.0.9 LTS. The older
    # 26.0.5 build remains accepted while rolling out to controllers that
    # have not yet been recompiled.
    if info['model'] != 'AXC F 3152' or info['runtime'] not in ('24.0.9.163', '26.0.5.107'):
        raise RuntimeError(
            f"{label}. CAN driver requires AXC F 3152 with Runtime 24.0.9.163 or 26.0.5.107."
        )
    deps = assets if tag == 'cp312' else assets / 'runtimes' / tag
    if not all((deps / name).is_file() for name in ('dependencies.json','dependencies.tar.gz')):
        raise RuntimeError(f"{label}. Offline package {tag} is missing.")
    return deps, label


def read_environment(client):
    _, stdout, stderr = client.exec_command('python3 -B -c ' + shlex.quote(PROBE), timeout=15)
    lines = stdout.read().decode(errors='replace').splitlines()
    raw = next((s[14:] for s in reversed(lines) if s.startswith('CANLOADER_ENV ')), None)
    if not raw:
        raise RuntimeError('PLC environment check failed. Check python3 and project read permissions. '
                           + stderr.read().decode(errors='replace')[-300:])
    return json.loads(raw)


@lru_cache(maxsize=4)
def select_driver(assets, project):
    archive, product, slot = {
        "mega": ("mega-2152.tar.gz", "2404267", 5),
        "hyper": ("release.tar.gz", "1069208", 7),
    }[project]
    path = assets / archive
    with tarfile.open(path) as package:
        metadata = package.extractfile("PCWE/PCWE.software-package-manifest.json")
        ident = json.loads(metadata.read())["identification"]
        if (ident["targetProductCodes"] != [product]
                or f"PCWE/Io/Arp.Io.AxlC/{slot}.tic" not in package.getnames()):
            raise RuntimeError(f"Incorrect CAN driver package: {archive}")
    return path, ident["name"]


def mega_driver_status(client, assets):
    archive, name = select_driver(assets, "mega")
    info = read_environment(client)
    matches = (info["entry"] == "PCWE" and info["project"] == driver_manifest(archive))
    compatible = (info["model"] == "AXC F 2152" and info["machine"] == "armv7l"
                  and info["runtime"].startswith("22.0."))
    return dict(driver=name, driverMatch=matches, targetMatch=compatible,
                controller=info["model"], runtime=info["runtime"])


def detect_environment(client, assets, *, allow_mismatch=False, info=None, project="hyper"):
    info = read_environment(client) if info is None else info
    profile = select_runtime(info, assets, project)
    active = info['entry']
    actual = info['project']
    if active not in ('', 'Default', 'PCWE') or (actual and active != 'PCWE'):
        raise RuntimeError(f"PLC project conflict (current={active or 'unset'}). Existing project preserved. Check CAN integration.")
    if actual:
        expected = driver_manifest(select_driver(assets, 'mega')[0] if project == 'mega' else assets / 'release.tar.gz')
        if actual != expected and allow_mismatch:
            return (*profile, False)
        if actual != expected:
            missing = expected.keys() - actual.keys()
            extra = actual.keys() - expected.keys()
            changed = [k for k in expected.keys() & actual.keys() if expected[k] != actual[k]]
            raise RuntimeError(f"PCWE project differs from CAN driver (missing {len(missing)}, extra {len(extra)}, "
                               f"changed {len(changed)}). Existing project preserved. Verify CAN integration.")
    return (*profile, bool(actual))



def project_signature(entry, files):
    return hashlib.sha256(json.dumps([entry or "", files], sort_keys=True).encode()).hexdigest()
