"""A journal GitHub could not serve is a temporary outage, never invalid metadata: every reader of the signed journal
ends in JournalUnreadable (exit 5) after three failed reads, and a check that cannot use the journal's answer does not
read it."""
import json
import subprocess
import tempfile
import unittest
from contextlib import chdir
from unittest.mock import patch

from test_pr_metadata_pipeline import META, PROJECT, Fixture, FakeGitHub, pull

QA = "| Row | Head | Result |\n| --- | --- | --- |\n| Lint | %(h)s | PASS |\n| Targeted | %(h)s | PASS |\n| e2e | %(h)s | PASS |"


def unreadable(*args, **kwargs):
    raise META["Failure"]("gh api failed (exit 1): 502")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.fixture = Fixture(cls.folder.name)
        cls.settings = META["settings_of"](PROJECT)
        with chdir(cls.fixture.work):
            cls.paths = META["changed_paths"](cls.fixture.base, cls.fixture.head)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def call(self, name, *args, github=None, **patches):
        replacements = dict(patches, **({"gh": github} if github else {}))
        with chdir(self.fixture.work), patch.dict(META[name].__globals__, replacements), patch("time.sleep"):
            return META[name](*args)


class JournalReadOnlyWhenItCanMatter(Base):
    def corrected(self):
        record = {"head": self.fixture.head, "base": self.fixture.base}
        body = (QA % {"h": self.fixture.head}) + "\n\n<!-- pr-metadata:\n" + json.dumps({"narrowCorrection": record}) + "\n-->"
        return pull(self.fixture, body=body)

    def confidence(self, settings):
        run = {"name": "unit-linux", "status": "completed", "conclusion": "success", "started_at": "2026-12-01T10:00:00Z"}
        return self.call("confidence_of", "example/project", self.corrected(), self.fixture.head, settings, self.paths, False,
                         github=FakeGitHub({}, runs=[run]), read_signed_state=unreadable)

    def test_checks_that_need_no_qa_row_are_graded_though_the_journal_cannot_be_read(self):
        entries = [e for e in self.settings["requiredChecks"] if e["source"] == "check-run"]
        result = self.confidence(dict(self.settings, requiredChecks=entries))
        self.assertEqual((result["failed"], [c["name"] for c in result["checks"]]), ([], ["unit-linux"]))

    def test_a_configured_qa_row_check_still_reads_the_journal_and_an_unreadable_one_is_a_retryable_failure(self):
        with self.assertRaises(META["JournalUnreadable"]):
            self.confidence(self.settings)


class ExhaustedReadsAreRetryable(Base):
    def test_three_failed_reads_of_the_journal_are_a_journal_unreadable(self):
        with patch.dict(META["signed_project_state"].__globals__, read_signed_state=unreadable), patch("time.sleep"):
            with self.assertRaises(META["JournalUnreadable"]):
                META["signed_project_state"]("o/r", "main")

    def test_the_intermediate_review_lookup_of_an_ordinary_pr_is_retryable(self):
        marker = '<!-- security-review: {"level": "intermediate", "assessor": "codex:m", "verdict": "pass"} -->'
        review = {"state": "COMMENTED", "commit": {"oid": self.fixture.head}, "body": marker, "databaseId": 5}
        pr = pull(self.fixture, reviews={"nodes": [review]})
        with self.assertRaises(META["JournalUnreadable"]):
            self.call("intermediate_review", pr, self.fixture.head, self.settings, read_signed_state=unreadable)

    def test_the_train_validation_of_principal_evidence_is_retryable(self):
        with self.assertRaises(META["JournalUnreadable"]):
            self.call("verify_hosted_principal", "o/r", pull(self.fixture), "main", {"included": []}, {"prs": []},
                      read_signed_state=unreadable)

    def test_a_journal_that_reads_and_does_not_verify_is_still_invalid_metadata(self):
        def wrong(*args):
            raise ValueError("invalid journal provenance")
        with self.assertRaises(META["BadInput"]):
            self.call("verify_hosted_principal", "o/r", pull(self.fixture), "main", {"included": []}, {"prs": []},
                      read_signed_state=wrong)
