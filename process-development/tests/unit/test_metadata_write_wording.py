"""A block the process could not write is told as that: what failed and that it is tried again, never as an invalid
block and never as a rewrite the process made."""
import runtime_loaded  # noqa: F401
import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock

from kit.runtime import metadata_owners as owners
from test_metadata_failed_write import REASON, failing_writer
from test_metadata_assessment import measurement, repair
from test_metadata_rewrite_memory import UNEARNED, prepared


class WriteWordingTests(unittest.TestCase):
    def test_a_writer_that_exits_non_zero_is_logged_as_a_write_that_could_not_be_made_with_its_reason(self):
        outcome, lines, _ = repair(measurement(REASON), write=Mock(side_effect=failing_writer))
        self.assertEqual(outcome, "not written")
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("PR #12 the process could not write its block: "), lines)
        self.assertIn("pr-metadata: gh failed", lines[0])
        self.assertTrue(lines[0].endswith("; tried again next pass"), lines)
        self.assertNotIn("invalid", lines[0])

    def test_a_train_member_whose_block_was_not_written_is_told_so_and_not_as_a_rewrite_the_process_made(self):
        for outcome, reason in (("not written", "the project writer did not write"), ("not rewritten (gh: connection reset)", "gh: connection reset")):
            owners.SAID.clear()
            heard = io.StringIO()
            with self.subTest(outcome=outcome), redirect_stderr(heard):
                owners.settle({}, {}, {}, prepared([UNEARNED]), {}, repair=lambda *rest, outcome=outcome: outcome)
            self.assertIn("the process could not write its block: " + reason + "; tried again next pass", heard.getvalue())
            self.assertNotIn("rewrote its block", heard.getvalue())

    def test_a_block_the_process_did_rewrite_and_that_is_still_refused_keeps_its_words(self):
        owners.SAID.clear()
        heard = io.StringIO()
        with redirect_stderr(heard):
            owners.settle({}, {}, {}, prepared([UNEARNED]), {}, repair=lambda *rest: "repaired")
        self.assertIn("the process rewrote its block: repaired; it leaves this train at pass %d if still refused" % owners.BOUND, heard.getvalue())


if __name__ == "__main__":
    unittest.main()
