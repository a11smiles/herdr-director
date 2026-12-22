"""The seat kept for a Task is lent at once when the Task it waits on has its review held back after repeated hangs.

Held back, the blocker's step is not running, so no age says how long it has been prepared: the seat would sit empty for the whole
backoff. The answer of a held-back review is the reason to lend."""
import io
import threading
import time
import unittest
from unittest.mock import patch

from kit.runtime import coverage_wait as cw, scope_intake
from test_selection_pass_budget import fresh_store, kept, run_pass

BLOCKED = dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e" * 64, criteria=["It works."],
               ownerDecision=dict(ask=False, at=1, noticed=True, resume="qa", stage="qa", waitsOnTasks=[601], reason="Task #601 blocks it"))


class HeldBackBlocker(unittest.TestCase):
    def test_the_seat_kept_for_the_waiting_task_is_lent_the_pass_its_blockers_review_is_held_back(self):
        hang = threading.Event()
        self.addCleanup(hang.set)
        for name in ("RUNNING", "GROUPS", "HUNG"):
            self.addCleanup(getattr(cw, name).clear)
        self.addCleanup(scope_intake.SWEPT.clear)
        def coverage(issue):
            hang.wait(60)
            return dict(issue=issue, ready=True, next="ready")
        rows = [dict(issue=601, status="Todo", parent=70, iteration="week")]
        store = fresh_store()
        store.state.setdefault("tasks", {})["157"] = BLOCKED
        with patch.object(scope_intake, "COVERAGE_WAIT", 0.02), patch.object(cw, "STUCK_AFTER", 0.2):
            for _ in range(4):                      # three abandons, then the held-back answer
                run_pass(store, rows, coverage, capacity=lambda: (2, set()))
                time.sleep(0.3)
            run_pass(store, rows, coverage, capacity=lambda: (2, set()))
        self.assertGreaterEqual(cw.HUNG[("r", 601)]["count"], cw.MOST_ABANDONS)
        self.assertIn("601", store.state.get("slotLent", {}), (store.state.get("slotLent"), dict(kept(store.state))))


if __name__ == "__main__":
    unittest.main()
