"""Review comments nobody resolved on a resumed existing PR are answered by its developer, then resolved by the process."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import dispatch, issue_team, migration_completion, owner_park, review_repair, reviewer_launch, security_threads
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan
from test_director_channel_methods import make_channel
from test_effects import MemoryStore

HEAD, NEXT = "a" * 40, "c" * 40
THREADS = [dict(thread="T1", path="package.json", line=22, author="reviewer", body="the script file is missing"),
           dict(thread="T2", path="tools/run.mjs", line=3, author="reviewer", body="unused import")]


def existing(head=HEAD, failed=("threads",)):
    return dict(next="resume-existing-pr", pr=442, head=head,
                completionCheck=dict(next="resolve-existing-pr-gates", pr=442, head=head, failed=list(failed)))


def answer(head=NEXT, **more):
    return dict(id="answer", issue=412, stage="development", status="settled", disposition="approved", epoch=2, cause="thread-correction/" + HEAD,
                threadRejection="digest", repairPr=442, inputHead=HEAD, head=head, repairPublication="published", **more)


class OwedTests(unittest.TestCase):
    def setUp(self):
        self.state = dispatch.new_state("o/r")
        self.state.update(epoch=2, owner=dict(machine="m", terminal="d"), issueTeams={"412": "lead"}, migrationInventory={"412": existing()})
        self.state["actions"].update(
            lead=dict(id="lead", issue=412, stage="issue-team", status="acknowledged", epoch=2, terminal="t4nm"),
            qa=dict(id="qa", issue=412, stage="qa", status="settled", disposition="approved", epoch=2, existingPr=442, inputHead=HEAD))
        self.state["stages"]["412/qa"] = ["qa"]
        self.channel = SimpleNamespace(cfg=dict(machine="m", targets=dict(development=dict(role="developer"), qa=dict(role="qa"),
                                                                           security=dict(role="security-analyst"))),
                                       enabled=lambda: True, broker=SimpleNamespace(capacity=None))

    def test_open_comments_are_owed_until_the_head_that_answers_them_and_again_when_more_arrive(self):
        state, entry = self.state, self.state["migrationInventory"]["412"]
        self.assertTrue(review_repair.owed_threads(state, 412, entry))
        for other in (dict(entry, completionCheck=dict(entry["completionCheck"], failed=["security"])),
                      dict(entry, completionCheck=dict(entry["completionCheck"], head=NEXT)),
                      dict(entry, completionCheck=dict(next="complete", pr=442, head=HEAD)), dict(entry, next="verify-landed-task")):
            self.assertFalse(review_repair.owed_threads(state, 412, other))
        # the published correction moved the head: the process resolves what that head answers
        state["actions"]["answer"] = answer()
        state["stages"]["412/development"] = ["answer"]
        moved = existing(NEXT)
        self.assertEqual(review_repair.thread_correction(state, 412, moved)["id"], "answer")
        self.assertIsNone(review_repair.thread_correction(state, 412, entry))
        self.assertFalse(review_repair.owed_threads(state, 412, moved))
        # comments still open after the process resolved the answers arrived later
        state["actions"]["answer"]["threadsResolved"] = ["T1", "T2"]
        self.assertTrue(review_repair.owed_threads(state, 412, moved))

    def test_the_developer_is_needed_for_open_comments_and_qa_then_security_for_the_answered_head(self):
        state = self.state
        state["migrationInventory"]["412"]["completionCheck"]["failed"] = ["threads", "security"]
        self.assertEqual(owner_park.needed_stage(state, 412, state["migrationInventory"]["412"]), "development")
        # the answered head: QA first, then the security review its completion names
        state["actions"]["answer"] = answer(threadsResolved=["T1", "T2"])
        state["stages"]["412/development"] = ["answer"]
        state["migrationInventory"]["412"] = dict(next="resume-existing-pr", pr=442, head=NEXT)
        self.assertEqual(owner_park.needed_stage(state, 412, state["migrationInventory"]["412"]), "qa")
        state["actions"]["qa2"] = dict(state["actions"]["qa"], id="qa2", inputHead=NEXT)
        state["stages"]["412/qa"].append("qa2")
        state["migrationInventory"]["412"] = existing(NEXT, failed=["security"])
        self.assertEqual(owner_park.needed_stage(state, 412, state["migrationInventory"]["412"]), "security")

    def test_a_referred_correction_of_another_finding_does_not_close_the_answer_to_comments(self):
        state = self.state
        state["actions"]["ci"] = dict(id="ci", issue=412, stage="development", status="settled", disposition="referred-to-owner", epoch=2,
                                      cause="ci-correction/" + HEAD, ciRejection="d", repairPr=442, inputHead=HEAD)
        state["stages"]["412/development"] = ["ci"]
        with self.assertRaisesRegex(Refused, "stage is closed"):
            dispatch.reserve(state, 412, "development", "another/" + HEAD, 2, qa_repair=True)
        action = dispatch.reserve(state, 412, "development", review_repair.THREAD_CAUSE + HEAD, 2, qa_repair=True)
        self.assertEqual((action["status"], action["cause"]), ("reserved", "thread-correction/" + HEAD))
        # the referred answer itself is sent again only as its own recovery
        action.update(status="settled", disposition="referred-to-owner", threadRejection="d", repairPr=442, inputHead=HEAD)
        with self.assertRaisesRegex(Refused, "stage is closed"):
            dispatch.reserve(state, 412, "development", "thread-correction/" + NEXT, 2, qa_repair=True)
        self.assertEqual(review_repair.repair_cause(state, 412, review_repair.THREAD_CAUSE + HEAD), "repair-recovery/" + action["id"])


class DelegationTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m", terminal="t"), migrationInventory={"412": existing()})
        self.cfg = dict(project="o/r", machine="m", worktree="/wt", witness=self.scratch.name + "/head",
                        targets=dict(development=dict(harness="claude", role="dev"), qa=dict(harness="codex", role="qa")))
        self.channel = SimpleNamespace(cfg=self.cfg, store=self.store, enabled=lambda: True, broker=SimpleNamespace(capacity=None))
        self.binding = dict(slug="o/r", branch="main", root="/r", project={})

    def delegate(self, threads=THREADS, pulls=None):
        delivered = {}
        def deliver(store, issue, stage, cause, epoch, send, *, admit):
            state = store.read()[1]
            delivered.update(stage=stage, cause=cause, action=admit(state, issue, stage, cause, epoch))
            return dict(id="receipt", status="reserved")
        live = [dict(pr=442, head=HEAD, state="OPEN")] if pulls is None else pulls
        with patch("kit.runtime.config.project_binding", return_value=self.binding), \
                patch.object(review_repair, "linked_pull_inventory", return_value=dict(pulls=live)), \
                patch("kit.runtime.pull_review.inspect_pull", return_value=dict(unresolved=[dict(thread=row["thread"]) for row in threads])), \
                patch("kit.runtime.migration.pull_files", return_value=["src/a.ts"]), \
                patch("kit.runtime.pull_review.task_evidence", return_value=dict(criteria=[dict(text="AC1")])), \
                patch("kit.runtime.scope_intake.delivery_lane", return_value="Standard"), \
                patch("kit.runtime.admission.check_files", side_effect=lambda binding, state, issue, paths: (list(paths), None)), \
                patch("kit.runtime.dispatch.reserve", side_effect=lambda state, *a, **k: dict(id="receipt")), \
                patch("kit.runtime.effects.deliver", deliver):
            return review_repair.delegate_thread_repair(self.channel, 412, comments=lambda binding, unresolved: list(threads)), delivered

    def test_the_comments_go_to_the_developer_with_their_files_in_scope(self):
        result, delivered = self.delegate()
        action = delivered["action"]
        self.assertEqual((result, delivered["stage"], delivered["cause"]),
                         (dict(id="receipt", status="reserved"), "development", "thread-correction/" + HEAD))
        self.assertEqual((action["repairPr"], action["inputHead"], action["criteria"], action["deliveryLane"]), (442, HEAD, ["AC1"], "Standard"))
        self.assertTrue({"package.json", "tools/run.mjs"} <= set(action["approvedRepairFiles"]), action["approvedRepairFiles"])
        packet = json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".pr-evidence"), action["threadRejection"]))
        self.assertEqual((packet["gate"], packet["pr"], packet["head"], packet["threads"]), ("threads", 442, HEAD, THREADS))
        with self.assertRaisesRegex(Refused, "requires the registered PR head"):
            self.delegate(pulls=[dict(pr=442, head=NEXT, state="OPEN")])
        with self.assertRaisesRegex(Refused, "no unresolved review comment remains"):
            self.delegate(threads=[])

    def test_nothing_is_sent_when_no_comment_is_owed_or_the_answer_is_already_out(self):
        self.store.state["actions"]["sent"] = dict(id="sent", issue=412, cause="thread-correction/" + HEAD, status="launched",
                                                   transport="send-claimed", terminal="t9")
        waiting, delivered = self.delegate()
        self.assertEqual((waiting["next"], waiting["receipt"], waiting["terminal"], delivered),
                         ("await-existing-pr-thread-correction", "sent", "t9", {}))
        self.store.state["migrationInventory"]["412"]["completionCheck"]["failed"] = ["security"]
        self.assertEqual(self.delegate(), (None, {}))

    def test_an_answer_whose_launch_was_lost_is_sent_again(self):
        channel, store, _ = make_channel(self.scratch.name, targets=dict(development=dict(role="dev"), qa=dict(role="qa")))
        self.addCleanup(channel.close)
        current = dict(id="r1", issue=412, threadRejection="d", repairPr=442)
        with patch("kit.runtime.review_repair.delegate_thread_repair", return_value="answering") as threads, \
                patch.object(channel, "enabled", return_value=True), \
                patch.object(channel.store, "read", return_value=(None, dict(actions={"r1": current}))), \
                patch("kit.runtime.director_channel.reconcile_launch", return_value=dict(status="reserved", transport="not-sent")):
            channel.recover_repair(dict(actions={"r1": current}), current)
        threads.assert_called_once_with(channel, 412)


class ResolutionTests(unittest.TestCase):
    def read(self, threads, sent):
        def read(args):
            if args[:2] == ["api", "user"]:
                return dict(login="process")
            if args[1].endswith("/compare/" + HEAD + "..." + NEXT):
                return dict(commits=[dict(commit=dict(message="Answer review\n\nThread 1: corrected - removed the script\n"
                                                              "- thread #2: not applicable - the import is used on line 9\nLane: Standard"))])
            if args[1] == "graphql" and "resolveReviewThread" in args[3]:
                thread = args[5][3:]
                sent.append(("resolve", thread))
                if threads[thread].get("refuse"):
                    return dict(errors=[dict(message="no")])
                threads[thread]["isResolved"] = True
                return {}
            if args[1] == "graphql":
                thread = args[5][3:]
                return dict(data=dict(node=dict(id=thread, **{k: v for k, v in threads[thread].items() if k != "refuse"})))
            sent.append((args[3], args[5]))
            return {}
        return read

    def node(self, head=NEXT, last=("reviewer", "the script file is missing"), resolved=False, number=442):
        return dict(isResolved=resolved, pullRequest=dict(number=number, headRefOid=head, state="OPEN"),
                    first=dict(nodes=[dict(fullDatabaseId="901")]), last=dict(nodes=[dict(author=dict(login=last[0]), body=last[1])]))

    def test_a_corrected_comment_is_resolved_without_a_reply_and_a_reason_is_posted_once_confirmed(self):
        binding, sent, fence = dict(slug="o/r"), [], Mock()
        threads = dict(T1=self.node(), T2=self.node(), T3=self.node(resolved=True), T4=self.node(head=HEAD))
        read = self.read(threads, sent)
        answers = security_threads.developer_answers(binding, HEAD, NEXT, read=read)
        self.assertEqual(answers, {1: "corrected - removed the script", 2: "not applicable - the import is used on line 9"})
        rows = [dict(thread=name) for name in ("T1", "T2", "T3", "T4")]
        # until a review confirmed the head, only the corrected comment is closed; the reason waits unposted
        waiting = []
        self.assertEqual(security_threads.resolve_answered(binding, 442, NEXT, rows, answers, fence, read=read, confirmed=False,
                                                           pending=waiting), ["T1"])
        self.assertEqual((sent, waiting), ([("resolve", "T1")], ["T2"]))
        del sent[:]
        self.assertEqual(security_threads.resolve_answered(binding, 442, NEXT, rows, answers, fence, read=read), ["T1", "T2"])
        reason = security_threads.ANSWERED % (NEXT, answers[2])
        self.assertEqual(sent, [("repos/o/r/pulls/442/comments/901/replies", "body=" + reason), ("resolve", "T2")])
        # a reason that is already the last reply is not posted twice
        del sent[:]
        threads["T2"] = self.node(last=("process", reason))
        security_threads.resolve_answered(binding, 442, NEXT, rows, answers, fence, read=read)
        self.assertEqual(sent, [("resolve", "T2")])
        threads["T1"] = dict(self.node(), refuse=True)
        with self.assertRaisesRegex(Refused, "could not be resolved"):
            security_threads.resolve_answered(binding, 442, NEXT, [dict(thread="T1")], answers, fence, read=read)

    def test_a_comment_with_no_answer_line_stays_open_and_keeps_the_task_out_of_ready(self):
        from kit.runtime.delivery import completion_gate
        from kit.runtime.review_threads import answer_case
        binding, sent = dict(slug="o/r"), []
        threads = dict(T1=self.node(), T2=self.node(), T3=self.node())
        rows = [dict(thread=name) for name in threads]
        answers = {1: "corrected - removed the script", 3: "looked at it"}
        self.assertEqual(security_threads.resolve_answered(binding, 442, NEXT, rows, answers, Mock(), read=self.read(threads, sent)), ["T1"])
        self.assertEqual((sent, [threads[name]["isResolved"] for name in threads]), ([("resolve", "T1")], [True, False, False]))
        self.assertEqual([answer_case(text) for text in ("Corrected - x", "fixed: y", "not an issue - z", "handled elsewhere - a.ts",
                                                         "already addressed - b", "false positive", "looked at it", "", None)],
                         ["corrected", "corrected", "reasoned", "reasoned", "reasoned", "reasoned", None, None, None])
        # the two open comments fail the completion gate whatever else passes
        passing = dict(conflicts=False, metadata_valid=True, checks=["passed"], delivery_verified=True)
        self.assertEqual((completion_gate(threads=2, **passing), completion_gate(threads=0, **passing)), ("refused", "accepted"))

    def test_the_process_closes_corrected_comments_on_publication_and_reasons_once_qa_approved(self):
        store = MemoryStore()
        store.state.update(epoch=2, owner=dict(machine="m", terminal="t"), migrationInventory={"412": dict(existing(NEXT), completionSource="e")},
                           stages={"412/development": ["answer"], "412/qa": []},
                           reviewThreads={"442": dict(head=NEXT, threads=[dict(thread="T1"), dict(thread="T2")])})
        store.state["actions"]["answer"] = answer()
        cfg, binding = dict(witness="/w/head"), dict(slug="o/r")
        def resolve(binding, pr, head, threads, answers, fence, *, confirmed, pending):
            if not confirmed:
                pending.append("T2")
            return ["T1", "T2"] if confirmed else ["T1"]
        resolve = Mock(side_effect=resolve)
        def close():
            snapshot = store.read()[1]
            return migration_completion.close_answered(cfg, store, binding, snapshot, lambda: True, "412", snapshot["migrationInventory"]["412"],
                                                       answers=Mock(return_value={1: "corrected", 2: "not an issue - x"}), resolve=resolve,
                                                       load=lambda storage, digest: canonical(dict(threads=THREADS)))
        # published and not yet approved by QA: the corrected comment is closed, the reason waits
        self.assertTrue(close())
        state = store.read()[1]
        self.assertEqual((state["actions"]["answer"]["threadsClosed"], "threadsResolved" in state["actions"]["answer"],
                          state["reviewThreads"]["442"]["threads"]), (["T1"], False, [dict(thread="T2")]))
        self.assertFalse(review_repair.owed_threads(state, 412, state["migrationInventory"]["412"]))
        self.assertFalse(close())
        self.assertEqual(resolve.call_count, 1)
        store.state["actions"]["qa"] = dict(id="qa", issue=412, stage="qa", status="settled", disposition="approved", existingPr=442, inputHead=NEXT)
        store.state["stages"]["412/qa"] = ["qa"]
        self.assertTrue(close())
        self.assertEqual(resolve.call_args.args[:5], (binding, 442, NEXT, THREADS, {1: "corrected", 2: "not an issue - x"}))
        state = store.read()[1]
        self.assertEqual((state["actions"]["answer"]["threadsResolved"], "442" in state["reviewThreads"]), (["T1", "T2"], False))
        self.assertNotIn("completionSource", state["migrationInventory"]["412"])
        self.assertFalse(close())
        self.assertEqual(resolve.call_count, 2)
        # a comment that could not be resolved is tried again on the next pass
        for name in ("threadsResolved", "threadsChecked"):
            del state["actions"]["answer"][name]
        store.state = state
        resolve.side_effect = RuntimeError("GitHub unavailable")
        with patch("sys.stderr") as log:
            self.assertFalse(close())
        self.assertRegex("".join(c.args[0] for c in log.write.call_args_list),
                         r"Existing Task #412 review comments pending: RuntimeError at migration_completion\.py:\d+ in \w+: GitHub unavailable")
        self.assertNotIn("threadsResolved", store.read()[1]["actions"]["answer"])

    def test_qa_of_the_answered_head_receives_the_comments(self):
        state = dict(actions=dict(answer=answer()), stages={"412/development": ["answer"]})
        load = lambda storage, digest: canonical(dict(threads=THREADS))
        self.assertEqual(reviewer_launch.review_comments(dict(witness="/w/head"), state, 412, dict(pr=442, head=NEXT), load=load),
                         dict(reviewComments=[dict(THREADS[0], number=1), dict(THREADS[1], number=2)]))
        self.assertEqual(reviewer_launch.review_comments(dict(witness="/w/head"), state, 412, dict(pr=442, head=HEAD), load=load), {})


if __name__ == "__main__":
    unittest.main()
