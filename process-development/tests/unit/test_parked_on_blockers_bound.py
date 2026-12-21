"""Work taken up but unable to move (parked on Tasks that block it) is bounded: while as many Tasks as there are team
seats wait for undelivered blockers none of which is moving, selection takes no further fresh Task, and a blocker that can
start is taken first."""
import io
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.scope_intake import parked_on_blockers, register_selected
from test_blocker_slot_and_new_finding import seats
from test_effects import MemoryStore


class ParkedBoundTests(unittest.TestCase):
    def pass_(self, parked=(7, 8, 9), blocker_ready=False, blocker_task=None, coverage=None):
        store = MemoryStore()
        state = seats()
        for number in parked:
            if str(number) not in state["tasks"]:
                state["tasks"][str(number)] = dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                                   ownerDecision=dict(waitsOnTasks=[40], ask=False))
        if blocker_task:
            state["tasks"]["40"] = blocker_task
        store.state.update(state, scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"}, epoch=1)
        rows = [dict(issue=n, parent=9, status="Todo") for n in (30, 40)]
        def measured(issue):
            ready = issue != 40 or blocker_ready
            return dict(issue=issue, ready=ready, requirement=9, next="ready" if ready else "await-requirement-review", gaps=[])
        def observe(binding, row):
            return dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0)), ["One result"]
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()):
            result = register_selected(dict(machine="host", witness=root + "/head"), store, dict(slug="r", root=root),
                                       dict(issues=rows, iteration="week"), [1, 2, *parked], 1, lambda: True,
                                       observe=observe, ready=lambda *_: True, coverage=coverage or measured,
                                       blockers=lambda *_: [])
        return result, store

    def test_no_fresh_task_is_taken_while_seat_count_tasks_wait_on_blockers_that_cannot_start(self):
        result, _ = self.pass_()
        self.assertNotEqual(result.get("issue"), 30, "a fresh Task was taken while 3 Tasks already wait on unstartable blockers")

    def test_a_blocker_that_can_start_is_taken_before_any_fresh_task_when_the_bound_is_hit(self):
        self.assertEqual(self.pass_(blocker_ready=True)[0].get("issue"), 40)

    def test_parked_tasks_whose_blocker_is_moving_or_that_are_too_few_do_not_hold_fresh_work_back(self):
        moving = dict(stage="development", active=None, slotEpoch=1, scope_evidence="e")
        self.assertEqual(self.pass_(blocker_task=moving)[0].get("issue"), 30)
        self.assertEqual(self.pass_(parked=(7, 8))[0].get("issue"), 30)
        self.assertEqual(parked_on_blockers(self.pass_(blocker_task=moving)[1].state), 0)

    def test_a_task_with_an_open_blocker_is_not_taken_up(self):
        gap = dict(reason="Condition 5 failed: blockers not merged or in the change the branch starts from: #40.")
        result, store = self.pass_(parked=(7,), coverage=lambda i: dict(issue=i, ready=False, requirement=9,
                                                                         next="correct-task-readiness", gaps=[gap]))
        self.assertNotEqual(result.get("next"), "dispatch")
        self.assertNotIn("30", store.state["tasks"])


if __name__ == "__main__":
    unittest.main()
