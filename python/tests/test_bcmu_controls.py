from collections import deque
import unittest

from canloader.models import CanFrame
from canloader.telemetry import adsc_query_length, query_frame, read_configured_cell_layout
from canloader.work_state import work_state_frame


class WorkStateTests(unittest.TestCase):
    def test_firmware_codes_and_unicast_address(self):
        commands = (
            ("release-discharge-limit", 7), ("release-charge-limit", 9),
            ("restore-charge-limit", 8), ("restore-discharge-limit", 6),
            ("software-reset", 5),
        )
        for name, code in commands:
            with self.subTest(name=name):
                self.assertEqual(work_state_frame(name, 0x50),
                                 CanFrame(0x04C85046, bytes((0xC1, 0, code, 0)), extended=True))

    def test_software_reset_broadcast_and_exact_target_validation(self):
        self.assertEqual(work_state_frame("software-reset", None),
                         CanFrame(0x04C8FF46, bytes.fromhex("C1 00 05 00"), extended=True))
        with self.assertRaises(ValueError):
            work_state_frame("software-reset", 0x59)
        with self.assertRaises(ValueError):
            work_state_frame("clear-faults", 0x50)


class AdscQueryTests(unittest.TestCase):
    def test_query_is_limited_to_the_configured_bank(self):
        count = adsc_query_length(160, 0, 252, 20)
        self.assertEqual(query_frame(160, 0, count, 80),
                         CanFrame(0x10FF50A0, bytes.fromhex("00 00 14"), extended=True))
        self.assertEqual(adsc_query_length(161, 0, 252, 280), 28)
        self.assertEqual(adsc_query_length(160, 250, 8, 280), 2)
        with self.assertRaises(ValueError):
            adsc_query_length(161, 0, 252, 20)

    def test_cell_layout_comes_from_the_selected_cluster_query_reply(self):
        class FakeCan:
            frames = deque([
                CanFrame(0x1251FF64, bytes.fromhex("C3 09 10 00 08 00 20 00"), extended=True),
                CanFrame(0x0C50FF64, bytes.fromhex("C3 09 20 00 08 00 50 00"), extended=True),
                CanFrame(0x1250FF64, bytes.fromhex("C3 09 14 00 08 00 28 00"), extended=True),
            ])

            def drain_frames(self):
                pass

            def send(self, frame, timeout):
                self.sent = frame

            def wait_for_frame(self, timeout):
                return self.frames.popleft() if self.frames else None

        can = FakeCan()
        self.assertEqual(read_configured_cell_layout(can, 80), (20, 40))
        self.assertEqual(can.sent, CanFrame(0x10FF5064, bytes.fromhex("00 09 03"), extended=True))
