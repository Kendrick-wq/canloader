"""BCMU work-state controls carried on object dictionary index 70."""

from __future__ import annotations
from .models import CanFrame


WORK_STATE_CODES = {
    "release-discharge-limit": 7,
    "release-charge-limit": 9,
    "restore-charge-limit": 8,
    "restore-discharge-limit": 6,
    "software-reset": 5,
}
BROADCAST = 0xFF


def work_state_frame(action: str, address: int | None) -> CanFrame:
    if not isinstance(action, str) or action not in WORK_STATE_CODES:
        raise ValueError("Unknown BCMU work-state command.")
    if address is not None and (type(address) is not int or not 0x50 <= address <= 0x58):
        raise ValueError("Select BCMU address 80–88 or broadcast.")
    destination = BROADCAST if address is None else address
    can_id = (2 << 25) | (0xC8 << 16) | (destination << 8) | 70
    return CanFrame(can_id, bytes((0xC1, 0, WORK_STATE_CODES[action], 0)), extended=True)
