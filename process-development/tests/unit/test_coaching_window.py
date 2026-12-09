import unittest

from kit.runtime.coaching import COUNTERS, window_events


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
