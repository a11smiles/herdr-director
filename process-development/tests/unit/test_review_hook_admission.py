from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused as BrokerRefused
from kit.runtime.native_review_permits import consume, issue_permit
from test_effects import MemoryStore

HEAD = "b" * 40


class HookAdmissionConformTests(unittest.TestCase):
    """Criteria 2996/4,5 and 2997/4,5: a conform exception is admitted only for the exact approved version and diff,
    and the real permit store spends it once."""
    def setUp(self):
        self.native = runpy.run_path(str(Path(__file__).resolve().parents[2] / "kit/scripts/plan_review.py"))
        self.diff = Mock(digest="d" * 64)
        self.record = dict(approved=dict(version=3), conformance=[])
        self.dispositions = {"7": 3}
        self.store = MemoryStore()
        self.store.state["owner"] = {"machine": "m", "terminal": "t1"}
        self.project = self.store.state["project"]
        self.native["hook_admission"].__globals__.update(
            repository_root=lambda: "/repo", review_dispositions=lambda root: self.dispositions,
            fetch_issue=lambda root, number: ("Task", "body"), record_path=lambda *a: "/repo/.process/plans/issue-7-t.json",
            load_valid_record=lambda *a: self.record, issue_slug=lambda *a: "issue-7-t",
            record_relative=lambda *a: ".process/plans/issue-7-t.json", task_diff=lambda *a: self.diff,
            review_subject=lambda root, number, op, version, digest: dict(issue=number, operation=op, version=version,
                                                                         candidate=digest, head=HEAD),
            protected_review=self.protected_review)
        patcher = patch("os.chdir")
        patcher.start()
        self.addCleanup(patcher.stop)

    def protected_review(self, root, subject, phase, used):
        try:
            consume(self.store, "m", self.project, subject, phase, lambda: 10, lambda: True, used)
            return True
        except BrokerRefused:
            return False

    def permit(self, digest, version=3):
        subject = dict(issue=7, operation="conform", version=version, candidate=digest, head=HEAD)
        issue_permit(self.store, "m", self.project, dict(schema=1, operation="issue-review-permit", project=self.project,
                     epoch=1, subject=subject, source="Director decision", reason="Verify the corrected diff.",
                     expires=20), lambda: 10)
        return subject

    def admit(self):
        self.native["hook_admission"](dict(cwd="/repo", tool_input=dict(command=".process/scripts/plan-review conform 7")))

    def test_only_the_permit_for_the_exact_diff_is_admitted_and_it_is_spent_once(self):
        subject = self.permit("e" * 64)  # a decision naming a different diff
        with self.assertRaisesRegex(self.native["Refused"], "protected Director decision"):
            self.admit()
        self.permit("d" * 64)
        self.admit()  # the matching diff passes the hook once; checking does not spend the permit
        with self.assertRaisesRegex(self.native["Refused"], "protected Director decision"):
            self.admit()  # a second check of the same permit exits 2 (criterion 2997/2)
        consume(self.store, "m", self.project, dict(subject, candidate="d" * 64), "launch", lambda: 10, lambda: True, 0)
        with self.assertRaisesRegex(BrokerRefused, "no unspent review exception"):
            consume(self.store, "m", self.project, dict(subject, candidate="d" * 64), "launch", lambda: 10, lambda: True, 0)
        statuses = {row["subject"]["candidate"]: row["status"] for row in self.store.state["nativeReviewPermits"].values()}
        self.assertEqual(statuses, {"e" * 64: "issued", "d" * 64: "spent"})

    def test_conform_without_exception_conditions_proceeds_and_stopped_history_blocks_it(self):
        self.dispositions = {}
        self.admit()  # no disposition, no deviation history: ordinary conform is not gated
        self.record["conformance"] = [dict(approvedVersion=3, result="deviates")] * 2
        with self.assertRaisesRegex(self.native["Refused"], "protected Director decision"):
            self.admit()  # two deviations on the approved version stop the stage until a permit names this diff
        self.permit("d" * 64)
        self.admit()

    def test_a_decision_for_another_approved_version_is_refused_before_any_permit_is_checked(self):
        self.permit("d" * 64, version=4)
        self.record["approved"]["version"] = 4
        with self.assertRaisesRegex(self.native["Refused"], "current approved version"):
            self.admit()
        self.assertEqual({r["status"] for r in self.store.state["nativeReviewPermits"].values()}, {"issued"})
