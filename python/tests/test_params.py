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

    def test_exit_accepts_request_ack_only(self):
        ack = reply(0x0650C80B, "C1 00 00 FF")
        self.channel([ack]).exit_config()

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

    @patch("canloader.params.time.sleep")
    def test_write_uses_legacy_request_delay_and_completion(self, sleep):
        channel = self.channel([reply(0x1250C80C, "C1 00 06")])
        channel.write_segment(1220, bytes(18))
        self.assertEqual(channel.can.sent[0].data, bytes.fromhex("C3 01 02 00 C4 04 12 00"))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.01] + [0.004] * 4)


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
        self.assertEqual(channel.can.sent, [self.request] * 5)

    def test_timeout_repeats_only_query_and_discards_partial_data(self):
        for partial in ([], self.fragments[:1]):
            channel = self.channel([self.ready], self.fragments)
            send = channel.can.send
            def drop(frame, timeout):
                if frame == self.query and frame not in channel.can.sent:
                    channel.can.sent.append(frame)
                    channel.can.incoming.extend(partial)
                else:
                    send(frame, timeout)
            channel.can.send = drop
            self.assertEqual(channel.read_segment(952, 12), b"\x50" + bytes(11))
            self.assertEqual(channel.can.sent.count(self.request), 1)
            self.assertEqual(channel.can.sent.count(self.query), 2)
            self.assertEqual(channel.read_retries[0]["stage"], "E0")

    def test_repeated_empty_query_stops_after_four_retries(self):
        channel = self.channel([self.ready], [])
        with self.assertRaisesRegex(TimeoutError, "4 retries exhausted"):
            channel.read_segment(952, 12)
        self.assertEqual(channel.can.sent, [self.request] + [self.query] * 5)

    def test_explicit_exit_reenters_once(self):
        channel = self.channel([reply(0x1250C80C, "C1 01 00")], [])
        with patch.object(channel, "enter_config") as enter:
            with self.assertRaisesRegex(RuntimeError, "mode inactive"):
                channel.read_segment(952, 12)
            enter.assert_called_once_with()

    def test_bad_frames_retry_without_combining_attempts(self):
        first, middle, last = self.fragments
        for issue, frames in {
            "offset6": [middle],
            "gap": [first, last],
            "conflict": [first, reply(0x1250C80D, "46 00 B8 03 0C 51 00 00")],
            "length": [reply(0x1250C80D, "46 00 B8 03")],
            "header": [reply(0x1250C80D, "46 00 B9 03 0C 50 00 00"), middle, last],
            "crc": [first, middle, reply(0x1250C80D, "85 0C 00 00 00 FF 10")],
        }.items():
            with self.subTest(issue=issue):
                channel = self.channel([self.ready], self.fragments)
                send = channel.can.send
                def inject(frame, timeout):
                    if frame == self.query and frame not in channel.can.sent:
                        channel.can.sent.append(frame)
                        channel.can.incoming.extend(frames + [self.idle])
                    else:
                        send(frame, timeout)
                channel.can.send = inject
                self.assertEqual(channel.read_segment(952, 12), b"\x50" + bytes(11))
                self.assertEqual(channel.can.sent.count(self.query), 2)
                self.assertEqual(channel.can.sent.count(self.request), 2 if issue == "header" else 1)
                self.assertEqual(len(channel.read_retries), 1)
                trace = "".join(channel.trace)
                self.assertIn("TX 10C8500D [3] E00011", trace)
                self.assertIn("RX 1250C80D", trace)
                self.assertIn("E0 error", trace)

    def test_busy_after_lost_ready(self):
        enter = reply(0x04C8500B, "C1 00 FF 00")
        leave = reply(0x04C8500B, "C1 00 00 FF")
        busy = reply(0x1250C80C, "C1 01 02")
        for scenario in ("valid", "wrong_address", "no_data", "exit_missing", "write_back"):
            with self.subTest(scenario=scenario):
                channel = self.channel([self.ready], self.fragments)
                channel.allow_read_recovery = scenario != "write_back"
                can = channel.can
                send = can.send
                def simulate(frame, timeout):
                    if frame == self.request and can.sent.count(frame) < 2:
                        if frame in can.sent:
                            can.incoming.extend([self.ack, busy])
                    elif frame == self.query and frame not in can.sent and scenario not in ("valid", "write_back"):
                        if scenario == "wrong_address":
                            can.incoming.extend([reply(0x1250C80D, "46 00 B9 03 0C 50 00 00"),
                                                 *self.fragments[1:], self.idle])
                    elif frame == leave:
                        if scenario != "exit_missing":
                            can.incoming.extend([reply(0x0650C80B, "C1 00 00 FF"),
                                                 reply(0x1250C80C, "C1 00 00")])
                    elif frame == enter:
                        can.incoming.extend([reply(0x0650C80B, "C1 00 FF 00"), self.idle])
                    else:
                        return send(frame, timeout)
                    can.sent.append(frame)
                can.send = simulate
                if scenario == "exit_missing":
                    with self.assertRaisesRegex(TimeoutError, "confirm recovery exit"):
                        channel.read_segment(952, 12)
                    self.assertNotIn(enter, can.sent)
                    continue
                self.assertEqual(channel.read_segment(952, 12), b"\x50" + bytes(11))
                control = [f for f in can.sent if f in (enter, leave, self.request, self.query)]
                expected = [self.request, self.request]
                if scenario == "write_back":
                    expected += [self.request]
                elif scenario != "valid":
                    expected += [self.query, leave, enter, self.request]
                self.assertEqual(control, expected + [self.query])

    def test_trace_window(self):
        channel = self.channel([], [])
        for i in range(2100):
            channel._record(str(i))
        self.assertEqual(len(channel.trace), 2048)
        self.assertTrue(channel.trace[-1].endswith(" 2099\n"))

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
