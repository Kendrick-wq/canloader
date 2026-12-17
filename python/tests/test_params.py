from collections import deque
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from canloader.models import CanFrame
from canloader.params import ParamChannel, build_write_frames, run


def reply(can_id, data):
    return CanFrame(can_id, bytes.fromhex(data), extended=True)


class FakeCan:
    def __init__(self, replies, queued=()):
        self.replies = replies
        self.incoming = deque(queued)
        self.sent = []

    def send(self, frame, timeout):
        self.sent.append(frame)
        self.incoming.extend(self.replies)

    def drain_frames(self):
        frames = list(self.incoming)
        self.incoming.clear()
        return frames

    def wait_for_frame(self, timeout):
        return self.incoming.popleft() if self.incoming else None


class ParameterModeTests(unittest.TestCase):
    ack = reply(0x0650C80B, "C1 00 FF 00")
    ready = reply(0x1250C80C, "C1 00 01")

    def channel(self, replies, queued=()):
        channel = ParamChannel(0x50, "", 1.5, dry_run=True)
        channel.dry_run = False
        channel.can = FakeCan(replies, queued)
        return channel

    def test_enter_accepts_unicast_confirmation_and_ready_in_same_read(self):
        channel = self.channel([self.ack, self.ready])
        channel.enter_config()
        self.assertEqual(channel.can.sent, [reply(0x04C8500B, "C1 00 FF 00")])

    def test_enter_accepts_legacy_alternate_status_index(self):
        channel = self.channel([self.ack, reply(0x0C50FF0D, "C1 00 01")])
        channel.enter_config()

    def test_enter_rejects_confirmation_from_another_cluster_or_request_echo(self):
        channel = self.channel([reply(0x0651C80B, "C1 00 FF 00"),
                                reply(0x04C8500B, "C1 00 FF 00"), self.ready])
        with self.assertRaisesRegex(TimeoutError, "acknowledge"):
            channel.enter_config()

    def test_enter_requires_fresh_ready_status_from_target(self):
        channel = self.channel([self.ack, reply(0x1251C80C, "C1 00 01")], queued=[self.ready])
        with self.assertRaisesRegex(TimeoutError, "configuration idle"):
            channel.enter_config()

    def test_exit_requires_device_state(self):
        ack = reply(0x0650C80B, "C1 00 00 FF")
        with self.assertRaises(TimeoutError):
            self.channel([ack]).exit_config()
        self.channel([ack, reply(0x1250C80C, "C1 00 00")]).exit_config()

    def test_write_fragment_headers_and_data(self):
        for size in [*range(2, 25, 2), 28]:
            packet = bytes(range(size + 2))
            frames = build_write_frames(1220, size, packet)
            self.assertEqual(b"".join(f[2:] for f in frames), bytes((196, 4, size)) + packet)
            for i, frame in enumerate(frames):
                self.assertEqual(frame[1], i * 6)
                self.assertEqual(frame[0] & 63, len(frame) - 2)
                self.assertEqual(frame[0] >> 6, 1 if i == 0 else 2 if i == len(frames)-1 else 0)
        self.assertEqual(build_write_frames(1220, 18, bytes(20))[-1][:2], bytes.fromhex("85 12"))

    def test_write_requires_ready_complete_idle_in_sequence(self):
        ack = reply(0x0650C80B, "C3 01 02 00 C4 04 12 00")
        ready = reply(0x1250C80C, "C1 00 04")
        done = reply(0x1250C80C, "C1 00 06")
        busy = reply(0x1250C80C, "C1 01 02")
        channel = self.channel([ack, busy])
        with self.assertRaisesRegex(RuntimeError, "busy"):
            channel.write_segment(1220, bytes(18))
        self.assertEqual(len(channel.can.sent), 1)
        for statuses in [[], [done], [self.ready]]:
            with self.assertRaises(TimeoutError):
                self.channel([ack, ready, *statuses]).write_segment(1220, bytes(18))
        channel = self.channel([ack, ready, done, self.ready])
        channel.write_segment(1220, bytes(18))
        self.assertEqual(len(channel.can.sent), 5)


