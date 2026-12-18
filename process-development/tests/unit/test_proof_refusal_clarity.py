"""A worker cannot read the proof rule: harmless variation is accepted, every refusal names the failed field and
carries a valid example for the action, and a proof refused under an earlier rule is taken up again."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime import worker_receipts
from kit.runtime.broker_cli import proof_note
from kit.runtime.dispatch import Refused
from kit.runtime.probe_evidence import ProofRefused, normalized_proof, proof_command, proof_examples, verify_proof
from kit.runtime.worker_receipts import reconsider_refused_proof, refusal_text, tell_worker

ACTION, HEAD, BASE = "8" * 64, "6" * 40, "4" * 40
ASSIGNMENT = dict(check="c1-signin-setuser", criterion="After sign-in, Sentry.setUser receives only the user id and role.",
                  purpose="disposable")
WHY = "no network, no Stytch credentials and no SQL stack in this worker"
ARGV = ["node", "/run/process-outbox/probe/c1-signin-setuser.mjs", "http://127.0.0.1:3000"]


def delivered_with(report):
    """Judge the proof for a developer that also moved the head off its base."""
    return verify_proof(ASSIGNMENT, report, BASE, HEAD, "/nowhere", ACTION)


class ShapeTests(unittest.TestCase):
    def test_every_shape_the_stuck_developer_submitted_is_accepted_and_reduced_to_the_documented_one(self):
        shapes = (
            ("the action id and a list of step descriptions", dict(assignment=ACTION, command=["submit /sign-in on local web"], unavailable=WHY)),
            ("the action id with the check fields beside it", dict(assignment=ACTION, command="pnpm dev", unavailable=WHY, head=HEAD, **ASSIGNMENT)),
            ("the assignment object and a short argument list", dict(assignment=ASSIGNMENT, command=["pnpm", "dev"], unavailable=WHY)),
            ("the assignment object and the probe arguments", dict(assignment=ASSIGNMENT, command=ARGV, unavailable=WHY)),
            ("the action id, a check field and the probe arguments", dict(assignment=ACTION, check="c1-signin-setuser", command=ARGV, unavailable=WHY)),
            ("the assignment object with more fields", dict(assignment=dict(ASSIGNMENT, head=HEAD), command="pnpm dev", unavailable=WHY)),
        )
        for name, report in shapes:
            with self.subTest(name):
                proof = normalized_proof(ASSIGNMENT, report, HEAD, ACTION)
                self.assertEqual((proof["assignment"], proof["unavailable"], set(proof)), (ASSIGNMENT, WHY, {"assignment", "command", "unavailable"}))
                # The developer also delivered a change: the head moved off the base, and the proof still stands.
                self.assertIsNone(delivered_with(report))
        self.assertEqual(proof_command(ARGV), " ".join(ARGV))
        self.assertEqual(proof_command("  pnpm   dev "), "pnpm dev")
        for nothing in (None, "", " ", [], ["node", " "], [1], dict(run="x")):
            self.assertIsNone(proof_command(nothing))

    def test_a_refusal_names_the_field_and_carries_a_valid_example_for_this_action(self):
        cases = (("field assignment: expected the object in proof-assignment.json", dict(assignment="f" * 64, command="x", unavailable=WHY)),
                 ("field check: this action is assigned the check c1-signin-setuser", dict(assignment=ACTION, check="other", command="x", unavailable=WHY)),
                 ("field command: expected the reproduction command as text or as a list of arguments", dict(assignment=ASSIGNMENT, unavailable=WHY)),
                 ("field unavailable: expected one sentence", dict(assignment=ASSIGNMENT, command="x", unavailable=["no network"])),
                 ("field red: expected an object with head, exit and observation, or the field unavailable", dict(assignment=ASSIGNMENT, command="x")))
        for words, report in cases:
            with self.subTest(words), self.assertRaises(ProofRefused) as refused:
                normalized_proof(ASSIGNMENT, report, HEAD, ACTION)
            self.assertIn(words, str(refused.exception))
            example = refused.exception.example
            self.assertEqual(example, proof_examples(ASSIGNMENT, HEAD))
            self.assertIn(json.dumps(example["unavailable"], separators=(",", ":")), str(refused.exception))
            # Each example is itself a valid submission once its placeholders are filled in.
            self.assertEqual(normalized_proof(ASSIGNMENT, example["unavailable"], HEAD)["assignment"], ASSIGNMENT)
            filled = dict(example["redGreen"], red=dict(example["redGreen"]["red"], head=BASE))
            self.assertEqual(set(normalized_proof(ASSIGNMENT, filled, HEAD)), {"assignment", "command", "red", "green"})
        with self.subTest("a disposable red and green proof that moved the head points at the unavailable shape"), \
                self.assertRaisesRegex(Refused, "must leave the delivery head at " + BASE + ".*Submit the unavailable shape"):
            report = dict(assignment=ASSIGNMENT, command="x", red=dict(head=BASE, exit=1, observation="a"),
                          green=dict(head=HEAD, exit=0, observation="b"))
            with unittest.mock.patch("kit.runtime.probe_evidence.subprocess.run", return_value=Mock(returncode=0)):
                delivered_with(report)

    def test_the_brief_and_the_typed_refusal_show_the_worker_the_same_example(self):
        note = proof_note(ASSIGNMENT)
        example = proof_examples(ASSIGNMENT)
        for shape in ("unavailable", "redGreen"):
            self.assertIn(json.dumps(example[shape], separators=(",", ":")), note)
        self.assertIn("as text or as a list of arguments", note)
        self.assertIn("whether or not you also delivered a change", note)
        try:
            normalized_proof(ASSIGNMENT, dict(assignment=ASSIGNMENT, unavailable=WHY), HEAD)
        except ProofRefused as refused:
            text = refusal_text(str(refused), refused.example)
        self.assertIn("field command", text)
        self.assertIn('"check":"c1-signin-setuser"', text)
        self.assertIn("an example field with a valid submission of each shape", text)
        self.assertNotIn("example field", refusal_text("the head moved", None))
        self.assertNotIn("\n", text)


class ReconsiderTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.area = Path(scratch.name)
        (self.area / "grant").mkdir()
        (self.area / "outbox").mkdir()
        self.raw = json.dumps(dict(request=dict(operation="settle", expires=5000), signature="s")).encode()
        self.digest = hashlib.sha256(self.raw).hexdigest()
        (self.area / "outbox" / f"refused-settle-{self.digest}.json").write_bytes(self.raw)
        self.note = self.area / "grant/settle-refused.json"
        self.note.write_text(json.dumps(dict(receipt=ACTION, settlement=self.digest, assessment="a" * 64,
                                             reason="proof evidence must identify the assigned check and reproduction command")))
        self.action = dict(id=ACTION, status="acknowledged", epoch=3, proofAssignment=ASSIGNMENT, terminal="t9", head=HEAD)
        self.store = Mock()
        self.store.read.return_value = (1, dict(epoch=3, actions={ACTION: self.action}))
        self.send = Mock()
        self.live = Mock(return_value=dict(state="live", address="t9"))

    def again(self, now=1000):
        with unittest.mock.patch("kit.runtime.herdr.terminal_identity", return_value=(ACTION, "t0")):
            return reconsider_refused_proof(dict(worktree="/wt"), self.store, self.area, ACTION, clock=lambda: now,
                                            send=self.send, observe=self.live)

    def test_a_refused_proof_whose_request_is_still_valid_goes_back_to_the_outbox_once(self):
        self.assertEqual(self.again(), "resubmitted")
        self.assertEqual((self.area / "outbox/settle.json").read_bytes(), self.raw)
        self.send.assert_not_called()
        (self.area / "outbox/settle.json").unlink()
        self.assertIsNone(self.again())

    def test_an_expired_one_is_told_again_with_the_example_and_its_note_gains_it(self):
        self.assertEqual(self.again(now=4990), "told")
        self.assertFalse((self.area / "outbox/settle.json").exists())
        terminal, text = self.send.call_args.args
        self.assertEqual(terminal, "t9")
        self.assertIn("rule that has since been relaxed", text)
        self.assertIn('"check":"c1-signin-setuser"', text)
        note = json.loads(self.note.read_text())
        self.assertEqual(note["example"], proof_examples(ASSIGNMENT, HEAD))
        self.assertIsNone(self.again(now=4990))
        self.assertEqual(self.send.call_count, 1)
        with self.subTest("a worker whose terminal has ended is only recorded"):
            self.setUp()
            self.live.return_value = dict(state="finished", address="t9")
            self.assertEqual(self.again(now=4990), "recorded")
            self.send.assert_not_called()

    def test_nothing_is_taken_up_for_a_settled_action_a_new_rule_refusal_or_another_kind_of_refusal(self):
        cases = (("the action already settled", lambda: self.action.update(status="settled")),
                 ("an earlier Director epoch", lambda: self.action.update(epoch=2)),
                 ("no proof was assigned", lambda: self.action.pop("proofAssignment")),
                 ("a submission is already waiting", lambda: (self.area / "outbox/settle.json").write_bytes(b"{}")),
                 ("the settlement was received", lambda: (self.area / "received-settle").touch()),
                 ("the refusal already carries its example", lambda: self.note.write_text(json.dumps(dict(json.loads(self.note.read_text()), example={})))),
                 ("the refusal is about something else", lambda: self.note.write_text(json.dumps(dict(json.loads(self.note.read_text()), reason="the head moved")))),
                 ("the note is unreadable", lambda: self.note.write_text("{")))
        for name, change in cases:
            with self.subTest(name):
                self.setUp()
                change()
                self.assertIsNone(self.again())
                self.send.assert_not_called()
        with self.subTest("the worker is told only in its own live terminal"):
            self.setUp()
            state = dict(actions={ACTION: self.action})
            with unittest.mock.patch("kit.runtime.herdr.terminal_identity", return_value=(ACTION, "t0")):
                self.assertFalse(tell_worker(dict(worktree="/wt"), state, ACTION, "x", send=self.send,
                                             observe=Mock(return_value=dict(state="live", address="t8"))))
                self.assertFalse(tell_worker(dict(worktree="/wt"), state, ACTION, "x", send=self.send,
                                             observe=Mock(side_effect=ValueError("x"))))
            self.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
