import unittest

from types import SimpleNamespace

from kit.runtime import bootstrap, director, issue_team, review_wait
from kit.runtime.director_channel import bookkeeping
from kit.runtime.scope_intake import spent_loans


def finished(stage="complete", **lead):
    """Task #160 published as PR #586 with its lead open in t1."""
    row = dict(dict(id="lead", issue=160, stage="issue-team", status="acknowledged", epoch=3, terminal="t1"), **lead)
    return dict(epoch=3, actions={"lead": row}, issueTeams={"160": "lead"}, landedTasks={}, stages={},
                tasks={"160": dict(stage=stage, slotEpoch=3, scope_evidence="e", active=None,
                                   publication=dict(pr=586, head="h"))})


class Journal:
    def __init__(self, state):
        self.state = state


def write(store, snapshot, enabled, key, task, change):
    change(store.state, store.state["tasks"][key])
    return True


class StandDownTests(unittest.TestCase):
    def test_a_finished_task_with_nothing_out_frees_its_seat_and_keeps_it_while_a_turn_is_out(self):
        state = finished()
        self.assertTrue(review_wait.waits_for_review(state, "160", state["tasks"]["160"]))
        channel = SimpleNamespace(broker=SimpleNamespace(capacity=lambda: (1, {"t1"})))
        # a finished Task holds no seat (seats.holders), even before its lead is stood down
        self.assertTrue(bootstrap.seat_is_free(channel, state))
        review_wait.stand_down(state, "160")
        self.assertTrue(bootstrap.seat_is_free(channel, state))
        busy = finished()
        busy["actions"]["qa"] = dict(id="qa", issue=160, stage="qa", status="acknowledged", epoch=3)
        self.assertFalse(bootstrap.seat_is_free(channel, busy))
        self.assertFalse(review_wait.waits_for_review(busy, "160", busy["tasks"]["160"]))
        busy["actions"]["qa"]["stage"] = "delivery-review"
        self.assertTrue(review_wait.waits_for_review(busy, "160", busy["tasks"]["160"]))

    def test_a_task_still_at_work_or_with_a_returned_gate_keeps_its_lead(self):
        for state in (finished("qa"), finished(readyReceipt="r"), finished(status="settled"),
                      finished(reviewVerdict=dict(action="v", status="Not Ready", pr=586, head="h"))):
            self.assertFalse(review_wait.waits_for_review(state, "160", state["tasks"]["160"]))

    def test_a_verdict_still_reaches_a_stood_down_lead(self):
        state = finished()
        review_wait.stand_down(state, "160")
        issue_team.record_team_verdict(state, 160, dict(action="v", pr=586, head="h"), approved=False)
        self.assertEqual(state["actions"]["lead"]["reviewVerdict"]["action"], "v")
        issue_team.record_team_verdict(state, 160, dict(action="w", pr=586, head="h"), approved=True)
        self.assertEqual((state["actions"]["lead"]["disposition"], state["actions"]["lead"]["readyReceipt"]), ("approved", "w"))


