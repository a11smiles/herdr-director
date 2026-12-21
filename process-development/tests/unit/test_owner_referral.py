import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.alerts import advance_question, queue_question
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan
from test_effects import MemoryStore


class OwnerReferralTests(unittest.TestCase):
    def answer_metadata_referral(self, published_head):
        self.cfg["worktree"]="/project"
        answer="remeasure-published-metadata"
        packet=dict(self.packet,action="delivery-gate/measurement",options=[answer,"retain-delivery-hold"])
        key=queue_question(self.cfg,self.store,1,packet,dict(route="owner"))
        self.store.state["questions"][key].update(state="open",parent="director",machine="machine",terminal="alert")
        self.store.state["tasks"]={"7":dict(stage="owner-decision",publication=dict(head=published_head),
            gateDecision=dict(gate="metadata",digest="measurement",head="a"*40,exhausted=False))}
        self.witness.with_suffix(".alerts").joinpath(key+".answer").write_text(
            f"12:34:56 EVENT ANSWER {key[:20]}: {answer}\n")
        reader=Mock(return_value=Mock(stdout=json.dumps(dict(state="finished",exit_code=0))))
        with patch("kit.runtime.alerts.find_launch",return_value="alert"):
            row=advance_question(self.cfg,self.store,key,reader)
        return row,self.store.state["tasks"]["7"]

    def test_current_metadata_referral_resumes_verification_on_the_recorded_head(self):
        row,task=self.answer_metadata_referral("a"*40)
        self.assertTrue(row["applied"])
        self.assertEqual((task["stage"],task["metadataRemeasured"]),("verify-task-completion","measurement"))
        self.assertNotIn("gateDecision",task)

    def test_answer_for_a_superseded_pr_head_cannot_release_a_delivery_hold(self):
        row,task=self.answer_metadata_referral("b"*40)
        self.assertEqual(row["state"],"answered")
        self.assertNotIn("applied",row)
        self.assertEqual((task["stage"],task["gateDecision"]["head"]),("owner-decision","a"*40))

    def test_cleanup_of_an_answered_alert_cannot_remove_another_terminal(self):
        self.cfg["worktree"] = "/project"
        row = dict(state="answered", machine="machine", parent="director", terminal="ask-original")
        self.store.state["questions"] = {"question": row}
        commands = Mock()
        with patch("kit.runtime.alerts.find_launch", return_value="different-terminal"):
            with self.assertRaisesRegex(Refused, "answered question terminal changed"):
                advance_question(self.cfg, self.store, "question", commands)
        commands.assert_not_called()
        self.assertEqual(self.store.tip, 0)
        self.assertNotIn("released", self.store.state["questions"]["question"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.witness = Path(temp.name) / "head"
        self.cfg = dict(project="r", machine="machine", witness=str(self.witness))
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="machine", terminal="director")
        self.packet = dict(project="r", issue=7, action="implementation-choice", measurement="observed",
                           criteria=["Publish the verified revision."], options=["wait", "proceed"],
                           evidence="Private decision evidence.", risk="high", category="implementation")

    def test_only_owner_routed_implementation_questions_enter_the_alert_queue(self):
        for category, route in (("product", "owner"), ("implementation", "implement")):
            with self.subTest(category=category, route=route):
                self.assertIsNone(queue_question(self.cfg, self.store, 1,
                    dict(self.packet, category=category), dict(route=route)))
        self.assertEqual(self.store.tip, 0)
        self.assertFalse(self.witness.with_suffix(".alerts").exists())

    def test_repeated_referral_keeps_one_private_packet_and_one_journal_entry(self):
        ruling = dict(route="owner")
        key = queue_question(self.cfg, self.store, 1, self.packet, ruling)
        self.assertEqual(queue_question(self.cfg, self.store, 1, self.packet, ruling), key)
        self.assertEqual(self.store.tip, 1)
        row = self.store.state["questions"][key]
        details = json.loads(read_plan(self.witness.with_suffix(".alerts"), row["details"]))
        self.assertEqual(details["evidence"], self.packet["evidence"])
        self.assertNotIn(self.packet["evidence"], json.dumps(self.store.state))
        # A still-pending question whose packet changed says what the process knows now: written once, refused never.
        changed = dict(self.packet, options=["different"])
        self.assertEqual(queue_question(self.cfg, self.store, 1, changed, ruling), key)
        self.assertEqual(self.store.tip, 2)
        self.assertEqual(json.loads(read_plan(self.witness.with_suffix(".alerts"), self.store.state["questions"][key]["details"]))["options"],
                         ["different"])
        self.assertEqual(queue_question(self.cfg, self.store, 1, changed, ruling), key)
        self.assertEqual(self.store.tip, 2, "an idle pass writes nothing")
        # One already put to its owner stands as asked.
        self.store.state["questions"][key]["state"] = "open"
        self.assertEqual(queue_question(self.cfg, self.store, 1, self.packet, ruling), key)
        self.assertEqual(self.store.tip, 2)
