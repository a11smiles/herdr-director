"""Pins the composed briefs the live-model evals (tests/provider/test_role_instruction_evals.py) exercise, so an edit that
drops an instruction fails this unit gate before the evals are ever run."""
import unittest
from pathlib import Path

from kit.runtime import analyst, review_contents as rc, reviewer_launch

ROLES = Path(rc.__file__).resolve().parents[1]/"roles"


class RequirementReviewerBriefTests(unittest.TestCase):
    def test_the_brief_states_each_shape_rule_the_validators_enforce_so_the_first_attempt_passes(self):
        for text in ("Each newTasks entry has exactly the keys title, body, covers",
                     "one line of at most 256 characters",
                     '"### Outcome" section and exactly one numbered, unchecked criterion written "- [ ] 1. <result>"',
                     'The words "and" must\nnot appear in the title, in the Outcome, or in the result after "then"',
                     "one entry for each unowned\n(criterion, role) pair and each pair in one proposal only",
                     "never its text",
                     "Accepted shape: title"):
            self.assertIn(text, analyst.BRIEF)

    def test_the_brief_gives_each_gap_the_resolution_the_record_decides(self):
        for text in ("when a Task's criterion contradicts its Requirement, the Requirement's written criteria win "
                     "(resolve: correct\nthe Task's text to match the Requirement's criterion N)",
                     "(resolve: rewrite criterion N from the answer in\ncomment ID)",
                     "(resolve: write it from comment ID)",
                     "as one gap on the Requirement, never as several: a Task that only restates the undecided criterion",
                     "Only a choice that no recorded statement decides is a product choice for the owner; report it once, as one gap"):
            self.assertIn(text, analyst.BRIEF)


class SecurityReviewerBriefTests(unittest.TestCase):
    def test_an_answered_point_is_not_raised_again_unless_the_body_begins_new_evidence(self):
        for text in ("packet.answered", "the line number AS IT WAS at the commit measuredAt (not a line of the head you review)",
                     "Find that code in the head you review",
                     "Do not report again a finding about the same code that is unchanged since measuredAt and whose answer holds",
                     "report it only when its body begins 'New evidence:'",
                     "A finding on changed code, or on any other code, is reported as usual"):
            self.assertIn(text, reviewer_launch.ANSWERED_NOTE)

    def test_the_base_brief_asks_for_findings_with_level_path_line_and_body(self):
        for text in ("level (R0 through R3)", "repository-relative path", "line at the head", "blockAtLevel"):
            self.assertIn(text, reviewer_launch.SECURITY_BRIEF)


class RoleGuideTests(unittest.TestCase):
    def test_the_architect_guide_carries_plan_contents_and_the_developer_guide_before_every_push_and_corrections(self):
        architect = (ROLES/"architect.md").read_text()
        self.assertIn("## Plan contents\n\nEvery plan lists, for each file type it touches", architect)
        self.assertIn("It states one fact-check per platform assumption before the developer starts.", architect)
        developer = (ROLES/"developer.md").read_text()
        self.assertIn("## Before every push\n\nRun the repository's linters and the full affected suites.", developer)
        self.assertIn("When a comment shows a class of defect, find every other instance in the diff and fix them in the same push.",
                      developer)


if __name__ == "__main__":
    unittest.main()


class BrokerPlanReviewBriefTests(unittest.TestCase):
    """The broker brief a plan reviewer gets is composed by named pieces, so a live eval can run the very text."""

    def test_the_plan_review_brief_is_composed_from_named_pieces_and_carries_the_plan_contents_check(self):
        from kit.runtime import broker_cli
        brief = broker_cli.assignment_brief("Decide whether the plan satisfies exactly the written criteria.", "act1",
                                            ["1. The formatter returns EMPTY."])
        self.assertIn("Assigned action: act1", brief)
        self.assertIn("1. The formatter returns EMPTY.", brief)
        self.assertIn("kind=criterion-gap", brief)
        self.assertIn("{kind:plan-findings,findings:[...]}", broker_cli.PLAN_REVIEW_NOTE)
        self.assertIn("Approve when all written criteria are satisfied within scope.", broker_cli.PLAN_REVIEW_NOTE)
        self.assertNotIn("Plan contents check", broker_cli.PLAN_REVIEW_NOTE)
