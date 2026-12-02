"""BMS CAN loader protocol converted from the Java implementation."""

from __future__ import annotations

from .models import CanFrame


MESSAGE_HANDLE = 0xE0
MESSAGE_SECTION_START = 0xE1
MESSAGE_SECTION_DATA = 0xE2
MESSAGE_SECTION_RETRY = 0xE3
MESSAGE_SECTION_CRC = 0xE4
MESSAGE_ROUTER = 0xE5
MESSAGE_SEARCH = 0xE6

COMMAND_RESET_NETWORK = 1
COMMAND_RESET = 2
COMMAND_ENTER_LOAD = 3
COMMAND_EXIT_LOAD = 4
COMMAND_ENTER_TRANSMIT = 5
COMMAND_EXIT_TRANSMIT = 6

RUN_TRANSMIT = 0
RUN_LOAD = 1
RUN_APPLICATION = 2

STATE_TRANSMIT_NO_APP = 0
STATE_TRANSMIT_APP = 1
STATE_LOAD_READY = 2
STATE_LOAD_PREPARE_FAILED = 3
STATE_LOAD_PREPARED = 4
STATE_LOAD_TRANSMITTING = 5
STATE_LOAD_TRANSMIT_FAILED = 6
STATE_LOAD_TRANSMIT_OK = 7
STATE_FLASH_FAILED = 8
STATE_FLASH_OK = 9
STATE_APP_RUNNING = 10


def _extended_loader_id(net: int, ecu: int, message_type: int) -> int:
    return (
        (1 << 27)
        | (1 << 24)
        | ((message_type & 0xFF) << 16)
        | ((net & 0xFF) << 8)
        | (ecu & 0xFF)
    )


def search_device(net: int = 0xFF, ecu: int = 0xFF) -> CanFrame:
    return CanFrame.data_frame(_extended_loader_id(net, ecu, MESSAGE_SEARCH), bytes(8))


def enter_transmit(net: int = 0, ecu: int = 0xFF) -> CanFrame:
    return _handle_command(net, ecu, COMMAND_ENTER_TRANSMIT)


def exit_transmit(net: int = 0, ecu: int = 0xFF) -> CanFrame:
    return _handle_command(net, ecu, COMMAND_EXIT_TRANSMIT)


def enter_load(net: int, ecu: int, section_count: int) -> CanFrame:
    data = bytearray(8)
    data[0] = 1
    data[1] = COMMAND_ENTER_LOAD
    data[3] = section_count & 0xFF
    data[4] = (section_count >> 8) & 0xFF
    return CanFrame.data_frame(_extended_loader_id(net, ecu, MESSAGE_HANDLE), data)


def exit_load(net: int = 0xFF, ecu: int = 0xFF) -> CanFrame:
    return _handle_command(net, ecu, COMMAND_EXIT_LOAD)


def reset_devices() -> CanFrame:
    return _handle_command(0xFF, 0xFF, COMMAND_RESET)


def section_start(
    net: int,
    ecu: int,
    start_address: int,
    length: int,
    crc: int,
) -> CanFrame:
    data = bytearray(8)
    data[0] = start_address & 0xFF
    data[1] = (start_address >> 8) & 0xFF
    data[2] = (start_address >> 16) & 0xFF
    data[3] = (start_address >> 24) & 0xFF
    data[4] = length & 0xFF
    data[5] = (length >> 8) & 0xFF
    data[6] = crc & 0xFF
    data[7] = (crc >> 8) & 0xFF
    return CanFrame.data_frame(_extended_loader_id(net, ecu, MESSAGE_SECTION_START), data)


def section_data(
    net: int,
    ecu: int,
    section: bytes,
    index: int,
    length: int,
) -> CanFrame:
    if not 0 <= length <= 5:
        raise ValueError("one section data frame carries at most five bytes")
    if index < 0 or index + length > len(section):
        raise ValueError("section data range is invalid")

    data = bytearray(8)
    data[0] = index & 0xFF
    data[1] = ((length << 4) & 0xF0) | ((index >> 8) & 0x0F)
    data[2 : 2 + length] = section[index : index + length]
    return CanFrame.data_frame(_extended_loader_id(net, ecu, MESSAGE_SECTION_DATA), data)


def section_crc(net: int, ecu: int, is_last: bool, crc: int) -> CanFrame:
    data = bytearray(8)
    data[0] = 0xFF if is_last else 1
    data[1] = crc & 0xFF
    data[2] = (crc >> 8) & 0xFF
    return CanFrame.data_frame(_extended_loader_id(net, ecu, MESSAGE_SECTION_CRC), data)


def bcmu_service_control(start: bool) -> CanFrame:
    data = bytearray(8)
    data[0] = 0xAA if start else 0x55
    return CanFrame(0x750, data, extended=False)


def parse_device_status(frame: CanFrame):
    if frame.extended is False or frame.dlc < 8:
        return None
    message_type = (frame.can_id >> 16) & 0xFF
    if message_type != MESSAGE_SEARCH:
        return None

    data = frame.data
    from .models import Device

    return Device(
        net=(frame.can_id >> 8) & 0xFF,
        ecu=frame.can_id & 0xFF,
        chip_type=data[0],
        can_num=data[1],
        run_model=data[2],
        run_state=data[3],
        boot_version=data[4] | (data[5] << 8),
        app_version=data[6] | (data[7] << 8),
    )


def _handle_command(net: int, ecu: int, command: int) -> CanFrame:
    data = bytearray(8)
    data[0] = 1
    data[1] = command
    return CanFrame.data_frame(_extended_loader_id(net, ecu, MESSAGE_HANDLE), data)
