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
            for i in range(5):
                self.complete(stage, str(i))
            snapshot = copy.deepcopy(self.state)
            with self.assertRaises(BudgetExhausted):
                self.reserve(stage=stage, cause="six")
            self.assertEqual(self.state, snapshot)

    def test_older_or_invalid_stage_history_cannot_grant_extra_turns(self):
        for remaining in ({},{"plan":6},{"plan":True}):
            self.state["tasks"] = {"12":{"historyBaseline":{"remaining":remaining}}}
            with self.subTest(remaining=remaining),self.assertRaises(BudgetExhausted):
                self.reserve()
            self.assertFalse(self.state["actions"])

    def test_reservation_is_not_an_acknowledgment(self):
        record = self.reserve()
        self.assertEqual(record["status"], "reserved")
        self.assertEqual(self.reserve()["id"], record["id"])
        with self.assertRaises(Refused):
            self.reserve(cause="new-wakeup")
        with self.assertRaises(Refused):
            settle(self.state, record["id"], 3, "approved")

    def test_idempotent_seen_result_and_fenced_owner(self):
        rec = self.complete("plan", "abc")
        self.assertEqual(self.reserve(cause="abc"), rec)
        with self.assertRaises(Refused):
            self.reserve(cause="new", epoch=1)
        with self.assertRaises(Refused):
            self.reserve(stage="plan-v2")

    def test_accepted_stage_cannot_restart_itself(self):
        rec = self.reserve()
        acknowledge(self.state, rec["id"], 3, "t123")
        settle(self.state, rec["id"], 3, "approved")
        with self.assertRaises(Refused):
            self.reserve(cause="timer")

    def test_unresolved_effect_survives_owner_change(self):
        rec = self.reserve()
        self.state["epoch"] = 4
        with self.assertRaises(Refused):
            acknowledge(self.state, rec["id"], 3, "t1")
        with self.assertRaises(Refused):
            self.reserve(cause="restart", epoch=4)
