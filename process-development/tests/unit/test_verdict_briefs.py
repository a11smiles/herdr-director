"""Where the two verdicts are asked for and where the process writes them: the briefs and the completion check."""
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_broker_cli_destination import Fixture
from test_task_completion_branches import EarlyHandoffTests

FLOOR = dict(floor="R1", domains=["business-logic"],
             rules=[dict(minLevel="R1", domains=["business-logic"], files=["apps/api/src/x.ts"])])


def launched(stage, scratch, floor=FLOOR, task=None, **action):
    fixture = Fixture(stage, scratch, task=task, **action)
    with patch("kit.runtime.metadata_assessment.matrix_floor", return_value=floor) as measured:
        fixture.send(read_plan=Mock(return_value=b"X"))
    return fixture, measured


class VerdictBriefTests(unittest.TestCase):
    def test_the_reviewer_is_shown_the_floor_and_the_analyst_the_confidence_shape(self):
        with tempfile.TemporaryDirectory() as scratch:
            task = dict(artifact="dev", started=dict(head="b" * 40))
            reviewer, measured = launched("conformance", scratch, task=task)
            measured.assert_called_once_with("repo", "b" * 40, "rev", known=[None])
            for text in ("The risk matrix gives the floor R1", "settle approved <risk.json>", "level one of R1, R2, R3"):
                self.assertIn(text, reviewer.brief)
            self.assertEqual(reviewer.mocks["issue_grant"].call_args.kwargs["risk"], FLOOR)
            self.assertFalse(reviewer.mocks["issue_grant"].call_args.kwargs["confidence"])

            analyst, measured = launched("qa", scratch, task=task)
            measured.assert_not_called()
            self.assertIn('Add confidence to qa.json beside report, of exactly this shape: {"level":"C3"}', analyst.brief)
            self.assertTrue(analyst.mocks["issue_grant"].call_args.kwargs["confidence"])
            self.assertIsNone(analyst.mocks["issue_grant"].call_args.kwargs["risk"])

    def test_a_change_that_cannot_be_measured_or_an_existing_pull_request_is_not_asked(self):
        with tempfile.TemporaryDirectory() as scratch:
            unmeasured, _ = launched("conformance", scratch, floor=None, task=dict(artifact="dev", started=dict(head="b" * 40)))
            self.assertNotIn("risk matrix", unmeasured.brief)
            self.assertIsNone(unmeasured.mocks["issue_grant"].call_args.kwargs["risk"])
            unstarted, measured = launched("conformance", scratch, task=dict(artifact="dev"))
            measured.assert_not_called()
            self.assertNotIn("risk matrix", unstarted.brief)
            existing, _ = launched("qa", scratch, existingPr=12)
            self.assertNotIn("Add confidence to qa.json", existing.brief)
            self.assertFalse(existing.mocks["issue_grant"].call_args.kwargs["confidence"])


class CompletionWriteTests(unittest.TestCase):
    setUp = EarlyHandoffTests.setUp
    advance = EarlyHandoffTests.advance

    def measured(self, **more):
        return dict(current=True, valid=False, validationReport="- assessments.risk.level is \"unknown\"",
                    evidence=dict(risk=dict(intermediate=dict(verdict="not required"))), **more)

    def test_the_process_writes_the_assessed_fields_and_waits_for_the_validator(self):
        assess = Mock(return_value=True)
        metadata = Mock(return_value=self.measured())
        result = self.advance(metadata=metadata, assess=assess, comment=Mock())
        self.assertEqual(result, dict(next="await-task-checks", pr=77, head=self.head, checks=["pr-metadata"]))
        state, issue, binding, pr, head, measured, body, fence = assess.call_args.args
        self.assertEqual((issue, pr, head, measured, body), (7, 77, self.head, metadata.return_value, "Passed"))

    def test_a_block_the_process_leaves_alone_still_reaches_the_correction_path(self):
        assess = Mock(return_value=False)
        with patch("kit.runtime.task_completion.metadata_finding", return_value=dict(next="correct-task-metadata")) as finding:
            result = self.advance(metadata=Mock(return_value=self.measured()), assess=assess, comment=Mock(return_value=None))
        self.assertEqual(result, dict(next="correct-task-metadata"))
        finding.assert_called_once()
        assess.assert_called_once()
        malformed = Mock()
        with patch("kit.runtime.task_completion.metadata_finding", return_value=dict(next="correct-task-metadata")):
            self.advance(metadata=Mock(return_value=self.measured(malformed=True)), assess=malformed,
                         comment=Mock(return_value=None))
        malformed.assert_not_called()


del EarlyHandoffTests


if __name__ == "__main__":
    unittest.main()
