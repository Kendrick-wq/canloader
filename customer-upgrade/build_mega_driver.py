"""Pack the offline Engineer output for the Mega Power 3152 PROFINET station du2."""
import argparse
import hashlib
import json
from pathlib import Path
import tarfile
from xml.etree import ElementTree as ET


from plc_environment import select_driver, valid_du2


def verify(pcwe):
    manifest = pcwe / "PCWE.manifest.config"
    files = {entry.get("path"): entry.get("hash") for entry in ET.parse(manifest).findall(".//File")}
    for name, digest in files.items():
        path = (pcwe / name).resolve()
        if not path.is_relative_to(pcwe) or hashlib.sha512(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Engineer manifest mismatch: {name}")
    metadata = pcwe / "PCWE.software-package-manifest.json"
    target = json.loads(metadata.read_text("utf-8-sig"))["identification"]
    if target["targetProductCodes"] != ["1069208"] or target["targetFirmwareRevision"] != "24.0.0":
        raise ValueError("Expected AXC F 3152 / firmware 2024.0.0")
    if not valid_du2((pcwe / "Io/Arp.Io.PnC/device-aruid-1.tic").read_bytes()):
        raise ValueError("Expected du2 remote slot 5 CAN at 500 kbit/s")
    esm = ET.parse(pcwe / "Plc/Esm/PCWE.esm.config")
    if esm.find(".//{*}CyclicTask").get("cycleTime") != "5000000" or "Plc/Eclr/eCLR.img" not in files:
        raise ValueError("Expected compiled 5 ms CAN task")
    return sorted(set(files) | {manifest.name, metadata.name, "Libraries.crc"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pcwe", type=Path)
    args = parser.parse_args()
    source = args.pcwe.resolve()
    names = verify(source)
    output = Path(__file__).with_name("mega-3152-du2.tar.gz")
    with tarfile.open(output, "w:gz") as package:
        for name in names:
            package.add(source / name, arcname="PCWE/" + name, recursive=False)
        source = Path(__file__).resolve().parents[1] / "python/canloader"
        for file in sorted(source.glob("*.py")):
            package.add(file, arcname="python/canloader/" + file.name)
    select_driver(output.parent, "mega")
    print(output, len(names), "compiled project files")
