"""A comment on a draft train is its member Task's to answer like one on its own pull request: the Task is routed from
Ready, seated ahead of new work, never held behind another Task's file claim, answered by an earlier reason when the same
comment returns, and a closed train holds nobody."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import gate_findings, review_threads, seat_chain, train_answers, train_fault, train_threads
from test_effects import MemoryStore

PUBLISHED, MERGED, NEWEST = "a" * 40, "b" * 40, "c" * 40


def train_row(thread="T1", **more):
    body = "Quote the variable."
    return dict(dict(thread=thread, path="ci.sh", line=58, author="copilot-pull-request-reviewer", finding=False,
                     digest=train_answers.digest(body), train=dict(pr=967)), **more)


def finished(**task):
    """Task 361: complete and Ready on PUBLISHED; its newest development head NEWEST was made on the merge of main the process
    prepared on PUBLISHED and was never published."""
    held = dict(stage="complete", active=None, correction=None, artifact="dev", resolved=[], approvedPlan="plan", prReceipt="pr1",
                publication=dict(pr=707, head=PUBLISHED, handoff="h"), ownerTurns={},
                completionCheck=dict(next="complete", head=PUBLISHED, pr=707, status="Ready"),
                baseRefreshed=dict(head=PUBLISHED, merge=MERGED))
    held.update(task)
    return dict(tasks={"361": held}, actions=dict(dev=dict(id="dev", head=NEWEST, inputHead=MERGED, issue=361)), epoch=1,
                stages={"361/development": ["dev"]}, landedTasks={}, project="o/r",
                reviewThreads={"707": dict(head=PUBLISHED, issue=361, threads=[train_row()])})


class DescendTests(unittest.TestCase):
    def test_a_head_made_on_the_merge_prepared_on_the_published_head_stands_on_it(self):
        state = finished()
        self.assertTrue(gate_findings.descends(state, 361, state["tasks"]["361"], PUBLISHED))

    def test_a_head_made_on_something_else_does_not(self):
        state = finished()
        state["actions"]["dev"]["inputHead"] = "d" * 40
        self.assertFalse(gate_findings.descends(state, 361, state["tasks"]["361"], PUBLISHED))


class RouteTests(unittest.TestCase):
    def route(self, state):
        with tempfile.TemporaryDirectory() as tmp:
            return review_threads.route_registered(dict(slug="o/r", branch="main"), state, "361", state["tasks"]["361"],
                                                   Path(tmp) / "head.pr-evidence",
                                                   comments=lambda binding, rows: [dict(row, body="Quote the variable.") for row in rows])

    def test_a_finished_task_with_a_newer_head_is_returned_to_development_bound_to_that_head(self):
        changes = self.route(finished())
        self.assertEqual((changes["stage"], changes["gateCorrection"]["head"]), ("development", NEWEST))
        from kit.runtime import scope_amendment
        held = dict(finished()["tasks"]["361"], **changes)
        self.assertIsNone(scope_amendment.unbound_gate(finished(), held), "the gate is not closed as belonging to a replaced head")

    def test_a_newer_head_that_does_not_stand_on_the_published_one_leaves_the_task_alone(self):
        state = finished()
        state["actions"]["dev"]["inputHead"] = "d" * 40
        self.assertIsNone(self.route(state))


class ClaimTests(unittest.TestCase):
    def live(self, comments, writing=True):
        state = dict(project="o/r", epoch=1, landedTasks={}, actions={}, issueTeams={}, slotLent={}, migrationInventory={},
                     reviewThreads={"847": dict(head=PUBLISHED, threads=[train_row()])} if comments else {}, tasks={})
        state["tasks"]["361"] = dict(stage="development", active=None, iterationStart="2026-11-30", launchAdmission=dict(writeFiles=["ci.sh"]),
                                     publication=dict(pr=707, head=PUBLISHED))
        # a claim holds files only while a turn writes them: #361's correction turn is out
        if writing:
            state["actions"]["w361"] = dict(id="w361", issue=361, stage="development", epoch=1, status="sent")
        state["tasks"]["481"] = dict(stage="development", active=None, iterationStart="2026-11-30", slotWait=5,
                                     launchAdmission=dict(writeFiles=["ci.sh"]), publication=dict(pr=847, head=PUBLISHED),
                                     gateCorrection=dict(head=PUBLISHED, digest="d"))
        return state

    def test_a_task_answering_comments_on_its_own_published_pr_waits_for_no_earlier_claimant_that_is_not_writing(self):
        self.assertNotIn(481, seat_chain.claim_edges(self.live(True, writing=False)))

    def test_a_task_answering_comments_waits_for_an_earlier_claimant_that_is_writing_the_file(self):
        # was: assertNotIn(481, ...) with 361's turn out; two developers never write one file at once
        self.assertEqual(seat_chain.claim_edges(self.live(True)).get(481), {361})

    def test_the_same_task_without_comments_still_waits_for_the_earlier_claimant(self):
        self.assertEqual(seat_chain.claim_edges(self.live(False)).get(481), {361})


class ClosedTrainTests(unittest.TestCase):
    def test_a_train_that_is_closed_holds_no_correction_from_answering(self):
        read = Mock(return_value=dict(state="closed", head=dict(sha="e" * 40)))
        self.assertTrue(review_threads.on_train(dict(slug="o/r"), PUBLISHED, [train_row()], read=read))

    def test_an_open_train_that_lacks_the_corrected_head_does_not_pass(self):
        read = Mock(side_effect=lambda argv: dict(state="open", head=dict(sha="e" * 40), status="diverged"))
        self.assertFalse(review_threads.on_train(dict(slug="o/r"), PUBLISHED, [train_row()], read=read))


class MemoryTests(unittest.TestCase):
    ASKED = "Quote   the variable.\n"

    def earlier(self, answer="not an issue - the value is a fixed word", path="ci.sh"):
        return [dict(path=path, line=58, comment=self.ASKED, answer=answer, head="a" * 12)]

    def test_the_same_comment_on_the_same_file_is_the_same_whatever_its_spacing_and_case(self):
        self.assertEqual(train_answers.digest("Quote the VARIABLE."), train_answers.digest(self.ASKED))
        self.assertNotEqual(train_answers.digest("Quote the variable?"), train_answers.digest(self.ASKED))

    def test_only_a_reason_is_remembered_not_a_correction(self):
        self.assertEqual(list(train_answers.remembered(self.earlier()).values()), ["not an issue - the value is a fixed word"])
        self.assertEqual(train_answers.remembered(self.earlier(answer="corrected - quoted")), {})

    def test_a_returning_comment_is_answered_by_the_earlier_reason_and_resolved_without_a_turn(self):
        state = finished()
        resolve = Mock(return_value=["T1"])
        closed, left = train_answers.reuse(dict(slug="o/r"), state, "361", state["tasks"]["361"], None, Mock(),
                                           answered=lambda *a: self.earlier(), resolve=resolve)
        self.assertEqual((closed, left), (["T1"], []))
        self.assertEqual(resolve.call_args.args[1:3], (707, PUBLISHED))
        self.assertEqual(resolve.call_args.args[4], {1: "not an issue - the value is a fixed word"})

    def test_a_comment_on_another_file_or_never_answered_is_left_owed(self):
        state = finished()
        for rows in (self.earlier(path="other.sh"), []):
            closed, left = train_answers.reuse(dict(slug="o/r"), state, "361", state["tasks"]["361"], None, Mock(),
                                               answered=lambda *a, rows=rows: rows, resolve=Mock())
            self.assertEqual((closed, [row["thread"] for row in left]), ([], ["T1"]))

    def test_a_thread_of_a_train_carries_the_digest_of_its_comment(self):
        node = dict(thread="T1", path="ci.sh", line=58, comment=1, url="u", body=self.ASKED, author="copilot", lastAuthor="copilot",
                    lastBody="x")
        with patch.object(train_threads, "open_threads", return_value=[node]):
            found = train_threads.assign(dict(slug="o/r"), 967, [dict(pr=707)], files=lambda b, pr, read=None: {"ci.sh"})
        self.assertEqual(found[707][0]["digest"], train_answers.digest("Quote the variable."))


class MonitorTests(unittest.TestCase):
    def setUp(self):
        train_fault.SAID.clear()
        train_fault.IDLE.clear()
        train_fault.SEATED.clear()
        self.addCleanup(train_fault.SEATED.clear)
        self.addCleanup(train_fault.SAID.clear)
        self.addCleanup(train_fault.IDLE.clear)

    def test_a_member_owing_a_train_comment_that_is_queued_is_said_seated_once(self):
        state = finished(stage="development", slotWait=5)
        state["tasks"]["361"]["gateCorrection"] = dict(head=PUBLISHED, digest="d")
        out = io.StringIO()
        with patch.object(train_fault, "placed", return_value=True):
            train_fault.say(state, 1000, out=out)
            train_fault.say(state, 1100, out=out)
        self.assertEqual(out.getvalue(), "Train comment on #967 for PR #707: Task #361 is seated to answer it\n")

    def test_a_member_nobody_works_is_not_said_seated(self):
        out = io.StringIO()
        with patch.object(train_fault, "placed", return_value=False):
            train_fault.say(finished(), 1000, out=out)
        self.assertNotIn("is seated", out.getvalue())
