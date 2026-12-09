import json
from pathlib import Path
import tempfile
import unittest

from kit.runtime.coaching import COUNTERS, captured_window, window_events
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes


class CoachingWindowTests(unittest.TestCase):
    def test_adjacent_reports_attribute_a_worker_event_to_exactly_one_period(self):
        counts = dict.fromkeys(COUNTERS, 0)
        counts.update(entries=1, messages=1)
        data = dict(harness="claude", unread=0, sessions=[
            dict(source="session", nested=False, unread=0, rows=[[stamp, counts] for stamp in (9, 10, 19, 20)])
        ])
        first, = window_events(data, 10, 20)["sessions"]
        following, = window_events(data, 20, 30)["sessions"]
        self.assertEqual((first["first"], first["last"], first["messages"]), (10, 19, 2))
        self.assertEqual((following["first"], following["last"], following["messages"]), (20, 20, 1))

    def test_unread_session_remains_visible_without_claiming_activity(self):
        data = dict(harness="copilot", unread=1, sessions=[
            dict(source="unread", nested=True, unread=1, rows=[]),
            dict(source="empty", nested=False, unread=0, rows=[]),
        ])
        report = window_events(data, 10, 20)
        self.assertEqual((report["unread"], report["sourcesScanned"]), (1, 2))
        session, = report["sessions"]
        self.assertEqual((session["source"], session["unread"], session["entries"]), ("unread", 1, 0))
        self.assertIsNone(session["first"])
        self.assertIsNone(session["last"])


class CoachingSnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name)

    def snapshot(self, harness, messages, tools):
        counts = dict.fromkeys(COUNTERS, 0)
        counts.update(entries=messages + tools, messages=messages, toolCalls=tools)
        data = dict(harness=harness, unread=0, sessions=[
            dict(source="a" * 64, nested=False, unread=0, rows=[[12, counts]])
        ])
        return save_bytes(self.archive, json.dumps(data).encode())

    def test_rotated_worker_metrics_preserve_each_observed_minimum_without_double_counting(self):
        snapshots = dict(ack=self.snapshot("claude", 3, 1), settle=self.snapshot("claude", 1, 3))
        logs = captured_window(self.archive, snapshots, 10, 20)
        self.assertTrue(logs["countsAreLowerBounds"])
        row, = logs["sessions"]
        self.assertEqual((row["messages"], row["toolCalls"], row["entries"]), (3, 3, 4))

    def test_coaching_cannot_combine_reports_attributed_to_different_harnesses(self):
        snapshots = dict(ack=self.snapshot("claude", 1, 0), settle=self.snapshot("codex", 1, 0))
        with self.assertRaisesRegex(Refused, "different harnesses"):
            captured_window(self.archive, snapshots, 10, 20)
