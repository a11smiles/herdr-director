import hashlib
import json
from subprocess import CompletedProcess
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.pull_review import ReviewEvidenceChanged, review_provenance


class PullProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.binding={"project":{},"root":"/project"}
        self.head="a"*40
        self.body="QA ran against the published commit."
        self.packet=dict(pr=440,head=self.head,body_sha256=hashlib.sha256(self.body.encode()).hexdigest(),
                         claims=[{"verdict":"VERIFIED"},{"verdict":"UNVERIFIABLE"},{"verdict":"FAILED"}])

    def verify(self,code):
        run=Mock(return_value=CompletedProcess([],code,json.dumps(self.packet)))
        return review_provenance(self.binding,440,self.head,self.body,run=run,required=True)

    def test_required_provenance_identifies_the_exact_claims_needing_manual_review(self):
        result=self.verify(2)
        self.assertEqual(result["counts"],{"VERIFIED":1,"UNVERIFIABLE":1,"FAILED":1})
        self.assertEqual(result["manual"],[2])
        self.assertEqual(result["claims"],self.packet["claims"])

    def test_edited_pr_body_invalidates_a_previously_measured_provenance_report(self):
        self.body+=" New claim."
        with self.assertRaises(ReviewEvidenceChanged):
            self.verify(2)

    def test_a_successful_exit_cannot_clear_a_failed_provenance_claim(self):
        with self.assertRaisesRegex(Refused,"exit and findings disagree"):
            self.verify(0)
