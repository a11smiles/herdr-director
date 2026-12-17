"""A backlog with gaps in its records still moves: defaults are written and the gap is reported."""
import json
from types import SimpleNamespace
import unittest

from kit.runtime.migration import correction_scope
from kit.runtime.pull_review import tolerate_unassessed
from kit.runtime.scope_intake import adopted_until
from kit.runtime.security_threads import resolve_advisory
from kit.runtime.tracker import STARTABLE, assign_default_lane


class SoftBacklogTests(unittest.TestCase):
    def test_a_task_without_a_lane_gets_the_default_and_a_note_for_the_program_manager(self):
        calls = []
        def run(argv, **options):
            calls.append((argv, options.get("input")))
            body = "## Context\n- Parent: #26\n- Blocked by: none\n\n## Acceptance criteria\n- [ ] works"
            return SimpleNamespace(returncode=0, stdout=json.dumps(dict(body=body)))
        self.assertTrue(assign_default_lane("/w", 7, run=run))
        written = calls[1][1].split("\n")
        self.assertEqual(written[written.index("- Blocked by: none") + 1], "- Lane: Standard")
        self.assertEqual(calls[2][0][:4], ["gh", "issue", "comment", "7"])
        self.assertIn("Program manager", calls[2][0][-1])

    def test_a_task_that_names_a_lane_is_left_alone(self):
        calls = []
        def run(argv, **options):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout=json.dumps(dict(body="- Lane: Hihg")))
        self.assertFalse(assign_default_lane("/w", 7, run=run))
        self.assertEqual(len(calls), 1)

    def test_a_correction_without_a_plan_may_touch_the_packages_of_its_pull_request(self):
        scope = correction_scope(["apps/api/src/services/auth.ts", "tools/check.mjs", "package.json"])
        self.assertEqual(scope, ["apps/api", "apps/api/src/services/auth.ts", "package.json", "tools", "tools/check.mjs"])

    def test_backlog_that_predates_the_process_starts_like_adopted_work(self):
        self.assertEqual(adopted_until(dict(issue=476, since="2026-12-07T00:00:00+00:00")), 476)
        self.assertEqual(adopted_until(dict(issue=0, adoptedBacklog=90)), 90)
        self.assertEqual(adopted_until(None), 0)
        holding = dict(project=dict(director=dict(settings=dict(holdExistingBacklog=True))))
        self.assertEqual(adopted_until(dict(issue=476, since="2026-12-07T00:00:00+00:00"), holding), 0)
        self.assertEqual(STARTABLE, ("Planned", "Todo"))


class AdvisoryThreadTests(unittest.TestCase):
    def thread(self, review, resolved=False):
        comment = dict(fullDatabaseId="9", author=dict(login="bot"), pullRequestReview=dict(fullDatabaseId=review))
        return dict(data=dict(node=dict(id="T", isResolved=resolved, pullRequest=dict(number=4, headRefOid="h"),
                                        comments=dict(nodes=[comment]))))

    def run_with(self, node):
        calls = []
        def read(argv):
            calls.append(argv)
            if argv == ["api", "user"]:
                return dict(login="bot")
            return node if any(part.startswith("query=query") for part in argv) else {}
        closed = resolve_advisory(dict(slug="o/r"), 4, "h", 77, [dict(thread="T", path="a")], lambda: None, read=read)
        return closed, calls

    def test_a_thread_of_the_passing_review_is_answered_and_closed(self):
        closed, calls = self.run_with(self.thread("77"))
        self.assertEqual(closed, 1)
        self.assertIn("repos/o/r/pulls/4/comments/9/replies", calls[2])
        self.assertTrue(any(part.startswith("query=mutation") for part in calls[3]))

    def test_a_thread_of_another_review_stays_open(self):
        closed, calls = self.run_with(self.thread("78"))
        self.assertEqual((closed, len(calls)), (0, 2))


class UnassessedRecordTests(unittest.TestCase):
    def test_a_description_that_was_never_assessed_is_a_record_gap(self):
        report = '- assessments.risk.level is "unknown"\n- assessments.risk.assessor "unknown" is neither an agents[].id nor human:@<handle>'
        measured = tolerate_unassessed(dict(valid=False, current=False, validationReport=report))
        self.assertEqual((measured["valid"], measured["current"], measured["validationReport"]), (True, True, ""))
        self.assertIn("program manager", measured["recordGaps"])
        self.assertIn(report, measured["recordGaps"])

    def test_an_assessed_description_that_fails_validation_still_fails(self):
        failed = dict(valid=False, current=True, validationReport="- lane Standard is below High")
        self.assertEqual(tolerate_unassessed(failed), failed)
        self.assertEqual(tolerate_unassessed(dict(valid=True)), dict(valid=True))


if __name__ == "__main__":
    unittest.main()
