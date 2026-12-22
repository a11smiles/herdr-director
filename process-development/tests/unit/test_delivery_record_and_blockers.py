"""GitHub is the record. (1) A closed issue whose pull request is still open is recorded as closed on GitHub, never as a merged pull
request, and the record clears when the issue is open again. (2) A returned Task stops waiting for a blocker the readiness test no longer
finds. (3) The sweep records what GitHub says through one batched read; a failed read marks nothing and a partial error for one pull
request does not fail the batch. (4) A returned row from before `blockers` was recorded is passed over by the readiness test, before a
seat is taken."""
import unittest
from unittest.mock import patch

from kit.runtime import backlog_structure as bs
from kit.runtime import merged_close, scope_intake
from kit.runtime.tracker import Unreadable
from test_files_held_only_while_written import Base, MINE, task
from test_github_delivery_frees_returned_tasks import answer

BLOCKER_GAP = dict(issue=484, reason="Condition 5 failed: blockers not merged or in the change the branch starts from: #481.")


def graph(argv):
    return dict(data=dict(repository=dict(issues=dict(pageInfo=dict(hasNextPage=False, endCursor=None), nodes=[]))))


class Recorded(Base):
    def record(self, reply):
        with patch("kit.runtime.tracker.query", return_value=reply):
            return bs.record_delivered(self.store, dict(epoch=1, owner=self.state["owner"]), lambda: True)

    def test_a_closed_issue_with_an_open_unmerged_pull_request_is_recorded_as_closed_never_as_merged_and_clears_on_reopen(self):
        self.tasks(**{"481": task("development", pr=847)})
        self.record(answer(i481=dict(state="CLOSED"), p481=dict(merged=False)))
        row = self.state["tasks"]["481"]
        self.assertFalse(row["publication"]["merged"])
        self.assertTrue(row["closedOnGithub"])
        self.record(answer(i481=dict(state="OPEN"), p481=dict(merged=False)))
        self.assertNotIn("closedOnGithub", self.state["tasks"]["481"])
        self.assertFalse(self.state["tasks"]["481"]["publication"]["merged"])

    def test_a_merged_pull_request_is_recorded_merged_and_a_reopened_issue_without_a_pull_request_clears(self):
        self.tasks(**{"481": task("complete", pr=847), "482": task("development")})
        self.record(answer(i481=dict(state="OPEN"), p481=dict(merged=True), i482=dict(state="CLOSED")))
        self.assertTrue(self.state["tasks"]["481"]["publication"]["merged"])
        self.assertTrue(self.state["tasks"]["482"]["closedOnGithub"])
        self.record(answer(i481=dict(state="OPEN"), p481=dict(merged=True), i482=dict(state="OPEN")))
        self.assertTrue(self.state["tasks"]["481"]["publication"]["merged"])
        self.assertNotIn("closedOnGithub", self.state["tasks"]["482"])


class OnePullRequestFailing(unittest.TestCase):
    def test_a_partial_error_for_one_pull_request_does_not_fail_the_batch(self):
        def query(argv):
            text = " ".join(argv)
            if "pullRequest(number:902)" in text and "pullRequest(number:901)" in text:
                raise Unreadable("GitHub Project inventory unavailable")
            if "pullRequest(number:902)" in text:
                raise Unreadable("GitHub Project inventory unavailable")
            return answer(**{"i481": dict(state="OPEN"), "p481": dict(merged=True), "i482": dict(state="OPEN"),
                             "i483": dict(state="CLOSED")})
        with patch("kit.runtime.tracker.query", side_effect=query):
            found = merged_close.read_delivered(dict(project="o/r"), {481: 901, 482: 902, 483: None})
        self.assertEqual(found, {481, 483})


