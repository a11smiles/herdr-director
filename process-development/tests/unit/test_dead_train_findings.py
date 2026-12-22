"""A review comment of a draft train closed without merging, carried to a member as a general comment, is the member's finding
until its developer answers it, and nothing is resolved before that answer.

Every test runs the real publication pass (`review_threads.observe`) against the GitHub stub with the real draft-train reader,
then the paths the member's Task takes from the journal that pass wrote (`route_registered`, `close_registered`, the
completion check and the train's candidate screen). No packet is built by hand where the process builds one."""
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import review_threads, task_completion, train_candidates
from kit.runtime.plans import read_plan
from test_dead_train_comments import World, A_PATCH, change

TRAIN_ONLY = ("docs/train-only.md", 5, "This note contradicts the member's change.")


class General(World):
    def storage(self):
        return Path(self.tmp) / "evidence.pr-evidence"

    def carry(self):
        dead = self.remark(*TRAIN_ONLY)
        self.observe()
        self.die()
        self.observe()
        return dead

    def route(self):
        state = self.store.read()[1]
        return review_threads.route_registered(self.binding, state, "123", state["tasks"]["123"], self.storage())

    def answer(self, said):
        """The Task's developer answers what `route` sent it: a correcting commit whose message carries the answer line, a
        settled approved turn, and the process's closing path (review_threads.close_registered) on the new head."""
        changes = self.route()
        self.assertIsNotNone(changes, "the general comment is routed to the member's developer")
        base = self.heads[456]
        head = self.gh.commit("m1", said, files=[change("src/a.ts", A_PATCH)])
        state = self.store.read()[1]
        state["tasks"]["123"].update(changes, publication=dict(pr=456, head=head, handoff="h", pushed=head), artifact="turn", active=None)
        state["actions"]["turn"] = dict(id="turn", issue=123, stage="development", status="settled", disposition="approved",
                                        head=head, inputHead=base, gateEvidence=changes["correction"])
        state["stages"]["123/development"] = ["turn"]
        state["actions"]["conf"] = dict(id="conf", issue=123, stage="conformance", status="settled", disposition="approved", inputHead=head)
        state["stages"]["123/conformance"] = ["conf"]
        self.heads[456] = head
        closed = review_threads.close_registered(self.binding, state, 123, state["tasks"]["123"], self.storage(), lambda: None, head)
        self.store.state = state
        if closed:
            self.store.state["tasks"]["123"].update({k: v for k, v in closed.items() if k != "closedThreads"})
        return closed

    def test_a_general_comment_is_sent_to_the_member_s_developer_with_its_text_and_its_dead_thread_stays_open(self):
        dead = self.carry()
        for _ in range(3):
            self.observe()
        changes = self.route()
        self.assertIsNotNone(changes, "the general comment is routed to the member's developer")
        self.assertEqual(changes["stage"], "development")
        packet = json.loads(read_plan(self.storage(), changes["correction"]))
        row, = packet["threads"]
        self.assertEqual((row["general"], row["path"], row["line"], row["number"]), (True, "docs/train-only.md", 5, 1))
        self.assertIn("This note contradicts the member's change.", row["body"])
        self.assertNotEqual(row["thread"], dead, "the general comment has its own identity, not the dead thread's")
        old, = self.threads(self.train)
        self.assertEqual((old["isResolved"], len(old["comments"])), (False, 2), "only the 'carried to' reply is made before it is answered")
        self.assertIn("carried to", old["comments"][1]["body"])

    def test_a_ready_member_that_owes_a_general_comment_is_no_train_candidate_and_is_once_it_is_answered(self):
        self.carry()
        self.assertEqual(train_candidates.open_comments(self.binding, 456), 1)
        self.assertEqual(train_candidates.open_comments(self.binding, 789), 0)
        closed = self.answer("Thread 1: corrected - removed the note")
        self.assertEqual(len(closed["closedThreads"]), 1)
        self.observe()
        self.assertEqual(train_candidates.open_comments(self.binding, 456), 0)

    def test_the_completion_check_of_a_member_that_owes_a_general_comment_fails_the_threads_gate(self):
        self.carry()
        state = self.store.read()[1]
        head = self.heads[456]
        state["tasks"]["123"].update(stage="verify-task-completion", completionCheck=dict(next="complete", head=head))
        pull = dict(checkRollup="SUCCESS", pendingChecks=[], unresolved=[], mergeable="MERGEABLE", reviewedHead=True, base="main",
                    state="OPEN", body="Passed", head=head)
        packet = dict(pull=dict(pull), task=dict(criterionProblems=[]), metadata=dict(current=True, valid=True),
                      qaGate=dict(required=False), trunk=dict(required=False), exemptions=dict(required=False), provenance=dict(exit=0))
        found = []
        with patch.object(task_completion, "signed_qa_report", return_value=({}, b"", dict(report="Passed", criteria=[dict(criterion="Met")]))), \
                patch.object(task_completion, "handoff_unchanged", return_value=True), \
                patch.object(task_completion, "qa_ledger_stale", return_value=False), \
                patch.object(task_completion, "prior_security_findings", return_value=[]), \
                patch.object(task_completion, "exempt_recorded", side_effect=lambda value, *a: value), \
                patch.object(task_completion, "hosted_checks_failed", return_value=False), \
                patch.object(task_completion, "pull_facts", return_value=1):
            metadata = Mock(return_value=dict(current=True, valid=True, evidence=dict(risk=dict(intermediate=dict(verdict="not required")))))
            result = task_completion.complete_task(
                self.binding, state, 123, self.storage(), self.storage(), Mock(), inspect=Mock(return_value=pull),
                evidence=Mock(return_value=dict(criteria=[dict(text="Met")], criterionProblems=[], qaRecords={})), ledger=Mock(),
                measure=Mock(return_value=packet), metadata=metadata, refresh=Mock(), checkout=__import__("contextlib").nullcontext,
                write=Mock(), current_status=Mock(return_value="Ready"))
        self.assertEqual((result["next"], result["failed"]), ("resolve-task-gates", ["threads"]))
        held = json.loads(read_plan(self.storage(), result["evidence"]))["pull"]["unresolved"]
        self.assertIn("This note contradicts the member's change.", json.dumps(held))

    def test_the_developer_s_answer_closes_the_general_comment_and_only_then_is_the_dead_thread_resolved(self):
        dead = self.carry()
        row, = self.owed(456)
        closed = self.answer("Thread 1: corrected - removed the note")
        self.assertEqual(closed["closedThreads"], [row["thread"]])
        self.assertFalse(self.threads(self.train)[0]["isResolved"], "resolving the commit is not the dead thread's closing")
        self.observe()
        self.assertEqual(self.owed(456), [], "an answered general comment leaves the record by itself")
        old, = self.threads(self.train)
        self.assertEqual((old["isResolved"], old["id"]), (True, dead))
        self.observe()
        self.assertIsNone(self.route())
        self.assertEqual(len(self.general(456)), 1, "the answer is the correction: nothing more is posted for it")


