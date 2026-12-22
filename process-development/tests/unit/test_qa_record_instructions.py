"""Prevention at the source: QA records a row that can only be measured after publication with the fixed token
PENDING-PUBLICATION in its result cell, never as BLOCKED; the process returns for it after publication."""
from pathlib import Path
import tempfile
import unittest

from kit.runtime import qa_record
from test_broker_cli_destination import Fixture


class InstructionTests(unittest.TestCase):
    def test_the_qa_brief_names_the_fixed_token_and_says_blocked_is_never_used_for_it(self):
        with tempfile.TemporaryDirectory() as scratch:
            fixture = Fixture("qa",scratch,inputHead="h2")
            fixture.state["actions"]["qa1"] = dict(assessment="d")
            fixture.send()
            self.assertIn(qa_record.TOKEN+" in the result cell",fixture.brief)
            self.assertIn("never BLOCKED",fixture.brief)
            self.assertIn("returns for it after publication",fixture.brief)

    def test_the_qa_analyst_guide_says_the_same(self):
        guide = (Path(qa_record.__file__).resolve().parents[1]/"roles/qa-analyst.md").read_text()
        text = " ".join(guide.split())
        self.assertIn("`"+qa_record.TOKEN+"` in the result cell",text)
        self.assertIn("never as BLOCKED",text)
        self.assertIn("returns for it after publication",text)
