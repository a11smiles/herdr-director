"""GitHub is the record: a Task whose pull request GitHub reports merged, or whose issue GitHub reports closed, holds nothing, though the
journal never saw the merge. One batched read (merged_close.read_delivered, through tracker.query) is recorded on the journal rows by
the sweep (backlog_structure.record_delivered), and every hold reading then treats the Task as delivered."""
import unittest
from unittest.mock import patch

from kit.runtime import backlog_structure as bs
from kit.runtime import merged_close
from test_files_held_only_while_written import Base, MINE, task


def answer(**rows):
    """The shape tracker.query returns for merged_close's aliased read: i<N> {state}, p<N> {merged}."""
    return dict(data=dict(repository=rows))


class Read(unittest.TestCase):
    def test_a_merged_pull_request_or_a_closed_issue_is_delivered_and_an_open_unmerged_one_is_not(self):
        reply = answer(i481=dict(state="OPEN"), p481=dict(merged=True, mergeCommit=dict(oid="a" * 40)),
                       i482=dict(state="CLOSED"), i483=dict(state="OPEN"), p483=dict(merged=False, mergeCommit=None),
                       i484=dict(state="OPEN"), p484=None)
        with patch("kit.runtime.tracker.query", return_value=reply) as query:
            found = merged_close.read_delivered(dict(project="o/r"), {481: 901, 482: None, 483: 903, 484: 904})
        self.assertEqual(found, {481, 482})
        self.assertEqual(query.call_count, 1)


class Bisect(unittest.TestCase):
    """read_states re-reads a failed batch in halves only when GitHub ANSWERED with an error about the query's content; a transport
    failure or a timeout stops the sweep's read at once."""
    ROWS = {n: 900 + n for n in range(1, 9)}

    def good(self, argv):
        text = argv[3]
        return answer(**{k: dict(state="OPEN") for k in ("i%d" % n for n in self.ROWS if "i%d:" % n in text)})

    def test_a_timeout_on_the_first_batch_is_one_call_and_marks_nothing(self):
        from kit.runtime import tracker
        with patch("kit.runtime.tracker.query", side_effect=tracker.Unreadable("GitHub could not be read")) as query:
            with self.assertRaises(merged_close.Refused):
                merged_close.read_states(dict(project="o/r"), self.ROWS)
        self.assertEqual(query.call_count, 1)

    def test_a_transport_failure_on_a_half_stops_the_bisection_and_calls_nothing_further(self):
        from kit.runtime import tracker
        replies = [tracker.Answered("Could not resolve to a PullRequest with the number of 905"), tracker.Unreadable("GitHub could not be read")]
        with patch("kit.runtime.tracker.query", side_effect=replies) as query:
            with self.assertRaises(merged_close.Refused):
                merged_close.read_states(dict(project="o/r"), self.ROWS)
        self.assertEqual(query.call_count, 2)

    def test_an_error_answer_naming_one_unreadable_pull_request_is_bisected_and_the_others_are_read(self):
        from kit.runtime import tracker

        def reply(argv):
            if "p5:" in argv[3] or "pullRequest(number:905)" in argv[3]:
                raise tracker.Answered("Could not resolve to a PullRequest with the number of 905")
            return self.good(argv)
        with patch("kit.runtime.tracker.query", side_effect=reply):
            found = merged_close.read_states(dict(project="o/r"), self.ROWS)
        self.assertEqual(found, {n: "open" for n in self.ROWS if n != 5})


class Recorded(Base):
    def record(self, delivered):
        bs.record_delivered(self.store, dict(epoch=1, owner=self.state["owner"]), lambda: True, read=lambda state, rows: set(delivered) & set(rows))

    def test_a_merged_task_the_journal_never_saw_merge_is_recorded_and_frees_a_returned_task_in_one_sweep(self):
        self.tasks(**{"481": task("complete", pr=847), "482": task("development", files=["x"])})
        self.state["backlogReturns"] = {"484": dict(at=1, waitsOn=[481], blockers=[481], files=MINE)}
        self.assertEqual(self.select()["next"], "no-eligible-task")
        self.record([481])
        self.assertTrue(self.state["tasks"]["481"]["publication"]["merged"])
        self.assertEqual(self.select()["next"], "dispatch", self.why())

    def test_a_task_closed_by_a_person_on_github_with_no_pull_request_holds_nothing(self):
        self.tasks(**{"482": task("development", files=MINE)})
        self.state["backlogReturns"] = {"484": dict(at=1, waitsOn=[482], blockers=[482], files=MINE)}
        self.record([482])
        self.assertEqual(self.select()["next"], "dispatch", self.why())

    def test_a_delivered_task_with_a_turn_writing_now_still_holds_its_files(self):
        self.tasks(**{"481": task("development", pr=847)})
        self.state["actions"] = {"t1": dict(issue=481, stage="development", status="sent")}
        self.state["backlogReturns"] = {"484": dict(at=1, waitsOn=[481], files=MINE)}
        self.record([481])
        self.assertEqual(self.select()["next"], "no-eligible-task")
