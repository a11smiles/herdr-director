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


class GeneralBase(World):
    """The helpers the general-comment tests share; it holds no test, so the classes that build on it run only their own."""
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


class General(GeneralBase):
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


class DevelopingBase(World):
    """Task 123 is in development on a correction packet that names the train's thread, as the process built it."""
    HUNK = "@@ -10,3 +13,4 @@\n const a = 1;\n+const token = read();"

    def storage(self):
        return Path(self.tmp) / "evidence.pr-evidence"

    def observe(self, step=1000, **more):
        return super().observe(step, storage=self.storage(), **more)

    def packet_for(self, dead):
        from kit.runtime.authority import canonical
        from kit.runtime.plans import save_bytes
        row = dict(thread=dead, path="src/a.ts", line=14, author="copilot-pull-request-reviewer", body="[R1] Handle the empty token.",
                   number=1, train=dict(pr=self.train))
        packet = dict(gate="threads", issue=123, pr=456, head=self.heads[456], checks=[], threads=[row], numbered=True,
                      instruction="Answer every comment.")
        return save_bytes(self.storage(), canonical(packet))

    def develop(self, digest, active=False):
        state = self.store.state
        state["tasks"]["123"].update(stage="development", correction=digest, gateFindings=[digest],
                                     gateCorrection=dict(head=self.heads[456], digest=digest), active="turn" if active else None)
        state["actions"]["turn"] = dict(id="turn", issue=123, stage="development", status="running" if active else "settled",
                                        gateEvidence=digest, inputHead=self.heads[456], head=self.heads[456])
        state["stages"]["123/development"] = ["turn"]

    def finish(self, said):
        """The developer settles its turn on a correcting commit whose message holds the answer line; conformance approves it."""
        base = self.heads[456]
        head = self.gh.commit("m1", said, files=[change("src/a.ts", A_PATCH)])
        state = self.store.state
        state["actions"]["turn"].update(status="settled", disposition="approved", head=head, inputHead=base)
        state["actions"]["conf"] = dict(id="conf", issue=123, stage="conformance", status="settled", disposition="approved", inputHead=head)
        state["stages"]["123/conformance"] = ["conf"]
        state["tasks"]["123"].update(stage="complete", active=None, correction=None, gateCorrection=None, artifact="turn",
                                     publication=dict(pr=456, head=head, handoff="h", pushed=head))
        state["tasks"]["123"]["gateFindings"] = state["tasks"]["123"].get("gateFindings", [])
        self.heads[456] = head
        return head

    def route(self):
        state = self.store.read()[1]
        return review_threads.route_registered(self.binding, state, "123", state["tasks"]["123"], self.storage())

    def close(self, head):
        state = self.store.read()[1]
        return review_threads.close_registered(self.binding, state, 123, state["tasks"]["123"], self.storage(), lambda: None, head)


