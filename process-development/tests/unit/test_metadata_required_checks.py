from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from kit.runtime import settings


with patch.object(sys, "path", sys.path.copy()):
    metadata = runpy.run_path(str(Path(settings.__file__).resolve().parents[1] / "scripts/pr-metadata.py"))


class MetadataRequiredCheckTests(unittest.TestCase):
    expand = staticmethod(metadata["expand_metadata"])

    def test_registered_code_scanning_check_uses_its_shared_security_classification(self):
        checks = self.expand({"requiredChecks": ["CodeQL"]})["requiredChecks"]
        self.assertEqual(checks, [dict(name="CodeQL", source="check-run", kind="security", label="CodeQL code scanning")])

    def test_each_declared_workflow_result_keeps_its_kind_and_display_label(self):
        workflow = dict(name="Verify", workflow="verify.yml", results={"static": "Lint", "full-suite": "Unit"})
        checks = self.expand({"requiredChecks": [workflow]})["requiredChecks"]
        self.assertEqual(checks, [
            dict(name="Verify", workflow="verify.yml", source="check-run", kind="static", label="Lint"),
            dict(name="Verify", workflow="verify.yml", source="check-run", kind="full-suite", label="Unit")])

    def test_unknown_shared_check_cannot_silently_disappear_from_required_metadata(self):
        with self.assertRaisesRegex(ValueError, "unknown shared PR check"):
            self.expand({"requiredChecks": ["Unregistered check"]})


class MetadataQaRowTests(unittest.TestCase):
    head = "a" * 40

    def row(self, result, head=None):
        return f"| Row | Head | Result |\n| --- | --- | --- |\n| unit | {head or self.head} | {result} |"

    def test_later_review_replaces_an_older_comment_at_the_same_head(self):
        pr = dict(body=self.row("PASS"), comments={"nodes": [{"createdAt": "2026-12-09T09:00:00Z",
                                                             "body": self.row("PASS")}]},
                  reviews={"nodes": [{"submittedAt": "2026-12-09T10:00:00Z", "body": self.row("FAIL")}]})
        self.assertEqual(metadata["qa_rows"](pr, self.head), {"unit": "failed"})

    def test_passing_row_for_a_prior_head_supplies_no_evidence_for_the_current_head(self):
        self.assertEqual(metadata["qa_rows"]({"body": self.row("PASS", "b" * 40)}, self.head), {})

    def test_a_truncated_table_row_cannot_be_reported_as_a_passing_check(self):
        text = f"| Row | Head | Result | Notes |\n| --- | --- | --- | --- |\n| unit | {self.head} | PASS |"
        self.assertEqual(metadata["qa_rows"]({"body": text}, self.head), {})


class MetadataRiskLaneTests(unittest.TestCase):
    def test_lane_must_cover_both_the_reported_risk_and_the_path_based_floor(self):
        for reported, floor in (("R2", "R0"), ("R0", "R2")):
            with self.subTest(reported=reported, floor=floor):
                facts = dict(number=9, lane="Standard", floor=floor, bodyLanes=["Standard"])
                failure, = metadata["lane_failures"](reported, facts)
                self.assertIn("High", failure)
                self.assertEqual(metadata["lane_failures"](reported, dict(facts, lane="High", bodyLanes=["High"])), [])

    def test_two_body_lane_declarations_require_a_single_unambiguous_choice(self):
        facts = dict(number=9, lane="High", floor="R2", bodyLanes=["Standard", "High"])
        failure, = metadata["lane_failures"]("R2", facts)
        self.assertIn("2 Lane: lines", failure)

    def test_an_unknown_lane_cannot_pass_even_for_the_lowest_risk(self):
        facts = dict(number=9, lane=None, floor="R0", bodyLanes=[])
        failure, = metadata["lane_failures"]("R0", facts)
        self.assertIn("lane is unknown", failure)


class MetadataSecurityReviewTests(unittest.TestCase):
    def test_required_intermediate_review_needs_a_passing_verdict_even_after_a_green_scan(self):
        complete = metadata["security_review_complete"]
        for verdict in (None, "failed", "not run"):
            with self.subTest(verdict=verdict):
                self.assertFalse(complete(required=True, intermediate=verdict, scanned=True, approved=False))
        self.assertTrue(complete(required=True, intermediate="passed", scanned=False, approved=False))

    def test_dedicated_scan_completes_security_when_intermediate_review_is_optional(self):
        complete = metadata["security_review_complete"]
        self.assertTrue(complete(required=False, intermediate=None, scanned=True, approved=False))
        self.assertFalse(complete(required=False, intermediate=None, scanned=False, approved=False))

    def test_verified_human_approval_is_a_valid_security_review_disposition(self):
        self.assertTrue(metadata["security_review_complete"](required=True, intermediate=None,
                                                            scanned=False, approved=True))


class TrainPrincipalDispositionTests(unittest.TestCase):
    policy = {"security": {"principalMinLevel": "R2", "blockAtLevel": "R3", "recordAtLevel": "R1"}}

    def test_below_the_principal_review_floor_no_assessment_is_required(self):
        self.assertEqual(metadata["principal_security"](9, "R1", {}, self.policy),
                         ({"verdict": "not required"}, []))

    def test_a_missing_assessment_for_the_train_member_is_reported_as_not_run(self):
        self.assertEqual(metadata["principal_security"](9, "R2", {"8": {}}, self.policy),
                         ({"verdict": "not run"}, []))

    def test_only_blocking_findings_drop_the_member_and_recordable_findings_remain_visible(self):
        findings = [{"summary": name, "level": level} for name, level in
                    (("informational", "R0"), ("recorded", "R1"), ("blocking", "R3"))]
        assessment = {"9": {"assessor": "security", "verdict": "reviewed", "findings": findings}}
        record, blockers = metadata["principal_security"](9, "R2", assessment, self.policy)
        self.assertEqual(blockers, ["blocking"])
        self.assertEqual(record, dict(assessor="security", verdict="reviewed", findings=findings[1:], dropped=True))
