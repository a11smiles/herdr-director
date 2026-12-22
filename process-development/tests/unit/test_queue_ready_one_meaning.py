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
        # as recorded: leads stood down for a review (awaits-delivery-review), seats given up long ago, no slotWait; the
        # security review of the head is what each Task waits for, and the process runs it
        state = world({345: task(345, "review-task-security"), 483: task(483, "review-task-security"),
                       433: task(433, "await-task-checks", stage="adjudicate-delivery-gate")})
        state["issueTeams"] = {str(issue): LEAD for issue in (345, 433, 483)}
        return state

    def view(self, state, cap=8):
        now = int(time.time())
        return {row["issue"]: row for row in queue_first.classify(state, foresee.waiting(state, now, cap), now)["queue"]}

    def test_the_slot_queue_does_not_hold_a_task_that_waits_for_a_review(self):
        self.assertEqual(director.slot_queue(self.state()), [])

    def test_every_entry_the_view_calls_ready_is_one_the_slot_queue_seats(self):
        state = self.state()
        queue = director.slot_queue(state)
        for issue, row in self.view(state).items():
            self.assertEqual(row["ready"], issue in queue, (issue, row["waitsFor"]))

    def test_a_task_that_waits_for_a_review_is_listed_with_that_wait_not_with_a_free_seat(self):
        rows = self.view(self.state())
        self.assertEqual({issue: row["waitsFor"].split(" of ")[0] for issue, row in rows.items()},
                         {345: "the security review", 483: "the security review", 433: "hosted checks (CI)"})

    def test_an_entry_in_the_slot_queue_is_ready_and_waits_for_a_seat(self):
        state = self.state()
        state["tasks"]["345"]["slotWait"] = 1500
        rows = self.view(state)
        self.assertEqual((director.slot_queue(state), rows[345]["ready"], rows[345]["waitsFor"]), ([345], True, "a free seat"))

    def test_no_wait_fault_says_a_ready_entry_waited_while_a_seat_was_free_for_a_task_that_waits_for_a_review(self):
        state = self.state()
        now = int(time.time()) + 7200
        rows = foresee.waiting(state, now, 8)
        for row in rows:
            row["since"] = now - 3600
        self.assertEqual(queue_first.faults(state, rows, now, 8), [])


if __name__ == "__main__":
    unittest.main()
