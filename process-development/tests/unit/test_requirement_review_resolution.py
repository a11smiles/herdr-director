"""evaluate (the review's real entry point) marks what the written record decides, in the order the brief states."""
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.requirement_review import evaluate
import test_requirement_review as base


class ResolutionOrderTests(unittest.TestCase):
    setUp = base.RequirementReviewTests.setUp

    def contradiction(self):
        self.ctx["checkConflicts"] = True
        self.ctx["tasks"][0]["criteria"][0] = "Return the latest value."
        self.report["conflicts"] = [dict(kind="contradiction", reason="The stored and latest values can differ.", citations=[
            dict(issue=2, criterion=1, quote="recorded value"), dict(issue=3, criterion=1, quote="latest value")])]

    def test_an_owner_answer_that_decides_the_cited_requirement_criterion_wins_over_the_older_requirement_text(self):
        self.contradiction()
        gaps = evaluate(self.ctx, self.report, Mock())["gaps"]
        self.assertEqual({(g["resolution"], g["answerComment"]) for g in gaps}, {("owner-answer", 10)})

    def test_a_contradiction_no_answer_decides_is_still_decided_by_the_requirement_for_the_task_text(self):
        self.contradiction()
        self.report["questions"][0]["criteria"] = []
        self.report["questions"][0]["answer"] = None
        self.report["questions"][0]["issue"] = 5
        gaps = [g for g in evaluate(self.ctx, self.report, Mock())["gaps"] if g.get("conflict")]
        self.assertEqual({g["resolution"] for g in gaps}, {"task-text"})

    def test_a_malformed_question_report_is_refused_never_a_type_error_whatever_the_conflicts_are(self):
        self.contradiction()
        for shape in ([[1]], "1", None, {}, [{"a": 1}], [True]):
            with self.subTest(shape=shape):
                self.report["questions"][0]["criteria"] = shape
                with self.assertRaises(Refused):
                    evaluate(self.ctx, self.report, Mock())
        del self.report["questions"][0]["criteria"]
        with self.assertRaises(Refused):
            evaluate(self.ctx, self.report, Mock())


if __name__ == "__main__":
    unittest.main()
