"""A Requirement correction is carried to its end by the backlog service, not only by selection offering one of its Tasks."""
import io
import unittest

from kit.runtime import requirement_drive as drive
from kit.runtime.admission import LaunchHeld
from test_effects import MemoryStore

BINDING = dict(project=dict(tracker=dict(requirementCoverage=True)))


class DriveTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["requirementCorrections"] = {
            "131": dict(status="written", anchor=769, turns=2),
            "132": dict(status="closed", anchor=759),
            "134": dict(status="question", anchor=794),
            "135": dict(status="dispatched", anchor="x"),
            "136": dict(status="failed", anchor=800)}

    def test_each_open_correction_is_reviewed_through_its_anchor_task_and_closed_or_question_ones_are_not(self):
        seen, memory = [], {}
        done = drive.drive({}, self.store, BINDING, lambda: True, None, memory=memory,
                           review=lambda cfg, store, binding, issue, enabled, capacity: seen.append(issue), clock=lambda: 1000)
        self.assertEqual((seen, done), ([769, 800], [131, 136]))
        seen.clear()
        drive.drive({}, self.store, BINDING, lambda: True, None, memory=memory, review=lambda *a: seen.append(a), clock=lambda: 1001)
        self.assertEqual(seen, [], "bounded: not again within the interval")
        drive.drive({}, self.store, BINDING, lambda: True, None, memory=memory, review=lambda *a: seen.append(a), clock=lambda: 1000 + drive.EVERY)
        self.assertEqual(len(seen), 2)

    def test_one_failure_or_hold_never_stops_the_others(self):
        out, seen = io.StringIO(), []
        def review(cfg, store, binding, issue, enabled, capacity):
            if issue == 769:
                raise ValueError("bad read")
            seen.append(issue)
        self.assertEqual(drive.drive({}, self.store, BINDING, lambda: True, None, memory={}, review=review, out=out), [136])
        self.assertIn("Requirement #131 correction not advanced", out.getvalue())
        def held(*a):
            raise LaunchHeld("paused")
        self.assertEqual(drive.drive({}, self.store, BINDING, lambda: True, None, memory={}, review=held), [])

    def test_projects_without_requirement_coverage_are_left_alone(self):
        self.assertEqual(drive.drive({}, self.store, dict(project=dict(tracker={})), lambda: True, None, memory={},
                                     review=lambda *a: self.fail("reviewed")), [])
