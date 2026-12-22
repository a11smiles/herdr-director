"""The two turns that carry a stale-record finding are briefed each with its own text: QA, after publication, records
what the process measured; the architect republishes the description. Neither is given the other's, nor the
pre-publication text of QA's first turn."""
import tempfile
import unittest

from qa_record_support import record_turn

POST = ("The pull request is published. For each row named below, record the measured result from correction.json: PASS or "
        "FAIL with the evidence named there. Do not write PENDING-PUBLICATION or BLOCKED for a row whose measurement is in "
        "the packet. Change no other row.")


class TurnBriefTests(unittest.TestCase):
    def test_the_qa_turn_gets_only_the_post_publication_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            brief = record_turn("qa",tmp)
        self.assertIn(POST,brief)
        for contradicting in ("pre-publication task QA","never BLOCKED","Measure each","returns for it after publication"):
            self.assertNotIn(contradicting,brief)

    def test_the_architect_turn_gets_only_its_own_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            brief = record_turn("completion",tmp)
        self.assertIn("Republish the description",brief)
        for foreign in ("Measure each","record the measured result",POST):
            self.assertNotIn(foreign,brief)
