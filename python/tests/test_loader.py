from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock

from canloader.firmware import FirmwareImage, FirmwareSection, section_crc16
from canloader.loader import CanLoader, LoaderError, LoaderTiming, discover_devices
from canloader.log import LoaderLog
from canloader.models import CanFrame
from canloader.protocol import (
    COMMAND_ENTER_LOAD,
    COMMAND_ENTER_TRANSMIT,
    COMMAND_EXIT_LOAD,
    COMMAND_EXIT_TRANSMIT,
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

    def __init__(self, net=0):
        self.net = net
        self.frames = []
        self.sent = []
        self.run_model = RUN_APPLICATION
        self.run_state = STATE_APP_RUNNING
        self.started = False
        self.closed = False
        self.app_minor_version = 4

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
            elif command == COMMAND_EXIT_TRANSMIT:
                self.set_state(RUN_APPLICATION, STATE_APP_RUNNING)
            elif command == COMMAND_RESET:
                self.app_minor_version = 5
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
                self.app_minor_version,
                0x03,
            )
        )
        can_id = (1 << 27) | (1 << 24) | (MESSAGE_SEARCH << 16) | (self.net << 8) | 0x50
        return CanFrame(can_id, data, extended=True)


class LoaderTests(unittest.TestCase):
    def test_bcmu_broadcast_uses_shared_boot_address_then_verifies_each_cluster(self):
        class Clusters(ScenarioBackend):
            def drain_frames(self):
                replies = []
                for frame in super().drain_frames():
                    for address in addresses:
                        ecu = address if frame.data[2] == RUN_APPLICATION else 0x50
                        replies.append(CanFrame((frame.can_id & ~0xff) | ecu, frame.data, extended=True))
                return replies

        data = bytes(range(12))
        section = FirmwareSection(0x1000, data, section_crc16(data))
        for addresses in ([81], [80, 81], list(range(80, 89))):
            with self.subTest(addresses=addresses):
                backend = Clusters()
                log = Mock()
                loader = CanLoader(backend, FirmwareImage(Path("test.hex"), (section,)), log,
                                   preferred_net=0, timing=LoaderTiming(response_timeout=0.1,
                                   final_section_timeout=0.1, reset_response_timeout=0.1))
                loader._sleep = lambda seconds: loader._pump()
                loader.run()
                commands = [f.data[1] for f in backend.sent if (f.can_id >> 16) & 255 == MESSAGE_HANDLE]
                self.assertEqual(commands, [COMMAND_ENTER_TRANSMIT, COMMAND_ENTER_LOAD, COMMAND_EXIT_LOAD,
                                            COMMAND_EXIT_TRANSMIT, COMMAND_RESET])
                self.assertTrue(all(f.can_id & 0xffff == 0xff for f in backend.sent
                                    if (f.can_id >> 16) & 255 != MESSAGE_SEARCH))
                self.assertEqual(set(addresses), {d.ecu for d in loader.devices.matching(0)})
                log.info.assert_any_call(f"After reset: {len(addresses)}/{len(addresses)} target devices confirmed online")

    def test_missing_cluster_after_exit_blocks_broadcast_reset(self):
        backend = ScenarioBackend()
        loader = CanLoader(backend, FirmwareImage(Path("test.hex"), ()), Mock(), preferred_net=0)
        loader._sleep = lambda seconds: loader._pump()
        with self.assertRaisesRegex(LoaderError, "Exit transmit: 1/2 confirmed.*81"):
            loader._finish_upgrade(0, {80, 81})
        self.assertFalse(any(f.data[1] == COMMAND_RESET for f in backend.sent))

    def test_discovery_keeps_same_address_on_both_networks_separate(self):
        class BothNetworks(ScenarioBackend):
            def send(self, frame, timeout=None):
                super().send(frame, timeout)
                self.frames.append(ScenarioBackend(net=1).status_frame())

        backend = BothNetworks()
        reported = []
        devices = discover_devices(backend, timeout=1.0,
                                   on_device=lambda device: reported.append((device.key, len(backend.sent))))
        self.assertEqual([(0, 0x50), (1, 0x50)], [device.key for device in devices])
        self.assertEqual([((0, 0x50), 1), ((1, 0x50), 1)], reported)
        self.assertEqual([0xFFFF, 0x00FF, 0x01FF], [frame.can_id & 0xFFFF for frame in backend.sent])
        self.assertTrue(all((frame.can_id >> 16) & 0xFF == MESSAGE_SEARCH for frame in backend.sent))

    def test_bmu_recovery_does_not_reset_bcmu(self):
        backend = ScenarioBackend(net=1)
        loader = CanLoader(backend, FirmwareImage(Path("firmware.hex"), ()), Mock(), preferred_net=1)
        loader._sleep = Mock()

        loader._recover_from_failure(1)

        control = [frame for frame in backend.sent if (frame.can_id >> 16) & 0xFF == MESSAGE_HANDLE]
        self.assertEqual([COMMAND_EXIT_LOAD] * 3 + [COMMAND_EXIT_TRANSMIT, COMMAND_RESET],
                         [frame.data[1] for frame in control])
        self.assertTrue(all(frame.can_id & 0xFFFF == 0x01FF for frame in control))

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
        backend = ScenarioBackend(net=1)
        loader = CanLoader(
            backend,
            firmware,
            LoaderLog(directory.name),
            preferred_net=1,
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
                mode_exit_delay=0,
                reset_settle_delay=0,
                reset_response_timeout=0.02,
            ),
        )

        loader.run()

        self.assertTrue(backend.started)
        self.assertTrue(backend.closed)
        message_types = [(frame.can_id >> 16) & 0xFF for frame in backend.sent]
        self.assertIn(MESSAGE_SECTION_START, message_types)
        self.assertIn(MESSAGE_SECTION_CRC, message_types)
        search_targets = {
            frame.can_id & 0xFFFF
            for frame, message_type in zip(backend.sent, message_types)
            if message_type == MESSAGE_SEARCH
        }
        self.assertEqual({0xFFFF}, search_targets)
        handle_commands = [
            frame.data[1]
            for frame in backend.sent
            if (frame.can_id >> 16) & 0xFF == MESSAGE_HANDLE
        ]
        self.assertEqual([COMMAND_EXIT_LOAD, COMMAND_EXIT_TRANSMIT, COMMAND_RESET], handle_commands[-3:])
        for frame, message_type in zip(backend.sent, message_types):
            if message_type != MESSAGE_SEARCH:
                self.assertEqual(0x01FF, frame.can_id & 0xFFFF)
        self.assertEqual(MESSAGE_SEARCH, (backend.sent[-1].can_id >> 16) & 0xFF)
        log = (Path(directory.name) / "canloader.log").read_text(encoding="utf-8")
        before_reset = next(line for line in log.splitlines() if "Before reset: net=1, addr=80" in line)
        after_reset = next(line for line in log.splitlines() if "After reset: net=1, addr=80" in line)
        self.assertIn("app=v3.4", before_reset)
        self.assertIn("app=v3.5", after_reset)
        self.assertIn("After reset: 1/1 target devices confirmed online", log)

    def test_target_still_in_transmit_mode_blocks_reset(self):
        class SecondTargetStaysInTransmit(ScenarioBackend):
            def drain_frames(self):
                frames = super().drain_frames()
                for frame in frames.copy():
                    data = bytearray(frame.data)
                    data[2], data[3] = RUN_TRANSMIT, STATE_TRANSMIT_APP
                    frames.append(CanFrame(frame.can_id + 1, data, extended=True))
                return frames

        backend = SecondTargetStaysInTransmit()
        loader = CanLoader(
            backend, FirmwareImage(Path("firmware.hex"), ()), Mock(),
            timing=LoaderTiming(mode_exit_delay=0),
        )
        with self.assertRaisesRegex(LoaderError, r"Exit transmit: 1/2 confirmed.*81"):
            loader._finish_upgrade(0, {0x50, 0x51})
        self.assertFalse(any(frame.data[1] == COMMAND_RESET for frame in backend.sent))

    def test_missing_post_reset_reply_does_not_use_pre_reset_version(self):
        class OfflineAfterReset(ScenarioBackend):
            reset = False

            def send(self, frame, timeout=None):
                super().send(frame, timeout)
                if (frame.can_id >> 16) & 0xFF == MESSAGE_HANDLE and frame.data[1] == COMMAND_RESET:
                    self.reset = True
                if self.reset:
                    self.frames.clear()

        backend = OfflineAfterReset()
        log = Mock()
        loader = CanLoader(
            backend, FirmwareImage(Path("firmware.hex"), ()), log,
            timing=LoaderTiming(mode_exit_delay=0, reset_settle_delay=0, reset_response_timeout=0.02),
        )
        with self.assertRaisesRegex(LoaderError, r"Post-reset application versions not confirmed.*80"):
            loader._finish_upgrade(0, {0x50})
        log.info.assert_any_call("After reset: 0/1 target devices confirmed online")
        self.assertEqual(1, sum(frame.data[1] == COMMAND_RESET for frame in backend.sent))

    def test_last_section_waits_for_all_target_flash_results(self):
        backend = ScenarioBackend()
        backend.set_state(RUN_LOAD, STATE_FLASH_OK)
        loader = CanLoader(
            backend, FirmwareImage(Path("firmware.hex"), ()), Mock(),
            timing=LoaderTiming(check_delay=0.001),
        )
        with self.assertRaisesRegex(LoaderError, "timed out waiting for BMS section result"):
            loader._wait_section_outcome(0, 0.02, {0x50, 0x51})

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
