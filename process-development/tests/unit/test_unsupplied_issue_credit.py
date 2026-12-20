"""A review the process left without the issue text its criteria name is a turn lost to the process, never a reason to ask
the owner; a park that counted the Governor's turns without that credit goes back to the Governor."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import owner_stop
from kit.runtime.dispatch import new_state, process_fault_turns
from kit.runtime.stop_rulings import NO_TURNS
from test_owner_stop import delivered, turn


class UnsuppliedIssueTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cfg = dict(project="o/r", checkoutRoot=directory.name)
        self.state = new_state("o/r")
        self.state["epoch"] = 1
        self.task = delivered(self.state)
        self.task["criteria"] = ["Given #456, when it is read, then it says what #789 says."]
        self.action = turn(self.state, "conformance", "referred-to-owner")
        self.task.update(stage="owner-decision", ownerDecision=dict(
            stage="conformance", resume="conformance", receipt="a" * 64, asked=self.action["id"], ask=True, noticed=True, question="q"))
        self.grant = owner_stop_area(self.cfg, self.action["id"]) / "grant"

    def test_a_review_whose_grant_held_no_issue_text_is_credited_and_its_park_undone_with_the_alert_withdrawn(self):
        self.assertEqual(owner_stop.unsupplied_rounds(self.cfg, self.state, 31, self.task), [])
        self.grant.mkdir(parents=True)
        self.assertEqual(owner_stop.unsupplied_rounds(self.cfg, self.state, 31, self.task), [self.action["id"]])
        (self.grant / "issues").mkdir()
        self.assertEqual(owner_stop.unsupplied_rounds(self.cfg, self.state, 31, self.task), [])
        self.assertIsNone(owner_stop.faulted_park(self.state, 31, self.task))
        self.task["processFaultTurns"] = [self.action["id"]]
        self.assertEqual(process_fault_turns(self.state, 31, "conformance"), 1)
        self.state.setdefault("reviewAssignments", {})[self.action["id"]] = dict(issue=31)
        last = owner_stop.faulted_park(self.state, 31, self.task)
        owner_stop.restore_faulted(self.state, 31, self.task, last)
        self.assertEqual((self.task["stage"], self.task.get("ownerDecision"), self.state["reviewAssignments"]), ("conformance", None, {}))
        self.assertTrue(self.action["missingVerdict"])

    def test_a_park_that_asked_the_owner_for_spent_governor_turns_returns_to_the_governor_once_they_are_credited(self):
        asked = self.action["id"]
        self.task["ownerDecision"].update(governorSpent=True, reason="the qa worker referred it")
        self.task["governorRulings"] = [dict(stage="stop", case=f"stop/task/{asked}/0", reason=NO_TURNS, at=1)]
        self.assertFalse(owner_stop.governor_credited(self.state, 31, self.task))
        self.task["processFaultTurns"] = [asked]
        with patch.object(owner_stop, "exhausted_stages", return_value=["governor"]):
            self.assertFalse(owner_stop.governor_credited(self.state, 31, self.task))
        with patch.object(owner_stop, "exhausted_stages", return_value=[]):
            self.assertTrue(owner_stop.governor_credited(self.state, 31, self.task))
        owner_stop.restore_governor(self.state, 31, self.task, 2)
        own = self.task["ownerDecision"]
        self.assertEqual((own["governor"], own["ask"], own["receipt"] != "a" * 64), ("stop", False, True))
        self.assertTrue(self.task["governorRulings"][0]["credited"])


def owner_stop_area(cfg, action):
    from kit.runtime.worker_receipts import action_area
    return action_area(cfg, action)


if __name__ == "__main__":
    unittest.main()
