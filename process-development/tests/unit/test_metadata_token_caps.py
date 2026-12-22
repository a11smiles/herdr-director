"""The writer caps a token sum as it caps a time sum, so its own block always validates, and a ledger row with one bad
field keeps its other fields: only the field that is not a number is skipped, and it is named."""
import json
import unittest

import test_pr_metadata_pipeline as pipeline
from test_metadata_ledger_block import DEV, GOOD, write_ledger
from test_pr_metadata_pipeline import META


class WriterTokenTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: pipeline.PrMetadataPipelineTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: pipeline.PrMetadataPipelineTests.tearDownClass.__func__(cls))
    invoke = pipeline.PrMetadataPipelineTests.invoke
    github = pipeline.PrMetadataPipelineTests.github

    def entry(self, *flags):
        code, out, err = self.invoke(self.github(), "9", *flags, "--json")
        self.assertEqual(code, 0, err)
        return next(a for a in json.loads(out)["agents"] if a["id"] == DEV), err

    def body_of(self, *flags):
        code, out, err = self.invoke(self.github(), "9", *flags, "--json")
        meta = json.loads(out)
        meta["assessments"]["risk"].update(level="R1", assessor="human:@owner", rationale="r")
        meta["assessments"]["confidence"].update(level="C0", assessor="human:@owner")
        return "Lane: Standard\n\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta)

    def test_two_rows_of_six_trillion_tokens_are_capped_and_the_writers_own_block_validates(self):
        huge = dict(GOOD, tokens={"input": 6 * 10 ** 12, "output": 5})
        write_ledger(self.state, [huge, huge])
        entry, _ = self.entry()
        self.assertEqual(entry["tokens"]["input"], 10 ** 13)
        body = self.body_of()
        for flags in (("--validate",), ("--notes-only", "--validate"), ("--notes-only", "--check")):
            with self.subTest(flags=flags):
                code, out, err = self.invoke(self.github(body=body), "9", *flags)
                self.assertEqual(code, 0, out + err)
        write_ledger(self.state, [GOOD])

    def test_a_row_with_one_bad_token_field_keeps_its_time_and_its_other_tokens_and_names_the_bad_field(self):
        write_ledger(self.state, [dict(GOOD, tokens={"input": "many", "output": 5})])
        entry, err = self.entry()
        self.assertEqual((entry["wallSeconds"], entry["activeSeconds"], entry["tokens"]["output"], entry["tokens"]["input"]), (600, 300, 5, 0))
        self.assertIn("input", err)
        self.assertIn("s1", err)
        write_ledger(self.state, [GOOD])

    def test_a_row_with_one_bad_time_keeps_its_other_time_and_its_tokens_and_names_the_bad_field(self):
        write_ledger(self.state, [dict(GOOD, wallSeconds="long")])
        entry, err = self.entry()
        self.assertEqual((entry["wallSeconds"], entry["activeSeconds"], entry["tokens"]["input"]), (0, 300, 10))
        self.assertIn("wallSeconds", err)
        write_ledger(self.state, [GOOD])


if __name__ == "__main__":
    unittest.main()