class Developing(DevelopingBase):
    def test_a_finding_the_developer_already_answered_on_the_dead_thread_is_not_carried_as_owed_and_is_resolved_with_that_answer(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=self.HUNK)
        self.observe()
        self.develop(self.packet_for(dead))
        self.finish("Thread 1: corrected - guarded the token")
        self.die()
        self.observe()
        self.observe()
        self.assertEqual((self.carried(456), self.general(456)), ([], []))
        old, = self.threads(self.train)
        self.assertTrue(old["isResolved"])
        self.assertIn("guarded the token", old["comments"][1]["body"])
        self.assertEqual(self.owed(456), [])
        self.assertIsNone(self.route(), "the finding is not sent to a developer a second time")

    def test_a_developer_out_on_the_old_packet_settles_the_carried_comment_with_its_answer_and_the_finding_is_one_round(self):
        from kit.runtime import comment_rounds
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=self.HUNK)
        digest = self.packet_for(dead)
        self.observe()
        self.develop(digest, active=True)
        self.die()
        self.observe()
        thread, = self.carried(456)
        state = self.store.read()[1]
        self.assertEqual(state["deadTrainCarry"][dead]["posted"]["thread"], thread["id"], "the journal maps the dead thread to the carried one")
        self.assertEqual(state["tasks"]["123"]["correction"], digest, "a developer that is out is not handed another packet")
        head = self.finish("Thread 1: corrected - guarded the token")
        self.observe()
        self.assertIsNone(self.route(), "the carried comment is the finding the developer just answered: no second turn")
        closed = self.close(head)
        self.assertEqual(closed["closedThreads"], [thread["id"]])
        self.assertTrue([t for t in self.threads(456) if t["id"] == thread["id"]][0]["isResolved"])
        state = self.store.read()[1]
        self.assertEqual(comment_rounds.rounds(state, 123, state["tasks"]["123"], self.storage()), 1)

    def test_the_replies_on_the_dead_thread_are_part_of_the_carried_comment_in_order(self):
        self.gh.thread(self.train, path="src/a.ts", line=14, author="copilot-pull-request-reviewer", body="[R1] Handle the empty token.",
                       hunk=self.HUNK, replies=[("dev", "This cannot be empty here."), ("copilot-pull-request-reviewer", "It can after a retry.")])
        self.observe()
        self.die()
        self.observe()
        text = self.carried(456)[0]["comments"][0]["body"]
        self.assertLess(text.index("[R1] Handle the empty token."), text.index("dev: This cannot be empty here."))
        self.assertLess(text.index("dev: This cannot be empty here."), text.index("copilot-pull-request-reviewer: It can after a retry."))

    def test_a_task_in_development_on_a_packet_that_names_a_dead_thread_gets_it_carried_and_repointed_though_the_record_is_empty(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=self.HUNK)
        digest = self.packet_for(dead)
        self.develop(digest)
        self.assertEqual(self.owed(456), [])
        self.die()
        self.observe()
        thread, = self.carried(456)
        task = self.store.read()[1]["tasks"]["123"]
        self.assertNotEqual(task["correction"], digest)
        moved = json.loads(read_plan(self.storage(), task["correction"]))
        self.assertEqual([(row["thread"], row["number"], row.get("train")) for row in moved["threads"]], [(thread["id"], 1, None)])
        self.assertTrue(self.threads(self.train)[0]["isResolved"])
        self.gh.clear_log()
        self.observe()
        self.assertEqual(self.gh.writes(), [])

    def test_a_task_in_development_on_a_packet_that_names_a_thread_of_a_merged_train_is_never_written_to_and_the_train_is_read_once(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=self.HUNK)
        self.develop(self.packet_for(dead))
        self.die(merged=True)
        self.gh.clear_log()
        for _ in range(3):
            self.observe()
        self.assertEqual(self.gh.writes(), [])
        self.assertEqual(len([r for r in self.gh.log() if r["method"] == "GET" and r["path"].endswith("pulls/%d" % self.train)]), 1)


class Repointed(DevelopingBase):
    """A Task in development on a packet that names a dead thread of a train-only file: the packet is repointed to the carried
    general comment, and the developer's numbered answer to it settles it."""
    def packet_for(self, dead):
        row = dict(thread=dead, path=TRAIN_ONLY[0], line=TRAIN_ONLY[1], author="copilot-pull-request-reviewer", body=TRAIN_ONLY[2],
                   number=1, train=dict(pr=self.train))
        packet = dict(gate="threads", issue=123, pr=456, head=self.heads[456], checks=[], threads=[row], numbered=True,
                      instruction="Answer every comment.")
        from kit.runtime.authority import canonical
        from kit.runtime.plans import save_bytes
        return save_bytes(self.storage(), canonical(packet))

    def repointed(self):
        dead = self.remark(*TRAIN_ONLY)
        self.observe()
        self.develop(self.packet_for(dead))
        self.die()
        self.observe()
        task = self.store.read()[1]["tasks"]["123"]
        self.store.state["actions"]["turn"].update(gateEvidence=task["correction"])
        return dead, task

    def rounds_of_task(self):
        from kit.runtime import comment_rounds
        state = self.store.read()[1]
        return comment_rounds.rounds(state, 123, state["tasks"]["123"], self.storage())

    def test_a_repointed_general_row_keeps_its_comment_and_its_answer_settles_it_in_one_round_and_resolves_the_dead_thread(self):
        dead, task = self.repointed()
        row, = json.loads(read_plan(self.storage(), task["correction"]))["threads"]
        self.assertEqual((row["general"], row["thread"].startswith("general-"), row["thread"] != dead), (True, True, True))
        self.assertIn(TRAIN_ONLY[2], row["body"])
        head = self.finish("Thread 1: corrected - removed the note")
        self.observe()
        closed = self.close(head)
        self.assertEqual(closed["closedThreads"], [row["thread"]])
        self.assertEqual(closed["generalSettled"], [row["thread"]])
        self.store.state["tasks"]["123"].update({k: v for k, v in closed.items() if k != "closedThreads"})
        self.observe()
        self.observe()
        self.assertTrue(self.threads(self.train)[0]["isResolved"])
        self.assertIsNone(self.route(), "the finding is not sent to a developer a second time")
        self.assertEqual(self.rounds_of_task(), 1)


