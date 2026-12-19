"""A review turn the process ended itself leaves no receipt: its plan and its head stay open to review."""
import unittest

from kit.runtime import broker, idle_worker
from kit.runtime.dispatch import Refused, acknowledge, new_state, review_receipts
from kit.runtime.workflow import authorize_stage, begin_task, finish_stage, reviewed_head, stage_refusal

HEAD = "a" * 40
CLOSED = "this head and plan already have a review receipt"


def delivered():
    """A Task whose approved plan has a delivered head waiting for conformance."""
    state = new_state("project"); state["epoch"] = 1
    begin_task(state, 31, ["AC-1"])
    for stage, fields in (("plan", {}), ("development", dict(head=HEAD))):
        action = authorize_stage(state, 31, stage, 1)
        acknowledge(state, action["id"], 1, "t1")
        action.update(fields)
        finish_stage(state, 31, action["id"], 1, "approved")
    task = state["tasks"]["31"]
    task.update(approvedPlan="plan1", artifact=action["id"])
    return state, task


def review(state, stage):
    """Admit a review turn the way a dispatch does: the stage's own gate, then the closed-head rule."""
    task = state["tasks"]["31"]
    closed = reviewed_head(state, 31, stage, task)
    if closed:
        raise Refused(closed)
    action = authorize_stage(state, 31, stage, 1)
    plan = task.get("candidatePlan" if stage == "plan" else "approvedPlan")
    action.update(plan=plan, **(dict(inputHead=HEAD) if stage != "plan" else {}))
    acknowledge(state, action["id"], 1, "t2")
    return action


class ProcessEndedTurnTests(unittest.TestCase):
    def test_an_idle_closed_review_and_a_seat_yielded_qa_leave_their_head_open(self):
        state, task = delivered()
        idle = review(state, "conformance")
        self.assertEqual((idle["inputHead"], idle["plan"]), (HEAD, "plan1"))
        idle_worker.end_turn(state, idle, 10, False)
        self.assertEqual(idle["disposition"], "interrupted")
        self.assertEqual(review_receipts(state, 31, "conformance"), [])
        self.assertIsNone(stage_refusal(state, 31, "conformance"))
        again = review(state, "conformance")
        finish_stage(state, 31, again["id"], 1, "approved")
        self.assertEqual([key for key, _ in review_receipts(state, 31, "conformance")], [again["id"]])
        # A lead's own QA ended when its seat was given up is the same: the next lead is given QA on that head.
        own = review(state, "qa")
        own.update(status="settled", disposition="interrupted", settledAt=20,
                   idleClosed=dict(terminal="t2", reminders=0, at=20, toolOutage=False, seatYielded=True))
        task["active"] = None
        self.assertIsNone(stage_refusal(state, 31, "qa"))
        verdict = review(state, "qa")
        finish_stage(state, 31, verdict["id"], 1, "revision-required")
        # A turn that did give its verdict closes the head, for the lead's step and for the dispatch alike.
        task.update(stage="qa")
        self.assertEqual(stage_refusal(state, 31, "qa"), CLOSED)
        with self.assertRaisesRegex(Refused, CLOSED):
            review(state, "qa")

    def test_the_plan_rule_reads_the_same_list(self):
        state = new_state("project"); state["epoch"] = 1
        begin_task(state, 31, ["AC-1"])
        state["tasks"]["31"].update(candidatePlan="plan2")
        turn = review(state, "plan")
        self.assertTrue(broker.plan_reviewed(state, 31, "plan2"))
        idle_worker.end_turn(state, turn, 10, False)
        self.assertFalse(broker.plan_reviewed(state, 31, "plan2"))
        self.assertNotIn(turn["id"], [key for key, _ in review_receipts(state, 31, "plan")])


if __name__ == "__main__":
    unittest.main()