class SegmentReadTests(unittest.TestCase):
    request = reply(0x04C8500B, "C3 01 01 00 B8 03 0C 00")
    ack = reply(0x0650C80B, "C3 01 01 00 B8 03 0C 00")
    ready = reply(0x1250C80C, "C1 00 03")
    idle = reply(0x1250C80C, "C1 00 01")
    query = reply(0x10C8500D, "E0 00 11")
    fragments = (
        reply(0x1250C80D, "46 00 B8 03 0C 50 00 00"),
        reply(0x1250C80D, "06 06 00 00 00 00 00 00"),
        reply(0x1250C80D, "85 0C 00 00 00 FF 11"),
    )

    def channel(self, ready, fragments):
        class SegmentCan(FakeCan):
            def send(inner, frame, timeout):
                inner.sent.append(frame)
                if frame == self.request:
                    inner.incoming.extend([self.ack, *ready])
                elif frame == self.query:
                    inner.incoming.extend([*fragments, self.idle])

        channel = ParamChannel(0x50, "", 1.5, dry_run=True)
        channel.dry_run = False
        channel.can = SegmentCan([])
        return channel

    def test_reassembles_and_confirms_captured_segment(self):
        channel = self.channel([self.ready], self.fragments)
        self.assertEqual(channel.read_segment(952, 12), b"\x50" + bytes(11))
        self.assertEqual(channel.can.sent, [self.request, self.query] + [
            CanFrame(0x14C8500D, fragment.data, extended=True) for fragment in self.fragments
        ])

    def test_does_not_query_before_bcmu_is_ready(self):
        channel = self.channel([], self.fragments)
        with self.assertRaisesRegex(TimeoutError, "ready to read"):
            channel.read_segment(952, 12)
        self.assertEqual(channel.can.sent, [self.request])

    def test_rejects_corrupt_read_crc(self):
        fragments = [*self.fragments[:2], reply(0x1250C80D, "85 0C 00 00 00 FF 10")]
        channel = self.channel([self.ready], fragments)
        with self.assertRaisesRegex(ValueError, "read CRC"):
            channel.read_segment(952, 12)


class BulkParameterReadTests(unittest.TestCase):
    def job(self, action):
        return {
            "cluster": 80, "action": action, "config_ready": True,
            "segments": [
                {"segment": 26, "base_address": 1304, "type_size": 2, "items": [
                    {"address": 1304, "type": "U16R"}, {"address": 1305, "type": "U16R"},
                ]},
                {"segment": 31, "base_address": 1436, "type_size": 2, "items": [
                    {"address": 1436, "type": "U16R"},
                    {"address": 1916, "type": "U8R"}, {"address": 1917, "type": "U8R"},
                ]},
            ],
        }

    def run_job(self, action, channel_factory, progress=None):
        with TemporaryDirectory() as temporary:
            path = Path(temporary)
            source, destination = path / "job.json", path / "result.json"
            source.write_text(json.dumps(self.job(action)), encoding="utf-8")
            with patch("canloader.params.ParamChannel", channel_factory):
                result = run(source, destination, "", 1.5, False, progress)
            self.assertEqual(json.loads(destination.read_text(encoding="utf-8")), result)
            return result

    def test_read_splits_overlap_gaps_and_type_changes_and_reports_progress(self):
        calls = []

        class Channel:
            def read_segment(self, base, size):
                calls.append((base, size))
                return bytes(range(1, size + 1))

            def close(self):
                pass

        events = []
        result = self.run_job("read", lambda *_: Channel(), lambda *event: events.append(event))
        self.assertEqual(result["state"], "completed")
        self.assertEqual(calls, [(1304, 2), (1305, 2), (1436, 2), (1916, 2)])
        self.assertEqual(events, [(1, 2, 26), (2, 2, 31)])
        self.assertEqual([item["readback"] for item in result["segments"][1]["items"]], [258, 1, 2])

    def test_invalid_write_layout_returns_error_without_opening_can(self):
        def open_can(*_):
            self.fail("Invalid write must not open CAN")

        result = self.run_job("write", open_can)
        self.assertEqual(result["state"], "failed")
        self.assertIn("segment 26: addresses are not contiguous", result["error"])
