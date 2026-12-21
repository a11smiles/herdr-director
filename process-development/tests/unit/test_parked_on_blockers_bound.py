"""Work taken up but unable to move (parked on Tasks that block it) is bounded: while as many Tasks as there are team
seats wait for undelivered blockers that cannot start, selection takes no further fresh Task."""
import io
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.scope_intake import register_selected
from test_blocker_slot_and_new_finding import seats
from test_effects import MemoryStore


class ParkedBoundTests(unittest.TestCase):
    def test_no_fresh_task_is_taken_while_seat_count_tasks_wait_on_blockers_that_cannot_start(self):
        store = MemoryStore()
        state = seats()
        for number in (8, 9):  # three Tasks (7, 8, 9) taken up and parked on blockers 40/41, none of them startable
            state["tasks"][str(number)] = dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                               ownerDecision=dict(waitsOnTasks=[40], ask=False))
        store.state.update(state, scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"}, epoch=1)
        rows = [dict(issue=n, parent=9, status="Todo") for n in (30, 40)]
        def coverage(issue):
            ready = issue != 40
            return dict(issue=issue, ready=ready, requirement=9, next="ready" if ready else "await-requirement-review",
                        gaps=[])
        def observe(binding, row):
            return dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0)), ["One result"]
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()):
            result = register_selected(dict(machine="host", witness=root + "/head"), store, dict(slug="r", root=root),
                                       dict(issues=rows, iteration="week"), [1, 2, 7, 8, 9], 1, lambda: True,
                                       observe=observe, ready=lambda *_: True, coverage=coverage, blockers=lambda *_: [])
        self.assertNotEqual(result.get("issue"), 30, "a fresh Task was taken while 3 Tasks already wait on unstartable blockers")


if __name__ == "__main__":
    unittest.main()
