"""A correction that leaves the head unchanged disputes the finding: one same-head review, then the Governor rules."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import adjudication
from kit.runtime.adjudication import open_stalled_disputes, rule_disputes
from kit.runtime.director_channel import correction_for_head
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.reviews import record_stop
from kit.runtime.worker_receipts import dispute_response
from kit.runtime.workflow import authorize_correction, dispute_pending, open_dispute, reviewed_head
from test_broker_cli_destination import Fixture
from test_effects import MemoryStore

HEAD = "h" * 40


def correct(state):
    """Ask for the correction of issue 7's last rejection, as the lead's dispatch does."""
    return authorize_correction(state, 7, {}, HEAD, [], 1)


def stalled(state, review_stage="conformance", **task):
    """Issue 7 after its developer settled approved on the head the last review rejected."""
    state["actions"].update(
        rv=dict(id="rv", issue=7, stage=review_stage, disposition="revision-required", inputHead=HEAD, finding="f" * 64, ordinal=2),
        dev=dict(id="dev", issue=7, stage="development", disposition="approved", head=HEAD, inputHead=HEAD, reviewReceipt="rv"))
    state["stages"][f"7/{review_stage}"] = ["r0", "rv"]
    state.setdefault("tasks", {})["7"] = dict(stage="conformance", active=None, artifact="dev", criteria=["AC1"], correction=None, resolved=[],
                               rechecks=dict(conformance="dev", qa="dev"), **task)
    return state["tasks"]["7"]


class PendingRulingTests(unittest.TestCase):
    def test_a_disputed_finding_awaiting_the_governor_is_neither_owed_nor_admitted_as_a_review(self):
        state = MemoryStore().state
        task = stalled(state, review_stage="qa")
        task.update(stage="qa", approvedPlan="p", rechecks={})
        state["actions"]["rv"].update(plan="p", status="settled")
        state["actions"]["r0"] = dict(id="r0", issue=7, stage="qa", status="settled", disposition="revision-required")
        self.assertFalse(dispute_pending(task))
        task["disputeCase"] = dict(state="pending", receipt="rv", first="r0", development="dev", head=HEAD, stage="qa")
        self.assertTrue(dispute_pending(task))
        self.assertIn("awaits the Governor", reviewed_head(state, 7, "qa", task))
        task["disputedReview"] = dict(receipt="rv", development="dev", head=HEAD, stage="qa", dismissed=True)
        self.assertFalse(dispute_pending(task))
        self.assertNotIn("awaits the Governor", str(reviewed_head(state, 7, "qa", task)))


class DisputeTests(unittest.TestCase):
    def test_an_unchanged_head_goes_back_to_the_review_that_rejected_it_once(self):
        store = MemoryStore()
        state = store.state
        task = stalled(state, reviewStop=dict(stage="conformance", receipt="rv", finding="f" * 64))
        self.assertTrue(open_dispute(state, 7, state["actions"]["dev"]))
        self.assertEqual(task["disputedReview"], dict(receipt="rv", development="dev", head=HEAD, stage="conformance"))
        self.assertEqual((task["reviewPermit"], task["forwardPermit"]), (dict(receipt="rv", candidate=HEAD), "rv"))
        self.assertIsNone(correction_for_head(state, 7, task))
        # a correction that came back on the same head is answered: the review that asked for it judges the head again
        task.pop("disputedReview")
        task["stage"] = "conformance"
        self.assertEqual(correction_for_head(state, 7, task), "rv")
        task["correctionReceipts"] = {"rv": "dev"}
        self.assertIsNone(correction_for_head(state, 7, task))
        task.pop("correctionReceipts")
        task["disputedReview"] = dict(receipt="rv", development="dev", head=HEAD, stage="conformance")
        # one finding gets one such review
        task.pop("disputedReview")
        self.assertFalse(open_dispute(state, 7, state["actions"]["dev"]))
        # a QA finding returns to QA; a changed head, a measured correction or an earlier dispute review do not qualify
        task = stalled(state, review_stage="qa")
        self.assertTrue(open_dispute(state, 7, state["actions"]["dev"]))
        self.assertEqual((task["stage"], task["rechecks"]), ("qa", dict(qa="dev")))
        self.assertNotIn("reviewPermit", task)
        for label, change in (("changed head", ("dev", dict(inputHead="g" * 40))), ("measured", ("dev", dict(measurement="m"))),
                              ("gate", ("dev", dict(gateEvidence="g"))), ("referred", ("dev", dict(disposition="referred-to-owner"))),
                              ("already a dispute review", ("rv", dict(dispute=dict(receipt="r0")))),
                              ("approved review", ("rv", dict(disposition="approved")))):
            with self.subTest(label):
                task = stalled(state)
                state["actions"][change[0]].update(change[1])
                self.assertFalse(open_dispute(state, 7, state["actions"]["dev"]))
                self.assertNotIn("disputedReview", task)
        task = stalled(state)
        task["active"] = "x"
        self.assertEqual(open_stalled_disputes(state), [])
        task = stalled(state)
        self.assertEqual(open_stalled_disputes(state), [7])
        self.assertEqual(open_stalled_disputes(state), [])

    def test_a_second_rejection_on_the_same_head_is_ruled_by_the_governor_and_falls_back_without_a_ruling(self):
        cfg = dict(machine="m", project="r", governorEvidence="/unused")
        def pending():
            store = MemoryStore()
            store.state["owner"] = dict(machine="m", terminal="t1")
            task = stalled(store.state, reviewStop=dict(stage="conformance", receipt="rv2", finding="f" * 64))
            review = dict(id="rv2", issue=7, stage="conformance", disposition="revision-required", inputHead=HEAD, finding="f" * 64,
                          plan="p", dispute=dict(receipt="rv", development="dev", head=HEAD, stage="conformance"))
            store.state["actions"]["rv2"] = review
            store.state["stages"]["7/conformance"] = ["rv", "rv2"]
            record_stop(store.state, task, review)
            return store, task
        store, task = pending()
        self.assertEqual(task["disputeCase"], dict(state="pending", receipt="rv2", first="rv", development="dev", head=HEAD,
                                                   stage="conformance"))
        self.assertIsNone(correction_for_head(store.state, 7, task))
        with patch("kit.runtime.workflow.correction_action", return_value="cause"), self.assertRaisesRegex(Refused, "disputed"):
            correct(store.state)
        packet = dict(action="dispute/conformance/rv2/" + HEAD)
        def rule(result):
            store, _ = pending()
            with patch.object(adjudication, "dispute_packet", return_value=packet), \
                    patch.object(adjudication, "governor_target", return_value={}), \
                    patch.object(adjudication, "decide_case", **result) as decide:
                rule_disputes(cfg, store, None, None)
            self.assertEqual(decide.call_args.args[3], packet)
            return store, store.state["tasks"]["7"]
        store, task = rule(dict(return_value=dict(route="implement", choice="dismiss-finding", closure="The code parses the body.")))
        self.assertEqual(task["disputeCase"]["state"], "dismissed")
        self.assertEqual(task["disputedReview"], dict(receipt="rv2", development="dev", head=HEAD, stage="conformance", dismissed=True,
                                                      instruction="The Governor ruled: The code parses the body."))
        self.assertEqual(task["reviewPermit"], dict(receipt="rv2", candidate=HEAD))
        store, task = rule(dict(return_value=dict(route="implement", choice="developer-changes-code", closure="Parse string bodies.")))
        self.assertEqual((task["disputeCase"]["state"], task["disputeCase"]["instruction"]),
                         ("change", "The Governor ruled: Parse string bodies."))
        self.assertNotIn("disputedReview", task)
        self.assertEqual(correction_for_head(store.state, 7, task), "rv2")
        with patch("kit.runtime.workflow.correction_action", return_value="cause"), \
                patch("kit.runtime.workflow.reserve", return_value=dict(id="d2")):
            action = correct(store.state)
        self.assertEqual(action["disputeRuling"], "The Governor ruled: Parse string bodies.")
        self.assertNotIn("disputeCase", task)
        # no ruling: the finding stands and the stage's turn limit ends the cycle
        for label, result in (("referred", dict(return_value=dict(route="owner"))), ("failed", dict(side_effect=Refused("no")))):
            with self.subTest(label):
                _, task = rule(result)
                self.assertEqual((task["disputeCase"]["state"], task["disputeCase"]["instruction"]), ("change", None))
        _, task = rule(dict(return_value=dict(route="await-evidence")))
        self.assertEqual(task["disputeCase"]["state"], "pending")
        with self.assertRaises(Conflict):
            rule(dict(side_effect=Conflict("busy")))
        # a dismissed finding's review, and an exhausted turn, open no case
        store, task = pending()
        task.pop("disputeCase")
        record_stop(store.state, task, dict(store.state["actions"]["rv2"], dispute=dict(dismissed=True)))
        record_stop(store.state, task, dict(store.state["actions"]["rv2"], disposition="exhausted"))
        self.assertNotIn("disputeCase", task)

    def test_the_briefs_carry_the_dispute_to_the_developer_the_reviewer_and_back(self):
        with tempfile.TemporaryDirectory() as scratch:
            with patch("kit.runtime.worker_receipts.action_area", return_value=Path(scratch)):
                self.assertIn("no written response", dispute_response({}, "dev"))
                (Path(scratch) / "outbox").mkdir()
                (Path(scratch) / "outbox/dispute.md").write_text(" sentry.ts:146 parses the body \n")
                self.assertEqual(dispute_response({}, "dev"), "sentry.ts:146 parses the body")
                developer = Fixture("development", scratch, task=dict(artifact="art"), reviewReceipt="rv")
                developer.state["actions"].update(rv=dict(id="rv"), art=dict(head="head1"))
                developer.send()
                self.assertIn("/run/process-outbox/dispute.md", developer.mocks["launch_argv"].call_args.args[2])
                ruled = Fixture("development", scratch, task=dict(artifact="art"), reviewReceipt="rv", disputeRuling="The Governor ruled: X.")
                ruled.state["actions"].update(rv=dict(id="rv"), art=dict(head="head1"))
                ruled.send()
                brief = ruled.mocks["launch_argv"].call_args.args[2]
                self.assertIn("The Governor ruled: X. Change the code", brief)
                self.assertNotIn("dispute.md", brief)
                for dismissed, words in ((False, "answered the last finding without changing the code"), (True, "That ruling is binding")):
                    reviewer = Fixture("conformance", scratch, task=dict(artifact="art"),
                                       dispute=dict(receipt="rv", development="dev", head="head1", stage="conformance", dismissed=dismissed))
                    reviewer.state["actions"].update(rv=dict(id="rv"), art=dict(head="head1"))
                    reviewer.send()
                    brief = reviewer.mocks["launch_argv"].call_args.args[2]
                    self.assertIn(words, brief)
                    self.assertIn("a gap in the plan's wording is not a finding when the code meets the criterion", brief)
                    attached = reviewer.mocks["issue_grant"].call_args.kwargs["correction"]
                    self.assertEqual((attached["finding"], attached["developerResponse"]),
                                     ({"kind": "finding"}, "sentry.ts:146 parses the body"))
                    self.assertEqual("governorRuling" in attached, dismissed)


if __name__ == "__main__":
    unittest.main()
