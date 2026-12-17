"""Pack the offline Engineer output for the Mega Power 2152 station."""
import argparse
import hashlib
import json
from pathlib import Path
import tarfile
from xml.etree import ElementTree as ET


# Axioline type, device ID and process data bytes, in physical bus order.
MODULES = [(4194306, 7449, 2), (8388610, 7448, 2), (2068, 7169, 20),
           (256, 5443589, 0), (131136, 177, 64)]


def verify(pcwe):
    manifest = pcwe / "PCWE.manifest.config"
    files = {entry.get("path"): entry.get("hash") for entry in ET.parse(manifest).findall(".//File")}
    for name, digest in files.items():
        path = (pcwe / name).resolve()
        if not path.is_relative_to(pcwe) or hashlib.sha512(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Engineer manifest mismatch: {name}")
    metadata = pcwe / "PCWE.software-package-manifest.json"
    target = json.loads(metadata.read_text("utf-8-sig"))["identification"]
    if target["targetProductCodes"] != ["2404267"] or target["targetFirmwareRevision"] != "2022.0.0":
        raise ValueError("Expected AXC F 2152 / firmware 2022.0.0")
    axl = pcwe / "Io/Arp.Io.AxlC"
    if sorted(int(p.stem) for p in axl.glob("*.tic") if p.stem.isdigit()) != [1, 2, 3, 4, 5]:
        raise ValueError("Expected five Axioline modules")
    for i, (kind, code, size) in enumerate(MODULES, 1):
        root = ET.parse(axl / f"{i}.tic")
        fields = {v.get("n"): v.findtext("V") for v in root.findall("./E/AL/A")}
        actual = (int(fields["DeviceType"], 16), int(fields["DeviceId"], 16),
                  int(fields["DeviceLength"]), int(fields["NodeId"]), int(fields["ConsecutiveNumber"]))
        if actual != (kind, code, size * 8, i - 1, i):
            raise ValueError(f"Wrong module at slot {i}")
    params = {v.findtext("AL/A[@n='Index']/V"): v.findtext("AL/A[@n='Value']/V")
              for v in root.findall(".//E[@n='PARA']")}
    if int(params["1378"], 16) != 500000:
        raise ValueError("Expected 500 kbit/s")
    gds = ET.parse(pcwe / "Plc/Gds/PCWE.gds.config")
    links = [(c.get("startPort"), c.get("endPort")) for c in gds.findall(".//{*}Connector")]
    if sorted(links) != [("Arp.Io.AxlC/4.IN64byte", "Arp.Plc.Eclr/main12.CanInputPD"),
                         ("Arp.Plc.Eclr/main12.CanOutputPD", "Arp.Io.AxlC/4.OUT64byte")]:
        raise ValueError("Unexpected CAN port mapping")
    esm = ET.parse(pcwe / "Plc/Esm/PCWE.esm.config")
    if esm.find(".//{*}CyclicTask").get("cycleTime") != "5000000" or "Plc/Eclr/eCLR.img" not in files:
        raise ValueError("Expected compiled 5 ms CAN task")
    return sorted(set(files) | {manifest.name, metadata.name, "Libraries.crc"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pcwe", type=Path)
    parser.add_argument("--py38-deps", type=Path, required=True,
                        help="Pure Python h2 4.1.0, hpack 4.0.0, hyperframe 6.0.1 and protobuf 5.29.5")
    parser.add_argument("--grpc-stubs", type=Path, required=True)
    parser.add_argument("--runtime-output", type=Path, required=True)
    args = parser.parse_args()
    source = args.pcwe.resolve()
    names = verify(source)
    output = Path(__file__).with_name("mega-2152.tar.gz")
    libraries = ("h2", "hpack", "hyperframe", "google/protobuf")
    if any(not (args.py38_deps / name / "__init__.py").is_file() for name in libraries):
        parser.error("The Python 3.8 dependency directory is incomplete")
    runtime = args.runtime_output
    runtime.mkdir(parents=True, exist_ok=True)
    with tarfile.open(output, "w:gz") as package:
        for name in names:
            package.add(source / name, arcname="PCWE/" + name, recursive=False)
        source = Path(__file__).resolve().parents[1] / "python/canloader"
        for file in sorted(source.glob("*.py")):
            package.add(file, arcname="python/canloader/" + file.name)
    entries = {}
    with tarfile.open(runtime / "dependencies.tar.gz", "w:gz") as package:
        def add(file, path):
            package.add(file, arcname=path)
            entries[path] = hashlib.sha256(file.read_bytes()).hexdigest()

        for name in libraries:
            for file in sorted((args.py38_deps / name).rglob("*.py")):
                add(file, file.relative_to(args.py38_deps).as_posix())
        for file in sorted(args.grpc_stubs.rglob("*.py")):
            if not file.name.endswith("_pb2_grpc.py"):
                add(file, file.relative_to(args.grpc_stubs).as_posix())
        for name in ("mega_power.py", "mega_read_pb2.py"):
            add(Path(__file__).with_name(name), name)
        for path in sorted(args.py38_deps.glob("*.dist-info")):
            for license_file in path.rglob("LICENSE*"):
                if license_file.is_file():
                    add(license_file, "licenses/" + path.name + "/" + license_file.name)
    (runtime / "dependencies.json").write_text(json.dumps(entries, sort_keys=True), encoding="ascii")
    print(output, len(names), "compiled project files")
