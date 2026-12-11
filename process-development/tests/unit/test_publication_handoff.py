import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.task_publication import landed_publication, verified_handoff


class PublicationHandoffTests(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.head="a"*40
        self.pr=Path(scratch.name)/"pr"
        self.qa=Path(scratch.name)/"qa"
        self.lookup=Mock(return_value=dict(pr=44,merged=True,head=self.head))
        self.fence=Mock(side_effect=AssertionError("Unexpected publication write"))

    def state(self, report_body="Closes #7\n\nQA passed"):
        qa=save_bytes(self.qa,json.dumps(dict(issue=7,head=self.head,report="QA passed")).encode())
        pr=save_bytes(self.pr,json.dumps(dict(issue=7,head=self.head,qa=qa,branch="issue-7",
                                             title="[api] Complete issue seven",body=report_body)).encode())
        approval=dict(status="settled",disposition="approved",inputHead=self.head)
        actions=dict(architect=dict(approval,stage="completion",issue=7,assessment=pr),qa=dict(approval,assessment=qa))
        return dict(tasks={"7":dict(stage="publish-task-pr",active=None,prReceipt="architect",qaReceipt="qa")},actions=actions)

    def verified(self, state):
        return verified_handoff(state,7,{"revision":self.head},self.pr,self.qa)

    def test_publication_reuses_the_merged_approved_head_without_reopening_the_pr(self):
        self.assertEqual(landed_publication(self.lookup.return_value,self.head),dict(pr=44,head=self.head,merged=True))
        self.fence.assert_not_called()

    def test_a_different_landed_revision_or_a_closed_pr_cannot_complete_the_task(self):
        self.lookup.return_value["head"]="b"*40
        with self.assertRaisesRegex(Refused,"another head"):
            landed_publication(self.lookup.return_value,self.head)
        with self.assertRaisesRegex(Refused,"closed PR"):
            landed_publication(dict(pr=44,merged=False,state="closed",head=self.head),self.head)
        self.assertIsNone(landed_publication(None,self.head))
        self.assertIsNone(landed_publication(dict(pr=44,merged=False,state="open",head=self.head),self.head))
        self.fence.assert_not_called()

    def test_publication_requires_the_architect_to_preserve_the_approved_qa_report(self):
        task,action,handoff,qa=self.verified(self.state())
        self.assertEqual((handoff["branch"],qa["report"],action["stage"]),("issue-7","QA passed","completion"))
        with self.assertRaisesRegex(Refused,"approved QA report"):
            self.verified(self.state(report_body="Closes #7"))
        self.lookup.assert_not_called()

    def test_the_handoff_must_be_settled_approved_and_on_the_authorized_branch_and_head(self):
        state=self.state()
        task=state["tasks"]["7"]
        task["started"]=dict(branch="other")
        with self.assertRaisesRegex(Refused,"branch authorized"):
            self.verified(state)
        task.pop("started")
        changes={"stage":lambda state:state["tasks"]["7"].update(stage="development"),
                 "active":lambda state:state["tasks"]["7"].update(active="w"),
                 "status":lambda state:state["actions"]["architect"].update(status="reserved"),
                 "disposition":lambda state:state["actions"]["architect"].update(disposition="revision-required")}
        for name,change in changes.items():
            state=self.state()
            change(state)
            with self.subTest(name),self.assertRaisesRegex(Refused,"settled architect handoff"):
                self.verified(state)
        with self.assertRaisesRegex(Refused,"approved QA report"):
            verified_handoff(self.state(),7,{"revision":"b"*40},self.pr,self.qa)
