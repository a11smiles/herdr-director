"""The author is asked about a block only after the process really wrote it. A writer that exited non-zero wrote nothing,
and a block that was already valid or lacks a field the process cannot compute was not rewritten either: each is tried
again on the later passes up to the bound, and then is a process defect, never the author's."""
import runtime_loaded  # noqa: F401
import subprocess
import unittest
from unittest.mock import Mock, patch

from kit.runtime import metadata_assessment as assessment, metadata_owners as owners
from test_metadata_assessment import measurement, repair
from test_metadata_rewrite_memory import UNEARNED, prepared

REASON = "- assessments.confidence.assessor \"unknown\" is neither an agents[].id nor human:@<handle>"


def failing_writer(binding, number, head, assess, write=True):
    """The project writer exiting 3, as the real one does when it cannot read the pull request."""
    return assessment.write_block(binding, number, head, assess, write=write,
                                  run=lambda *a, **k: subprocess.CompletedProcess(a, 3, "", "pr-metadata: gh failed"))


class FailedWriteTests(unittest.TestCase):
    def test_a_writer_that_exits_non_zero_is_a_write_that_did_not_happen_not_an_invalid_block(self):
        outcome, lines, _ = repair(measurement(REASON), write=Mock(side_effect=failing_writer))
        self.assertEqual(outcome, "not written")

    def test_a_failed_write_is_tried_on_every_pass_to_the_bound_and_is_then_the_process_defect_never_the_authors(self):
        calls, raised = [], Mock()
        failed = lambda *rest: calls.append(1) or "not written"
        previous, result = {}, None
        with patch.object(owners, "raise_defect", raised):
            for _ in range(owners.BOUND):
                result = owners.settle({}, {}, {}, prepared([UNEARNED]), previous, repair=failed)
                self.assertNotEqual(result.get("next"), "drop-failed-member-checks")
                previous = result
        self.assertEqual(len(calls), owners.BOUND)
        self.assertEqual(result["next"], "refresh-train-assembly")
        self.assertEqual(result["metadataHeld"]["9"]["owner"], owners.PROCESS)
        self.assertEqual(raised.call_count, 1)

    def test_a_block_found_valid_or_incomplete_was_not_rewritten_so_the_author_is_not_asked_for_it(self):
        for outcome in ("valid", "incomplete", "pending", "ungrounded", "not written"):
            with self.subTest(outcome=outcome):
                repair = lambda *rest, outcome=outcome: outcome
                first = owners.settle({}, {}, {}, prepared([UNEARNED]), {}, repair=repair)
                second = owners.settle({}, {}, {}, prepared([UNEARNED]), first, repair=repair)
                self.assertEqual(first["metadataRewritten"], [])
                self.assertNotEqual(second.get("next"), "drop-failed-member-checks")


if __name__ == "__main__":
    unittest.main()
