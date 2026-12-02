"""Firmware parsing for the loader's 1024-byte CAN transfer sections."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


SECTION_CAPACITY = 1024


@dataclass(frozen=True, slots=True)
class FirmwareSection:
    start_address: int
    data: bytes
    crc: int


@dataclass(frozen=True, slots=True)
class FirmwareImage:
    path: Path
    sections: tuple[FirmwareSection, ...]

    @property
    def section_count(self) -> int:
        return len(self.sections)


def section_crc16(data: bytes) -> int:
    """Match the Java loader's CalcDataCrc bit order."""
    crc = 0xFFFF
    for value in data:
        crc ^= value
        for _ in range(8):
            if crc & 1:
                crc ^= 0xA001
            crc >>= 1
    return crc & 0xFFFF


def parse_firmware(path: str | Path) -> FirmwareImage:
    firmware_path = Path(path)
    suffix = firmware_path.suffix.lower()
    if suffix == ".hex":
        records = _read_intel_hex(firmware_path)
    elif suffix in {".s19", ".glo"}:
        records = _read_srecord(firmware_path)
    else:
        raise ValueError(f"unsupported firmware extension: {suffix or '<none>'}")

    sections = tuple(_build_sections(records))
    if not sections:
        raise ValueError("firmware contains no data records")
    return FirmwareImage(firmware_path, sections)


def _read_intel_hex(path: Path) -> list[tuple[int, bytes]]:
    records: list[tuple[int, bytes]] = []
    upper_address = 0
    eof_seen = False

    for line_number, raw_line in enumerate(path.read_text(encoding="ascii").splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        if not line.startswith(":"):
            raise ValueError(f"{path}:{line_number}: Intel HEX record must start with ':'")
        try:
            record = bytes.fromhex(line[1:])
        except ValueError as exc:
            raise ValueError(f"{path}:{line_number}: invalid Intel HEX") from exc
        if len(record) < 5:
            raise ValueError(f"{path}:{line_number}: truncated Intel HEX record")

        length = record[0]
        if len(record) != length + 5:
            raise ValueError(f"{path}:{line_number}: Intel HEX length mismatch")
        if sum(record) & 0xFF:
            raise ValueError(f"{path}:{line_number}: Intel HEX checksum mismatch")

        offset = (record[1] << 8) | record[2]
        record_type = record[3]
        payload = record[4 : 4 + length]

        if record_type == 0x00:
            records.append(((upper_address + offset) & 0xFFFFFFFF, payload))
        elif record_type == 0x01:
            eof_seen = True
            break
        elif record_type == 0x02:
            if length != 2:
                raise ValueError(f"{path}:{line_number}: invalid segment address record")
            upper_address = int.from_bytes(payload, "big") << 4
        elif record_type == 0x04:
            if length != 2:
                raise ValueError(f"{path}:{line_number}: invalid linear address record")
            upper_address = int.from_bytes(payload, "big") << 16
        elif record_type in {0x03, 0x05}:
            continue
        else:
            raise ValueError(f"{path}:{line_number}: unsupported Intel HEX record {record_type}")

    if not eof_seen:
        raise ValueError(f"{path}: Intel HEX end-of-file record is missing")
    return records


def _read_srecord(path: Path) -> list[tuple[int, bytes]]:
    records: list[tuple[int, bytes]] = []
    eof_seen = False
    for line_number, raw_line in enumerate(path.read_text(encoding="ascii").splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        if len(line) < 4 or line[0] != "S" or line[1] not in "012356789":
            raise ValueError(f"{path}:{line_number}: unsupported S-record")
        try:
            payload = bytes.fromhex(line[2:])
        except ValueError as exc:
            raise ValueError(f"{path}:{line_number}: invalid S-record") from exc
        if not payload or payload[0] != len(payload) - 1:
            raise ValueError(f"{path}:{line_number}: S-record length mismatch")
        if (sum(payload) & 0xFF) != 0xFF:
            raise ValueError(f"{path}:{line_number}: S-record checksum mismatch")

        if line[1] in "789":
            eof_seen = True
            break
        if line[1] in "056":
            continue
        address_size = {"1": 2, "2": 3, "3": 4}[line[1]]
        if len(payload) < 1 + address_size + 1:
            raise ValueError(f"{path}:{line_number}: truncated S-record")
        address = int.from_bytes(payload[1 : 1 + address_size], "big")
        records.append((address, payload[1 + address_size : -1]))
    if not eof_seen:
        raise ValueError(f"{path}: S-record end record is missing")
    return records


def _build_sections(records: list[tuple[int, bytes]]) -> list[FirmwareSection]:
    ordered = sorted(records, key=lambda item: item[0])
    merged: list[tuple[int, bytearray]] = []

    for address, payload in ordered:
        if not payload:
            continue
        offset = 0
        while offset < len(payload):
            chunk = payload[offset : offset + SECTION_CAPACITY]
            chunk_address = address + offset
            if merged:
                current_address, current_data = merged[-1]
                expected = current_address + len(current_data)
                if chunk_address < expected:
                    raise ValueError(f"overlapping firmware data at 0x{chunk_address:08X}")
                if chunk_address == expected and len(current_data) + len(chunk) <= SECTION_CAPACITY:
                    current_data.extend(chunk)
                    offset += len(chunk)
                    continue
            merged.append((chunk_address, bytearray(chunk)))
            offset += len(chunk)

    return [
        FirmwareSection(address, bytes(data), section_crc16(data))
        for address, data in merged
    ]
