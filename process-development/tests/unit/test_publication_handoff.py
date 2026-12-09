import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.task_publication import publish_task


class PublicationHandoffTests(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.head="a"*40
        self.pr=Path(scratch.name)/"pr"
        self.qa=Path(scratch.name)/"qa"
        self.lookup=Mock(return_value=dict(pr=44,merged=True,head=self.head))
        self.fence=Mock(side_effect=AssertionError("Unexpected publication write"))

    def publish(self, report_body="Closes #7\n\nQA passed"):
        qa=save_bytes(self.qa,json.dumps(dict(issue=7,head=self.head,report="QA passed")).encode())
        pr=save_bytes(self.pr,json.dumps(dict(issue=7,head=self.head,qa=qa,branch="issue-7",
                                             title="[api] Complete issue seven",body=report_body)).encode())
        approval=dict(status="settled",disposition="approved",inputHead=self.head)
        actions=dict(architect=dict(approval,stage="completion",issue=7,assessment=pr),qa=dict(approval,assessment=qa))
        state=dict(tasks={"7":dict(stage="publish-task-pr",active=None,prReceipt="architect",qaReceipt="qa")},actions=actions)
        return publish_task({"slug":"o/r"},state,7,{"revision":self.head},self.pr,self.qa,self.fence,lookup=self.lookup)

    def test_publication_reuses_the_merged_approved_head_without_reopening_the_pr(self):
        self.assertEqual(self.publish(),dict(pr=44,head=self.head,merged=True))
        self.fence.assert_not_called()

    def test_a_different_landed_revision_cannot_complete_the_task(self):
        self.lookup.return_value["head"]="b"*40
        with self.assertRaisesRegex(Refused,"another head"):
            self.publish()
        self.fence.assert_not_called()

    def test_publication_requires_the_architect_to_preserve_the_approved_qa_report(self):
        with self.assertRaisesRegex(Refused,"approved QA report"):
            self.publish(report_body="Closes #7")
        self.lookup.assert_not_called()
