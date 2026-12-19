"""A delivery review that judged nothing, or that named gates the process has since measured again, is run again
by the process itself, a bounded number of times, and its lead is told the process holds the next move."""
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import delivery_review, issue_team
from kit.runtime.delivery_review import AGAIN, RERUNS, admit_review, extend_review, rerun_owed, review_runs
from kit.runtime.dispatch import BudgetExhausted, Refused, acknowledge, new_state, settle
from kit.runtime.scheduled_review import ScheduledReview

HEAD = "a" * 40
CAUSE = f"review/42/{HEAD}/inputs"
SLOT = "o/r/completed-work-review/13"


def completed(disposition="exhausted", **last):
    """Existing PR 42 of issue 12, complete at HEAD, whose fifth delivery review settled in an earlier slot."""
    state = new_state("o/r")
    state.update(epoch=1, owner=dict(machine="host", terminal="t1"))
    entry = dict(pr=42, head=HEAD, evidence="e", completionSource="e", verifyCompletion=True, next="resume-existing-pr",
                 completionCheck=dict(next="complete", pr=42, head=HEAD))
    state["migrationInventory"] = {"12": entry}
    for ordinal in range(1, 6):
        key = f"r{ordinal}"
        state["actions"][key] = dict(id=key, issue=12, stage="delivery-review", ordinal=ordinal, epoch=1, status="settled",
                                     disposition="approved", cause=f"review/42/old{ordinal}", head="b" * 40, assessment="x",
                                     slot="o/r/completed-work-review/12")
        state["stages"].setdefault("12/delivery-review", []).append(key)
    state["actions"]["r5"].update(disposition=disposition, cause=CAUSE, head=HEAD, **last)
    state["jobs"] = {SLOT: dict(job="completed-work-review", state="reviewing",
                                candidates=[dict(issue=12, pr=42, head=HEAD, claim="free")],
                                preparations={"12": dict(next="review-evidence", evidence="ev", pr=42, head=HEAD, inputs="inputs")})}
    state["issueTeams"] = {"12": "lead"}
    state["actions"]["lead"] = dict(id="lead", issue=12, stage="issue-team", epoch=1, status="acknowledged", terminal="t9",
                                    reviewVerdict=dict(action="r5", pr=42, head=HEAD, status="Not Ready"))
    return state, entry


def admit(state, cause):
    return admit_review(state, 12, "delivery-review", cause, 1, slot=SLOT, evidence="ev")


