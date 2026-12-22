"""A selection pass never waits for one candidate's Requirement review: the review goes on beside the pass and the next
candidate is measured in the same pass.

`analyst.task_review` reads the Requirement and its Tasks, takes a checkout and launches the reviewer; that took 126 s for one
candidate while every free seat waited. A candidate whose review is not on record is passed over as awaiting its review, the
review is carried on in the background (one at a time for a Requirement), and the candidate is taken the pass after it ends."""
import io
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from kit.runtime import scope_intake
from test_effects import MemoryStore

TASK = dict(id="I", state="OPEN", createdAt="2026-12-05T00:00:00Z", body="", closedByPullRequestsReferences=dict(totalCount=0))
ROWS = [dict(issue=n, status="Todo", parent=n - 21, iteration="week") for n in (30, 31, 32)]   # three Requirements


class Pass:
    def __init__(self, coverage):
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        self.coverage = coverage
        scope_intake.VERDICTS.clear()
        scope_intake.SWEPT.clear()

    def run(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", err):
            began = time.monotonic()
            result = scope_intake.select_next(dict(witness=root + "/head", machine="m"), self.store, dict(slug="r", root=root),
                                              dict(issues=ROWS, iteration="week", starts={"week": "2026-12-01"}), [], 1, lambda: True,
                                              observe=lambda *_: (TASK, ["AC1"]), ready=lambda *a, **k: True, blockers=lambda *_: [],
                                              coverage=self.coverage)
        return result, time.monotonic() - began, err.getvalue()


class NeverWaitsTests(unittest.TestCase):
    def setUp(self):
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.addCleanup(scope_intake.VERDICTS.clear)
        self.calls = []
        patcher = patch.object(scope_intake, "COVERAGE_WAIT", 0.2, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.forget)

    def forget(self):
        try:
            from kit.runtime import coverage_wait
        except ImportError:
            return
        coverage_wait.RUNNING.clear()

    def coverage(self, issue):
        self.calls.append(issue)
        if issue == 30:
            self.release.wait(3)   # a review that does not settle until the test lets it
        return dict(issue=issue, ready=True, next="ready")

    def test_the_candidate_whose_review_does_not_settle_is_passed_over_and_the_next_one_is_started_in_the_same_pass(self):
        world = Pass(self.coverage)
        result, took, said = world.run()
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 31))
        self.assertLess(took, 5)

    def test_the_review_is_not_started_twice_while_it_runs_and_the_candidate_is_taken_the_pass_after_it_settles(self):
        world = Pass(self.coverage)
        world.run()
        world.store.state["tasks"] = {}
        again, _, _ = world.run()
        self.assertEqual(self.calls.count(30), 1)
        self.release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not self.settled(30):
            time.sleep(0.01)
        world = Pass(self.coverage)
        world.store = MemoryStore()
        world.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        result, _, _ = world.run()
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 30))
        self.assertEqual(self.calls.count(30), 1)

    def settled(self, issue):
        try:
            from kit.runtime import coverage_wait
        except ImportError:
            return True
        return coverage_wait.settled(("r", issue))

    def test_a_candidate_whose_review_is_not_ready_is_still_held_by_it(self):
        def holding(issue):
            return dict(issue=issue, ready=False, next="await-requirement-review", waits="the review is out", gaps=[])
        result, _, _ = Pass(holding).run()
        self.assertEqual(result["next"], "await-requirement-review")

    def test_a_review_that_fails_is_raised_to_the_pass_as_before_and_not_kept(self):
        from kit.runtime.broker import CapacityFull
        def failing(issue):
            raise CapacityFull("project issue cap reached")
        with self.assertRaises(CapacityFull):
            Pass(failing).run()

    def test_a_review_that_answers_inside_the_wait_costs_the_pass_nothing_extra(self):
        result, took, _ = Pass(lambda issue: dict(issue=issue, ready=True, next="ready")).run()
        self.assertEqual((result["issue"], self.calls), (30, []))


def tearDownModule():
    """The selection passes here leave the board they read in the process's memory; the next test file starts without it."""
    from kit.runtime import director
    for memory in (director.WORKING, director.BOARD, director.OFFERED, director.ASKED):
        memory.clear()


if __name__ == "__main__":
    unittest.main()
