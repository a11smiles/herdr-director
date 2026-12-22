"""The reviewer guide says how a row that waits for publication is judged, right after the BLOCKED-row sentence."""
from pathlib import Path
import unittest

from kit.runtime.measured_facts import RULE

BLOCKED = ("A missing row, a row at another head, or a failing or BLOCKED row with no product-owner exemption\n   is a finding "
           "against the PR's QA.")


class ReviewerGuideMeasuredTests(unittest.TestCase):
    def test_the_rule_follows_the_blocked_row_sentence_which_is_unchanged(self):
        text = " ".join((Path(__file__).resolve().parents[2]/"kit/roles/reviewer.md").read_text().split())
        blocked = " ".join(BLOCKED.split())
        self.assertEqual(text.count(blocked),1)
        self.assertEqual(text.count(RULE),1)
        self.assertIn(blocked+" "+RULE+" A PR's changed paths never narrow",text)
