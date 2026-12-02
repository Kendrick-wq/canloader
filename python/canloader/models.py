"""Core CAN and device models."""

from __future__ import annotations

from dataclasses import dataclass


STANDARD_ID_MASK = 0x7FF
EXTENDED_ID_MASK = 0x1FFFFFFF
MAX_DATA_LENGTH = 8


@dataclass(frozen=True, slots=True)
class CanFrame:
    can_id: int
    data: bytes = b""
    extended: bool = False
    remote: bool = False

    def __post_init__(self) -> None:
        maximum = EXTENDED_ID_MASK if self.extended else STANDARD_ID_MASK
        if not 0 <= self.can_id <= maximum:
            raise ValueError("CAN ID is outside the selected frame format")
        if len(self.data) > MAX_DATA_LENGTH:
            raise ValueError("classical CAN payload cannot exceed 8 bytes")
        object.__setattr__(self, "data", bytes(self.data))

    @classmethod
    def data_frame(cls, can_id: int, data: bytes = b"") -> "CanFrame":
        return cls(can_id, data, extended=can_id > STANDARD_ID_MASK)

    @property
    def dlc(self) -> int:
        return len(self.data)


@dataclass(slots=True)
class Device:
    net: int
    ecu: int
    chip_type: int
    can_num: int
    run_model: int
    run_state: int
    boot_version: int
    app_version: int

    @property
    def key(self) -> tuple[int, int]:
        return self.net, self.ecu

    @property
    def boot_version_text(self) -> str:
        return f"v{(self.boot_version >> 8) & 0xFF}.{self.boot_version & 0xFF}"

    @property
    def app_version_text(self) -> str:
        return f"v{(self.app_version >> 8) & 0xFF}.{self.app_version & 0xFF}"
