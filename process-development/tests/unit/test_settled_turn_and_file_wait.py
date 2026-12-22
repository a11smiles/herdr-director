"""A stage the Task owes is never answered with a turn that already settled, and Tasks that overlap and wait for files
on each other are ordered, so the one that goes first is never held by the one that waits behind it."""
import io
import unittest

from kit.runtime import admission, issue_team, workflow
from kit.runtime.dispatch import Refused, acknowledge, new_state, reserve


class Dispatching(unittest.TestCase):
    turn = refused = None

    def stage(self, state, issue, stage):
        self.turn = self.refused = None
        try:
            self.turn = workflow.authorize_stage(state, issue, stage, 1)
        except Refused as error:
            self.refused = str(error)


class SettledTurnTests(Dispatching):
    def world(self, disposition, **fields):
        state = new_state("project")
        state["epoch"] = 1
        workflow.begin_task(state, 123, ["AC-1"])
        task = state["tasks"]["123"]
        task.update(stage="development", approvedPlan="p1", candidatePlan="p1", artifact="art", correction="dg",
                    gateCorrection=dict(head="h1", digest="dg"))
        state["actions"]["art"] = dict(id="art", head="h1", disposition="approved", status="settled", issue=123, stage="development")
        done = reserve(state, 123, "development", "correction/dg", 1, approved_correction=True)
        acknowledge(state, done["id"], 1, "t1")
        done.update(status="settled", disposition=disposition, inputHead="h1", plan="p1", **fields)
        task["artifact"] = done["id"]
        done["head"] = "h1"
        return state, task, done

    def test_a_correction_the_turn_answered_without_a_new_head_is_owed_again_as_a_turn_of_its_own(self):
        # The live shape: the developer's turn on a gate finding settled approved on the head it was given, a ruling then
        # asked for the correction in code, and the same finding on the same head hashes to that turn.
        state, task, done = self.world("approved")
        self.stage(state, 123, "development")
        self.assertIsNone(self.refused)
        self.assertEqual((self.turn["status"], self.turn["cause"]), ("reserved", "correction/dg"))
        self.assertNotEqual(self.turn["id"], done["id"])
        self.assertEqual(task["active"], self.turn["id"])
        self.assertEqual(state["stages"]["123/development"], [done["id"], self.turn["id"]])

    def test_a_turn_that_ended_with_no_record_is_followed_by_a_turn_of_its_own_for_every_stage(self):
        state, task, done = self.world("interrupted")
        self.stage(state, 123, "development")
        self.assertEqual((self.turn["status"], self.turn["id"] != done["id"]), ("reserved", True))
        for stage in ("conformance", "qa", "completion"):
            with self.subTest(stage):
                state = new_state("project")
                state["epoch"] = 1
                workflow.begin_task(state, 123, ["AC-1"])
                state["tasks"]["123"].update(stage=stage, approvedPlan="p1", candidatePlan="p1", artifact="art",
                                             rechecks={stage: "d1"})
                state["actions"]["art"] = dict(id="art", head="h1", disposition="approved", status="settled", issue=123,
                                               stage="development")
                ended = reserve(state, 123, stage, "recheck/d1", 1, approved_correction=True)
                acknowledge(state, ended["id"], 1, "t1")
                ended.update(status="settled", disposition="interrupted", inputHead="h1", plan="p1")
                self.stage(state, 123, stage)
                self.assertEqual((self.turn["status"], self.turn["id"] != ended["id"]), ("reserved", True))


def waiting(state, number, files, *, claim=True, seated=True, since=100, **record):
    """A Task at development with a worker nowhere, a claim on `files` and a dispatch that waits for them."""
    workflow.begin_task(state, number, ["AC-1"])
    task = state["tasks"][str(number)]
    task.update(stage="development", iterationStart="2026-01-01", launchAdmission=dict(policy="launch-rules", writeFiles=files, hotFiles=[]),
                **record)
    done = reserve(state, number, "development", "initial", 1)
    acknowledge(state, done["id"], 1, "t1")
    done.update(status="settled", disposition="approved")
    lead = dict(id=f"lead{number}", issue=number, stage="issue-team", status="acknowledged" if seated else "settled", epoch=1)
    state["actions"][lead["id"]] = lead
    state.setdefault("issueTeams", {})[str(number)] = lead["id"]
    state.setdefault("fileWaits", {})[str(number)] = dict(lead=lead["id"], role="developer", files=files, reason="x", since=since)
    if not seated:
        task.update(slotWait=since, slotYielded=since, seatYields=[dict(kind="files")])
    return task


class FileWaitTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("project")
        self.state["epoch"] = 1
        self.state.setdefault("issueTeams", {})
        waiting(self.state, 456, ["a.txt", "shared.json"], since=100)
        waiting(self.state, 789, ["b.txt", "shared.json"], since=200)

    def test_two_waiting_tasks_that_overlap_with_no_worker_out_are_ordered_and_the_earlier_goes_first(self):
        self.assertIsNone(admission.held_by(self.state, 456, ["shared.json"]), "the earlier waiter is held by nobody")
        self.assertIsNone(admission.held_by(self.state, 789, ["shared.json"]), "no worker is out: nobody writes the file, nobody holds it")
        self.assertEqual(admission.waiting_ahead(self.state, 789, ["shared.json"]), 456, "the later still stands behind the earlier in the line")

    def test_a_claim_without_a_worker_never_holds_the_earlier_iteration_and_a_worker_out_always_holds(self):
        self.state["tasks"]["789"]["iterationStart"] = "2025-01-01"
        self.assertIsNone(admission.held_by(self.state, 789, ["shared.json"]))
        self.assertIsNone(admission.held_by(self.state, 456, ["shared.json"]))
        out = reserve(self.state, 456, "development", "correction/x", 1, approved_correction=True)
        out["status"] = "acknowledged"
        self.assertEqual(admission.held_by(self.state, 789, ["shared.json"]), 456, "a turn in flight holds the files")

    def test_a_wait_that_stands_yielded_is_ordered_the_same_and_a_ring_is_logged_once_and_broken(self):
        state = new_state("project")
        state["epoch"] = 1
        waiting(state, 456, ["shared.json"], since=100, seated=False)
        waiting(state, 789, ["shared.json"], since=200)
        self.assertIsNone(admission.held_by(state, 456, ["shared.json"]))
        self.assertIsNone(admission.held_by(state, 789, ["shared.json"]), "a Task that gave its seat up holds nobody")
        out = io.StringIO()
        issue_team.RINGS.clear()
        self.assertFalse(issue_team.note_wait_rings(state, out), "the order leaves no ring")
        # a ring the order does not reach: both claim, neither waits in the line, each waits on the other's claim
        ring = {456: {789}, 789: {456}}
        original = admission.blockers
        admission.blockers = lambda state, number, files: ring[number]
        try:
            self.assertEqual(admission.wait_cycles(state), [[456, 789]])
            self.assertEqual(admission.ring_yielders(state), {789})
            self.assertTrue(issue_team.note_wait_rings(state, out))
            self.assertFalse(issue_team.note_wait_rings(state, out))
        finally:
            admission.blockers = original
        self.assertEqual(out.getvalue().count("File wait ring: #456, #789"), 1)
        self.assertIn("#456 goes first", out.getvalue())


if __name__ == "__main__":
    unittest.main()
