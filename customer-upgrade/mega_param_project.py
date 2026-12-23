"""Generate the separate Mega Power parameter-maintenance project for Engineer."""
from pathlib import Path
import re
import shutil
import uuid
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PLC = ROOT / "plc-can-rx"
PROJECT = "MegaPower-PN-24-UpgradeFilter"


def set_values(text, pattern, value, count):
    text, replaced = re.subn(pattern, lambda m: m[1] + str(value), text)
    if replaced != count:
        raise ValueError(f"Unexpected Engineer layout for {pattern}: {replaced} matches")
    return text


def variables(original):
    # Preserve worksheet and port identities, including the PROFINET connections.
    ids = dict(re.findall(r"^\s*(\w+) : .*?\{Id\('([^']+)'\)\};", original, re.M))
    source = (PLC / "CanReceive.var").read_text("utf-8")
    source += "\n" + (PLC / "ParamFilter.var").read_text("utf-8")
    def add_id(match):
        name = match[1]
        key = ids.get(name) or str(uuid.uuid5(uuid.NAMESPACE_URL, PROJECT + "/" + name))
        return f"    {name} : {match[2]} {{Id('{key}')}};"
    source = re.sub(r"^    (\w+) : (.*?)(?: \{Id\('[^']+'\)\})?;", add_id, source, flags=re.M)
    if not ids or any(key not in source for key in ids.values()):
        raise ValueError("Existing PLC port or variable would be lost")
    return original[:original.index("\nVAR")] + "\n" + source.replace("\n", "\r\n")


BESS3_DIRECTORY = "/AXL_F_BK_PN2/"
BESS4_DIRECTORY = "/AXL_F_BK_PN3/"
UUID_PATTERN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


def bess4_id(identifier):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, PROJECT + "/bess4/" + identifier))


def add_bess4(files):
    """Copy the BESS3 coupler and bind its fourth instance to the same CAN program."""
    station_files = {name: raw for name, raw in files.items() if BESS3_DIRECTORY in name}
    if not station_files:
        raise ValueError("Missing BESS3 source topology")
    identities = {}
    for name, raw in station_files.items():
        ids = re.findall(UUID_PATTERN, name)
        # Preserve catalogue IDs and shared MRP domain references.
        ids += re.findall(r'AutomationML:[^"]+"[^>]*>(' + UUID_PATTERN + r')</', raw.decode("utf-8", "ignore"))
        for ident in ids:
            identities[ident] = bess4_id(ident)

    project_name = "PROJECT/PROJECT.proj"
    project = files[project_name].decode("utf-8")
    project_rows = re.compile(
        r'(?m)^([ \t]*<(?P<tag>\w+) Include="[^"\r\n]*AXL_F_BK_PN2(?:\\[^"\r\n]*)?"[^>]*>.*?</(?P=tag)>)',
        flags=re.S,
    )
    for row in project_rows.finditer(project):
        for ident in re.findall(r"<Id>(" + UUID_PATTERN + r")</Id>", row[0]):
            identities[ident] = bess4_id(ident)

    def renamed(text):
        for old, new in identities.items():
            text = text.replace(old, new)
        return text.replace("AXL_F_BK_PN2", "AXL_F_BK_PN3").replace("main14", "main15")

    entries = {
        "VirtualSlotNumber": (2, 3),
        "PN:ARUID": (3, 4),
        "PN:CRInputFrameID": (36866, 36867),
    }
    for name, raw in station_files.items():
        text = renamed(raw.decode("utf-8"))
        text = text.replace("192.168.20.23", "192.168.20.24").replace("bess3", "bess4")
        text = text.replace("6265737333", "6265737334")
        text = re.sub(r"(PN:ARUUID[^>]*>\[UTF-8;)([0-9A-Fa-f]+)",
                      lambda m: m[1] + bess4_id(bytes.fromhex(m[2]).decode()).encode().hex().upper(), text)
        for field, (old, new) in entries.items():
            text = re.sub(rf'({field}[^"]*"[^>]*>){old}(?=<)', lambda m: m[1] + str(new), text)
        text = re.sub(r'(PN:NodeID"[^>]*>)(\d+)(?=<)', lambda m: m[1] + str(int(m[2]) + 20), text)
        files[renamed(name)] = text.encode("utf-8")

    variables_name = next(name for name in files if name.endswith("/GlobalVariables.var"))
    source = files[variables_name].decode("utf-8")
    for line in source.splitlines(keepends=True):
        if "main14." in line:
            identifier = re.search(r"Id\('(" + UUID_PATTERN + r")'\)", line)[1]
            identities[identifier] = bess4_id(identifier)
            source = source.replace(line, line + renamed(line), 1)
    files[variables_name] = source.encode("utf-8")

    for suffix, pattern in (
        ("/EsmConfiguration.esmc", r'[^\r\n]*<ProgramInstance[^\r\n]*name="main14"[^\r\n]*\r?\n'),
        ("/ResourceSettings.set", r'[^\r\n]*PROGRAM main14 WITH[^\r\n]*\r?\n'),
    ):
        name = next(name for name in files if name.endswith(suffix))
        source = files[name].decode("utf-8")
        line = re.search(pattern, source)[0]
        identifier = re.search(UUID_PATTERN, line)[0]
        identities[identifier] = bess4_id(identifier)
        files[name] = source.replace(line, line + renamed(line), 1).encode("utf-8")

    name = next(name for name in files if name.endswith("/DataList.dl") and "/PN_Master/" not in name)
    source = files[name].decode("utf-8")
    station_ids = tuple(identities)

    def clone_datum(match):
        row = match[0]
        has_station_role = any(f'SourceId="{ident}' in row for ident in station_ids)
        if "main14" not in row and not has_station_role:
            return row
        identifier = re.search(r'Uuid="(' + UUID_PATTERN + r')"', row)[1]
        copy = renamed(row).replace(identifier, bess4_id(identifier), 1)
        copy = re.sub(r"(<NodeId>)(\d+)(</NodeId>)", lambda m: m[1] + str(int(m[2]) + 20) + m[3], copy)
        return row + "\r\n    " + copy

    files[name] = re.sub(r"<Datum\b[^>]*>.*?</Datum>", clone_datum, source, flags=re.S).encode("utf-8")
    def clone_project_row(match):
        copied = renamed(match[0])
        if match["tag"] == "Folder" and 'AXL_F_BK_PN3"' in copied:
            copied = re.sub(r"<ParentIndex>(\d+)</ParentIndex>",
                            lambda m: f"<ParentIndex>{int(m[1]) + 1}</ParentIndex>", copied)
        return match[0] + "\r\n" + copied

    files[project_name] = project_rows.sub(clone_project_row, project).encode("utf-8")


