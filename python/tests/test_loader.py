from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from canloader.firmware import FirmwareImage, FirmwareSection, section_crc16
from canloader.loader import CanLoader, LoaderTiming
from canloader.log import LoaderLog
from canloader.models import CanFrame
from canloader.protocol import (
    COMMAND_ENTER_LOAD,
    COMMAND_ENTER_TRANSMIT,
    COMMAND_EXIT_LOAD,
    COMMAND_RESET,
    MESSAGE_HANDLE,
    MESSAGE_SEARCH,
    MESSAGE_SECTION_CRC,
    MESSAGE_SECTION_START,
    RUN_APPLICATION,
    RUN_LOAD,
    RUN_TRANSMIT,
    STATE_APP_RUNNING,
    STATE_FLASH_OK,
    STATE_LOAD_PREPARED,
    STATE_LOAD_READY,
    STATE_LOAD_TRANSMITTING,
    STATE_LOAD_TRANSMIT_OK,
    STATE_TRANSMIT_APP,
)


class ScenarioBackend:
    status = SimpleNamespace(
        rx_ready=True,
        rx_diag=0x8000,
        tx_ready=True,
        rx_bus_off=False,
        rx_overrun=False,
    )

    def __init__(self):
        self.frames = []
        self.sent = []
        self.run_model = RUN_APPLICATION
        self.run_state = STATE_APP_RUNNING
        self.started = False
        self.closed = False

    def start(self):
        self.started = True

    def close(self):
        self.closed = True

    def drain_frames(self):
        frames, self.frames = self.frames, []
        return frames

    def send(self, frame, timeout=None):
        self.sent.append(frame)
        message_type = (frame.can_id >> 16) & 0xFF
        if message_type == MESSAGE_HANDLE:
            command = frame.data[1]
            if command == COMMAND_ENTER_TRANSMIT:
                self.set_state(RUN_TRANSMIT, STATE_TRANSMIT_APP)
            elif command == COMMAND_ENTER_LOAD:
                self.set_state(RUN_LOAD, STATE_LOAD_READY)
            elif command == COMMAND_EXIT_LOAD:
                self.set_state(RUN_TRANSMIT, STATE_TRANSMIT_APP)
            elif command == COMMAND_RESET:
                self.set_state(RUN_APPLICATION, STATE_APP_RUNNING)
        elif message_type == MESSAGE_SECTION_START:
            self.set_state(RUN_LOAD, STATE_LOAD_PREPARED)
        elif message_type == MESSAGE_SECTION_CRC:
            if frame.data[0] == 0xFF:
                self.set_state(RUN_LOAD, STATE_FLASH_OK)
            else:
                self.set_state(RUN_LOAD, STATE_LOAD_TRANSMIT_OK)
        elif message_type == MESSAGE_SEARCH:
            self.frames.append(self.status_frame())

    def set_state(self, run_model, run_state):
        self.run_model, self.run_state = run_model, run_state
        self.frames.append(self.status_frame())

    def status_frame(self):
        data = bytes(
            (
                1,
                0,
                self.run_model,
                self.run_state,
                0x02,
                0x01,
                0x04,
                0x03,
            )
        )
        can_id = (1 << 27) | (1 << 24) | (MESSAGE_SEARCH << 16) | 0x50
        return CanFrame(can_id, data, extended=True)


class LoaderTests(unittest.TestCase):
    def test_stages_section_before_header_and_commits_after_ready(self):
        events = []

        class BatchBackend(ScenarioBackend):
            def stage_batch(self, frames):
                events.append(("stage", len(frames)))
                return frames

            def send_staged_batch(self, frames, timeout=None):
                events.append(("commit", self.run_state))
                if len(frames) != 3:
                    raise AssertionError("expected three frames")

            def send(self, frame, timeout=None):
                if (frame.can_id >> 16) & 0xFF == MESSAGE_SECTION_START:
                    events.append(("header", None))
                super().send(frame, timeout)

        with tempfile.TemporaryDirectory() as directory:
            data = bytes(range(12))
            section = FirmwareSection(0x1000, data, section_crc16(data))
            backend = BatchBackend()
            loader = CanLoader(
                backend,
                FirmwareImage(Path("firmware.hex"), (section,)),
                LoaderLog(directory),
                timing=LoaderTiming(broadcast_delay=0, check_delay=0),
            )
            loader._flash_section(0, section, is_last=False)

        self.assertEqual(
            [("stage", 3), ("header", None), ("commit", STATE_LOAD_PREPARED)],
            events,
        )

    def test_happy_path_uses_transactional_plc_backend(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        data = bytes(range(12))
        firmware = FirmwareImage(
            Path("firmware.hex"),
            (FirmwareSection(0x1000, data, section_crc16(data)),),
        )
        backend = ScenarioBackend()
        loader = CanLoader(
            backend,
            firmware,
            LoaderLog(directory.name),
            preferred_net=0,
            timing=LoaderTiming(
                response_timeout=0.4,
                section_timeout=0.5,
                final_section_timeout=0.5,
                section_send_delay=0,
                broadcast_delay=0,
                check_delay=0,
                final_flash_wait=0,
                load_settle_delay=0,
                max_section_retries=2,
            ),
        )

        loader.run()

        self.assertTrue(backend.started)
        self.assertTrue(backend.closed)
        message_types = [(frame.can_id >> 16) & 0xFF for frame in backend.sent]
        self.assertIn(MESSAGE_SECTION_START, message_types)
        self.assertIn(MESSAGE_SECTION_CRC, message_types)
        handle_commands = [
            frame.data[1]
            for frame in backend.sent
            if (frame.can_id >> 16) & 0xFF == MESSAGE_HANDLE
        ]
        self.assertTrue(
            any(
                (frame.can_id >> 16) & 0xFF == MESSAGE_HANDLE
                and frame.data[1] == COMMAND_RESET
                for frame in backend.sent
            )
        )
        self.assertEqual(MESSAGE_SEARCH, (backend.sent[-1].can_id >> 16) & 0xFF)

    def test_transmitting_state_requests_crc_resend(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        firmware = FirmwareImage(
            Path("firmware.hex"), (FirmwareSection(0, b"\x01", section_crc16(b"\x01")),)
        )
        backend = ScenarioBackend()
        backend.set_state(RUN_LOAD, STATE_LOAD_TRANSMITTING)
        loader = CanLoader(
            backend,
            firmware,
            LoaderLog(directory.name),
            preferred_net=0,
            timing=LoaderTiming(check_delay=0),
        )

        self.assertEqual("crc", loader._wait_section_outcome(0, 0.2))


if __name__ == "__main__":
    unittest.main()
