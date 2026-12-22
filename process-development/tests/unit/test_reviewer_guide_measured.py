"""The reviewer guide says how a row that waits for publication is judged, right after the BLOCKED-row sentence."""
from pathlib import Path
import unittest

BLOCKED = ("A missing row, a row at another head, or a failing or BLOCKED row with no product-owner exemption\n   is a finding "
           "against the PR's QA.")
SENTENCE = ("A row that says it waits for publication is judged against the section 'Measured by the process at this head' of "
            "your packet: it is not a finding only when the section names the very thing the row waits for and shows it passed at "
            "this head; when the section shows it failed, does not name it, or names only part of what the row requires, the row "
            "is a finding as before.")


class ReviewerGuideMeasuredTests(unittest.TestCase):
    def test_the_sentence_follows_the_blocked_row_sentence_which_is_unchanged(self):
        text = " ".join((Path(__file__).resolve().parents[2]/"kit/roles/reviewer.md").read_text().split())
        blocked = " ".join(BLOCKED.split())
        self.assertEqual(text.count(blocked),1)
        self.assertEqual(text.count(SENTENCE),1)
        self.assertIn(blocked+" "+SENTENCE+" A PR's changed paths never narrow",text)

    def test_the_sentence_the_brief_carries_is_the_sentence_of_the_guide(self):
        from kit.runtime.measured_facts import RULE
        self.assertEqual(RULE,SENTENCE)