class DeliveryReviewRerunTests(unittest.TestCase):
    def test_a_review_without_a_verdict_or_with_remeasured_gates_is_owed_again_and_a_real_not_ready_is_not(self):
        state, entry = completed()
        last = state["actions"]["r5"]
        # a Not Ready with findings stands until the process has measured the gates it named again
        self.assertIsNone(rerun_owed(state, 12, last, SLOT))
        entry["gateRechecked"] = "r5"
        self.assertIn("measured again and hold", rerun_owed(state, 12, last, SLOT))
        # never in the hour that produced it, and never while the completion fails
        self.assertIsNone(rerun_owed(state, 12, last, last["slot"]))
        entry["completionCheck"]["next"] = "resolve-existing-pr-gates"
        self.assertIsNone(rerun_owed(state, 12, last, SLOT))
        # a reviewer that stopped, ran out or never delivered judged nothing
        for fields in (dict(disposition="interrupted"), dict(disposition="exhausted"), dict(disposition="referred-to-owner"),
                       dict(disposition="approved", missingVerdict=dict(absent=True))):
            stopped, _ = completed(**fields)
            stopped["actions"]["r5"].pop("assessment")
            self.assertEqual(rerun_owed(stopped, 12, stopped["actions"]["r5"], SLOT), "it ended without a verdict")
        running, _ = completed()
        running["actions"]["r5"]["status"] = "acknowledged"
        self.assertIsNone(rerun_owed(running, 12, running["actions"]["r5"], SLOT))
        self.assertEqual([row["id"] for row in review_runs(state, 12, CAUSE + AGAIN + "1")], ["r5"])

    def test_the_stage_takes_a_bounded_number_of_further_reviews_after_its_last_turn(self):
        state, entry = completed()
        with self.assertRaises(BudgetExhausted):
            admit(copy.deepcopy(state), CAUSE + AGAIN + "1")
        entry["gateRechecked"] = "r5"
        again = admit(state, CAUSE + AGAIN + "1")
        self.assertEqual((again["ordinal"], again["status"], entry["ownerTurns"], entry["reviewExtensions"]),
                         (6, "reserved", {"delivery-review": 1}, ["r5"]))
        self.assertIs(admit(state, CAUSE + AGAIN + "1"), again)
        with self.assertRaises(Refused):
            admit(state, "review/42/" + HEAD + "/other" + AGAIN + "1")
        # the re-run says Not Ready again: one more after the next re-measurement, then the stage limit stands
        for ordinal in (6, 7):
            key = state["stages"]["12/delivery-review"][-1]
            row = state["actions"][key]
            acknowledge(state, key, 1, "t3")
            row["assessment"] = "y"
            settle(state, key, 1, "revision-required")
            self.assertEqual(row["disposition"], "exhausted")
            entry["gateRechecked"] = key
            row["slot"] = "earlier"
            if ordinal == 6:
                self.assertEqual(admit(state, CAUSE + AGAIN + "2")["ordinal"], 7)
        self.assertEqual(len(entry["reviewExtensions"]), RERUNS)
        with self.assertRaises(BudgetExhausted):
            admit(state, CAUSE + AGAIN + "3")
        self.assertFalse(extend_review(state, 12, "delivery-review", row, SLOT))

    def test_a_review_of_an_earlier_head_does_not_close_the_stage_for_the_new_head(self):
        state, entry = completed()
        state["actions"]["r5"].update(head="b" * 40, cause="review/42/" + "b" * 40)
        self.assertEqual(admit(state, CAUSE)["ordinal"], 6)
        self.assertEqual(entry["reviewExtensions"], ["r5"])
        # a registered Task is extended on its own record
        task_state, _ = completed()
        task_state.setdefault("tasks", {})["12"] = dict(stage="complete", publication=dict(pr=42, head=HEAD), gateRechecked="r5")
        self.assertTrue(extend_review(task_state, 12, "delivery-review", task_state["actions"]["r5"], SLOT))
        self.assertEqual(task_state["tasks"]["12"]["ownerTurns"], {"delivery-review": 1})

    def test_the_hourly_review_launches_the_rerun_itself_and_stops_for_the_governor_once_the_reruns_are_spent(self):
        state, entry = completed(disposition="interrupted")
        state["actions"]["r5"].pop("assessment")
        store = SimpleNamespace(read=lambda: ("tip", state), append=lambda tip, new: None)
        job = ScheduledReview(dict(machine="host", worktree="/nowhere", witness="/nowhere/w"), store, lambda: True)
        self.addCleanup(job.close)
        job.launch, job.publish = Mock(return_value=True), Mock(return_value=True)
        row, prepared = state["jobs"][SLOT]["candidates"][0], state["jobs"][SLOT]["preparations"]["12"]
        said = []
        with patch("builtins.print", lambda *words, **_: said.append(" ".join(map(str, words)))):
            self.assertTrue(job.continue_prepared(state, SLOT, state["jobs"][SLOT], row, prepared, (SLOT, 12)))
            job.launch.assert_called_once_with(SLOT, row, prepared, CAUSE + AGAIN + "1")
            job.continue_prepared(state, SLOT, state["jobs"][SLOT], row, prepared, (SLOT, 12))
            self.assertEqual(len(said), 1)
            self.assertIn("is run again by the process: it ended without a verdict", said[0])
            # both re-runs also ended without a verdict
            for number in (1, 2):
                key = f"again{number}"
                state["actions"][key] = dict(state["actions"]["r5"], id=key, cause=CAUSE + AGAIN + str(number))
                state["stages"]["12/delivery-review"].append(key)
            job.launch.reset_mock()
            # the Governor is given the stop once; every later hour finds it stopped and says nothing
            self.assertTrue(job.continue_prepared(state, SLOT, state["jobs"][SLOT], row, prepared, (SLOT, 12)))
            for _ in range(2):
                self.assertFalse(job.continue_prepared(state, SLOT, state["jobs"][SLOT], row, prepared, (SLOT, 12)))
        job.launch.assert_not_called()
        job.publish.assert_not_called()
        self.assertEqual(len(said), 2)
        self.assertIn("Task #12 stopped for a Governor ruling: the delivery review of PR #42", said[1])
        self.assertIn("was run 3 times and it ended without a verdict", said[1])
        from kit.runtime.stop_rulings import STOP
        self.assertEqual((entry["ownerDecision"]["governor"], entry["ownerDecision"]["stage"]), (STOP, "delivery-review"))
        del entry["ownerDecision"]
        # a settled review with a verdict is published as before
        state["actions"]["again2"].update(assessment="z", disposition="approved")
        self.assertTrue(job.continue_prepared(state, SLOT, state["jobs"][SLOT], row, prepared, (SLOT, 12)))
        job.publish.assert_called_once_with(SLOT, row, "again2")

    def test_the_lead_is_told_the_process_holds_the_next_move_and_a_spent_rerun_is_a_named_defect(self):
        state, entry = completed()
        status = dict(stage="await-publication-verification")
        self.assertEqual(issue_team.returned_review(state, 12, entry), dict(action="r5", spent=False))
        self.assertIsNone(issue_team.unowned_existing(state, 12, status))
        # a failed criterion is the developer's correction, not a gate
        state["actions"]["lead"]["criterionRejection"] = "r5"
        self.assertIsNone(issue_team.returned_review(state, 12, entry))
        state["actions"]["lead"].pop("criterionRejection")
        entry["reviewExtensions"] = ["x", "y"]
        self.assertTrue(issue_team.returned_review(state, 12, entry)["spent"])
        self.assertIn("still says Not Ready for a delivery gate", issue_team.unowned_existing(state, 12, status))
        for change in (lambda: state["actions"]["lead"]["reviewVerdict"].update(status="Ready"),
                       lambda: entry["completionCheck"].update(next="resolve-existing-pr-gates")):
            change()
            self.assertIsNone(issue_team.returned_review(state, 12, entry))
            state["actions"]["lead"]["reviewVerdict"]["status"] = "Not Ready"


if __name__ == "__main__":
    unittest.main()
