import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root.parent / "python")]
from app import DeviceConnection, MaintenanceJob


class MaintenanceReconnectTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0
        self.device = DeviceConnection("plc:2222", "test")
        self.device.client = Mock()
        self.server = Mock(device=self.device)
        with patch("app.Thread"):
            self.job = MaintenanceJob(self.server, self.device, "exit")
        for target, replacement in [
            ("app.time.monotonic", lambda: self.clock),
            ("app.time.sleep", self.sleep),
            ("app.select_driver", lambda *_: (None, "CanDuplex")),
        ]:
            p = patch(target, replacement)
            p.start()
            self.addCleanup(p.stop)

    def sleep(self, seconds):
        self.clock += seconds

    def test_delayed_reset_both_modes(self):
        for action, name in (("exit", "pms_hcp3"), ("enter", "CanDuplex")):
            with self.subTest(action=action):
                self.job.action = action
                self.clock = 0
                self.job.recovery_deadline = None
                old = self.device.client
                client = Mock()
                def probe(*args, **kwargs):
                    if self.clock == 7:
                        raise ConnectionResetError()
                    return 0, "", ""
                self.job.command = probe
                self.server.reset_mock()
                with patch("app.connect", side_effect=[ConnectionRefusedError(), client]) as connect, \
                        patch("app.active_project_name", return_value=name):
                    self.job.verify_switch()
                self.assertIs(self.device.client, client)
                self.assertEqual(connect.call_count, 2)
                connect.assert_called_with("plc:2222", "test")
                old.close.assert_called_once()
                self.assertEqual(self.device.pms_mode, action == "exit")
                self.server.start_viewer_reader.assert_called_once()
                self.assertGreaterEqual(self.clock, 15)

    def test_start_reply_lost_does_not_repeat_start(self):
        self.job.command = Mock(side_effect=[EOFError(), (0, "", "")])
        with patch("app.connect", return_value=Mock()):
            self.job.start_runtime()
        self.assertEqual(self.job.command.call_count, 2)
        self.assertIn("test -S", self.job.command.call_args.args[0])

    def test_timeout(self):
        with patch("app.connect", side_effect=ConnectionRefusedError()), patch("app.logging.warning"):
            with self.assertRaisesRegex(RuntimeError, "manually"):
                self.job.recover_ssh()
        self.assertEqual(self.clock, 60)
        self.assertEqual(self.device.state, "dropped")

    def test_wrong_project_not_accepted(self):
        self.job.command = Mock(return_value=(0, "", ""))
        with patch("app.active_project_name", return_value="CanDuplex"):
            with self.assertRaisesRegex(RuntimeError, "Unexpected PLC project"):
                self.job.verify_switch()
        self.server.start_viewer_reader.assert_not_called()
