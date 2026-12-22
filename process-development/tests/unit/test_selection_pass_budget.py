"""One budget for a whole selection pass, and no seat left empty for a review that never ends.

The wait for a Requirement review is paid once in a pass (the first time a step is submitted, within one shared budget), never again for a
step already running; every loop of the pass stops at the pass's budget; a blocker whose review has been prepared for a minute lends
its seat; a step older than its bound is a wait fault: abandoned and started again. A `concurrent.futures.TimeoutError` of any
interpreter is a wait that expired."""
import concurrent.futures
import io
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from kit.runtime import coverage_wait, director, scope_intake
from test_effects import MemoryStore
from test_selection_never_waits_for_a_review import TASK


def ask(project, issue, step, wait, **kwargs):
    return coverage_wait.bounded(project, issue, step, wait, **kwargs)


def run_pass(store, rows, coverage, *, starts=None, ready=lambda *a, **k: True, capacity=None, **options):
    with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()) as said:
        result = scope_intake._select_next(dict(witness=root + "/head", machine="m"), store, dict(slug="r", root=root),
                                           dict(issues=rows, iteration="week", starts=starts or {"week": "2026-12-01"}), [], 1,
                                           lambda: True, observe=lambda *_: (TASK, ["AC1"]), ready=ready, blockers=lambda *_: [],
                                           coverage=coverage, capacity=capacity, **options)
    return result, said.getvalue()


def kept(state):
    return director.kept_slots(state, set())


def fresh_store():
    store = MemoryStore()
    store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
    scope_intake.VERDICTS.clear()
    scope_intake.SWEPT.clear()
    return store


class OldTimeout(Exception):
    """What `concurrent.futures.TimeoutError` is before Python 3.11: not the builtin."""


class LateFuture(concurrent.futures.Future):
    def __init__(self, error, finished):
        super().__init__()
        self.error, self.finished = error, finished

    def result(self, timeout=None):
        raise self.error

    def done(self):
        return self.finished


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.addCleanup(coverage_wait.RUNNING.clear)
        self.addCleanup(coverage_wait.GROUPS.clear)
        self.addCleanup(scope_intake.SWEPT.clear)
        self.addCleanup(scope_intake.VERDICTS.clear)


class OldInterpreterTests(Cleanup):
    def test_a_wait_that_expired_is_not_an_error_whichever_class_the_interpreter_raises_for_it(self):
        with patch.object(concurrent.futures, "TimeoutError", OldTimeout), \
                patch.object(coverage_wait, "_submit", lambda work, issue: LateFuture(OldTimeout(), False)):
            answer = ask("p", 5, lambda issue: {}, 0.01)
        self.assertEqual((answer["next"], answer["preparing"], len(coverage_wait.RUNNING)), ("await-requirement-review", True, 1))


class PassBudgetTests(Cleanup):
    def hung(self, issue):
        self.release.wait(10)
        return dict(issue=issue, ready=True, next="ready")

    def test_thirty_five_candidates_whose_reviews_are_being_prepared_cost_the_pass_one_wait_not_thirty_five(self):
        rows = [dict(issue=n, status="Todo", parent=500 + n, iteration="week") for n in range(100, 135)]
        with patch.object(scope_intake, "COVERAGE_WAIT", 0.3):
            store = fresh_store()
            began = time.monotonic()
            first, said = run_pass(store, rows, self.hung)
            took = time.monotonic() - began
            began = time.monotonic()
            run_pass(store, rows, self.hung)
            again = time.monotonic() - began
        self.assertEqual((first["next"], first["count"], "ran out of time" in said), ("await-requirement-review", 35, False))
        self.assertLess(took, 2.0)
        self.assertLess(again, 1.0, "a step already running is not waited for again")

    def test_the_budget_of_the_pass_stops_the_candidates_of_a_later_iteration_too(self):
        rows = [dict(issue=n, status="Todo", parent=500 + n, iteration="next") for n in range(100, 135)]
        slow = lambda *a, **k: time.sleep(0.05) or False
        with patch.object(scope_intake, "SELECTION_BUDGET", 0.4):
            began = time.monotonic()
            run_pass(fresh_store(), rows, None, starts={"week": "2026-12-01", "next": "2026-12-15"}, ready=slow)
            took = time.monotonic() - began
        self.assertLess(took, 1.2)


class StuckStepTests(Cleanup):
    def world(self):
        store = fresh_store()
        store.state.setdefault("tasks", {})["157"] = dict(
            stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e" * 64, criteria=["It works."],
            ownerDecision=dict(ask=False, at=1, noticed=True, resume="qa", stage="qa", waitsOnTasks=[601], reason="Task #601 blocks it"))
        return store, [dict(issue=601, status="Todo", parent=70, iteration="week"), dict(issue=602, status="Todo", parent=71, iteration="week")]

    def coverage(self, issue):
        if issue == 601:
            self.release.wait(10)
        return dict(issue=issue, ready=True, next="ready")

    def test_a_blocker_whose_review_has_been_prepared_for_a_minute_lends_its_seat_and_a_free_one_is_counted(self):
        store, rows = self.world()
        with patch.object(scope_intake, "COVERAGE_WAIT", 0.05), patch.object(coverage_wait, "LEND_AFTER", 0.3, create=True):
            first, _ = run_pass(store, rows, self.coverage, capacity=lambda: (2, set()))
            kept_then = kept(store.state)
            time.sleep(0.4)
            second, _ = run_pass(store, rows, self.coverage, capacity=lambda: (2, set()))
        self.assertEqual((first["issue"], 157 in kept_then, second["issue"]), (602, True, 602))
        self.assertIn("601", store.state.get("slotLent", {}))
        self.assertEqual(kept(store.state), {})

    def test_a_step_older_than_its_bound_is_a_wait_fault_abandoned_and_started_again(self):
        calls = []
        def step(issue):
            calls.append(issue)
            self.release.wait(10)
            return dict(issue=issue, ready=True, next="ready")
        with patch.object(coverage_wait, "STUCK_AFTER", 0.3, create=True), patch("sys.stderr", io.StringIO()) as said:
            ask("p", 8, step, 0.01)
            time.sleep(0.4)
            ask("p", 8, step, 0.01)
            time.sleep(0.1)
        self.assertEqual((calls, "abandoned" in said.getvalue()), ([8, 8], True))


def tearDownModule():
    """The selection passes here leave the board they read in the process's memory; the next test file starts without it."""
    from kit.runtime import director
    for memory in (director.WORKING, director.BOARD, director.OFFERED, director.ASKED):
        memory.clear()


if __name__ == "__main__":
    unittest.main()
