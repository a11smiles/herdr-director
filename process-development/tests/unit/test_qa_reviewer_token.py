"""The second fixed token: a row the delivery reviewer owns is recorded REVIEWER, is not stale, and the reviewer guide says
what each token means (a PENDING-PUBLICATION row at review is a finding; a REVIEWER row is the reviewer's own gate)."""
from pathlib import Path
import tempfile
import unittest

from kit.runtime import qa_record
from qa_record_support import record_turn
from test_broker_cli_destination import Fixture

ROLES = Path(qa_record.__file__).resolve().parents[1]/"roles"
RULE = "run by the delivery reviewer at review time"


def flat(text):
    return " ".join(text.split())


class ReviewerTokenTests(unittest.TestCase):
    def test_a_row_recorded_reviewer_is_not_stale(self):
        text = "| Gate | Result | Evidence |\n| --- | --- | --- |\n| G27 | REVIEWER | Run by the delivery reviewer at review time. |\n"
        self.assertEqual(qa_record.stale_rows(text),[])

    def test_both_qa_briefs_and_the_qa_guide_define_the_reviewer_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Fixture("qa",tmp,inputHead="h2")
            first.state["actions"]["qa1"] = dict(assessment="d")
            first.send()
            for text in (first.brief,record_turn("qa",tmp),(ROLES/"qa-analyst.md").read_text()):
                self.assertIn("REVIEWER",text)
                self.assertIn(RULE,flat(text))

    def test_the_reviewer_guide_defines_both_tokens_and_keeps_its_blocked_rule(self):
        guide = flat((ROLES/"reviewer.md").read_text())
        self.assertIn("A `PENDING-PUBLICATION` row is a row QA could not measure before publication; after publication the "
                      "process has QA record its measured result, so one still present at review is a finding.",guide)
        self.assertIn("A `REVIEWER` row is the reviewer's own gate to run now and is never a finding by itself.",guide)
        self.assertIn("A missing row, a row at another head, or a failing or BLOCKED row with no product-owner exemption is "
                      "a finding against the PR's QA.",guide)
