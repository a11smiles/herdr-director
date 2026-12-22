"""A block the process's own writer produces always validates: in ledger mode the ceiling on an agent's time is taken from
the same sessions the ledger sum uses, and is never below the value the writer itself writes."""
import json
import unittest
from pathlib import Path

import test_pr_metadata_pipeline as pipeline
from test_pr_metadata_pipeline import META

DEV = "developer-claude-code-opus"
BIG = 5_000_000      # more than the notes' span plus a day for the session, as several ledger rows of one session add up


class LedgerCeilingTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: (pipeline.PrMetadataPipelineTests.setUpClass.__func__(cls),
                                          (Path(cls.folder.name) / "state" / "ledger" / "2026-12-01.jsonl").write_text(json.dumps({
                                              "harness": "claude-code", "session": "s1", "wallSeconds": BIG, "activeSeconds": BIG // 2,
                                              "tokens": {"input": 10, "output": 5}}) + "\n")))
    tearDownClass = classmethod(lambda cls: pipeline.PrMetadataPipelineTests.tearDownClass.__func__(cls))
    invoke = pipeline.PrMetadataPipelineTests.invoke
    github = pipeline.PrMetadataPipelineTests.github

    def test_the_writers_block_for_an_agent_whose_ledger_time_exceeds_its_notes_span_validates_and_is_current(self):
        code, out, _ = self.invoke(self.github(), "9", "--json")
        meta = json.loads(out)
        self.assertEqual(next(a for a in meta["agents"] if a["id"] == DEV)["wallSeconds"], BIG)
        meta["assessments"]["risk"].update(level="R1", assessor="human:@owner", rationale="r")
        meta["assessments"]["confidence"].update(level="C0", assessor="human:@owner")
        body = "Lane: Standard\n\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta)
        code, out, _ = self.invoke(self.github(body=body), "9", "--validate")
        self.assertEqual(code, 0, out)
        code, out, err = self.invoke(self.github(body=body), "9", "--notes-only", "--check")
        self.assertEqual(code, 0, out + err)
