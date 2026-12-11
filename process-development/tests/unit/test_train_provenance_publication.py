from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.authority import canonical
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.pull_review import ReviewEvidenceChanged
from kit.runtime.train_report import publish_report


class TrainProvenancePublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.storage = Path(temp.name)
        self.binding = {"slug": "org/project", "branch": "main"}
        self.original = "Release notes"
        head = "a" * 40
        branch = "train/current"
        publication = dict(pr=5, branch=branch, head=head)
        body = save_bytes(self.storage, self.original.encode())
        packet = dict(publication, body=body, started="10:00", ended="10:01",
                      report=dict(exit=0, manual=[], counts=dict(VERIFIED=1, FAILED=0, UNVERIFIABLE=0)))
        evidence = save_bytes(self.storage, canonical(packet))
        identity = dict(pr=5, head=head, body=body, evidence=evidence)
        assessment = save_bytes(self.storage, canonical(dict(identity, manual=[], findings=[], candidates=[])))
        self.job = dict(publication=publication, provenanceReview="review", assessment=assessment)
        self.action = dict(identity, id="review", assessment=assessment, stage="train-provenance",
                           status="settled", disposition="approved")
        repo = {"full_name": self.binding["slug"]}
        self.pr = dict(number=5, state="open", draft=True, body=self.original,
                       head=dict(ref=branch, sha=head, repo=repo), base=dict(ref="main", repo=repo))
        self.read = Mock(side_effect=lambda _: self.pr.copy())
        self.write = Mock(side_effect=lambda binding, number, text, storage, lock: self.pr.update(body=text))

    def publish(self):
        return publish_report(self.binding, self.job, self.action, self.storage, 7, read=self.read, write=self.write)

    def test_retry_after_verified_publication_preserves_the_receipt_without_a_second_write(self):
        receipt = self.publish()
        self.assertEqual(self.publish(), receipt)
        self.write.assert_called_once()
        self.assertIn("1 verified", self.pr["body"])
        self.assertEqual(read_plan(self.storage, receipt["body"]).decode(), self.pr["body"])

    def test_a_concurrent_description_edit_is_preserved(self):
        self.pr["body"] += " edited independently"
        with self.assertRaisesRegex(ReviewEvidenceChanged, "before reporting"):
            self.publish()
        self.write.assert_not_called()

    def test_a_writer_that_returns_without_updating_the_pr_cannot_confirm_publication(self):
        self.write.side_effect = None
        with self.assertRaisesRegex(ReviewEvidenceChanged, "during report publication"):
            self.publish()
