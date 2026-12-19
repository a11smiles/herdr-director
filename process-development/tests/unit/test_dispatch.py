import copy
import unittest
from kit.runtime.dispatch import (
    reserve,
    acknowledge,
    settle,
    new_state,
    BudgetExhausted,
    STAGES,
    Refused,
)


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("repo1")
        self.state["epoch"] = 3

    def reserve(self, issue=12, stage="plan", cause="finding-1", epoch=3):
        scope=dict(verified_delivery_head=True,iteration_key="e"*64) if stage=="iteration-conflict-review" else {}
        return reserve(self.state, issue, stage, cause, epoch,**scope)

    def complete(self, stage, cause):
        receipt = self.reserve(stage=stage, cause=cause)
        acknowledge(self.state, receipt["id"], 3, "terminal:1")
        settle(self.state, receipt["id"], 3, "revision-required")
        return receipt

    def test_five_per_stage(self):
        for stage in sorted(STAGES):
            # A Requirement review's five turns are for one written state: its cause names that state.
            state = "requirement/d/after/" if stage == "requirement-review" else ""
            for i in range(5):
                self.complete(stage, state + str(i))
            snapshot = copy.deepcopy(self.state)
            with self.assertRaises(BudgetExhausted):
                self.reserve(stage=stage, cause=state + "six")
            self.assertEqual(self.state, snapshot)
            if state:
                self.assertEqual(self.reserve(stage=stage, cause="requirement/e/after/5")["ordinal"], 1)
        self.state = new_state("repo1")
        self.state["epoch"] = 3
        for remaining in ({},{"plan":6},{"plan":True}):
            self.state["tasks"] = {"12":{"historyBaseline":{"remaining":remaining}}}
            with self.subTest(remaining=remaining),self.assertRaises(BudgetExhausted):
                self.reserve()
            self.assertFalse(self.state["actions"])

    def test_reservation_is_idempotent_fenced_and_not_an_acknowledgment(self):
        record = self.reserve()
        self.assertEqual(record["status"], "reserved")
        self.assertEqual(self.reserve()["id"], record["id"])
        with self.assertRaises(Refused):
            self.reserve(cause="new-wakeup")
        with self.assertRaises(Refused):
            settle(self.state, record["id"], 3, "approved")
        self.state = new_state("repo1")
        self.state["epoch"] = 3
        rec = self.complete("plan", "abc")
        self.assertEqual(self.reserve(cause="abc"), rec)
        with self.assertRaises(Refused):
            self.reserve(cause="new", epoch=1)
        with self.assertRaises(Refused):
            self.reserve(stage="plan-v2")

    def test_accepted_or_unresolved_stage_cannot_restart_itself(self):
        rec = self.reserve()
        self.state["epoch"] = 4
        with self.assertRaises(Refused):
            acknowledge(self.state, rec["id"], 3, "t1")
        with self.assertRaises(Refused):
            self.reserve(cause="restart", epoch=4)
        self.state["epoch"] = 3
        acknowledge(self.state, rec["id"], 3, "t123")
        settle(self.state, rec["id"], 3, "approved")
        with self.assertRaises(Refused):
            self.reserve(cause="timer")
