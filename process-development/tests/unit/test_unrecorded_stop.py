"""A Task at owner-decision always has the record that says why: one the broker left bare (as #361's was for 29 seconds
on 2026-12-21, stage written by the worker's settlement and the record only by the next sweep) is recorded by the
sweep, shown as the process's own meanwhile, and returned to the stage its evidence supports if it cannot be."""
import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from kit.runtime import owner_stop, places
from kit.runtime.dispatch import Refused
from kit.runtime.owner_stop import park_or_repair, repair_unrecorded, stale_active
from test_owner_stop import MemoryStore, delivered, turn, with_lead


class UnrecordedStopTests(unittest.TestCase):
    def setUp(self):
        # #361: delivered and published as PR #707, its completion worker referred it, the stage was written, no record.
        self.store = MemoryStore()
        self.state = self.store.state
        self.task = delivered(self.state)
        self.lead = with_lead(self.state)
        self.last = turn(self.state, "conformance", "referred-to-owner")
        self.last.update(settledAt=9)
        self.task.update(publication=dict(pr=707, head="e" * 40), stage="owner-decision", active=None)

    def repair(self, **fields):
        self.task.update(fields)
        err = io.StringIO()
        with redirect_stderr(err):
            park_or_repair(self.state, 31, self.task, 100)
        return err.getvalue()

    def test_the_sweep_records_the_stop_and_asks_no_owner(self):
        self.repair()
        own = self.state["tasks"]["31"]["ownerDecision"]
        self.assertEqual((self.state["tasks"]["31"]["stage"], own.get("ask"), own.get("governor")), ("owner-decision", False, "stop"))

    def test_a_stop_that_cannot_be_recorded_returns_to_the_stage_before_it_with_one_line_naming_the_defect(self):
        with patch.object(owner_stop, "forward_or_park", side_effect=Refused("question changed after referral")):
            said = self.repair()
        live = self.state["tasks"]["31"]
        self.assertEqual((live["stage"], live.get("ownerDecision"), live["slotResumed"]), ("conformance", None, True))
        self.assertEqual(said.count("\n"), 1)
        self.assertIn("Task #31 was at owner-decision with no owner decision record: this is a defect in the process", said)
        self.assertIn("question changed after referral", said)

    def test_with_no_recorded_stage_the_gates_on_its_head_decide(self):
        self.state["actions"].pop(self.last["id"])
        self.state["stages"]["31/conformance"].remove(self.last["id"])
        self.task["stage"] = "owner-decision"
        with redirect_stderr(io.StringIO()):
            repair_unrecorded(self.state, 31, self.task, 100, "test")
        self.assertEqual(self.task["stage"], "verify-task-completion")
        self.task.update(stage="owner-decision", publication=None)
        with redirect_stderr(io.StringIO()):
            repair_unrecorded(self.state, 31, self.task, 100, "test")
        self.assertEqual(self.task["stage"], "development")

    def test_a_turn_that_is_gone_no_longer_holds_the_task(self):
        self.task["active"] = "gone"
        self.assertTrue(stale_active(self.state, self.task))
        self.repair()
        self.assertIsNone(self.state["tasks"]["31"]["active"])
        self.assertTrue(self.state["tasks"]["31"]["ownerDecision"])

    def test_advance_repairs_a_bare_task_whose_stop_cannot_be_written(self):
        self.store.state = self.state
        with patch.object(owner_stop, "forward_or_park", side_effect=KeyError("x")), redirect_stderr(io.StringIO()):
            owner_stop.advance({}, self.store, dict(slug="o/r", root="."), self.store.read()[1], lambda: True)
        self.assertEqual(self.store.state["tasks"]["31"]["stage"], "conformance")

    def test_the_view_shows_a_bare_stop_as_the_process_own_and_not_the_owners(self):
        state = dict(self.state, landedTasks={}, migrationInventory={}, issueTeams={})
        pull = dict(number=707, headRefName="issue-31-x", headRefOid="h", baseRefName="main", isDraft=False, mergeable="MERGEABLE",
                    closingIssuesReferences=[dict(number=31)], body="")
        row = places.places(dict(slug="o/r"), state, [pull])[0]
        self.assertEqual(row["place"], "process")
        self.assertNotIn("waits for the owner", row["detail"])


if __name__ == "__main__":
    unittest.main()
