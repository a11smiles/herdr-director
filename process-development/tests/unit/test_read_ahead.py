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

    def test_only_the_first_candidate_is_read_until_the_pass_has_found_it_not_startable_and_then_no_more_than_the_window_beyond(self):
        ahead = self.Ahead(Ctx, rows(1, 2, 3, 4, 5), observe=self.observe, window=2)
        self.wait_for(1)
        time.sleep(0.1)
        self.assertEqual(sorted(self.calls), [1])       # a pass that seats its first candidate has read nothing else
        ahead.reached(1)
        self.wait_for(3)
        time.sleep(0.1)
        self.assertEqual(sorted(self.calls), [1, 2, 3])

    def test_a_pass_that_finds_nothing_startable_reads_each_of_eighteen_candidates_once_and_never_more_than_the_window_ahead(self):
        numbers = list(range(1, 19))
        ahead = self.Ahead(Ctx, rows(*numbers), observe=self.observe, window=2, most=2)
        deepest = 0
        for number in numbers:
            ahead.first(dict(issue=number), self.observe)
            deepest = max(deepest, len(set(self.calls)) - number)
            ahead.reached(number)
            time.sleep(0.02)
        self.assertEqual((sorted(self.calls), deepest <= 2), (numbers, True))

    def test_the_reads_ahead_widen_by_the_window_for_each_candidate_found_not_startable_up_to_the_most(self):
        numbers = list(range(1, 19))
        ahead = self.Ahead(Ctx, rows(*numbers), observe=self.observe, window=2, most=6)
        depths = []
        for number in range(1, 6):
            ahead.reached(number)
            self.wait_for(min(18, number + min(6, 2 * number)))
            time.sleep(0.05)
            depths.append(len(set(self.calls)) - number)
        # After the first candidate two beyond it are read, after the second four, after the third six, and never more than six.
        self.assertEqual(depths, [2, 4, 6, 6, 6], self.calls)

    def test_a_read_still_under_way_is_waited_for_only_as_long_as_the_pass_has_budget_and_close_starts_no_more(self):
        began = threading.Event()
        def stuck(binding, row):
            self.calls.append(row["issue"])
            began.set()
            self.gate.wait(5)
            return dict(number=row["issue"])
        ahead = self.Ahead(Ctx, rows(1, 2, 3), observe=stuck, window=2, remaining=lambda: 0.1)
        began.wait(5)
        started = time.monotonic()
        found = ahead.first(dict(issue=1), lambda binding, row: "by the pass")
        self.assertEqual((found, time.monotonic() - started < 2), ("by the pass", True))
        ahead.close()
        ahead.reached(1)
        time.sleep(0.1)
        self.assertEqual(self.calls, [1])
        self.gate.set()

    def test_the_first_read_of_a_task_is_the_one_made_ahead_and_a_second_read_is_made_by_the_pass(self):
        ahead = self.Ahead(Ctx, rows(1, 2), observe=self.observe, window=2)
        self.wait_for(1)
        live = []
        taken = ahead.first(dict(issue=1), lambda binding, row: live.append(row["issue"]))
        self.assertEqual((taken["number"], live), (1, []))
        again = ahead.first(dict(issue=1), lambda binding, row: live.append(row["issue"]) or "live")
        self.assertEqual((again, live), ("live", [1]))

    def test_the_task_and_its_readiness_are_read_at_the_same_time(self):
        started = threading.Event()
        def observe(binding, row):
            return dict(number=row["issue"]) if started.wait(5) else None
        def readiness(root, issue):
            started.set()
        ahead = self.Ahead(Ctx, rows(1), observe=observe, readiness=readiness, window=1)
        self.assertEqual(ahead.first(dict(issue=1), lambda binding, row: "by the pass"), dict(number=1))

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