class Killed(BaseException):
    """The broker dies here: not an error the carrier may catch."""


def dies_before(step):
    from kit.runtime import dead_train
    original = dead_train.Carrier.write

    def write(self, dead, **fields):
        if step in fields:
            raise Killed()
        return original(self, dead, **fields)
    return patch.object(dead_train.Carrier, "write", write)


class Exactly(World):
    def restart(self):
        self.read_at = {}
        from kit.runtime import train_threads
        self.drafts = train_threads.DraftThreads(clock=lambda: self.now, out=self.out)

    def test_a_general_comment_posted_before_the_kill_is_found_by_its_marker_and_never_posted_a_second_time_on_any_path(self):
        from test_dead_train_comments import REFUSED, SHIFTED_HUNK
        self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        self.gh.fault(r"POST repos/o/r/pulls/456/comments", status=422, body=REFUSED, times=2)
        with dies_before("posted"), self.assertRaises(Killed):
            self.observe()
        self.assertEqual(len(self.general(456)), 1, "line, then file, were refused: the general comment was posted before the kill")
        self.restart()
        self.observe()
        self.observe()
        self.assertEqual((len(self.general(456)), self.carried(456)), (1, []))
        self.assertEqual([row["general"] for row in self.owed(456)], [True])


class Quiet(World):
    def reads(self, suffix):
        return [row for row in self.gh.log() if row["method"] == "GET" and row["path"].endswith(suffix)]

    def test_a_pass_reads_the_files_of_another_member_once_however_many_comments_it_carries(self):
        self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk="@@ -10,3 +13,4 @@\n const a = 1;\n+const token = read();")
        self.remark("src/a.ts", 15, "[R2] Name the token.", hunk="@@ -10,3 +13,5 @@\n const a = 1;\n+const token = read();\n const b = 2;")
        self.gh.mutate(lambda m: m["commits"].__setitem__(self.heads[789], dict(m["commits"][self.heads[789]],
                       files=[change("src/b.ts", "@@ -1,1 +1,2 @@\n x\n+y"), change("src/a.ts", "@@ -1,1 +1,2 @@\n x\n+y")])))
        self.observe()
        self.die()
        self.gh.clear_log()
        self.observe()
        self.assertEqual(len(self.carried(456)), 2)
        self.assertEqual(len(self.reads("pulls/789/files?per_page=100")), 1)

    def test_a_carried_thread_that_was_resolved_already_is_not_owed_during_the_wait_after_a_failed_reply(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk="@@ -10,3 +13,4 @@\n const a = 1;\n+const token = read();")
        self.observe()
        self.die()
        self.gh.thread(456, path="src/a.ts", line=11, author="bot", resolved=True,
                       body="Carried from train #%d, by x: [R1] Handle the empty token.\n\n<!-- carried-from:%s -->" % (self.train, dead))
        self.gh.fault(r"MUTATION addPullRequestReviewThreadReply", status=502, times=3)
        for step in (1000, 130, 130):
            self.observe(step=step)
            self.assertEqual(self.owed(456), [])
        before = len(self.gh.attempted_writes())
        self.observe(step=130)
        self.assertEqual(len(self.gh.attempted_writes()), before, "the fourth pass is inside the wait: nothing is tried")
        self.assertEqual(self.owed(456), [], "inside the wait the finding is still not owed: its thread is resolved")
