import unittest

from canloader.models import CanFrame
from canloader.protocol import (
    COMMAND_ENTER_LOAD,
    MESSAGE_HANDLE,
    MESSAGE_SEARCH,
    enter_load,
    parse_device_status,
    search_device,
    section_crc,
    section_data,
    section_start,
)


class ProtocolTests(unittest.TestCase):
    def test_search_uses_extended_broadcast_id(self):
        frame = search_device()
        self.assertEqual(0x09E6FFFF, frame.can_id)
        self.assertTrue(frame.extended)
        self.assertEqual(bytes(8), frame.data)

    def test_enter_load_carries_little_endian_section_count(self):
        frame = enter_load(0, 0xFF, 0x0102)
        self.assertEqual(0x09E000FF, frame.can_id)
        self.assertEqual(COMMAND_ENTER_LOAD, frame.data[1])
        self.assertEqual(0x02, frame.data[3])
        self.assertEqual(0x01, frame.data[4])

    def test_section_data_encodes_length_and_offset(self):
        section = bytes(range(256)) + bytes(range(8))
        full = section_data(0, 0xFF, section, 255, 5)
        self.assertEqual(0x09E200FF, full.can_id)
        self.assertEqual(bytes.fromhex("FF 50 FF 00 01 02 03 00"), full.data)
        tail = section_data(0, 0xFF, section, 260, 4)
        self.assertEqual(bytes.fromhex("04 41 04 05 06 07 00 00"), tail.data)
        self.assertEqual(8, tail.dlc)

    def test_section_crc_is_little_endian_in_header_and_trailer(self):
        header = section_start(0, 0x50, 0x08008800, 1024, 0x4C20)
        self.assertEqual(0x09E10050, header.can_id)
        self.assertEqual(bytes.fromhex("00 88 00 08 00 04 20 4C"), header.data)
        trailer = section_crc(0, 0x50, False, 0x4C20)
        self.assertEqual(0x09E40050, trailer.can_id)
        self.assertEqual(bytes.fromhex("01 20 4C 00 00 00 00 00"), trailer.data)
        self.assertEqual(0xFF, section_crc(0, 0x50, True, 0x4C20).data[0])

    def test_device_status_uses_java_byte_order_for_versions(self):
        frame = CanFrame(
            0x09E60050,
            bytes((2, 1, 0, 2, 0x34, 0x12, 0x78, 0x56)),
            extended=True,
        )
        device = parse_device_status(frame)
        self.assertIsNotNone(device)
        self.assertEqual((0, 0x50), device.key)
        self.assertEqual(0x1234, device.boot_version)
        self.assertEqual(0x5678, device.app_version)
        self.assertEqual(MESSAGE_SEARCH, (frame.can_id >> 16) & 0xFF)


if __name__ == "__main__":
    unittest.main()
