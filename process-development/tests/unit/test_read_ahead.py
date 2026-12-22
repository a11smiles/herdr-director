"""The reads of the next candidates are made ahead of the pass, a sibling of a Requirement whose review is being prepared is not
waited for, and the Project's own record is asked of GitHub once in a pass."""
import threading
import time
import unittest
from unittest.mock import patch

from kit.runtime import coverage_wait, pass_reads, scope_intake, tracker


def ask(project, issue, step, wait, **kwargs):
    return coverage_wait.bounded(project, issue, step, wait, **kwargs)


class Ctx:
    observe = staticmethod(lambda binding, row: dict(number=row["issue"]))
    binding = dict(slug="r", root="/nowhere", project=dict(tracker=dict(kind="github-project", number=1, owner="org")))


def rows(*numbers):
    return [dict(issue=n) for n in numbers]


class ReadAheadTests(unittest.TestCase):
    def setUp(self):
        from kit.runtime.read_ahead import Ahead
        self.Ahead = Ahead
        self.calls, self.gate = [], threading.Event()
        self.addCleanup(self.gate.set)

    def observe(self, binding, row):
        self.calls.append(row["issue"])
        return dict(number=row["issue"], read=len(self.calls))

    def wait_for(self, count):
        deadline = time.monotonic() + 5
        while len(self.calls) < count and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_the_candidates_up_to_the_window_are_read_before_the_pass_reaches_them_and_no_more(self):
        ahead = self.Ahead(Ctx, rows(1, 2, 3, 4, 5), observe=self.observe, window=2)
        self.wait_for(2)
        time.sleep(0.1)
        self.assertEqual(sorted(self.calls), [1, 2])
        ahead.reached(1)
        self.wait_for(3)
        time.sleep(0.1)
        self.assertEqual(sorted(self.calls), [1, 2, 3])

    def test_the_first_read_of_a_task_is_the_one_made_ahead_and_a_second_read_is_made_by_the_pass(self):
        ahead = self.Ahead(Ctx, rows(1, 2), observe=self.observe, window=2)
        self.wait_for(2)
        live = []
        taken = ahead.first(dict(issue=1), lambda binding, row: live.append(row["issue"]))
        self.assertEqual((taken["number"], live), (1, []))
        again = ahead.first(dict(issue=1), lambda binding, row: live.append(row["issue"]) or "live")
        self.assertEqual((again, live), ("live", [1]))

    def test_a_read_that_failed_ahead_is_read_again_by_the_pass(self):
        def fails(binding, row):
            raise OSError("blip")
        ahead = self.Ahead(Ctx, rows(1), observe=fails, window=1)
        self.assertEqual(ahead.first(dict(issue=1), lambda binding, row: "by the pass"), "by the pass")

    def test_the_readiness_is_measured_ahead_with_no_default_lane_written(self):
        seen = []
        def readiness(root, issue):
            seen.append((root, issue))
        ahead = self.Ahead(Ctx, rows(7), observe=self.observe, readiness=readiness, window=1)
        ahead.first(dict(issue=7), self.observe)
        self.assertEqual(seen, [("/nowhere", 7)])
        with patch.object(scope_intake, "task_readiness") as measured:
            started = scope_intake.reading_ahead(Ctx, rows(8), scope_intake.observe_scope, scope_intake.ready_in_checkout)
            started.first(dict(issue=8), self.observe)
        written = measured.call_args.kwargs["assign"]("/nowhere", 8)
        self.assertIs(written, False)

    def test_only_the_pass_that_reads_github_itself_reads_ahead(self):
        self.assertIsNone(scope_intake.reading_ahead(Ctx, rows(1), lambda *a: None, scope_intake.ready_in_checkout))
        self.assertIsNone(scope_intake.reading_ahead(Ctx, rows(1), scope_intake.observe_scope, lambda *a: True))


class BusySiblingTests(unittest.TestCase):
    def test_a_sibling_whose_requirement_has_a_step_running_is_not_waited_for(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.addCleanup(coverage_wait.RUNNING.clear)
        first = ask("p", 30, lambda n: release.wait(5) or dict(issue=n, ready=True, next="ready"), 0.05, group=9)
        began = time.monotonic()
        second = ask("p", 31, lambda n: dict(issue=n, ready=True, next="ready"), 5, group=9)
        self.assertEqual((first["next"], second["next"], second.get("preparing")), ("await-requirement-review",) * 2 + (True,))
        self.assertLess(time.monotonic() - began, 1)
        release.set()
        deadline = time.monotonic() + 5
        while not coverage_wait.settled(("p", 31)) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(ask("p", 31, lambda n: {}, 1, group=9)["next"], "ready")


class ProjectViewTests(unittest.TestCase):
    def test_the_projects_record_is_read_once_in_a_pass_and_afresh_outside_one(self):
        asked = []
        def read(argv):
            asked.append(argv)
            return dict(id="PVT_1")
        binding = Ctx.binding
        with patch.object(tracker, "query", read):
            pass_reads.during(lambda: [pass_reads.project_view(binding, tracker.query) for _ in range(3)])()
            first = len(asked)
            [pass_reads.project_view(binding, tracker.query) for _ in range(2)]
        self.assertEqual((first, len(asked)), (1, 3))


if __name__ == "__main__":
    unittest.main()