class Unreadable(World):
    """One packet of a Task names a thread GitHub no longer serves: the answers of its other packets are still closed."""
    def test_a_packet_whose_thread_cannot_be_read_does_not_hold_back_the_answer_of_a_later_packet(self):
        from kit.runtime.authority import canonical
        from kit.runtime.plans import save_bytes
        storage = Path(self.tmp) / "evidence.pr-evidence"
        real = self.gh.thread(456, path="src/a.ts", line=11, author="copilot-pull-request-reviewer", body="Name the token.")
        base = self.heads[456]
        head = self.gh.commit("m1", "Thread 1: corrected - named", files=[change("src/a.ts", A_PATCH)])
        state = self.store.read()[1]
        stages = []
        for index, thread in enumerate(("PRRT_gone", real)):
            row = dict(thread=thread, path="src/a.ts", line=11, author="copilot-pull-request-reviewer", body="x", number=1)
            digest = save_bytes(storage, canonical(dict(gate="threads", issue=123, pr=456, head=base, checks=[], threads=[row], numbered=True)))
            state["actions"]["turn%d" % index] = dict(id="turn%d" % index, issue=123, stage="development", status="settled",
                                                      disposition="approved", head=head, inputHead=base, gateEvidence=digest)
            stages.append("turn%d" % index)
        state["stages"]["123/development"] = stages
        closed = review_threads.close_registered(self.binding, state, 123, state["tasks"]["123"], storage, lambda: None, head)
        self.assertEqual(closed["closedThreads"], [real])
        self.assertTrue([t for t in self.threads(456) if t["id"] == real][0]["isResolved"])
        self.assertEqual(len(closed["threadsResolved"]), 1, "the unreadable packet stays owed and is tried again")


class Reasoned(GeneralBase):
    def answered(self, said, confirmed=True):
        """The Task's developer answered with `said` on a head the pull request holds; returns (state, head)."""
        changes = self.route()
        base = self.heads[456]
        head = self.gh.commit("m1", said, files=[change("src/a.ts", A_PATCH)])
        state = self.store.read()[1]
        state["tasks"]["123"].update(changes, publication=dict(pr=456, head=head, handoff="h", pushed=head), artifact="turn", active=None)
        state["actions"]["turn"] = dict(id="turn", issue=123, stage="development", status="settled", disposition="approved",
                                        head=head, inputHead=base, gateEvidence=changes["correction"])
        state["stages"]["123/development"] = ["turn"]
        if confirmed:
            state["actions"]["conf"] = dict(id="conf", issue=123, stage="conformance", status="settled", disposition="approved", inputHead=head)
            state["stages"]["123/conformance"] = ["conf"]
        self.heads[456] = head
        return state, head

    def test_a_reason_answering_a_general_comment_is_posted_once_though_the_record_of_the_closing_is_lost_each_time(self):
        self.carry()
        state, head = self.answered("Thread 1: not an issue - generated file")
        for _ in range(3):
            # the journal write of the closing is lost each time, so the same state is closed again
            closed = review_threads.close_registered(self.binding, state, 123, state["tasks"]["123"], self.storage(), lambda: None, head)
            self.assertEqual(len(closed["closedThreads"]), 1)
        self.assertEqual(len([b for b in self.general(456) if "generated file" in b and "developer's answer" in b]), 1)


