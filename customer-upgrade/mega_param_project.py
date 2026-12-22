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


def generate(output):
    output.mkdir(parents=True, exist_ok=True)
    modules = interfaces = 0
    path = output / (PROJECT + ".pcwex")
    with zipfile.ZipFile(PLC / "MegaPower-PN-24.pcwex") as src, zipfile.ZipFile(path, "w") as dst:
        for entry in src.infolist():
            name = entry.filename
            raw = src.read(entry)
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
            dst.writestr(entry, raw)
    if (modules, interfaces) != (3, 3):
        raise ValueError("Expected exactly three remote CAN modules and PN interfaces")
    for lib in ("CANbus_11.pcwlx", "AsynCom_9.pcwlx"):
        shutil.copy2(ROOT / "canbus/PLCNE_CANbus_11_20211021/Files" / lib, output / lib)
    print(path)


if __name__ == "__main__":
    generate(ROOT / "dist/mega-power-upgrade")
