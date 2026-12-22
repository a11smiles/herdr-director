"""evaluate (the review's real entry point) marks what the written record decides, in the order the brief states."""
import copy
import unittest
from unittest.mock import Mock

from kit.runtime import requirement_correction as rc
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


class PartialAndTargetTests(unittest.TestCase):
    setUp = base.RequirementReviewTests.setUp

    def two_criteria(self):
        """Requirement criteria 1 (answered by Question #5, incorporated) and 2 (no answer) contradict each other."""
        self.ctx["checkConflicts"] = True
        self.ctx["requirement"]["criteria"] = ["Return the recorded value.", "Return the latest value."]
        self.report["criteria"].append(dict(criterion=2, expected="The latest value.", implementation=[dict(task=3, criterion=1)],
                                            verification=[dict(task=3, criterion=1)], existing=dict(implementation=[], verification=[])))
        self.report["conflicts"] = [dict(kind="contradiction", reason="Criteria 1 and 2 disagree on the value.", citations=[
            dict(issue=2, criterion=1, quote="recorded value"), dict(issue=2, criterion=2, quote="latest value")])]

    def test_a_contradiction_citing_an_answered_and_an_unanswered_criterion_is_not_decided_and_is_asked_naming_the_unanswered_one(self):
        self.two_criteria()
        result = evaluate(self.ctx, self.report, Mock())
        gaps = [g for g in result["gaps"] if g.get("conflict")]
        self.assertTrue(all("resolution" not in g for g in gaps))
        asked = rc.conflicts(result)
        self.assertEqual([g["criterion"] for g in asked], [2])
        self.assertIn("Criterion 2 of #2", rc.conflict_question(2, 2, asked[0])["body"])

    def contradiction_with_a_task(self, started):
        """Criterion 1 is answered and the Requirement already carries the answer; Task #3 holds the old text."""
        self.ctx["checkConflicts"] = True
        self.ctx["tasks"][0].update(state="open", criteria=["Return the older value."])
        self.report["conflicts"] = [dict(kind="contradiction", reason="Task 3 returns the older value.", citations=[
            dict(issue=2, criterion=1, quote="recorded value"), dict(issue=3, criterion=1, quote="older value")])]
        result = evaluate(self.ctx, self.report, Mock())
        state = {"tasks": {"3": dict(stage="development", approvedPlan="p")}} if started else {}
        return state, result

    def test_the_task_holding_the_old_text_is_the_item_once_the_requirement_carries_the_answer_and_never_repeats(self):
        # unstarted: the analyst's item for Task #3, naming the owner's comment, and nothing for the architect
        state, result = self.contradiction_with_a_task(started=False)
        items, _ = rc.correction_items(state, self.ctx, result)
        self.assertEqual([i["issue"] for i in items], [3])
        self.assertIn("owner comment 10", items[0]["reason"])
        self.assertEqual(rc.architect_gaps(state, result), [])
        # once the Task is written the review no longer finds the gap: nothing repeats
        written = copy.deepcopy(self.ctx)
        written["tasks"][0]["criteria"] = ["Return the recorded value."]
        self.report["conflicts"] = []
        self.assertEqual(rc.correction_items(state, written, evaluate(written, self.report, Mock()))[0], [])
        # started: the architect's, not the Requirement's and not the analyst's
        self.report["conflicts"] = [dict(kind="contradiction", reason="Task 3 returns the older value.", citations=[
            dict(issue=2, criterion=1, quote="recorded value"), dict(issue=3, criterion=1, quote="older value")])]
        started, result = self.contradiction_with_a_task(started=True)
        self.assertEqual(rc.correction_items(started, self.ctx, result)[0], [])
        self.assertEqual(len(rc.architect_gaps(started, result)), 2)
        # the Requirement not yet carrying the answer: the Requirement is the item, as before
        self.report["questions"][0]["answer"].pop("incorporated")
        pending, result = self.contradiction_with_a_task(started=False)
        self.assertEqual([i["issue"] for i in rc.correction_items(pending, self.ctx, result)[0] if "owner comment" in i["reason"]], [2])


if __name__ == "__main__":
    unittest.main()
