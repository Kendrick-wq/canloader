"""Read-only SSH preflight for the offline PLC deployment."""
import hashlib
import json
import shlex
import tarfile
from functools import lru_cache
from xml.etree import ElementTree as ET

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
    if project == "mega" and info["runtime"] != "24.0.9.163":
        raise RuntimeError(f"{label}. Mega Power du2 requires AXC F 3152 Runtime 24.0.9.163.")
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
    archive = {"mega": "mega-3152-du2.tar.gz", "hyper": "release.tar.gz"}[project]
    path = assets / archive
    with tarfile.open(path) as package:
        def data(name):
            return package.extractfile("PCWE/" + name).read()
        ident = json.loads(data("PCWE.software-package-manifest.json"))["identification"]
        links = ET.fromstring(data("Plc/Gds/PCWE.gds.config"))
        connections = {(c.get("startPort"), c.get("endPort")) for c in links.findall(".//{*}Connector")}
        valid = ident["targetProductCodes"] == ["1069208"]
        if project == "mega":
            valid = valid and ident["targetFirmwareRevision"] == "24.0.0"
            valid = valid and valid_du2(data("Io/Arp.Io.PnC/device-aruid-1.tic"))
            valid = valid and "PCWE/Io/Arp.Io.PnC/device-aruid-2.tic" not in package.getnames()
            rx, tx = "Arp.Io.PnC/14.CAN_IN", "Arp.Io.PnC/14.CAN_OUT"
        else:
            valid = valid and "PCWE/Io/Arp.Io.AxlC/7.tic" in package.getnames()
            rx, tx = "Arp.Io.AxlC/0.IN64byte", "Arp.Io.AxlC/0.OUT64byte"
        if not valid or not {(rx, "Arp.Plc.Eclr/main12.CanInputPD"),
                             ("Arp.Plc.Eclr/main12.CanOutputPD", tx)} <= connections:
            raise RuntimeError(f"Incorrect CAN driver package: {archive}")
    return path, ident["name"]


def valid_du2(raw):
    doc = ET.fromstring(raw)
    slots = [(a.findtext("A[@n='Slot']/V"), a.findtext("A[@n='ModuleId']/V"))
             for a in doc.iter("AL") if a.find("A[@n='ModuleId']") is not None]
    values = {v.text for v in doc.iter("V")}
    return (slots == list(enumerate_du2()) and {"du2", "192.168.20.21", "DCP_ADDRESS"} <= values
            and b"0562040007A120" in raw)


def enumerate_du2():
    for i, code in enumerate((1, 7449, 7448, 7169, 5443589, 177)):
        yield str(i), str(code)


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