def generate(output, stations=3):
    output.mkdir(parents=True, exist_ok=True)
    modules = interfaces = 0
    path = output / (PROJECT + ".pcwex")
    with zipfile.ZipFile(PLC / "MegaPower-PN-24.pcwex") as src:
        files = {name: src.read(name) for name in src.namelist()}
    if stations == 4:
        add_bess4(files)
    with zipfile.ZipFile(path, "w") as dst:
        for name, raw in files.items():
            if name.endswith("EsmConfiguration.esmc"):
                raw = set_values(raw.decode(), r'(<Task [^>]*name="main1"[^>]*intervalTime=")\d+', 1000000, 1).encode()
            elif name.endswith("ResourceSettings.set"):
                raw = set_values(raw.decode(), r"(TASK main1 \(INTERVAL := T#)\d+(?=ms)", 1, 1).encode()
            elif "/DAP/Interface/" in name and name.endswith(".ds"):
                interfaces += 1
                text = set_values(raw.decode(), r"(PN:(?:UpdateTime|RedRatUI|RedRat)(?:Output)?[^>\n]*>)8<", "1<", 6)
                raw = set_values(text, r"(PN:WtchD(?:Output)?[^>\n]*>)3<", "24<", 2).encode()
            elif "/PN_Master/" in name and "/AXL_F_IF_CAN_1H/DI512_DO512/" in name and name.endswith(".ds"):
                modules += 1
                # Leave the three startup filters open. Only the selected
                # instance may request a temporary 29-bit filter at run time.
            elif name.endswith("main.pou/Code.st"):
                filters = (PLC / "ParamFilter.st").read_text("utf-8")
                overview = (PLC / "OverviewFilter.st").read_text("utf-8").rstrip()
                filters = filters.replace("                    (* OVERVIEW_FILTER *)",
                                          "\n".join("                    " + line for line in overview.splitlines()))
                code = (PLC / "CanReceive.st").read_text("utf-8") + "\n" + filters
                raw = code.replace("\n", "\r\n").encode()
            elif name.endswith("main.pou/Variables.var"):
                raw = variables(raw.decode()).encode()
            dst.writestr(name, raw)
    if (modules, interfaces) != (stations, stations):
        raise ValueError("Unexpected number of remote CAN modules and PN interfaces")
    for lib in ("CANbus_11.pcwlx", "AsynCom_9.pcwlx"):
        shutil.copy2(ROOT / "canbus/PLCNE_CANbus_11_20211021/Files" / lib, output / lib)
    print(path)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--stations", type=int, choices=(3, 4), default=3)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    output = args.output_dir or ROOT / ("dist/mega-power-upgrade" if args.stations == 3 else "dist/mega-power-four-station-project")
    generate(output, args.stations)