class CallBackTests(unittest.TestCase):
    def test_a_not_ready_that_returns_the_task_to_work_queues_it_ahead_of_new_work(self):
        state = finished()
        review_wait.stand_down(state, "160")
        task = state["tasks"]["160"]
        self.assertFalse(review_wait.returned_to_work(state, "160", task))
        task["stage"] = "development"
        self.assertTrue(review_wait.returned_to_work(state, "160", task))
        review_wait.call_back(state, "160", task, 50)
        self.assertEqual((task["slotWait"], task["slotResumed"], state["actions"]["lead"]["disposition"]), (50, True, "interrupted"))
        self.assertFalse(review_wait.returned_to_work(state, "160", task))

    def test_a_stage_the_process_carries_calls_nobody_back(self):
        for stage in ("verify-task-completion", "adjudicate-delivery-gate", "owner-decision", "complete"):
            state = finished(stage)
            review_wait.stand_down(state, "160")
            self.assertFalse(review_wait.returned_to_work(state, "160", state["tasks"]["160"]))

    def test_the_sweep_stands_down_then_calls_back_and_says_each_once(self):
        store, said = Journal(finished()), []
        self.assertTrue(review_wait.sweep(store, store.state, lambda: True, write=write, out=said.append))
        self.assertEqual(store.state["actions"]["lead"]["disposition"], review_wait.STOOD_DOWN)
        self.assertFalse(review_wait.sweep(store, store.state, lambda: True, write=write, out=said.append))
        store.state["tasks"]["160"]["stage"] = "qa"
        self.assertTrue(review_wait.sweep(store, store.state, lambda: True, write=write, clock=lambda: 9, out=said.append))
        self.assertEqual(said, ["Task #160 is complete and waits for its delivery review: its lead is stood down and its seat is free",
                                "Task #160 was returned to qa by its review: it takes the next free seat ahead of new work"])


class YieldedLeadTests(unittest.TestCase):
    def test_a_lead_that_gave_up_its_seat_while_the_head_was_measured_is_stood_down_when_the_task_finishes(self):
        # The seat is given up two minutes into the hosted checks (seat_yield.gates_measured): the Task that then
        # finishes still receives its verdict, and a Not Ready calls a team back, as with a lead that stayed.
        state = finished(status="settled", disposition="interrupted", seatYield=dict(step="s", at=5))
        state["tasks"]["160"].update(slotWait=5, slotYielded=5)
        said = []
        self.assertTrue(review_wait.sweep(Journal(state), state, lambda: True, write=write, out=said.append))
        self.assertEqual(state["actions"]["lead"]["disposition"], review_wait.STOOD_DOWN)
        self.assertNotIn("slotWait", state["tasks"]["160"])
        issue_team.record_team_verdict(state, 160, dict(action="v", pr=586, head="h"), approved=False)
        self.assertEqual(state["actions"]["lead"]["reviewVerdict"]["action"], "v")
        state["tasks"]["160"]["stage"] = "development"
        self.assertTrue(review_wait.sweep(Journal(state), state, lambda: True, write=write, clock=lambda: 9, out=said.append))
        self.assertEqual((state["tasks"]["160"]["slotWait"], state["actions"]["lead"]["disposition"]), (9, "interrupted"))
        # a lead interrupted any other way is not this case
        other = finished(status="settled", disposition="interrupted")
        self.assertFalse(review_wait.waits_for_review(other, "160", other["tasks"]["160"]))


class PassTests(unittest.TestCase):
    def test_recording_a_landed_merge_is_bookkeeping_and_a_seating_answer_is_not(self):
        self.assertTrue(bookkeeping(dict(next="imported-merge", issue=412)))
        for answer in (dict(next="dispatch", issue=4), dict(next="resume-existing-pr", issue=4), dict(next="no-eligible-task")):
            self.assertFalse(bookkeeping(answer))

    def test_a_lent_slot_record_ends_with_its_reason(self):
        state = dict(slotLent={"600": {}, "601": {}, "602": {}, "9": {}}, landedTasks={"602": True},
                     tasks={"600": dict(stage="complete"), "601": dict(stage="plan")})
        self.assertEqual(spent_loans(state, [600, 601, 602]), [600, 602, 9])
        self.assertEqual(spent_loans(dict(state, slotLent={"601": {}}), [601]), [])

    def test_a_seat_names_the_turns_out_and_a_registered_task_that_waits_for_its_lead(self):
        state = finished("qa")
        state["actions"]["qa"] = dict(id="qa", issue=160, stage="qa", status="acknowledged", epoch=3, terminal="t2")
        state["tasks"]["589"] = dict(stage="plan", slotEpoch=3)
        self.assertEqual(director.seat_holders(state, {"t1", "t2"}),
                         ["#160 qa (qa out)", "#589 plan (lead launching)"])


if __name__ == "__main__":
    unittest.main()
