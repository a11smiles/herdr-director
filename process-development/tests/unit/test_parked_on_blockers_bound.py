"""Work taken up but unable to move (parked on Tasks that block it) is bounded: while as many Tasks as there are team
seats wait for undelivered blockers none of which is moving, selection takes no further fresh Task, and a blocker that can
start is taken first."""
import io
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.scope_intake import register_selected
from test_blocker_slot_and_new_finding import seats
from test_effects import MemoryStore


LATER = dict(starts={"week": "2026-12-01", "later": "2026-12-15"}, titles={"week": "week", "later": "later"})


class ParkedBoundTests(unittest.TestCase):
    def setUp(self):
        # selection notes the board in the process-wide director memory (keyed by project): leave none for other tests
        from kit.runtime import director
        for memory in (director.WORKING, director.BOARD, director.OFFERED, director.ASKED):
            memory.clear()
            self.addCleanup(memory.clear)

    def pass_(self, parked=(7, 8, 9), blocker_ready=False, blocker_task=None, coverage=None, later=False):
        store = MemoryStore()
        state = seats()
        for number in parked:
            if str(number) not in state["tasks"]:
                state["tasks"][str(number)] = dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                                   ownerDecision=dict(waitsOnTasks=[40], ask=False))
        if blocker_task:
            state["tasks"]["40"] = blocker_task
        store.state.update(state, scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"}, epoch=1)
        rows = [dict(issue=30, parent=9, status="Todo", iteration="week"),
                dict(issue=40, parent=9, status="Todo", iteration="later" if later else "week")]
        def measured(issue):
            ready = issue != 40 or blocker_ready
            return dict(issue=issue, ready=ready, requirement=9, next="ready" if ready else "await-requirement-review", gaps=[])
        def observe(binding, row):
            return dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0)), ["One result"]
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()):
            result = register_selected(dict(machine="host", witness=root + "/head"), store, dict(slug="r", root=root),
                                       dict(issues=rows, iteration="week", **LATER if later else {}), [1, 2, *parked], 1, lambda: True,
                                       observe=observe, ready=lambda *_: True, coverage=coverage or measured,
                                       blockers=lambda *_: [])
        return result, store

    def test_a_free_seat_is_never_left_empty_when_no_blocker_can_start(self):
        for later in (False, True):
            result, _ = self.pass_(later=later)
            self.assertEqual(result.get("issue"), 30, "the seat stayed empty while 3 Tasks wait on blockers that cannot start")

    def test_a_blocker_that_can_start_is_taken_before_any_fresh_task_when_the_bound_is_hit(self):
        self.assertEqual(self.pass_(blocker_ready=True)[0].get("issue"), 40)

    def test_parked_tasks_whose_blocker_is_moving_or_that_are_too_few_do_not_hold_fresh_work_back(self):
        moving = dict(stage="development", active=None, slotEpoch=1, scope_evidence="e")
        self.assertEqual(self.pass_(blocker_task=moving)[0].get("issue"), 30)
        self.assertEqual(self.pass_(parked=(7, 8))[0].get("issue"), 30)

    def test_a_task_with_an_open_blocker_is_not_taken_up(self):
        gap = dict(reason="Condition 5 failed: blockers not merged or in the change the branch starts from: #40.")
        result, store = self.pass_(parked=(7,), coverage=lambda i: dict(issue=i, ready=False, requirement=9,
                                                                         next="correct-task-readiness", gaps=[gap]))
        self.assertNotEqual(result.get("next"), "dispatch")
        self.assertNotIn("30", store.state["tasks"])


if __name__ == "__main__":
    unittest.main()
