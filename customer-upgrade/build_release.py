"""Build the embedded release from a verified PCWE runtime export and local dependencies."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--driver", type=Path, required=True)
    parser.add_argument("--grpc-assets", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    with TemporaryDirectory() as temporary:
        stage = Path(temporary)
        driver = stage / "PCWE"
        if not (args.driver / "Plc/Eclr/eCLR.img").is_file():
            parser.error("--driver must point at the compiled PCWE runtime directory")
        shutil.copytree(args.driver, driver, ignore=shutil.ignore_patterns("Src", "Source", "Sources"))
        shutil.copytree(source / "python/canloader", stage / "python/canloader",
                        ignore=shutil.ignore_patterns("__pycache__"))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(args.output, "w:gz") as archive:
            for path in (driver, stage / "python"):
                archive.add(path, arcname=path.name)
        for tag in ("cp312", "cp39", "cp310", "cp311", "cp313"):
            output = args.output.parent
            if tag != "cp312":
                output = output / "runtimes" / tag
            output.mkdir(parents=True, exist_ok=True)
            build_dependencies(stage, args.grpc_assets, output, tag)


def build_dependencies(stage, grpc_assets, output, tag):
    dependencies = stage / tag
    shutil.copytree(grpc_assets / "stubs", dependencies, ignore=shutil.ignore_patterns("__pycache__"))
    for pattern in (f"grpcio-1.71.2-{tag}-{tag}-manylinux*x86_64.whl", "protobuf-5.29.5-py3-none-any.whl"):
        wheel, = grpc_assets.glob(pattern)
        with ZipFile(wheel) as archive:
            archive.extractall(dependencies)
    with tarfile.open(output / "dependencies.tar.gz", "w:gz") as archive:
        for path in sorted(dependencies.iterdir()):
            archive.add(path, arcname=path.name)
    manifest = {
        path.relative_to(dependencies).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in dependencies.rglob("*")
        if path.is_file() and not any(part.endswith(".dist-info") for part in path.relative_to(dependencies).parts)
    }
    (output / "dependencies.json").write_text(json.dumps(manifest, sort_keys=True), encoding="ascii")


if __name__ == "__main__":
    main()
