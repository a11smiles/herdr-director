import unittest

from kit.runtime.dispatch import acknowledge, new_state, settle
from kit.runtime.review_repair import admit_repair


class RepairOutcomeTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("fixture")
        self.state["epoch"] = 1
        head = "b" * 40
        self.rejection = dict(record="c"*64, drop=dict(pr=12, head=head, reason="conflict", files=["a.md"]))
        self.route = dict(issue=7, next="verify-existing-pr", trainRejection=self.rejection)
        self.state.update(repairQueue=dict(epoch=1, routes=[self.route]),
            migrationInventory={"7":dict(next="resume-existing-pr", pr=12, head=head,
                registration=dict(historyBaseline=dict(remaining=dict(development=2))))})
        self.action = admit_repair(self.state, 7, self.rejection, 1)
        acknowledge(self.state,self.action["id"],1,"worker")
        self.route.update(selection=dict(receipt=self.action["id"]), checkedSlot="previous")

    def test_revision_releases_selection_for_one_successor_in_the_original_budget(self):
        from kit.runtime.review_repair import reconcile_repair_outcome
        settle(self.state,self.action["id"],1,"revision-required")
        reconcile_repair_outcome(self.state,self.action)
        self.assertNotIn("selection",self.route)
        self.assertNotIn("checkedSlot",self.route)
        successor = admit_repair(self.state,7,self.rejection,1)
        self.assertNotEqual(successor["id"],self.action["id"])
        self.assertEqual(successor["ordinal"],5)
        self.assertEqual(admit_repair(self.state,7,self.rejection,1)["id"],successor["id"])

    def test_terminal_dispositions_leave_an_issue_specific_handoff_in_the_journal(self):
        from kit.runtime.review_repair import reconcile_repair_outcome
        from copy import deepcopy
        for disposition in ("exhausted","referred-to-owner"):
            with self.subTest(disposition=disposition):
                state = deepcopy(self.state)
                settle(state,self.action["id"],1,disposition)
                reconcile_repair_outcome(state,state["actions"][self.action["id"]])
                outcome = state["repairQueue"]["routes"][0]["selection"]
                self.assertEqual((outcome["next"],outcome["issue"],outcome["receipt"],outcome["reason"]),
                                 ("route-owner-decision",7,self.action["id"],disposition))
