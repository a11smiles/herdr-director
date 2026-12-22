"""An entry the under-work view calls ready is one the slot queue seats: a Task whose only wait is a process step is not ready.

Recorded 22 December: three Tasks of the project yielded their seats while the process carried their step (hosted checks, the
security review of their head). The view listed each as ready, "waits for a free seat", while the slot queue holds none of
them and selection said "no queue entry is ready" and started net new work: two definitions of ready. The view now reads
the same facts the queue reads."""
import time
import unittest

from kit.runtime import director, foresee, queue_first
from kit.runtime.dispatch import new_state

LEAD = "a" * 64


def task(issue, check, *, comments=False, yielded_kind="process", stage="verify-task-completion"):
    return dict(stage=stage, active=None, slotEpoch=3, scope_evidence="e" * 64, criteria=["It works."],
                publication=dict(pr=900 + issue, head="b" * 40), issueTeam=None,
                completionCheck=dict(head="b" * 40, next=check, pr=900 + issue),
                seatYields=[dict(at=1000 + issue, kind=yielded_kind, lead=LEAD, mark="m", step="s",
                                 reason="yielded its seat after 2 idle minutes: the process publishes this Task's pull request, which needs no team")])


def world(tasks):
    state = new_state("o/r")
    state["epoch"] = 3
    state["owner"] = dict(machine="m", terminal="t0")
    state["tasks"] = {str(issue): record for issue, record in tasks.items()}
    state["actions"][LEAD] = dict(id=LEAD, issue=345, stage="issue-team", epoch=3, status="settled", disposition="awaits-delivery-review")
    return state


class OneMeaningTests(unittest.TestCase):
    def state(self):
        # as recorded: leads ended (awaits-delivery-review), seats given up long ago, no slotWait, the next step owed to a team
        state = world({345: task(345, "review-task-security"), 483: task(483, "review-task-security"),
                       433: task(433, "await-task-checks", stage="adjudicate-delivery-gate")})
        state["issueTeams"] = {str(issue): LEAD for issue in (345, 433, 483)}
        return state

    def view(self, state, cap=8):
        now = int(time.time())
        return {row["issue"]: row for row in queue_first.classify(state, foresee.waiting(state, now, cap), now)["queue"]}

    def test_a_task_that_gave_its_seat_up_and_is_owed_a_team_step_stands_in_the_slot_queue_in_the_order_it_yielded(self):
        self.assertEqual(director.slot_queue(self.state()), [345, 483])

    def test_every_entry_the_view_calls_ready_is_one_the_slot_queue_seats(self):
        state = self.state()
        queue = director.slot_queue(state)
        rows = self.view(state)
        self.assertEqual({issue for issue, row in rows.items() if row["ready"]}, set(queue))
        self.assertEqual({issue: rows[issue]["waitsFor"] for issue in queue}, {345: "a free seat", 483: "a free seat"})

    def test_a_task_whose_step_the_process_carries_is_not_ready_for_a_seat(self):
        rows = self.view(self.state())
        self.assertFalse(rows[433]["ready"])

    def test_nothing_is_ready_and_unqueued_in_the_queue_the_net_new_decision_reads(self):
        state = self.state()
        self.assertEqual(director.launchable_queue(state), [345, 483])


if __name__ == "__main__":
    unittest.main()
