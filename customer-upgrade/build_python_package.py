"""Create a browser upgrader distribution for an existing Python installation."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--wheels", type=Path, required=True, help="Offline dependency wheels for Windows x64 Python 3.12.")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    source = Path(__file__).resolve().parent
    canloader = source.parent / "python" / "canloader"
    files = {
        name: source / name
        for name in ("Start-PLC-Upgrader.cmd", "launcher.py", "app.py", "template_parser.py",
                     "index.html", "live_data.py", "debug_login.py",
                     "device_job.py", "requirements.txt")
    }
    for name in ("release.tar.gz", "dependencies.tar.gz", "dependencies.json"):
        files[name] = args.assets / name
    for name in ("__init__.py", "firmware.py", "loader.py", "models.py", "protocol.py", "telemetry.py",
                 "capture.py", "params.py", "work_state.py"):
        files[f"canloader/{name}"] = canloader / name
    files["README.md"] = source / "python-package-readme.md"
    wheels = sorted(args.wheels.glob("*.whl"))
    if not wheels:
        parser.error(f"No dependency wheels found in {args.wheels}")
    for wheel in wheels:
        files[f"wheels/{wheel.name}"] = wheel

    for path in files.values():
        if not path.is_file() or not path.stat().st_size:
            parser.error(f"Missing or empty package file: {path}")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(args.output, "w", compression=ZIP_DEFLATED) as archive:
        for name, path in files.items():
            archive.write(path, f"PLC-BCMU-Upgrader-Python/{name}")


if __name__ == "__main__":
    main()
