"""Pack the offline Engineer output for the Mega Power 3152 PROFINET stations bess1/2/3."""
import argparse
import hashlib
import json
from io import BytesIO
from pathlib import Path
import tarfile
from xml.etree import ElementTree as ET


from plc_environment import select_driver, valid_bess
from mega_param_project import PROJECT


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
    esm = ET.parse(pcwe / "Plc/Esm/PCWE.esm.config")
    can_task = esm.find(".//{*}CyclicTask[@name='main1']")
    cycle = can_task.get("cycleTime") if can_task is not None else None
    if cycle not in {"1000000", "2000000", "5000000"} or "Plc/Eclr/eCLR.img" not in files:
        raise ValueError("Expected compiled Mega Power CAN task at 1 ms, 2 ms or 5 ms")
    if target["name"] == PROJECT:
        image = (pcwe / "Plc/Eclr/eCLR.img").read_bytes()
        if cycle != "1000000" or not all(port in image for port in (
            b"CanRxHistoryMuted", b"CanRxBoxes", b"CanFilterRequest", b"CanFilterState", b"CanFilterKey"
        )):
            raise ValueError("Expected 1 ms task with station history selection and input box counter")
    station_count = 4 if (pcwe / "Io/Arp.Io.PnC/device-aruid-4.tic").is_file() else 3
    devices = (
        (f"bess{i}", f"192.168.20.{20 + i}", str(i), str(20 * i - 6), str(36863 + i))
        for i in range(1, station_count + 1)
    )
    for i, (station, ip, aruid, can_node, frame_id) in enumerate(devices, 1):
        raw = (pcwe / f"Io/Arp.Io.PnC/device-aruid-{i}.tic").read_bytes()
        if not valid_bess(raw, station, ip, aruid, can_node, frame_id):
            raise ValueError(f"Expected {station} remote slot 5 CAN at 500 kbit/s")
        doc = ET.fromstring(raw)
        records = [v.text for v in doc.iter("V") if (v.text or "").startswith("000705600100056101000562040007A120")]
        if len(records) != 1 or len(records[0]) != 1022 or records[0][34:42] != "056A0100":
            raise ValueError(f"Missing or unexpected CAN configuration for {station}")
        if not records[0][528:].startswith("056C0100"):
            raise ValueError(f"Unexpected CAN filtering in full monitoring project for {station}")
        if cycle == "5000000" and any(
            entry.findtext("V") in {"1", "2"} for entry in doc.iter("A")
            if entry.get("n") == "PN:ReductionRatio"
        ):
            raise ValueError(f"{station}: fast PROFINET requires matching main1 in EsmConfiguration.esmc")
        if cycle in {"1000000", "2000000"}:
            period = int(cycle) // 1_000_000
            for field, expected in (("SendClock", "32"), ("ReductionRatio", str(period)), ("DataHold", str(24 // period))):
                values = [entry.findtext("V") for entry in doc.iter("A") if entry.get("n") == f"PN:{field}"]
                if values != [expected, expected]:
                    raise ValueError(f"Expected {station} {period} ms PROFINET I/O with 24 ms monitor time ({field})")
    return sorted(set(files) | {manifest.name, metadata.name, "Libraries.crc"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pcwe", type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    source = args.pcwe.resolve()
    names = verify(source)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    stations = 4 if (source / "Io/Arp.Io.PnC/device-aruid-4.tic").is_file() else 3
    output = args.output_dir / ("mega-3152-bess-4.tar.gz" if stations == 4 else "mega-3152-bess.tar.gz")
    with tarfile.open(output, "w:gz") as package:
        for name in names:
            package.add(source / name, arcname="PCWE/" + name, recursive=False)
        source = Path(__file__).resolve().parents[1] / "python/canloader"
        for file in sorted(source.glob("*.py")):
            package.add(file, arcname="python/canloader/" + file.name)
        ident = json.loads((args.pcwe / "PCWE.software-package-manifest.json").read_text("utf-8-sig"))["identification"]
        if ident["name"] == PROJECT:
            marker = tarfile.TarInfo("python/canloader/selected_history")
            marker.size = len(PROJECT)
            package.addfile(marker, BytesIO(PROJECT.encode("ascii")))
    select_driver(output.parent, "mega", stations)
    print(output, len(names), "compiled project files")