class Answered(DevelopingBase):
    """A dead thread counts as answered only where the installed closing would have closed the real thread."""
    def test_an_answer_on_a_head_that_is_not_on_the_pull_request_is_carried_as_owed_with_that_answer_in_its_text(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=self.HUNK)
        self.observe()
        self.develop(self.packet_for(dead))
        base = self.heads[456]
        self.gh.branch("scratch", sha=base)
        head = self.gh.commit("scratch", "Thread 1: corrected - guarded the token", files=[change("src/a.ts", A_PATCH)])
        self.store.state["actions"]["turn"].update(status="settled", disposition="approved", head=head, inputHead=base)
        self.store.state["tasks"]["123"].update(stage="conformance", active=None)
        self.die()
        self.observe()
        self.observe()
        thread, = self.carried(456)
        self.assertIn("guarded the token", thread["comments"][0]["body"])
        self.assertEqual([row["thread"] for row in self.owed(456)], [thread["id"]])

    def test_a_reason_on_a_head_conformance_has_not_approved_is_carried_as_owed(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=self.HUNK)
        self.observe()
        self.develop(self.packet_for(dead))
        head = self.finish("Thread 1: not an issue - the token is checked upstream")
        self.store.state["stages"]["123/conformance"] = []
        self.die()
        self.observe()
        self.observe()
        thread, = self.carried(456)
        self.assertIn("checked upstream", thread["comments"][0]["body"])
        self.assertEqual([row["thread"] for row in self.owed(456)], [thread["id"]])

    def reviewed(self, at):
        dead = self.gh.thread(self.train, path="src/a.ts", line=14, author="copilot-pull-request-reviewer", body="[R1] Handle the empty token.",
                              hunk=self.HUNK, replies=[("copilot-pull-request-reviewer", "[R1] Still unguarded: the retry path is empty.", at)])
        self.observe()
        self.develop(self.packet_for(dead))
        self.finish("Thread 1: corrected - guarded the token")
        self.store.state["actions"]["turn"]["settledAt"] = 1_800_000_000
        self.die()
        self.observe()
        self.observe()

    def test_a_reviewer_reply_newer_than_the_answer_makes_the_comment_owed_again_with_the_answer_and_the_reply_in_its_text(self):
        self.reviewed("2027-01-20T00:00:00Z")
        thread, = self.carried(456)
        text = thread["comments"][0]["body"]
        self.assertIn("Still unguarded", text)
        self.assertIn("guarded the token", text)
        self.assertEqual([row["thread"] for row in self.owed(456)], [thread["id"]])

    def test_a_reviewer_reply_older_than_the_answer_leaves_the_comment_answered(self):
        self.reviewed("2026-12-01T00:00:00Z")
        self.assertEqual((self.carried(456), self.owed(456)), ([], []))
        self.assertTrue(self.threads(self.train)[0]["isResolved"])


class Adopted(GeneralBase):
    """Member 456 is an adopted existing pull request: a migration entry, no registered Task."""
    def setUp(self):
        super().setUp()
        state = self.store.state
        state["tasks"].pop("123")
        state["actions"].pop("dev123")
        state.setdefault("migrationInventory", {})["123"] = dict(next="resume-existing-pr", pr=456, head=self.heads[456])
        self.witness = Path(self.tmp) / "evidence"

    def rider(self):
        from kit.runtime import review_repair
        state = self.store.read()[1]
        return review_repair.thread_rider(dict(witness=str(self.witness)), self.binding, state, 123, state["migrationInventory"]["123"],
                                          inspect=lambda binding, pr, head: dict(unresolved=[]))

    def test_a_general_comment_carried_to_an_adopted_pull_request_is_sent_to_its_developer_and_its_answer_closes_it(self):
        from kit.runtime import migration_completion
        from kit.runtime.plans import read_plan
        dead = self.carry()
        self.assertEqual(len(self.owed(456)), 1)
        digest, numbered, _ = self.rider()
        row, = numbered
        self.assertEqual((row["general"], row["thread"] != dead), (True, True))
        self.assertIn(TRAIN_ONLY[2], row["body"])
        base = self.heads[456]
        head = self.gh.commit("m1", "Thread 1: corrected - removed the note", files=[change("src/a.ts", A_PATCH)])
        self.heads[456] = head
        state = self.store.state
        state["actions"]["fix"] = dict(id="fix", issue=123, stage="development", status="settled", disposition="approved", head=head,
                                       inputHead=base, threadRejection=digest, repairPr=456, repairPublication="published")
        state["stages"]["123/development"] = ["fix"]
        state["actions"]["qa"] = dict(id="qa", issue=123, stage="qa", status="settled", disposition="approved", existingPr=456, inputHead=head)
        state["stages"]["123/qa"] = ["qa"]
        state["migrationInventory"]["123"]["head"] = head
        self.assertTrue(migration_completion.close_answered(dict(witness=str(self.witness)), self.store, self.binding, self.store.read()[1],
                                                            lambda: True, "123", state["migrationInventory"]["123"]))
        self.observe()
        self.observe()
        self.assertEqual(self.owed(456), [])
        self.assertTrue(self.threads(self.train)[0]["isResolved"])
        self.assertIsNone(self.rider())
        self.assertEqual(len(self.general(456)), 1, "nothing more is posted for it")


