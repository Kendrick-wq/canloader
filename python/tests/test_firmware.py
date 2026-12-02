from pathlib import Path
import tempfile
import unittest

from canloader.firmware import SECTION_CAPACITY, modbus_crc, parse_firmware


class FirmwareTests(unittest.TestCase):
    def write_hex(self, *lines: str) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "firmware.hex"
        path.write_text("\n".join((*lines, ":00000001FF", "")) + "\n", encoding="ascii")
        return path

    def test_modbus_crc_matches_standard_vector(self):
        self.assertEqual(0x4B37, modbus_crc(b"123456789"))

    def test_merges_contiguous_intel_hex_records(self):
        image = parse_firmware(
            self.write_hex(
                ":03000000010203F7",
                ":020003000405F2",
            )
        )

        self.assertEqual(1, image.section_count)
        section = image.sections[0]
        self.assertEqual(0, section.start_address)
        self.assertEqual(b"\x01\x02\x03\x04\x05", section.data)
        self.assertEqual(modbus_crc(section.data), section.crc)

    def test_rejects_bad_intel_hex_checksum(self):
        with self.assertRaisesRegex(ValueError, "checksum"):
            parse_firmware(self.write_hex(":03000000010203F6"))

    def test_section_capacity_is_1024_bytes(self):
        self.assertEqual(1024, SECTION_CAPACITY)

    def test_reads_s1_records(self):
        def record(kind: str, address: int, data: bytes) -> str:
            payload = bytes((len(data) + 3,)) + address.to_bytes(2, "big") + data
            checksum = (0xFF - (sum(payload) & 0xFF)) & 0xFF
            return "S1" + (payload + bytes((checksum,))).hex().upper()

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "firmware.s19"
        path.write_text(
            record("S1", 0x1000, b"\x10\x20\x30")
            + "\nS9030000FC\n",
            encoding="ascii",
        )

        image = parse_firmware(path)
        self.assertEqual(0x1000, image.sections[0].start_address)
        self.assertEqual(b"\x10\x20\x30", image.sections[0].data)


if __name__ == "__main__":
    unittest.main()
