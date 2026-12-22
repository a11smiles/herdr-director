"""A Task whose body can no longer be corrected (a criteria ledger, or a closed issue) is judged from the tracker, never from the journal alone: its
item leaves the analyst's set, is filed once for the architect and holds nothing, and the rest of the review is sent in the same pass. A filing that
keeps failing is said once through the Requirement correction fault line."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import contextlib
import io
import unittest
from unittest.mock import patch

from kit.runtime import analyst, requirement_correction as rc
import test_requirement_correction as base

LEDGER = '\n<!-- criteria-ledger {"1":{"by":"qa-analyst","evidence":"x","hash":"abc"}} -->'
SEALED = dict(issue=601, reason="Criterion 2 of #601 does not say what verify returns when no account is found.")
WRITABLE = dict(issue=158, reason="Criterion 1 of #158 never says what verify returns when no account is found.")


class SealedCase(base.CorrectionCase):
    def setUp(self):
        super().setUp()
        self.bodies[32] = base.NUMBERED
        self.closed = set()

    def read(self, args):
        row = super().read(args)
        if args[1].endswith("/parent"):
            return row
        if row["number"] in self.closed:
            row["state"] = "closed"
        return row

    def verdict(self, *gaps):
        return dict(requirement=32, ready=False, next="correct-requirement", receipt=base.REVIEW, delivers={}, questionRoutes=[],
                    findings=list(gaps), gaps=list(gaps))

    def sent_tasks(self):
        return [[task["number"] for task in row["packet"]["tasks"]] for row in self.sent]

    def findings(self):
        return len(self.store.state.get("incidentalFindings", {}))


class SealedItemTests(SealedCase):
    def test_a_task_with_a_ledger_that_the_journal_does_not_call_complete_leaves_the_set_and_the_other_task_is_sent_in_the_same_pass(self):
        self.bodies[601] = base.TASK + LEDGER
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual(self.sent_tasks(), [[158]])
        self.assertEqual(self.findings(), 1)
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual(self.findings(), 1, "filed once")
        self.assertIn((601, SEALED["reason"]), rc.fault_pairs(self.store.state, 32), "the sealed item holds no Task")

    def test_a_task_closed_on_the_tracker_but_open_in_the_journal_is_taken_out_the_same_way(self):
        self.closed.add(601)
        self.assertEqual(self.step(self.verdict(SEALED, WRITABLE)), rc.CORRECTING)
        self.assertEqual(self.sent_tasks(), [[158]])
        self.assertEqual(self.findings(), 1)

    def test_when_every_item_is_sealed_nothing_is_sent_nothing_is_refused_and_each_is_filed_once(self):
        self.bodies[601] = base.TASK + LEDGER
        self.assertIsNone(self.step(self.verdict(SEALED)))
        self.assertIsNone(self.step(self.verdict(SEALED)))
        self.assertEqual((self.sent, self.findings()), ([], 1))

    def test_a_body_changed_by_someone_else_after_the_turn_was_sent_is_not_written_over_and_the_requirement_is_reviewed_again(self):
        self.assertEqual(self.step(self.verdict(WRITABLE)), rc.CORRECTING)
        self.settle(dict(requirement=32, bodies=[dict(issue=158, body=base.TASK_CORRECTED)]))
        self.bodies[158] = base.TASK + "\nEdited by hand.\n"
        self.assertEqual(self.step(), rc.REVIEWING)
        self.assertEqual((self.writes, self.store.state["requirementCorrections"]["32"]["status"]), ([], "stale"))


class FilingFailureTests(SealedCase):
    def fail(self, times, error="disk full"):
        err = io.StringIO()
        with patch("kit.runtime.correction_release.file_texts", side_effect=OSError(error)), contextlib.redirect_stderr(err):
            for _ in range(times):
                analyst._file_texts(self.cfg, self.store, self.binding, lambda: True, 32, [dict(WRITABLE, origin=WRITABLE["reason"])])
        return err.getvalue()

    def test_a_filing_that_keeps_failing_is_said_once_for_the_streak_naming_the_failure(self):
        said = self.fail(5)
        self.assertEqual(said.count("Requirement correction fault: Requirement #32"), 1)
        self.assertIn("disk full", said)

    def test_two_failures_are_not_yet_a_fault_and_a_success_ends_the_streak(self):
        self.assertNotIn("fault", self.fail(2))
        analyst._file_texts(self.cfg, self.store, self.binding, lambda: True, 32, [dict(WRITABLE, origin=WRITABLE["reason"])])
        self.assertEqual(self.store.state["requirementCorrections"]["32"]["filingFailures"], 0)
        self.assertNotIn("fault", self.fail(2))
        self.assertIn("fault", self.fail(1))


if __name__ == "__main__":
    unittest.main()
