"""The unchanged head is accepted only for a ruling that amends this correction's operation; an uncorrectable refusal needs an empty readable packet."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime import refused_handoff
from kit.runtime.broker import Broker
from kit.runtime.delivery_review import ruled_since
from kit.runtime.governor import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.stop_rulings import STOP
from test_comment_rounds import HEAD, CommentRoundFixture
from test_refused_handoff import Journal, amended, write
from test_ruled_unchanged_head import GENERIC

AMENDS = "Criteria 1 to 4 are met. This ruling amends approved plan operation O2: its command is replaced by the unfiltered one."


class NarrowRulingTests(CommentRoundFixture):
    def hand_in(self, statement, stopped_evidence, findings=False):
        body = dict(gate="delivery-review", pr=7, head=HEAD, criteria=["AC1"], findings=["The guard is missing."] if findings else [],
                    checks=[], threads=[])
        packet = save_bytes(self.storage, json.dumps(body).encode())
        self.state["actions"]["rev"] = dict(id="rev", issue=1, stage="delivery-review", status="settled", head=HEAD,
                                            disposition="revision-required", reservedAt=100, settledAt=200)
        self.state["stages"]["1/delivery-review"] = ["rev"]
        self.turn("stopped", gateEvidence=stopped_evidence or packet)
        self.task["governorBinding"] = dict(issue=1, stage="development", case="c", receipt="stopped", at=150, statement=statement)
        action = dict(id="now", issue=1, stage="development", status="acknowledged", inputHead=HEAD, gateEvidence=packet)
        broker = Mock(verify_head=Mock(), premise_config=self.cfg)
        Broker._verify_developer_head(broker, self.state, action, dict(head=HEAD))
        return broker

    def test_a_ruling_that_amends_the_operation_of_this_correction_lets_the_unchanged_head_through(self):
        self.hand_in(AMENDS, None).verify_head.assert_called_once()

    @unittest.skip("superseded: a ruling tied to this correction is accepted whatever it says; test_ruled_head_final.py")
    def test_a_resumed_review_with_code_findings_and_no_amendment_needs_a_new_commit(self):
        with self.assertRaisesRegex(Refused, "requires a new commit"):
            self.hand_in("Fix the missing guard and hand in the new head.", None, findings=True)

    def test_an_amendment_made_for_another_correction_does_not_excuse_this_one(self):
        with self.assertRaisesRegex(Refused, "requires a new commit"):
            self.hand_in(AMENDS, "e" * 64)


class ReservedSameSecondTests(unittest.TestCase):
    def test_a_review_reserved_in_the_second_of_the_ruling_is_not_discounted(self):
        state = dict(tasks={"1": dict(governorRulings=[dict(stage="stop", choice="resume-with-turns", at=150)])})
        self.assertFalse(ruled_since(state, 1, dict(reservedAt=150, settledAt=200)))
        self.assertTrue(ruled_since(state, 1, dict(reservedAt=149, settledAt=200)))


class RefusalPacketTests(unittest.TestCase):
    def stopped(self, body, count=3):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cfg = dict(worktree="/w", witness=str(Path(temp.name) / "head"))
        digest = save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"), json.dumps(body).encode()) if body is not None else "f" * 64
        state = amended(GENERIC, stage="development", gateEvidence=digest)
        state["actions"]["r3"]["receiptRefusal"]["count"] = count
        state["stages"] = {"432/development": ["r3"]}
        state["tasks"]["432"]["stage"] = "development"
        done = refused_handoff.sweep(cfg, Journal(state), state, lambda: True, write=write, clock=lambda: 10_000,
                                     observe=lambda *a: None, close=lambda *a: None, out=lambda text: None)
        return done, state["tasks"]["432"]

    @unittest.skip("superseded: expects stage plan, the stage is development; corrected in test_ruled_head_final.py")
    def test_an_empty_readable_packet_stops_for_a_ruling_and_one_with_a_check_stays_the_lead_step(self):
        done, task = self.stopped(dict(gate="delivery-review", checks=[], threads=[], findings=[]))
        self.assertEqual((done, task["ownerDecision"]["governor"]), (True, STOP))
        done, task = self.stopped(dict(gate="checks", checks=[dict(name="verify", excerpt="FAIL", failing=["FAIL"])], threads=[]))
        self.assertEqual((done, task["stage"]), (False, "plan"))

    def test_an_unreadable_packet_stays_the_lead_step(self):
        self.assertEqual(self.stopped(None)[0], False)


if __name__ == "__main__":
    unittest.main()
