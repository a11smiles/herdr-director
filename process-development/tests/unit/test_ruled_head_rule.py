"""An unchanged head handed in after a Governor ruling on this very correction is verified like any hand-in; a refusal nobody can correct stops for a ruling."""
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
from test_refused_handoff import Journal, amended, sweep, write

GENERIC = ("delivery gate correction requires a new commit for independent verification; a turn that changes no code "
           "because every review comment is answered with a reason writes each reason to answers.json in its outbox first")
CHECK = dict(name="verify", excerpt="FAIL a.test.ts", failing=["FAIL a.test.ts"])
REFUSED = "requires a new commit.*answers.json"


class RuledUnchangedHeadTests(CommentRoundFixture):
    def hand_in(self, ruled=True, tied=True, binding=150, checks=(), row=True, receipt="stopped"):
        """The review judged from 100 to 200; the Governor's binding answers a turn sent this correction (or another one)."""
        packet = save_bytes(self.storage, json.dumps(dict(gate="delivery-review", pr=7, head=HEAD, criteria=["AC1"],
                                                           findings=["The guard is missing."], checks=list(checks), threads=[])).encode())
        self.state["actions"]["rev"] = dict(id="rev", issue=1, stage="delivery-review", status="settled", head=HEAD,
                                            disposition="revision-required", reservedAt=100, settledAt=200)
        self.state["stages"]["1/delivery-review"] = ["rev"]
        self.turn("stopped", gateEvidence=packet if tied else "e" * 64)
        self.task["governorBinding"] = dict(issue=1, stage="development", case="c", receipt=receipt, at=binding) if ruled else None
        self.task["governorRulings"] = [dict(stage="stop", choice="resume-with-turns", at=binding)] if ruled and row else []
        action = dict(id="now", issue=1, stage="development", status="acknowledged", inputHead=HEAD, gateEvidence=packet)
        broker = Mock(verify_head=Mock(), premise_config=self.cfg)
        Broker._verify_developer_head(broker, self.state, action, dict(head=HEAD))
        return broker, action

    def test_a_ruling_on_this_correction_sends_the_unchanged_head_through_verification_and_owes_the_review_again(self):
        broker, action = self.hand_in()
        broker.verify_head.assert_called_once()
        self.assertEqual((action["head"], self.task["artifact"]), (HEAD, "now"))
        self.assertTrue(ruled_since(self.state, 1, self.state["actions"]["rev"]), "the review that judged before the ruling is not counted")

    def test_a_binding_tied_to_the_review_itself_is_accepted_and_one_with_no_ruling_row_is_refused(self):
        self.hand_in(tied=False, receipt="rev")[0].verify_head.assert_called_once()
        with self.assertRaisesRegex(Refused, REFUSED):
            self.hand_in(row=False)

    def test_a_review_reserved_in_the_second_of_the_ruling_is_not_discounted(self):
        self.task["governorRulings"] = [dict(stage="stop", choice="resume-with-turns", at=100)]
        self.assertFalse(ruled_since(self.state, 1, dict(reservedAt=100, settledAt=100)))

    def test_the_refusal_stands_for_a_ruling_on_another_correction_one_before_the_review_and_no_ruling(self):
        for name, kwargs in (("another correction", dict(tied=False)), ("before the review", dict(binding=50)),
                             ("at the reservation", dict(binding=100)), ("never ruled", dict(ruled=False))):
            with self.subTest(name), self.assertRaisesRegex(Refused, REFUSED):
                self.hand_in(**kwargs)

    def test_a_correction_naming_a_check_is_refused_even_after_a_tied_ruling(self):
        with self.assertRaisesRegex(Refused, "delivery gate correction: .*new commit on top of"):
            self.hand_in(checks=[CHECK])


class RefusalNobodyCanCorrectTests(unittest.TestCase):
    def test_a_refusal_record_without_a_reason_is_not_raised_on_nor_stopped(self):
        state = amended("x", stage="development")
        state["actions"]["r3"]["receiptRefusal"].pop("reason")
        self.assertEqual(refused_handoff.refused(state)[0]["id"], "r3")
        self.assertFalse(refused_handoff.uncorrectable(dict(worktree="/w"), state["actions"]["r3"]))
        self.assertFalse(sweep(state))

    def stopped(self, body, count=3):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cfg = dict(worktree="/w", witness=str(Path(temp.name) / "head"))
        digest = save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"), json.dumps(body).encode()) if body is not None else "f" * 64
        state = amended(GENERIC, stage="development", gateEvidence=digest)
        state["actions"]["r3"]["receiptRefusal"]["count"] = count
        state["stages"] = {"432/development": ["r3"]}
        state["tasks"]["432"]["stage"] = "development"
        closed = []
        done = refused_handoff.sweep(cfg, Journal(state), state, lambda: True, write=write, clock=lambda: 10_000,
                                     observe=lambda *a: None, close=lambda cfg, snap, row: closed.append(row["id"]), out=lambda text: None)
        return done, state, closed

    def test_the_third_refusal_with_an_empty_readable_packet_stops_for_a_ruling_in_that_pass_with_the_seat_free(self):
        done, state, closed = self.stopped(dict(gate="delivery-review", checks=[], threads=[], findings=[]))
        task, turn = state["tasks"]["432"], state["actions"]["r3"]
        self.assertEqual((done, task["stage"], task["ownerDecision"]["governor"], task["ownerDecision"]["asked"], turn["disposition"],
                          state["actions"]["lead"]["disposition"], closed), (True, "owner-decision", STOP, "r3", "interrupted", "owner-decision", ["r3"]))
        self.assertIn("requires a new commit", task["ownerDecision"]["stopped"])

    def test_a_refusal_with_a_check_in_the_packet_stays_the_lead_step(self):
        done, state, _ = self.stopped(dict(gate="checks", checks=[CHECK], threads=[]))
        self.assertEqual((done, state["tasks"]["432"]["stage"]), (False, "development"))

    def test_an_unreadable_packet_or_a_second_refusal_stays_the_lead_step(self):
        self.assertFalse(self.stopped(None)[0])
        self.assertFalse(self.stopped(dict(gate="delivery-review", checks=[], threads=[]), count=2)[0])


if __name__ == "__main__":
    unittest.main()
