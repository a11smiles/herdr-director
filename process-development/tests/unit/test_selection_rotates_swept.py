"""Once every candidate has been swept and the budget still cuts each pass short, the passes go round the whole queue.

The candidates were all measured and are all waiting on their Requirement's review; each pass has time for a part of them. Re-measuring
always from the front would never reach a Task late in the queue whose review is approved later: the candidate measured longest ago
goes first, earliest iteration first among them."""
import io
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import coverage_wait, scope_intake
from test_effects import MemoryStore
from test_selection_never_waits_for_a_review import TASK

CANDIDATES = 35
FIRST, LAST = 100, 100 + CANDIDATES - 1
BUDGET = 10


class SweptQueue(unittest.TestCase):
    def setUp(self):
        for patcher in (patch.object(scope_intake, "SELECTION_BUDGET", BUDGET), patch.object(scope_intake, "COVERAGE_WAIT", 0.02),
                        patch("sys.stderr", io.StringIO())):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(scope_intake.SWEPT.clear)
        self.addCleanup(getattr(scope_intake, "MEASURED", {}).clear)
        self.addCleanup(coverage_wait.RUNNING.clear)
        self.addCleanup(coverage_wait.GROUPS.clear)
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        self.rows = [dict(issue=n, status="Todo", parent=500 + n, iteration="week") for n in range(FIRST, FIRST + CANDIDATES)]
        self.measured, self.now, self.approved = [], [0.0], set()

    def observe(self, binding, row):
        self.measured.append(row["issue"])
        self.now[0] += 1            # one second of the pass's budget for each candidate measured
        return TASK, ["AC1"]

    def coverage(self, issue):
        if issue in self.approved:
            return dict(issue=issue, ready=True, next="ready")
        return dict(issue=issue, ready=False, next="await-requirement-review", gaps=[])     # its review is out with the reviewer

    def one_pass(self, rows=None, **queue):
        self.measured.clear()
        with tempfile.TemporaryDirectory() as root:
            return scope_intake.select_next(
                dict(witness=root + "/head", machine="m"), self.store, dict(slug="r", root=root),
                dict(issues=rows or self.rows, iteration="week", starts={"week": "2026-12-01"}, **queue), [], 1, lambda: True,
                observe=self.observe, ready=lambda *a, **k: True, blockers=lambda *_: [], coverage=self.coverage,
                capacity=lambda: (10, set()), clock=lambda: self.now[0])

    def test_a_task_whose_review_is_approved_after_every_candidate_was_swept_is_seated_within_one_round_of_the_queue(self):
        per_pass, seated = None, None
        for number in range(1, 20):
            if number == 7:
                self.approved.add(130)       # approved after the sixth pass, when every candidate had been swept at least once
            answer = self.one_pass()
            per_pass = per_pass or len(self.measured)
            if answer.get("next") == "dispatch":
                seated = (answer["issue"], number)
                break
        rounds = -(-CANDIDATES // per_pass) + 1
        self.assertEqual(seated and seated[0], 130, self.measured)
        self.assertLessEqual(seated[1] - 6, rounds, (seated, per_pass))

    def test_a_filtered_pass_between_the_ordinary_passes_does_not_restart_the_round(self):
        per_pass, seated = None, None
        for number in range(1, 20):
            if number == 7:
                self.approved.add(130)
            answer = self.one_pass()
            per_pass = per_pass or len(self.measured)
            if answer.get("next") == "dispatch":
                seated = (answer["issue"], number)
                break
            self.one_pass(self.rows[:3], filtered=True)         # a refill or repair pass over three issues of the queue
        rounds = -(-CANDIDATES // per_pass) + 1
        self.assertEqual(seated and seated[0], 130, self.measured)
        self.assertLessEqual(seated[1] - 6, rounds, (seated, per_pass))


def tearDownModule():
    """The selection passes here leave the board they read in the process's memory; the next test file starts without it."""
    from kit.runtime import director
    for memory in (director.WORKING, director.BOARD, director.OFFERED, director.ASKED):
        memory.clear()


if __name__ == "__main__":
    unittest.main()
