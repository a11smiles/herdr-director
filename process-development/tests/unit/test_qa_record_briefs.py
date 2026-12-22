"""The two turns that carry a stale-record finding are briefed each with its own text: QA, after publication, records
what the process measured; the architect republishes the description. Neither is given the other's, nor the
pre-publication text of QA's first turn."""
import tempfile
import unittest

from qa_record_support import record_turn

POST = ("The pull request is published. The rows named below are the rows of the record that are not settled (their result "
        "cell is not PASS, FAIL, REVIEWER or EXEMPT) and the rows the delivery review's findings name; change only those rows. "
        "For each: record the result the process measured, PASS or FAIL with the evidence named in correction.json under "
        "measured; or REVIEWER when the row's own text says the delivery reviewer runs it; or, when the packet holds no "
        "measurement for the row, leave it as it is and name the row and the reason in an `unmeasured` list of your settle JSON "
        '([{"row":<id>,"reason":<why>}]). A row the packet measured is never left unsettled.')


class TurnBriefTests(unittest.TestCase):
    def test_the_qa_turn_gets_only_the_post_publication_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            brief = record_turn("qa",tmp)
        self.assertIn(POST,brief)
        for contradicting in ("pre-publication task QA","never BLOCKED","Measure each","returns for it after publication","Do not write PENDING-PUBLICATION"):
            self.assertNotIn(contradicting,brief)

    def test_the_architect_turn_gets_only_its_own_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            brief = record_turn("completion",tmp)
        self.assertIn("Republish the description",brief)
        for foreign in ("Measure each","record the measured result",POST):
            self.assertNotIn(foreign,brief)
