"""A selection pass that its budget cuts every time still reaches every candidate within a bounded number of passes.

Candidates whose Requirement review is still being prepared are not swept (their review has not ended), so they must never sort
level with, or ahead of, candidates nobody has measured yet: eight passes once measured the same twelve of thirty-five."""
import io
import tempfile
import threading
import unittest
from unittest.mock import patch

from kit.runtime import coverage_wait, scope_intake
from test_effects import MemoryStore
from test_selection_never_waits_for_a_review import TASK

CANDIDATES = 35
LAST = 100 + CANDIDATES - 1


class Rotation(unittest.TestCase):
    def setUp(self):
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.addCleanup(coverage_wait.RUNNING.clear)
        self.addCleanup(coverage_wait.GROUPS.clear)
        self.addCleanup(scope_intake.SWEPT.clear)
        for patcher in (patch.object(coverage_wait, "CAP", threading.BoundedSemaphore(100)),
                        patch.object(scope_intake, "SELECTION_BUDGET", 10), patch.object(scope_intake, "COVERAGE_WAIT", 0.02),
                        patch("sys.stderr", io.StringIO())):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        self.rows = [dict(issue=n, status="Todo", parent=500 + n, iteration="week") for n in range(100, 100 + CANDIDATES)]
        self.measured, self.now = [], [0.0]

    def observe(self, binding, row):
        self.measured.append(row["issue"])
        self.now[0] += 1            # one second of the pass's budget for each candidate measured
        return TASK, ["AC1"]

    def coverage(self, issue):
        if issue != LAST:
            self.release.wait(30)   # every review but the last Task's is still being prepared
        return dict(issue=issue, ready=True, next="ready")

    def one_pass(self):
        with tempfile.TemporaryDirectory() as root:
            return scope_intake.select_next(
                dict(witness=root + "/head", machine="m"), self.store, dict(slug="r", root=root),
                dict(issues=self.rows, iteration="week", starts={"week": "2026-12-01"}), [], 1, lambda: True,
                observe=self.observe, ready=lambda *a, **k: True, blockers=lambda *_: [], coverage=self.coverage,
                capacity=lambda: (10, set()), clock=lambda: self.now[0])

    def test_every_candidate_is_measured_and_a_startable_one_late_in_the_order_is_seated_within_five_passes(self):
        seated = None
        for passes in range(1, 6):
            answer = self.one_pass()
            if answer.get("next") == "dispatch":
                seated = answer["issue"]
                break
        self.assertEqual((seated, set(self.measured) >= {row["issue"] for row in self.rows}), (LAST, True))


def tearDownModule():
    """The selection passes here leave the board they read in the process's memory; the next test file starts without it."""
    from kit.runtime import director
    for memory in (director.WORKING, director.BOARD, director.OFFERED, director.ASKED):
        memory.clear()


if __name__ == "__main__":
    unittest.main()