class Reads(DevelopingBase):
    """A packet that names a resolved thread of a draft train costs one read of the train per ten minutes, not one per pass."""
    def train_reads(self):
        return len([r for r in self.gh.log() if r["method"] == "GET" and r["path"].endswith("pulls/%d" % self.train)])

    def resolved_on_train(self):
        dead = self.gh.thread(self.train, path="src/a.ts", line=14, author="copilot-pull-request-reviewer", body="[R1] x", hunk=self.HUNK,
                              resolved=True)
        self.develop(self.packet_for(dead))
        self.gh.clear_log()
        return dead

    def test_a_packet_naming_a_resolved_thread_of_an_open_train_reads_the_train_once_in_ten_minutes_over_ten_passes(self):
        self.resolved_on_train()
        for _ in range(10):
            self.observe(step=121)
        self.assertEqual(self.train_reads(), 2, "passes at 121 s: the first, then the first one ten minutes later")

    def test_a_packet_naming_a_resolved_thread_of_a_closed_train_reads_the_train_and_the_thread_once_over_ten_passes(self):
        from kit.runtime import dead_train
        self.resolved_on_train()
        self.die()
        with patch.object(dead_train, "original_of", wraps=dead_train.original_of) as thread:
            for _ in range(10):
                self.observe(step=121)
        self.assertEqual((self.train_reads(), thread.call_count), (1, 1))
        self.assertEqual((self.carried(456), self.general(456), self.gh.writes()), ([], [], []))

    def test_a_new_packet_of_the_task_is_read_again_at_once(self):
        dead = self.resolved_on_train()
        self.observe(step=121)
        self.observe(step=121)
        self.assertEqual(self.train_reads(), 1)
        self.develop(self.other_packet(dead))
        self.observe(step=121)
        self.assertEqual(self.train_reads(), 2)

    def other_packet(self, dead):
        from kit.runtime.authority import canonical
        from kit.runtime.plans import save_bytes
        row = dict(thread=dead, path="src/a.ts", line=14, author="copilot-pull-request-reviewer", body="[R1] x", number=1, train=dict(pr=self.train))
        return save_bytes(self.storage(), canonical(dict(gate="threads", issue=123, pr=456, head=self.heads[456], checks=[], threads=[row],
                                                         numbered=True, instruction="Answer every comment, again.")))


class Screen(GeneralBase):
    def test_the_train_screen_counts_a_carried_general_comment_after_more_than_a_hundred_later_comments_on_the_pull_request(self):
        self.carry()
        self.assertEqual(train_candidates.open_comments(self.binding, 456), 1)

        def add(m):
            rows = m["comments"].setdefault("456", [])
            for index in range(101):
                rows.append(dict(rows[0], id=900000 + index, body="a later note %d" % index))
        self.gh.mutate(add)
        self.assertEqual(train_candidates.open_comments(self.binding, 456), 1)


class Ruled(World):
    """The Governor's closing paths reach a general carried comment as they reach a thread."""
    carry = GeneralBase.carry

    def test_a_governor_reason_is_posted_once_on_the_pull_request_for_a_general_comment_and_the_round_records_it_answered(self):
        from kit.runtime import comment_rounds, stop_rulings
        self.carry()
        row, = self.owed(456)
        self.assertTrue(stop_rulings.close_comment(self.binding, 456, self.heads[456], row["thread"], "ruled", body="Ruled: not an issue."))
        self.assertTrue(stop_rulings.close_comment(self.binding, 456, self.heads[456], row["thread"], "ruled", body="Ruled: not an issue."))
        self.assertEqual([b for b in self.general(456) if b.startswith("Ruled")], ["Ruled: not an issue."])
        task = {}
        comment_rounds.record(task, dict(digest="d", head=self.heads[456]), dict(route="implement", choice=comment_rounds.ANSWER, closure="x"),
                              3, 1, closed=[row["thread"]])
        self.assertEqual(task["generalSettled"], [row["thread"]])
