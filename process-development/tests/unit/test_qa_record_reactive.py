"""A Not Ready review that passed every criterion and names no file of the pull request's diff is about the record: its
findings go to QA verbatim as the qa-record correction, whatever the wording. A finding that names a changed file keeps
its existing route."""
import json
from pathlib import Path
import tempfile
import unittest

from kit.runtime.delivery_publish import route_rejected_delivery
from kit.runtime.plans import read_plan
from qa_record_support import CLEAN,HEAD,completion

FINDINGS = ["Gate G27 still says the delivery reviewer runs the final pushed-head gates after publication, but this is that review.",
            "Row typecheck reports no local result although hosted CI has passed on the head."]
FILES = ["infra/main.tf","tools/check-infra.mjs"]


class RecordedTests(unittest.TestCase):
    def test_a_not_ready_review_with_every_criterion_passed_leaves_its_findings_on_the_task(self):
        task = dict(stage="complete",artifact="dev",publication=dict(pr=8,head=HEAD),criteria=["c"])
        state = dict(tasks={"7":task},actions={"dev":{"head":HEAD}})
        receipt = dict(issue=7,head=HEAD,pr=8,action="review",assessment="report")
        answer = dict(criteria=[dict(number=1,result="passed",evidence="ok")],findings=FINDINGS)
        with tempfile.TemporaryDirectory() as folder:
            route_rejected_delivery(state,receipt,answer,Path(folder))
        self.assertEqual((task["stage"],task["gateRechecked"],task["reviewFindings"]),
                         ("verify-task-completion","review",dict(head=HEAD,action="review",findings=FINDINGS)))


class RaisedTests(unittest.TestCase):
    def raised(self,findings,task=None,files=FILES):
        with tempfile.TemporaryDirectory() as tmp:
            record = dict(reviewFindings=dict(head=HEAD,action="review",findings=findings),**(task or {}))
            result,write,storage = completion(CLEAN,tmp,status="Not Ready",task=record,changed=lambda *_:files)
            found = json.loads(read_plan(storage,result["digest"])) if result["next"]=="refresh-qa-record" else None
            return result,write,found

    def test_findings_that_name_no_changed_file_go_to_qa_word_for_word(self):
        result,write,found = self.raised(FINDINGS)
        self.assertEqual(result["next"],"refresh-qa-record")
        write.assert_not_called()
        self.assertEqual((found["gate"],found["reviewerFindings"],found["head"]),("qa-record",FINDINGS,HEAD))
        for text in FINDINGS:
            self.assertIn(text,found["qaInstruction"])

    def test_a_finding_that_names_a_changed_file_keeps_its_route(self):
        result,write,_ = self.raised([*FINDINGS,"infra/main.tf:138 does not scope the grant to the group."])
        self.assertEqual(result["next"],"complete")
        write.assert_called_once()

    def test_a_raised_head_and_a_diff_the_host_does_not_name_are_not_sent_to_qa(self):
        self.assertEqual(self.raised(FINDINGS,task=dict(qaRecordRaised=HEAD))[0]["next"],"complete")
        self.assertEqual(self.raised(FINDINGS,files=None)[0]["next"],"complete")


class NamedRowsTests(unittest.TestCase):
    def run_review(self,body,findings):
        with tempfile.TemporaryDirectory() as tmp:
            record = dict(reviewFindings=dict(head=HEAD,action="review",findings=findings))
            result,write,storage = completion(body,tmp,status="Not Ready",task=record,changed=lambda *_:FILES)
            found = json.loads(read_plan(storage,result["digest"])) if result["next"]=="refresh-qa-record" else None
            return result,write,found

    def test_the_rows_qa_may_change_are_those_the_findings_name_and_every_row_still_stale(self):
        from qa_record_support import STALE
        findings = ["Row infra-policy reports no output, and the other hosted rows still say BLOCKED."]
        result,_,found = self.run_review(STALE,findings)
        self.assertEqual(result["next"],"refresh-qa-record")
        self.assertEqual((found["rows"],found["reviewerFindings"]),(["typecheck","lint","G1","infra-policy"],findings))

    def test_findings_that_name_no_row_and_leave_no_row_stale_are_not_sent_to_qa(self):
        result,write,_ = self.run_review(CLEAN,["The summary reads badly and the wording is unclear."])
        self.assertEqual(result["next"],"complete")
        write.assert_called_once()
