"""An idle worker's turn is ended by `attend`: a Requirement's own review or correction turn is never parked as spent for it,
and every other requirement-review turn is as it was (exhausted on its fifth)."""
import runtime_loaded  # noqa: F401
import unittest

from kit.runtime import idle_worker
import test_idle_worker as base


class AttendTests(unittest.TestCase):
    setUp = base.IdleWorkerTests.setUp
    launch = base.IdleWorkerTests.launch
    attend = base.IdleWorkerTests.attend
    action = base.IdleWorkerTests.action

    def idle_out(self, subject, ordinal, refusal=None):
        row = self.action()
        row.update(stage="requirement-review", issue=101, planningSubject=subject, ordinal=ordinal,
                   idleReminders=dict(count=idle_worker.ATTEMPTS, at=9_000), **({"receiptRefusal": refusal} if refusal else {}))
        self.store.state["stages"] = {"101/requirement-review": [self.receipt]}
        self.now = 9_000 + idle_worker.REMIND_AFTER + 1
        self.assertEqual(self.attend(), "ended")
        return self.action()["disposition"]

    def test_the_fifth_idle_turn_of_a_correction_or_a_plain_review_is_interrupted_and_sent_again(self):
        for subject in ("correction", None):
            with self.subTest(subject=subject):
                self.setUp()
                self.assertEqual(self.idle_out(subject, 5), "interrupted")

    def test_the_fifth_idle_turn_of_any_other_requirement_review_or_one_after_a_refused_settle_closes_as_it_did(self):
        for subject, refusal in (("text", None), ("description", None), ("feature", None), ("correction", dict(reason="x", count=1, at=1))):
            with self.subTest(subject=subject, refusal=refusal):
                self.setUp()
                self.assertEqual(self.idle_out(subject, 5, refusal), "exhausted")


if __name__ == "__main__":
    unittest.main()
