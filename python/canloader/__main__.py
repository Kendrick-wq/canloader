"""Command-line entry point for the PLCnext Python CAN loader."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from .firmware import parse_firmware
from .loader import CanLoader, LoaderError, LoaderTiming
from .log import LoaderLog, upgrade_log


def byte_value(value: str) -> int:
    parsed = int(value, 0)
    if not 0 <= parsed <= 0xFF:
        raise argparse.ArgumentTypeError("value must be between 0 and 255")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PLCnext-native BMS CAN loader (no Java required)"
    )
    parser.add_argument(
        "--firmware",
        help="HEX/S19/GLO file; defaults to <storage>/otafile/S3G_BCMU_Release.hex",
    )
    parser.add_argument(
        "--storage-dir",
        default=os.environ.get(
            "CANLOADER_STORAGE_DIR", "/opt/plcnext/data/canloader"
        ),
    )
    parser.add_argument(
        "--socket",
        default=os.environ.get("CANLOADER_GDS_SOCKET", "/run/plcnext/grpc.sock"),
    )
    parser.add_argument(
        "--prefix",
        default=os.environ.get(
            "CANLOADER_PLC_PREFIX", "Arp.Plc.Eclr/main12."
        ),
    )
    parser.add_argument(
        "--deps",
        default=os.environ.get("CANLOADER_DEPS", "/opt/plcnext/canlog/deps"),
        help="directory containing grpc and PLCnext Python stubs",
    )
    parser.add_argument(
        "--net",
        type=byte_value,
        help="BMS network number; default selects the first detected network",
    )
    parser.add_argument(
        "--ecu",
        type=byte_value,
        default=0xFF,
        help="target ECU or 0xFF for the network broadcast",
    )
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--section-timeout", type=float, default=120.0)
    parser.add_argument("--final-flash-wait", type=float, default=20.0)
    parser.add_argument(
        "--check",
        action="store_true",
        help="only verify PLC CAN readiness and exit",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="parse and print firmware sections without accessing the PLC",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.check and args.dry_run:
        parser.error("--check and --dry-run cannot be used together")
    storage_dir = Path(args.storage_dir)
    if args.check or args.dry_run:
        return run(args, LoaderLog(storage_dir))
    try:
        with upgrade_log(storage_dir) as log:
            return run(args, log)
    except (OSError, RuntimeError) as exc:
        print(f"CAN upgrade failed: {exc}", file=sys.stderr, flush=True)
        return 1


def run(args: argparse.Namespace, log: LoaderLog) -> int:
    firmware_path = Path(args.firmware or log.directory / "otafile" / "S3G_BCMU_Release.hex")
    image = None
    if not args.check:
        log.info(f"Firmware selected: {firmware_path.name} ({firmware_path})")
        try:
            image = parse_firmware(firmware_path)
        except (OSError, ValueError) as exc:
            log.error(f"Firmware parse failed: {exc}")
            return 2

    if args.dry_run:
        assert image is not None
        log.info(
            f"Firmware {firmware_path}: {image.section_count} section(s)"
        )
        for index, section in enumerate(image.sections, 1):
            log.info(
                f"Section {index}: address=0x{section.start_address:08X}, "
                f"length={len(section.data)}, crc=0x{section.crc:04X}"
            )
        return 0

    deps = str(Path(args.deps))
    if deps and deps not in sys.path:
        sys.path.insert(0, deps)
    try:
        from .plc_gds import PlcGdsCan
    except ImportError as exc:
        log.error(str(exc))
        return 2

    backend = PlcGdsCan(
        logger=log,
        socket_path=args.socket,
        prefix=args.prefix,
        timeout=args.timeout,
    )
    try:
        backend.start()
        batch = backend.read_batch_status()
        if args.check:
            status = backend.status
            log.info(
                "PLC CAN check: "
                f"rx_ready={status.rx_ready}, diag=0x{status.rx_diag:04X}, "
                f"add_diag=0x{status.rx_add_diag:04X}, "
                f"tx_ready={status.tx_ready}, tx_fault={status.tx_fault}, "
                f"bus_off={status.rx_bus_off}, overrun={status.rx_overrun}, "
                f"batch_ready={batch.ready}, batch_busy={batch.busy}"
            )
            return 0 if batch.ready and not batch.tx_fault else 1

        if not batch.ready or batch.tx_fault:
            raise LoaderError("PLC CAN batch interface is not ready")

        loader = CanLoader(
            backend=backend,
            firmware=image,  # type: ignore[arg-type]
            logger=log,
            preferred_net=args.net,
            target_ecu=args.ecu,
            timing=LoaderTiming(
                response_timeout=args.timeout,
                section_timeout=args.section_timeout,
                final_section_timeout=max(60.0, args.final_flash_wait + 40.0),
                final_flash_wait=args.final_flash_wait,
            ),
        )
        loader.run()
        return 0
    except (LoaderError, RuntimeError) as exc:
        log.error(f"CAN upgrade failed: {exc}")
        return 1
    except KeyboardInterrupt:
        log.warning("CAN upgrade interrupted")
        return 130
    finally:
        backend.close()


if __name__ == "__main__":
    raise SystemExit(main())
