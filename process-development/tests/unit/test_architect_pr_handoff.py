import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.worker_receipts import verify_pr_handoff


class ArchitectPrHandoffTests(unittest.TestCase):
    def setUp(self):
        head = "b" * 40
        self.qa = {"status": "settled", "disposition": "approved", "inputHead": head, "assessment": "qa-proof"}
        self.state = {"tasks": {"413": {"qaReceipt": "receipt"}}, "actions": {"receipt": self.qa}}
        self.action = {"issue": 413, "inputHead": head}
        self.report = {"issue": 413, "head": head, "qa": "qa-proof", "branch": "issue-413",
                       "title": "[data] Describe the schema", "body": "Closes #413"}

    def test_a_branch_and_pr_description_with_the_assigned_qa_evidence_pass(self):
        verify_pr_handoff(self.state, self.action, self.report)

    def test_the_architect_cannot_hand_off_an_unverified_head_or_another_issues_report(self):
        with patch("kit.runtime.worker_receipts.subprocess.run") as git:
            for changed in [{"head": "c" * 40}, {"qa": "different-proof"}, {"issue": 412}]:
                with self.subTest(changed=changed), self.assertRaises(Refused):
                    verify_pr_handoff(self.state, self.action, dict(self.report, **changed))
            self.qa["disposition"] = "rejected"
            with self.assertRaises(Refused):
                verify_pr_handoff(self.state, self.action, self.report)
            git.assert_not_called()

    def test_git_rejects_an_unpublishable_branch_name_even_when_qa_is_approved(self):
        with self.assertRaisesRegex(Refused, "invalid branch name"):
            verify_pr_handoff(self.state, self.action, dict(self.report, branch="issue..413"))
