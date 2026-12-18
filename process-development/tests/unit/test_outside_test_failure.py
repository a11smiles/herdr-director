"""A test that fails in a file the pull request does not change is run again, then waits on the debt Task that owns it."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import gate_findings as gates, owner_park, question_hold, review_repair
from test_effects import MemoryStore
from test_gate_findings import HEAD, check, state_of

FILES = ["apps/api/src/sql.ts"]


def settle(rows, **options):
    rerun, find = Mock(), Mock(return_value=options.pop("debt", [589]))
    result = gates.outside_failure(dict(slug="o/r"), 442, HEAD, measure=lambda binding, head: [dict(row) for row in rows],
                                   files=lambda binding, pr: FILES, rerun=rerun, find=find, **options)
    return result, rerun, find


class OutsideFailureTests(unittest.TestCase):
    def test_the_failed_jobs_are_run_again_twice_and_then_the_debt_task_that_names_the_test_is_found(self):
        seen = set()
        for attempt in (1, 2):
            result, rerun, find = settle([check(attempt=attempt)], reran=seen)
            self.assertEqual((result, rerun.call_args.args), (dict(next="rerun", checks=["verify"], runs=[50], outside=["verify"]), ("o/r", 50)))
            find.assert_not_called()
        self.assertEqual(settle([check(attempt=2)], reran=seen)[1].call_count, 0)
        result, rerun, find = settle([check(attempt=3)])
        self.assertEqual(result, dict(next="blocked", tests=["src/appEntry.test.tsx"], checks=["verify"], debt=[589]))
        rerun.assert_not_called()
        # once its blocker landed the check is run one more time
        self.assertEqual(settle([check(attempt=3)], extra=1)[0]["next"], "rerun")
        # a failure in a file the pull request changes, or no failure, is not settled here
        FILES.append("apps/mobile/src/appEntry.test.tsx")
        self.addCleanup(FILES.pop)
        self.assertEqual((settle([check()])[0], settle([])[0]), (None, None))

    def test_open_debt_tasks_are_matched_by_the_test_file_name(self):
        read = Mock(return_value=dict(items=[dict(number=589, type=dict(name="Task")), dict(number=588, type=dict(name="Requirement"))]))
        self.assertEqual(gates.debt_tasks(dict(slug="o/r", project=dict(labels=dict(debt="tech-debt"))), ["src/screens/SessionScreen.test.tsx"], read=read), [589])
        self.assertEqual(read.call_args.args[0][-1], 'q=repo:o/r is:issue is:open label:tech-debt "SessionScreen.test.tsx" in:title,body')

    def test_a_registered_task_waits_on_the_debt_task_instead_of_sending_its_developer(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = state_of()
            options = dict(measure=lambda binding, head: [check(attempt=3)], rerun=Mock(), files=lambda binding, pr: FILES, comments=Mock())
            result = dict(failed=["checks"], head=HEAD, evidence="e" * 64)
            changes = gates.route(dict(slug="o/r", branch="main"), state, 159, Path(tmp), result, find=Mock(return_value=[589]), **options)
            self.assertEqual(changes, dict(answerBlockers=[589], completionCheck=dict(
                next="await-task-blocker", head=HEAD, pr=587, blockers=[589], tests=["src/appEntry.test.tsx"], failed=["checks"], evidence="e" * 64)))
            state["tasks"]["159"].update(changes)
            # the blocker hold of answered Tasks now carries it: its sweep holds it and releases it when #589 closes
            self.assertEqual(question_hold.answered_tasks(state), {159})
            task = state["tasks"]["159"]
            task["stage"] = "completion"
            self.assertTrue(gates.parked(state, task))
            task["ownerDecision"] = dict(waitsOnTasks=[589])
            self.assertFalse(gates.parked(state, task))
            # with no open debt Task the developer is told the test is outside the diff, as before
            fresh = state_of()
            changes = gates.route(dict(slug="o/r", branch="main"), fresh, 159, Path(tmp), result, find=Mock(return_value=[]), **options)
            self.assertEqual(changes["stage"], "development")


class ExistingPullTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state.update(epoch=1, owner=dict(machine="m"), issueTeams={"412": "lead"},
                                migrationInventory={"412": dict(next="resume-existing-pr", pr=442, head=HEAD)},
                                stages={"412/development": ["ci"]})
        self.store.state["actions"].update(
            lead=dict(id="lead", issue=412, stage="issue-team", status="acknowledged", epoch=1),
            ci=dict(id="ci", issue=412, stage="development", status="settled", disposition="referred-to-owner", epoch=1,
                    repairPr=442, inputHead=HEAD, ciRejection="d"))
        self.channel = SimpleNamespace(store=self.store, cfg={})

    def entry(self):
        return self.store.state["migrationInventory"]["412"]

    def settle(self, outcome):
        return review_repair.outside_ci_failure(self.channel, dict(slug="o/r"), 412, 442, HEAD, settle=Mock(return_value=outcome), clock=lambda: 100)

    def test_a_referred_check_is_run_again_and_never_parks_the_pr_for_its_owner(self):
        state = self.store.state
        # the developer referred a hosted check: nothing is parked until the failure is measured as the PR's own
        self.assertFalse(owner_park.referred(state, 412, self.entry(), "development"))
        self.assertIsNone(owner_park.closed_stage(state, 412, self.entry()))
        step = self.settle(dict(next="rerun", checks=["verify"], runs=[50], outside=["verify"]))
        self.assertEqual((step["next"], step["rerun"], self.entry()["ciFailure"]), ("await-existing-pr-ci", [50], dict(head=HEAD, outside=True)))
        self.assertIn("do not dispatch development", step["reason"])
        self.assertFalse(owner_park.referred(self.store.state, 412, self.entry(), "development"))
        self.assertIsNone(self.settle(None))
        self.assertEqual(self.entry()["ciFailure"], dict(head=HEAD, outside=False))
        self.assertTrue(owner_park.referred(self.store.state, 412, self.entry(), "development"))

    def test_spent_reruns_hold_the_pr_on_the_debt_task_release_its_team_and_ask_nobody(self):
        step = self.settle(dict(next="blocked", tests=["src/screens/SessionScreen.test.tsx"], checks=["verify"], debt=[589]))
        own = self.entry()["ownerDecision"]
        self.assertEqual((step["next"], step["blockers"], own["waitsOnTasks"], own["noticed"]), ("await-blocking-task", [589], [589], True))
        self.assertEqual(self.store.state["actions"]["lead"]["disposition"], "owner-decision")
        # selection starts the debt Task first: it is read from the held PR as it is from a held Task
        self.assertEqual(question_hold.task_blockers(self.store.state), [589])
        self.assertTrue(owner_park.parked(self.entry()))
        post, ask = Mock(side_effect=AssertionError("no notice")), Mock(side_effect=AssertionError("no Alert"))
        def advance(now, state_of):
            snapshot = self.store.read()[1]
            return owner_park.park_exhausted({}, self.store, dict(slug="o/r"), snapshot, lambda: True, post=post, ask=ask,
                                             head=Mock(side_effect=AssertionError), clock=lambda: now, state_of=state_of)
        self.assertFalse(advance(200, Mock(side_effect=AssertionError("read every five minutes"))))
        self.assertTrue(advance(500, lambda number: "open"))
        self.assertEqual(self.entry()["ownerDecision"]["checkedAt"], 500)
        self.assertTrue(advance(900, lambda number: "closed"))
        self.assertEqual((self.entry().get("ownerDecision"), self.entry()["ciFailure"]), (None, dict(head=HEAD, outside=True, landed=True)))
        # with no debt Task that names the test the lead is told to report it, and nothing is held
        self.entry().pop("ciFailure")
        step = self.settle(dict(next="blocked", tests=["src/x.test.ts"], checks=["verify"], debt=[]))
        self.assertEqual((step["next"], "ownerDecision" in self.entry()), ("report-outside-test-failure", False))


if __name__ == "__main__":
    unittest.main()
