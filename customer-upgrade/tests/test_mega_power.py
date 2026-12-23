import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root.parent / "python")]

from app import DeviceConnection, Handler, MEGA_COUPLERS
from live_data import decode_frame, index_fields
from mega_power import StationReader, inspect_station
from mega_read_pb2 import ReadResponse


def sample(counter=1, off=False):
    payload = bytes.fromhex("830319001a001b00")
    frame = {"structure": {"elements": [
        {"flag": True}, {"int_value": 0x1050FF59}, {"short_value": 8},
        {"count": counter}, {"flag": True}, {"flag": False},
        {"array": {"elements": [{"byte_value": b} for b in payload]}},
    ]}}
    return ReadResponse(items=[{"value": value} for value in [
        {"flag": True}, {"count": counter}, {"short_value": 0},
        {"array": {"elements": [frame, {}]}}, {"flag": off},
    ]])


class MegaTests(unittest.TestCase):
    def test_analog_slot_never_reads_can(self):
        with patch("mega_power.StationReader") as reader:
            reader.return_value.identity.side_effect = ["AXL F AI2 AO2 1H", "2702072"]
            result = inspect_station(Mock(), "21")
            self.assertFalse(result["ready"])
            self.assertEqual(result["reason"], "module")
            self.assertIn("2702072", result["platform"])
            reader.return_value.snapshot.assert_not_called()

    def test_missing_interface(self):
        with patch("mega_power.StationReader") as reader:
            reader.return_value.identity.side_effect = ["AXL F IF CAN 1H", "2702668"]
            reader.return_value.snapshot.side_effect = RuntimeError("missing")
            self.assertEqual(inspect_station(Mock(), "21")["reason"], "interface")

    def test_ring_to_template(self):
        reader = StationReader.__new__(StationReader)
        reader.previous = None
        reader.read = Mock(side_effect=[sample(0xffffffff), sample(), sample(), sample(2, True), sample(6)])
        self.assertEqual(reader.snapshot()["frames"], [])
        (can_id, data), = reader.snapshot()["frames"]
        fields = index_fields({"mainIndices": [{"index": "89", "fields": [
            {"sub": "3-5", "type": "U16"}]}]})
        self.assertEqual(decode_frame(fields, can_id, bytes.fromhex(data)),
                         (80, {"89:3": "25", "89:4": "26", "89:5": "27"}))
        self.assertEqual(reader.snapshot()["frames"], [])
        self.assertEqual(reader.snapshot(), {"ready": False, "frames": []})
        with self.assertRaisesRegex(RuntimeError, "overrun"):
            reader.snapshot()

    def test_invalid_coupler_is_rejected(self):
        handler = Mock()
        Handler.connect_device(handler, dict(project="mega", bus="24", address="192.168.20.12", password="demo"))
        self.assertEqual(handler.send_json.call_args.args[0], 400)

    def test_mega_connects_before_coupler_is_selected(self):
        handler = Mock()
        handler.server.device = None
        handler.server.busy.return_value = False
        handler.server.debug_login = None
        handler.server.lock = threading.RLock()
        with patch("app.DeviceConnection") as device, patch("app.Thread"):
            Handler.connect_device(handler, dict(project="mega", address="192.168.20.12", password="demo"))
        device.assert_called_once_with("192.168.20.12", "demo", "mega", None)
        self.assertEqual(handler.send_json.call_args.args[0], 202)
        self.assertIsNone(handler.send_json.call_args.args[1]["bus"])

    def test_coupler_selects_can_channel_prefix(self):
        self.assertEqual(MEGA_COUPLERS["21"], ("bess1", "Arp.Plc.Eclr/main12."))
        self.assertEqual(MEGA_COUPLERS["22"], ("bess2", "Arp.Plc.Eclr/main13."))
        self.assertEqual(MEGA_COUPLERS["23"], ("bess3", "Arp.Plc.Eclr/main14."))
        for bus, (_, prefix) in MEGA_COUPLERS.items():
            device = DeviceConnection("192.168.20.12", "demo", "mega", bus)
            self.assertEqual(device.can_prefix, prefix)
        self.assertEqual(DeviceConnection("192.168.1.12", "demo", "hyper").can_prefix,
                         "Arp.Plc.Eclr/main12.")

    def test_only_admin_can_deploy_mega(self):
        handler = Mock(path="/environment/deploy", VIEWER_POST=Handler.VIEWER_POST)
        handler.server.device.project = "mega"
        handler.server.operator.authorized.return_value = False
        Handler.do_POST(handler)
        self.assertEqual(handler.send_json.call_args.args[0], 403)
        handler.server.deploy_environment.assert_not_called()
        handler.server.operator.authorized.return_value = True
        Handler.do_POST(handler)
        self.assertEqual(handler.send_json.call_args.args[0], 202)
        handler.server.deploy_environment.assert_called_once()
