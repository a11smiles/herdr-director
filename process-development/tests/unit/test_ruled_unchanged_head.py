"""An unchanged head handed in after a Governor ruling that amended what the review judged is accepted; a refusal nobody can correct stops for a ruling."""
import json
import unittest
from unittest.mock import Mock

from kit.runtime.broker import Broker
from kit.runtime.delivery_review import ruled_since
from kit.runtime.governor import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.stop_rulings import STOP
from test_comment_rounds import HEAD, CommentRoundFixture
from test_refused_handoff import amended, sweep

GENERIC = ("delivery gate correction requires a new commit for independent verification; a turn that changes no code "
           "because every review comment is answered with a reason writes each reason to answers.json in its outbox first")


class RuledUnchangedHeadTests(CommentRoundFixture):
    def hand_in(self, packet, binding=None, reserved=100, settled=200):
        """The review judged from `reserved` to `settled`; the Governor's binding is recorded at `binding`."""
        self.state["actions"]["rev"] = dict(id="rev", issue=1, stage="delivery-review", status="settled", head=HEAD,
                                            disposition="revision-required", reservedAt=reserved, settledAt=settled)
        self.state["stages"]["1/delivery-review"] = ["rev"]
        if binding:
            self.task["governorBinding"] = dict(issue=1, stage="development", case="c", at=binding, statement="amended")
        action = dict(id="now", issue=1, stage="development", status="acknowledged", inputHead=HEAD, gateEvidence=packet)
        broker = Mock(verify_head=Mock(), premise_config=self.cfg)
        Broker._verify_developer_head(broker, self.state, action, dict(head=HEAD))
        return broker, action

    def empty(self):
        return save_bytes(self.storage, json.dumps(dict(gate="delivery-gates", pr=7, head=HEAD, failed=["operation"], checks=[], threads=[])).encode())

    @unittest.skip("superseded: its binding is not tied to the correction; covered with the tie in test_ruled_head_final.py")
    def test_an_unchanged_head_is_verified_like_any_hand_in_when_a_ruling_amended_what_the_review_judged(self):
        broker, action = self.hand_in(self.empty(), binding=150)
        broker.verify_head.assert_called_once()
        self.assertEqual((action["head"], self.task["artifact"]), (HEAD, "now"))

    def test_the_refusal_stands_without_a_ruling_or_when_the_ruling_came_before_the_review_judged(self):
        for name, binding in (("no ruling", None), ("ruling before the review", 50)):
            with self.subTest(name), self.assertRaisesRegex(Refused, "requires a new commit.*answers.json"):
                self.hand_in(self.empty(), binding=binding)

    def test_the_refusal_stands_when_the_correction_names_a_check_or_a_comment(self):
        check = dict(name="verify", excerpt="FAIL a.test.ts", failing=["FAIL a.test.ts"])
        checks = save_bytes(self.storage, json.dumps(dict(gate="checks", pr=7, head=HEAD, checks=[check], threads=[])).encode())
        with self.assertRaisesRegex(Refused, "delivery gate correction: .*new commit on top of"):
            self.hand_in(checks, binding=150)
        with self.assertRaisesRegex(Refused, "delivery gate correction: .*write answers.json as"):
            self.hand_in(self.packet("Guard it."), binding=150)

    def test_a_review_that_judged_before_the_ruling_is_not_counted_though_it_settled_after_it(self):
        review = dict(id="rev", reservedAt=100, settledAt=200)
        self.task["governorRulings"] = [dict(stage="stop", choice="resume-with-turns", at=150)]
        self.assertTrue(ruled_since(self.state, 1, review))
        self.assertFalse(ruled_since(self.state, 1, dict(review, reservedAt=151)))
        self.assertTrue(ruled_since(self.state, 1, dict(id="old", settledAt=100)))


class RefusalNobodyCanCorrectTests(unittest.TestCase):
    @unittest.skip("superseded: its packet is unreadable; covered with a readable packet in test_ruled_head_final.py")
    def test_the_third_refusal_that_names_nothing_to_correct_stops_the_task_for_a_ruling_in_that_pass(self):
        state, said, closed = amended(GENERIC, stage="development"), [], []
        state["stages"] = {"432/development": ["r3"]}
        state["tasks"]["432"]["stage"] = "development"
        self.assertTrue(sweep(state, said=said, closed=closed))
        task, turn = state["tasks"]["432"], state["actions"]["r3"]
        self.assertEqual((task["stage"], task["ownerDecision"]["governor"], turn["disposition"], state["actions"]["lead"]["disposition"],
                          closed), ("owner-decision", STOP, "interrupted", "owner-decision", ["r3"]))
        self.assertIn("requires a new commit", task["ownerDecision"]["stopped"])

    def test_a_refusal_that_names_something_to_correct_stays_the_lead_step(self):
        state = amended("delivery gate correction: the head aaaaaaaaaaaa is unchanged; commit the fix", stage="development")
        state["stages"] = {"432/development": ["r3"]}
        self.assertFalse(sweep(state))
        self.assertEqual(state["tasks"]["432"]["stage"], "plan")


if __name__ == "__main__":
    unittest.main()
