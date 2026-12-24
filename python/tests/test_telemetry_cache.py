import unittest
from unittest.mock import patch

from canloader.telemetry_cache import DeltaStream


class DeltaTests(unittest.TestCase):
    def test_only_latest_changes_and_expiry(self):
        stream = DeltaStream()
        frame = 0x0C50FF59
        with patch("canloader.telemetry_cache.time.monotonic", return_value=0):
            stream.put(frame, bytes.fromhex("010300"))
            stream.put(frame, bytes.fromhex("010301"))
        self.assertEqual(stream.batch(1, True)["frames"], [[frame, "010301"]])
        self.assertEqual(stream.batch(6, True)["frames"], [])
        self.assertEqual(stream.batch(180, True)["expired"], [(80, 89, 3, 1)])
        self.assertFalse(stream.cache)

    def test_limit(self):
        stream = DeltaStream()
        for i in range(10001):
            stream.put(0x0C50FF00 + i // 256, bytes((1, i % 256, 7)))
        self.assertEqual(len(stream.cache), 10000)
        self.assertNotIn((80, 0, 0, 1), stream.cache)

    @patch.dict("os.environ", {"CANLOADER_REFRESH": "30"})
    def test_idle_30s_and_eof(self):
        with patch("canloader.telemetry_cache.time.monotonic", return_value=0):
            stream = DeltaStream()
        with patch("select.select", return_value=([], [], [])), patch("builtins.print") as out:
            for t in (1, 21, 30, 31):
                with patch("canloader.telemetry_cache.time.monotonic", return_value=t):
                    self.assertTrue(stream.tick(True))
            self.assertEqual(out.call_count, 2)
        with patch("select.select", return_value=([0], [], [])), patch("os.read", return_value=b""):
            self.assertFalse(stream.tick(True))

    def test_streams_are_independent(self):
        a, b = DeltaStream(), DeltaStream()
        a.put(0x0C50FF59, bytes.fromhex("010307"))
        self.assertFalse(b.cache)
        self.assertEqual(len(a.cache), 1)
