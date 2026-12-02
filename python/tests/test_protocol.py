import unittest

from canloader.models import CanFrame
from canloader.protocol import (
    COMMAND_ENTER_LOAD,
    MESSAGE_HANDLE,
    MESSAGE_SEARCH,
    enter_load,
    parse_device_status,
    search_device,
    section_data,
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
        frame = section_data(0, 0xFF, bytes(range(10)), 6, 4)
        self.assertEqual(6, frame.data[0])
        self.assertEqual(0x50, frame.data[1])
        self.assertEqual(bytes((6, 7, 8, 9)), frame.data[2:6])
        self.assertEqual(6, frame.dlc)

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
