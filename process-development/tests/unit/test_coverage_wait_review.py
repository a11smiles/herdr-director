"""The review fixes of the coverage wait: an answer is kept until a pass collects it, a blocker's seat is never lent for a slow
review, one Requirement is measured by one step at a time, a step's own TimeoutError is its error, and exit is not delayed."""
import io
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from kit.runtime import scope_intake
from test_effects import MemoryStore
from test_selection_never_waits_for_a_review import TASK, Pass


def forget():
    from kit.runtime import coverage_wait
    coverage_wait.RUNNING.clear()


class CollectedTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(forget)

    def collect_after(self, later):
        from kit.runtime import coverage_wait
        release, calls, now = threading.Event(), [], [0.0]
        def step(issue):
            calls.append(issue)
            release.wait(5)
            return dict(issue=issue, ready=True, next="ready")
        first = coverage_wait.bounded("p", 30, step, 0.05, clock=lambda: now[0])
        self.assertEqual(first["next"], "await-requirement-review")
        release.set()
        deadline = time.monotonic() + 5
        while not coverage_wait.settled(("p", 30)) and time.monotonic() < deadline:
            time.sleep(0.01)
        now[0] = later
        again = coverage_wait.bounded("p", 30, step, 0.05, clock=lambda: now[0])
        return again["next"], calls

    def test_a_step_slower_than_the_wait_is_collected_by_the_first_pass_after_it_ends_whatever_the_time_since_it_started(self):
        for later in (60.0, 126.0, 190.0):
            with self.subTest(later=later):
                forget()
                self.assertEqual(self.collect_after(later), ("ready", [30]))

    def test_a_collected_answer_is_dropped_and_the_next_pass_measures_anew(self):
        from kit.runtime import coverage_wait
        calls = []
        def step(issue):
            calls.append(issue)
            return dict(issue=issue, ready=True, next="ready")
        coverage_wait.bounded("p", 30, step, 1)
        coverage_wait.bounded("p", 30, step, 1)
        self.assertEqual(calls, [30, 30])

    def test_a_step_that_raises_timeout_error_itself_surfaces_as_its_error_not_as_still_running(self):
        from kit.runtime import coverage_wait
        def boom(issue):
            raise TimeoutError("socket timed out")
        with self.assertRaises(TimeoutError):
            coverage_wait.bounded("p", 31, boom, 1)
        self.assertEqual(coverage_wait.RUNNING, {})

    def test_leaving_does_not_wait_for_a_step_that_is_running(self):
        from kit.runtime import coverage_wait
        hold = threading.Event()
        self.addCleanup(hold.set)
        coverage_wait.bounded("p", 32, lambda issue: hold.wait(30) or {}, 0.05)
        began = time.monotonic()
        coverage_wait.close()
        self.assertLess(time.monotonic() - began, 2)
        self.assertEqual(coverage_wait.RUNNING, {})

    def test_the_channel_closing_closes_the_wait(self):
        from kit.runtime import coverage_wait, director_channel
        closed = []
        with patch.object(coverage_wait, "close", lambda: closed.append(1)):
            channel = type("C", (), {"team_pool": type("P", (), {"shutdown": lambda *a, **k: None})(),
                                     "mailboxes": type("P", (), {"shutdown": lambda *a, **k: None})(),
                                     "pool": type("P", (), {"shutdown": lambda *a, **k: None})()})()
            director_channel.DirectorChannel.close(channel)
        self.assertEqual(closed, [1])


class OneRequirementAtATimeTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(forget)
        patcher = patch.object(scope_intake, "COVERAGE_WAIT", 0.2, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_siblings_of_one_requirement_are_measured_one_at_a_time_and_other_requirements_beside_them(self):
        running, peak, parents, lock = [], [0, 0], {30: 9, 31: 9, 40: 10}, threading.Lock()
        release = threading.Event()
        self.addCleanup(release.set)
        def coverage(issue):
            with lock:
                running.append(issue)
                peak[0] = max(peak[0], len([n for n in running if parents[n] == 9]))
                peak[1] = max(peak[1], len(running))
            release.wait(2)
            with lock:
                running.remove(issue)
            return dict(issue=issue, ready=True, next="ready")
        rows = [dict(issue=n, status="Todo", parent=parents[n], iteration="week") for n in (30, 31, 40)]
        store = MemoryStore()
        store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()):
            scope_intake.select_next(dict(witness=root + "/head", machine="m"), store, dict(slug="r", root=root),
                                     dict(issues=rows, iteration="week", starts={"week": "2026-12-01"}), [], 1, lambda: True,
                                     observe=lambda *_: (TASK, ["AC1"]), ready=lambda *a, **k: True, blockers=lambda *_: [],
                                     coverage=coverage)
            release.set()
        self.assertEqual(peak, [1, 2])


class BlockerSeatTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(forget)
        patcher = patch.object(scope_intake, "COVERAGE_WAIT", 0.1, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_blocker_whose_review_is_slow_is_waited_for_and_seated_and_its_kept_seat_is_not_lent(self):
        store = MemoryStore()
        store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        store.state.setdefault("tasks", {})["157"] = dict(
            stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e" * 64, criteria=["It works."],
            ownerDecision=dict(ask=False, at=1, noticed=True, resume="qa", stage="qa", waitsOnTasks=[601], reason="Task #601 blocks it"))
        rows = [dict(issue=601, status="Todo", parent=70, iteration="week"), dict(issue=602, status="Todo", parent=70, iteration="week")]
        def coverage(issue):
            if issue == 601:
                time.sleep(0.5)    # slower than the wait
            return dict(issue=issue, ready=True, next="ready")
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()) as said:
            result = scope_intake._select_next(dict(witness=root + "/head", machine="m"), store, dict(slug="r", root=root),
                                              dict(issues=rows, iteration="week", starts={"week": "2026-12-01"}), [], 1, lambda: True,
                                              observe=lambda *_: (TASK, ["AC1"]), ready=lambda *a, **k: True, blockers=lambda *_: [],
                                              coverage=coverage)
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 601))
        self.assertNotIn("601", store.state.get("slotLent", {}))


if __name__ == "__main__":
    unittest.main()