class SweepRecords(Base):
    def sweep_with(self, delivered, ready):
        done = bs.Structure(dict(machine="m", worktree="w"), self.store, lambda: True, read=graph, ready=ready,
                            link=lambda a, b: None, unlink=lambda a, b: None, delivered=delivered)
        self.state["project"] = "o/r"
        with patch("kit.runtime.config.project_binding", lambda root: dict(slug="o/r", root=self.root, project={})):
            done.sweep()
        self.state["project"] = "r"  # the checkout the selection below reads is `r`

    def test_a_merged_pull_request_flips_the_row_and_frees_the_returned_task_in_the_same_sweep(self):
        self.tasks(**{"481": task("complete", pr=847)})
        self.state["backlogReturns"] = {"484": dict(at=1, waitsOn=[481], blockers=[481], files=MINE, held=[])}
        self.sweep_with(lambda state, rows: {481}, lambda *a, **k: dict(gaps=[]))
        self.assertTrue(self.state["tasks"]["481"]["publication"]["merged"])
        self.assertNotIn("484", self.state["backlogReturns"])

    def test_a_failed_read_marks_nothing_and_the_rest_of_the_sweep_runs(self):
        def refuse(state, rows):
            raise Unreadable("GitHub could not be read")
        self.tasks(**{"481": task("complete", pr=847), "100": task("plan")})
        self.state["backlogReturns"] = {"484": dict(at=1, waitsOn=[481], blockers=[481], files=MINE, held=[])}
        ready = lambda root, number, ancestors=False: dict(gaps=[BLOCKER_GAP])
        self.sweep_with(refuse, ready)
        self.assertFalse(self.state["tasks"]["481"]["publication"]["merged"])
        self.assertIn("484", self.state["backlogReturns"])
        self.assertNotIn("100", self.state["tasks"], "the sweep went on and took back the Task the readiness test refuses")


class BlockerRemovedOnGithub(Base):
    def sweep_with(self, gaps):
        done = bs.Structure(dict(machine="m", worktree="w"), self.store, lambda: True, read=graph,
                            ready=lambda root, number, ancestors=False: dict(gaps=gaps), link=lambda a, b: None, unlink=lambda a, b: None,
                            delivered=lambda state, rows: set())
        self.state["project"] = "o/r"
        with patch("kit.runtime.config.project_binding", lambda root: dict(slug="o/r", root=self.root, project={})):
            done.sweep()
        self.state["project"] = "r"  # the checkout the selection below reads is `r`

    def returned(self):
        self.tasks(**{"481": task("qa", pr=847)})
        self.state["backlogReturns"] = {"484": dict(at=1, waitsOn=[481], blockers=[481], files=MINE, held=[])}

    def test_a_returned_task_stops_waiting_for_a_blocker_the_readiness_test_no_longer_finds_while_the_blocker_stays_open(self):
        self.returned()
        self.sweep_with([])
        self.assertNotIn("484", self.state["backlogReturns"])
        self.assertEqual(self.select()["next"], "dispatch", self.why())

    def test_a_returned_task_keeps_waiting_while_the_readiness_test_still_finds_the_blocker(self):
        self.returned()
        self.sweep_with([BLOCKER_GAP])
        self.assertIn("484", self.state["backlogReturns"])
        self.assertEqual(self.select()["next"], "no-eligible-task")

    def test_a_blocker_that_no_longer_exists_does_not_release_a_task_still_writing_the_file(self):
        self.returned()
        self.state["actions"] = {"t1": dict(issue=481, stage="development", status="sent")}
        self.sweep_with([])
        self.assertEqual(self.select()["next"], "no-eligible-task")


class LegacyRow(Base):
    def test_a_row_without_blockers_with_an_open_github_blocker_is_passed_over_by_the_readiness_test_and_nothing_is_launched(self):
        self.tasks(**{"481": task("qa", pr=847)})
        self.state["backlogReturns"] = {"484": dict(at=1, waitsOn=[481])}
        asked = []
        board = dict(iteration="week", issues=[dict(issue=484, parent=9, status="Planned")])
        def ready(root, number, *more, **keywords):
            asked.append(number)
            return False
        options = dict(observe=lambda binding, row: (dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0), body=""),
                                                      ["One result"]),
                       ready=ready, ancestor=lambda root, issue: "", coverage=None)
        with patch.object(scope_intake, "unready_words", lambda root, issue: "Condition 5 failed: blocked by #481", create=True), \
                patch("kit.runtime.tracker.unready_words", lambda root, issue: "Condition 5 failed: blocked by #481"):
            result = scope_intake.register_selected(dict(machine="m", witness=self.root + "/head"), self.store, self.binding, board,
                                                    frozenset(), 1, lambda: True, **options)
        self.assertNotEqual(result["next"], "dispatch")
        self.assertEqual(asked, [484])
        self.assertIn("Condition 5", self.why())
        self.assertNotIn("484", self.state["tasks"])


if __name__ == "__main__":
    unittest.main()
