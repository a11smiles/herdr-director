"""A QA-approved existing PR whose head its code reviewer has not reviewed is still measured, reviewed for security
and asked a review, instead of waiting on a review nobody requested."""
import contextlib
import io
import unittest
from unittest.mock import Mock

from kit.runtime import issue_team
from kit.runtime import migration_completion as completion
from kit.runtime.dispatch import Refused

from test_migration_advance import HEAD, MigrationAdvanceTests


class UnreviewedHeadTests(unittest.TestCase):
    setUp = MigrationAdvanceTests.setUp
    real_complete = MigrationAdvanceTests.real_complete
    entry = MigrationAdvanceTests.entry

    def advance(self, request):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            completion.advance_migrations(dict(machine="m", witness=str(self.witness)), self.store, self.binding,
                                          self.store.read()[1] | dict(owner=self.store.state["owner"]), lambda: True,
                                          complete=self.real_complete(), request=request)
        return errors.getvalue()

    def test_an_unreviewed_head_fails_its_gate_and_the_review_is_requested_once(self):
        self.pr["reviewedHead"] = False
        self.packet["metadata"]["evidence"]["risk"]["intermediate"]["verdict"] = "pending"
        request = Mock(return_value="code-reviewer[bot]")
        said = self.advance(request)
        check = self.entry()["completionCheck"]
        self.assertEqual((check["next"], check["failed"]), ("resolve-existing-pr-gates", ["reviewed", "security"]))
        self.assertTrue(completion.owed_security(dict(self.entry(), next="resume-existing-pr")))
        request.assert_called_once_with(self.binding, 8)
        self.assertEqual(self.entry()["reviewRequested"], HEAD)
        self.assertIn(f"Existing Task #7: PR #8 head {HEAD[:12]} has no review by code-reviewer[bot]; the process requested it", said)
        # Measured again while it still fails, the same head is not asked for twice.
        self.entry().update(completionCheckedAt=0)
        self.assertEqual(self.advance(request), "")
        request.assert_called_once()

    def test_a_request_that_fails_is_said_and_the_gates_are_still_recorded(self):
        self.pr["reviewedHead"] = False
        said = self.advance(Mock(side_effect=Refused("the code review could not be requested: 422")))
        self.assertEqual(self.entry()["completionCheck"]["failed"], ["reviewed"])
        self.assertEqual(self.entry()["reviewRequested"], HEAD)
        self.assertIn("has no review by its code reviewer and the request failed: the code review could not be requested: 422", said)

    def test_the_configured_reviewer_is_asked_by_its_login_and_then_as_a_bot(self):
        binding = dict(slug="o/n", project=dict(review=dict(codeReviewer="code-reviewer")))
        replies = [Mock(returncode=1, stderr="422 not a collaborator"), Mock(returncode=0, stderr="")]
        run = Mock(side_effect=replies)
        self.assertEqual(completion.request_code_review(binding, 8, run=run), "code-reviewer")
        asked = [call.args[0] for call in run.call_args_list]
        self.assertEqual([argv[3:7] for argv in asked], [
            ["POST", "repos/o/n/pulls/8/requested_reviewers", "-f", "reviewers[]=code-reviewer"],
            ["POST", "repos/o/n/pulls/8/requested_reviewers", "-f", "reviewers[]=code-reviewer[bot]"]])
        with self.assertRaisesRegex(Refused, "could not be requested: 404 gone"):
            completion.request_code_review(binding, 8, run=Mock(return_value=Mock(returncode=1, stderr="404\ngone")))
        with self.assertRaisesRegex(Refused, "no configured code reviewer"):
            completion.request_code_review(dict(slug="o/n", project={}), 8, run=run)

    def test_an_existing_pr_nobody_can_move_is_named_with_the_reason_and_its_lead_is_not_reminded(self):
        entry = dict(pr=8, head=HEAD, next="resume-existing-pr", planGate=dict(reason="no-record"),
                     delivery=dict(missingQa=[], qaWithoutExactHead=[2], checks="PENDING"))
        state = dict(migrationInventory={"7": entry}, tasks={})
        waiting = dict(stage="await-publication-verification")
        self.assertEqual(issue_team.unowned_existing(state, 7, waiting),
                         "PR #8 is QA-approved and its completion is not measured: its QA records are for another head; "
                         "its hosted checks are still running")
        entry.update(verifyCompletion=True, completionCheck=dict(next="resolve-existing-pr-gates", head=HEAD, failed=["reviewed"]))
        self.assertEqual(issue_team.unowned_existing(state, 7, waiting),
                         f"PR #8's completion fails reviewed on {HEAD[:12]} and no role has a step for it")
        entry["completionCheck"] = dict(next="complete", head=HEAD)
        self.assertIsNone(issue_team.unowned_existing(state, 7, waiting))
        self.assertIsNone(issue_team.unowned_existing(state, 7, dict(stage="security")))
        self.assertEqual(completion.unmeasured(dict(planGate=dict(approved=False), delivery=dict(missingQa=[1]))),
                         "its plan gate is not approved; criteria lack a QA record")
        out, now = io.StringIO(), [0]
        self.addCleanup(issue_team.STUCK.clear)
        for at in (0, 400, 900):
            now[0] = at
            issue_team.no_admissible_step(7, "await-publication-verification", None, clock=lambda: now[0], out=out,
                                          why="PR #8 cannot move")
        self.assertEqual(out.getvalue(), "Task #7 has no admissible next step at await-publication-verification: PR #8 cannot move\n")


if __name__ == "__main__":
    unittest.main()
