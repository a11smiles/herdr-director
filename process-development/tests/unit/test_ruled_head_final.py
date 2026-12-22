"""The unchanged head is accepted when the packet names nothing to answer and the Governor's binding answers a turn sent this very correction, after the review began to judge."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime import refused_handoff
from kit.runtime.broker import Broker
from kit.runtime.governor import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.stop_rulings import STOP
from test_comment_rounds import HEAD, CommentRoundFixture
from test_refused_handoff import Journal, amended, write
from test_ruled_unchanged_head import GENERIC


class TiedRulingTests(CommentRoundFixture):
    def hand_in(self, statement="Fix the missing guard.", tied=True, binding=150, findings=True):
        packet = save_bytes(self.storage, json.dumps(dict(gate="delivery-review", pr=7, head=HEAD, criteria=["AC1"],
                                                           findings=["The guard is missing."] if findings else [],
                                                           checks=[], threads=[])).encode())
        self.state["actions"]["rev"] = dict(id="rev", issue=1, stage="delivery-review", status="settled", head=HEAD,
                                            disposition="revision-required", reservedAt=100, settledAt=200)
        self.state["stages"]["1/delivery-review"] = ["rev"]
        self.turn("stopped", gateEvidence=packet if tied else "e" * 64)
        self.task["governorBinding"] = dict(issue=1, stage="development", case="c", receipt="stopped", at=binding, statement=statement)
        action = dict(id="now", issue=1, stage="development", status="acknowledged", inputHead=HEAD, gateEvidence=packet)
        broker = Mock(verify_head=Mock(), premise_config=self.cfg)
        Broker._verify_developer_head(broker, self.state, action, dict(head=HEAD))
        return broker

    def test_a_ruling_on_this_correction_lets_the_unchanged_head_be_verified_whatever_the_ruling_says(self):
        self.hand_in().verify_head.assert_called_once()

    def test_a_ruling_on_another_correction_or_before_the_review_judged_or_none_leaves_the_refusal(self):
        for name, kwargs in (("another correction", dict(tied=False)), ("before the review", dict(binding=50)),
                             ("at the reservation", dict(binding=100))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "requires a new commit.*answers.json"):
                self.hand_in(**kwargs)

    def test_a_task_never_ruled_on_keeps_the_refusal(self):
        self.task["governorBinding"] = None
        with self.assertRaisesRegex(Refused, "requires a new commit.*answers.json"):
            Broker._verify_developer_head(Mock(verify_head=Mock(), premise_config=self.cfg), self.state,
                                          dict(id="now", issue=1, stage="development", status="acknowledged", inputHead=HEAD,
                                               gateEvidence=self.packet()), dict(head=HEAD))


class RefusalPacketFinalTests(unittest.TestCase):
    def stopped(self, body):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cfg = dict(worktree="/w", witness=str(Path(temp.name) / "head"))
        digest = save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"), json.dumps(body).encode())
        state = amended(GENERIC, stage="development", gateEvidence=digest)
        state["stages"] = {"432/development": ["r3"]}
        state["tasks"]["432"]["stage"] = "development"
        done = refused_handoff.sweep(cfg, Journal(state), state, lambda: True, write=write, clock=lambda: 10_000,
                                     observe=lambda *a: None, close=lambda *a: None, out=lambda text: None)
        return done, state["tasks"]["432"]

    def test_an_empty_readable_packet_stops_in_that_pass_and_one_with_a_check_stays_the_lead_step(self):
        done, task = self.stopped(dict(gate="delivery-review", checks=[], threads=[], findings=[]))
        self.assertEqual((done, task["ownerDecision"]["governor"], task["ownerDecision"]["asked"]), (True, STOP, "r3"))
        self.assertIn("requires a new commit", task["ownerDecision"]["stopped"])
        done, task = self.stopped(dict(gate="checks", checks=[dict(name="verify", excerpt="FAIL", failing=["FAIL"])], threads=[]))
        self.assertEqual((done, task["stage"]), (False, "development"))


if __name__ == "__main__":
    unittest.main()
