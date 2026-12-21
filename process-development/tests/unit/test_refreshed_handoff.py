"""The head the process's own base refresh made is the new commit a gate correction turn is owed."""
import json
from unittest.mock import Mock

from kit.runtime import refreshed_handoff as rh
from kit.runtime.governor import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.workflow import finish_stage
from test_comment_rounds import HEAD, CommentRoundFixture

MERGED = "b" * 40


class RefreshedHandoffTests(CommentRoundFixture):
    def correction(self, digest, given=MERGED):
        self.task.update(stage="development", active="now", correction=digest, gateCorrection=dict(head=HEAD, digest=digest),
                         baseRefreshed=dict(head=HEAD, merge=MERGED, base="c" * 40))
        action = self.turn("now", gateEvidence=digest)
        action.update(status="acknowledged", disposition=None, inputHead=given)
        return action

    def settle(self, action, head):
        from types import SimpleNamespace
        from kit.runtime.broker import Broker
        broker = Mock(verify_head=Mock(), premise_config=self.cfg)
        broker._verify_developer_head = lambda *args: Broker._verify_developer_head(broker, *args)
        shape = SimpleNamespace(plan_approval=False, reviewing=False, dev_result=True, assessment_required=False, risk_verdict=False)
        Broker._verify_settlement(broker, self.state, action, dict(head=head), shape)
        return broker.verify_head

    def test_a_finding_on_one_head_a_refresh_to_another_and_the_developer_handing_that_back_is_a_correction(self):
        for name, packet in (("review comments", self.packet("Rename it.", "Harden it.")),
                             ("a failed hosted check", save_bytes(self.storage, json.dumps(dict(
                                 gate="delivery-gates", head=HEAD, failed=["checks"])).encode()))):
            with self.subTest(name):
                action = self.correction(packet)
                self.assertTrue(rh.refreshed(self.state, action))
                self.task["publication"]["head"] = HEAD
                self.settle(action, MERGED).assert_called_once()
                self.assertEqual(action["head"], MERGED)
                finish_stage(self.state, 1, "now", self.state["epoch"], "approved")
                self.assertEqual((self.task["stage"], "gateCorrection" in self.task, self.task["artifact"]),
                                 ("conformance", False, "now"))
                self.state["stages"]["1/development"].remove("now")

    def test_an_unchanged_head_that_is_the_one_the_finding_was_measured_on_is_still_refused(self):
        action = self.correction(self.packet("Rename it."), given=HEAD)
        self.assertFalse(rh.refreshed(self.state, action))
        with self.assertRaisesRegex(Refused, "delivery gate correction"):
            self.settle(action, HEAD)
        with self.subTest("a head that is not the recorded refresh is no refresh"):
            action = self.correction(self.packet("Rename it."), given="d" * 40)
            self.assertFalse(rh.refreshed(self.state, action))

    def test_the_park_for_the_refused_handoff_of_a_refreshed_head_is_lifted_and_another_park_is_not(self):
        said = "delivery gate correction: the head bbbbbbbbbbbb is unchanged and no answers.json is in your outbox"
        self.correction(self.packet("Rename it."))
        self.task.update(stage="owner-decision", active=None, ownerDecision=dict(
            defect=True, stage="development", resume="development", receipt="r", stopped=said))
        self.assertIn("base refresh", rh.lift(self.state, 1, self.task, 9))
        self.assertEqual((self.task["stage"], "ownerDecision" in self.task, "gateCorrection" in self.task), ("development", False, True))
        self.task.update(stage="owner-decision", ownerDecision=dict(defect=True, stage="development", receipt="r", stopped="other"))
        self.assertIsNone(rh.lift(self.state, 1, self.task, 9))
