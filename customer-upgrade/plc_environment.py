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
    runtime = info["runtime"]
    # 24.0.8 and 24.0.9 are both 2024.0 LTS patch lines. The PLC project
    # manifest targets firmware 24.0.0, so accept 24.0.8.x on site alongside
    # the already verified 24.0.9.163 build.
    runtime_24_lts = runtime in ("24.0.8", "24.0.9.163") or runtime.startswith("24.0.8.")
    if project == "mega" and not runtime_24_lts:
        raise RuntimeError(f"{label}. Mega Power bess1/2/3 requires AXC F 3152 Runtime 24.0.8.x or 24.0.9.163.")
    tag = 'cp' + ''.join(version.split('.')[:2])
    if (info['impl'] != 'cpython' or info['flags'] or tag not in ('cp39','cp310','cp311','cp312','cp313')
            or info['machine'] != 'x86_64' or info['bits'] != 64 or info['platform'] != 'linux'):
        raise RuntimeError(f"{label}. Requires standard Linux x86_64 CPython 3.9 to 3.13.")
    libc = info['libc']
    if libc and (not libc.startswith('glibc ') or tuple(map(int, libc.split()[1].split('.')[:2])) < (2, 17)):
        raise RuntimeError(f"{label}. Requires glibc 2.17 or later.")
    # CanDuplex-Slot7-500k-LTS is verified on Runtime 24.0.9 LTS; 24.0.8.x is
    # accepted for the same 2024.0 LTS line. The older 26.0.5 build remains
    # accepted while rolling out to controllers that have not yet been recompiled.
    if info['model'] != 'AXC F 3152' or not (runtime_24_lts or runtime == '26.0.5.107'):
        raise RuntimeError(
            f"{label}. CAN driver requires AXC F 3152 with Runtime 24.0.8.x, 24.0.9.163 or 26.0.5.107."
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
def select_driver(assets, project, stations=3):
    archive = {"mega": "mega-3152-bess.tar.gz", "hyper": "release.tar.gz"}[project]
    if project == "mega" and stations == 4:
        archive = "mega-3152-bess-4.tar.gz"
    path = assets / archive
    if project == "mega" and stations == 4 and not path.is_file():
        raise RuntimeError("现场配置了 BESS4，当前工具缺少四站 PLC 工程包。")
    with tarfile.open(path) as package:
        def data(name):
            return package.extractfile("PCWE/" + name).read()
        ident = json.loads(data("PCWE.software-package-manifest.json"))["identification"]
        links = ET.fromstring(data("Plc/Gds/PCWE.gds.config"))
        connections = {(c.get("startPort"), c.get("endPort")) for c in links.findall(".//{*}Connector")}
        valid = ident["targetProductCodes"] == ["1069208"]
        if project == "mega":
            valid = valid and ident["targetFirmwareRevision"] == "24.0.0"
            fourth = "PCWE/Io/Arp.Io.PnC/device-aruid-4.tic" in package.getnames()
            valid = valid and fourth == (stations == 4) and valid_mega_package(package, data, connections)
        else:
            valid = valid and "PCWE/Io/Arp.Io.AxlC/7.tic" in package.getnames()
            rx, tx = "Arp.Io.AxlC/0.IN64byte", "Arp.Io.AxlC/0.OUT64byte"
            valid = valid and {(rx, "Arp.Plc.Eclr/main12.CanInputPD"),
                               ("Arp.Plc.Eclr/main12.CanOutputPD", tx)} <= connections
        if not valid:
            raise RuntimeError(f"Incorrect CAN driver package: {archive}")
    return path, ident["name"]


def valid_bess(raw, station, ip, aruid, can_node, frame_id):
    doc = ET.fromstring(raw)
    slots = [(a.findtext("A[@n='Slot']/V"), a.findtext("A[@n='ModuleId']/V"))
             for a in doc.iter("AL") if a.find("A[@n='ModuleId']") is not None]
    values = {v.text for v in doc.iter("V")}
    def top(name):
        for a in doc.iter("A"):
            if a.get("n") == name:
                v = a.find("V")
                return v.text if v is not None else None
        return None
    frame_ids = {a.findtext("V") for a in doc.iter("A") if a.get("n") == "PN:FrameId"}
    if not (slots == list(enumerate_mega_slots()) and {"DCP_ADDRESS"} <= values
            and top("DnsName") == station and top("IP") == ip and top("ARUID") == aruid
            and frame_id in frame_ids):
        return False
    can_ok = False
    for mod in doc.iter("E"):
        if mod.get("n") == "PN:M" and any(a.get("n") == "ModuleId" and a.findtext("V") == "177"
                                           for a in mod.findall("AL/A")):
            for sm in mod.iter("E"):
                if sm.get("n") == "PN:SM" and any(a.get("n") == "NodeId" and a.findtext("V") == can_node
                                                   for a in sm.findall("AL/A")):
                    can_ok = True
    # Customer PMS bess1 CAN parameters: 0x560=0, 0x561=0, 0x562=500000.
    return can_ok and b"05600100056101000562040007A120" in raw


def valid_mega_package(package, data, connections):
    names = package.getnames()
    tic_prefix = "PCWE/Io/Arp.Io.PnC/device-aruid-"
    station_count = 4 if f"{tic_prefix}4.tic" in names else 3
    expected_tic = {f"{tic_prefix}{i}.tic" for i in range(1, station_count + 1)}
    if {name for name in names if name.startswith(tic_prefix)} != expected_tic:
        return False
    devices = (
        (f"bess{i}", f"192.168.20.{20 + i}", str(i), str(20 * i - 6), str(36863 + i))
        for i in range(1, station_count + 1)
    )
    for i, (station, ip, aruid, can_node, frame_id) in enumerate(devices, 1):
        raw = data(f"Io/Arp.Io.PnC/device-aruid-{i}.tic")
        if not valid_bess(raw, station, ip, aruid, can_node, frame_id):
            return False
    for station in range(1, station_count + 1):
        i, can_node = station + 11, str(20 * station - 6)
        if (f"Arp.Io.PnC/{can_node}.CAN_IN", f"Arp.Plc.Eclr/main{i}.CanInputPD") not in connections:
            return False
        if (f"Arp.Plc.Eclr/main{i}.CanOutputPD", f"Arp.Io.PnC/{can_node}.CAN_OUT") not in connections:
            return False
    return True


def enumerate_mega_slots():
    for i, code in enumerate((1, 7449, 7448, 7169, 5443589, 177)):
        yield str(i), str(code)


def detect_environment(client, assets, *, allow_mismatch=False, info=None, project="hyper", stations=3):
    info = read_environment(client) if info is None else info
    profile = select_runtime(info, assets, project)
    active = info['entry']
    actual = info['project']
    if active not in ('', 'Default', 'PCWE') or (actual and active != 'PCWE'):
        raise RuntimeError(f"PLC project conflict (current={active or 'unset'}). Existing project preserved. Check CAN integration.")
    if actual:
        expected = driver_manifest(select_driver(assets, 'mega', stations)[0] if project == 'mega' else assets / 'release.tar.gz')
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
