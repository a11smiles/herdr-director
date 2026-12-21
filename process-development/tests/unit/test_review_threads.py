"""Review comments on a pull request the process owns are read every pass and owed a correction at any stage."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import gate_findings, owner_park, review_repair, review_threads
from kit.runtime.authority import canonical
from kit.runtime.plans import read_plan, save_bytes
from test_effects import MemoryStore

HEAD, NEXT = "a" * 40, "b" * 40


def thread(name, author="copilot-pull-request-reviewer", **more):
    return dict(dict(thread=name, path="src/a.ts", line=3, author=author, finding=False), **more)


def existing(**more):
    return dict(next="resume-existing-pr", pr=440, head=HEAD, **more)


def store_of(**state):
    store = MemoryStore()
    store.state.update(epoch=1, owner=dict(machine="m"), project="o/r", **state)
    return store


def registered(stage="qa", **task):
    held = dict(stage=stage, active=None, correction=None, artifact="dev", resolved=[], approvedPlan="plan", prReceipt="pr1",
                publication=dict(pr=586, head=HEAD, handoff="h"), ownerTurns={})
    held.update(task)
    return dict(tasks={"160": held}, actions=dict(dev=dict(id="dev", head=HEAD)), stages={},
                reviewThreads={"586": dict(head=HEAD, threads=[thread("T1"), thread("T2")])})


def park_pass(store, ask):
    return owner_park.park_exhausted({}, store, dict(slug="o/r", root="."), store.read()[1], lambda: True, post=Mock(),
                                     head=Mock(return_value=HEAD), clock=lambda: 900, ask=ask)


class ReadingTests(unittest.TestCase):
    def test_every_pass_records_each_owned_pr_s_open_comments_and_says_what_is_new_once(self):
        store = store_of(tasks={"160": dict(stage="development", publication=dict(pr=586, head=HEAD)),
                                "156": dict(stage="complete", publication=dict(pr=514, head=HEAD, merged=True))},
                         migrationInventory={"413": existing(), "9": dict(next="resume-existing-pr", pr=7, head=HEAD)},
                         landedTasks={"9": {}})
        found = {586: dict(head=HEAD, state="OPEN", threads=[thread("T1"), thread("T2", author="a11smiles", finding=True)]),
                 440: dict(head=NEXT, state="OPEN", threads=[])}
        read, out, at, now = Mock(side_effect=lambda binding, pr: found[pr]), io.StringIO(), {}, [1000]
        def observe():
            return review_threads.observe(store, dict(slug="o/r"), store.read()[1], lambda: True, at, read=read,
                                          clock=lambda: now[0], out=out)
        self.assertEqual(review_threads.owned(store.state), [("160", 586), ("413", 440)])
        self.assertTrue(observe())
        seen = store.read()[1]["reviewThreads"]
        self.assertEqual((list(seen), seen["586"]["head"], seen["586"]["issue"], len(seen["586"]["threads"])), (["586"], HEAD, 160, 2))
        self.assertEqual(out.getvalue(), f"PR #586 has 2 unresolved review comments (a11smiles 1, copilot-pull-request-reviewer 1) on "
                                         f"{HEAD[:12]}: Task #160 owes each a correction or a reason\n")
        self.assertEqual((review_threads.recorded(store.state, 586, HEAD), review_threads.recorded(store.state, 586, NEXT)),
                         (found[586]["threads"], []))
        # the same comments are not read again within the interval, nor said twice after it
        self.assertFalse(observe())
        self.assertEqual(read.call_count, 2)
        now[0] += review_threads.EVERY
        self.assertFalse(observe())
        self.assertEqual((read.call_count, out.getvalue().count("\n")), (4, 1))
        # a new comment is said, and a PR whose comments are all resolved leaves the record
        found[440]["threads"] = [thread("T9")]
        found[586]["threads"] = []
        now[0] += review_threads.EVERY
        self.assertTrue(observe())
        self.assertEqual(list(store.read()[1]["reviewThreads"]), ["440"])
        self.assertIn("PR #440 has 1 unresolved review comment (copilot-pull-request-reviewer 1)", out.getvalue())

    def test_a_read_that_keeps_failing_says_so_once_and_the_reviewer_login_may_carry_bot(self):
        store = store_of(tasks={"160": dict(stage="development", publication=dict(pr=586, head=HEAD))})
        read, out, at, now = Mock(side_effect=review_threads.Refused("GitHub returned incomplete review threads")), io.StringIO(), {}, [1000]
        for _ in range(4):
            review_threads.observe(store, dict(slug="o/r"), store.read()[1], lambda: True, at, read=read, clock=lambda: now[0], out=out)
            now[0] += review_threads.EVERY
        self.assertEqual((read.call_count, out.getvalue().count("not read")), (4, 1))
        from kit.runtime import comment_rounds
        self.assertTrue(all(comment_rounds.automated(dict(author=name, body="x"))
                            for name in ("copilot-pull-request-reviewer", "copilot-pull-request-reviewer[bot]")))

    def test_the_reader_pages_through_every_thread_and_marks_a_delivery_finding(self):
        def page(nodes, more, head=HEAD):
            return dict(data=dict(repository=dict(pullRequest=dict(headRefOid=head, state="OPEN", reviewThreads=dict(
                pageInfo=dict(hasNextPage=more, endCursor="c1" if more else None), nodes=nodes)))))
        def node(name, body, resolved=False, login="a11smiles"):
            return dict(id=name, isResolved=resolved, path="a.ts", line=None, originalLine=7,
                        comments=dict(nodes=[dict(author=dict(login=login), body=body)]))
        read = Mock(side_effect=[page([node("T1", "[R2] the retry is unbounded"), node("T2", "done", resolved=True)], True),
                                 page([node("T3", "nit", login="copilot")], False)])
        found = review_threads.read_threads(dict(slug="o/r"), 440, read=read)
        self.assertEqual((found["head"], found["state"]), (HEAD, "OPEN"))
        self.assertEqual(found["threads"], [dict(thread="T1", path="a.ts", line=7, author="a11smiles", finding=True),
                                            dict(thread="T3", path="a.ts", line=7, author="copilot", finding=False)])
        self.assertEqual(read.call_args.args[0][-2:], ["-f", "after=c1"])
        # an answer with no repository, no pull request or no threads is refused by name, never a crash
        for reply in (dict(data=dict(nodes=[])), dict(data=dict(repository=None)), dict(data=dict(repository=dict(pullRequest=None))),
                      dict(data=dict(repository=dict(pullRequest=dict(headRefOid=HEAD, state="OPEN")))), [], dict(errors=[1])):
            with self.subTest(reply=reply), self.assertRaisesRegex(review_threads.Refused, "review threads"):
                review_threads.read_threads(dict(slug="o/r"), 440, read=Mock(return_value=reply))


class ExistingPrTests(unittest.TestCase):
    def test_recorded_comments_are_owed_before_qa_and_once_only_per_head(self):
        state = dict(migrationInventory={"413": existing()}, actions={}, stages={},
                     reviewThreads={"440": dict(head=HEAD, threads=[thread("T1")])})
        entry = state["migrationInventory"]["413"]
        self.assertTrue(review_repair.owed_threads(state, 413, entry))
        self.assertTrue(review_repair.thread_turn_due(state, 413, entry))
        with patch("kit.runtime.issue_team.rejected_criterion", return_value=None), \
                patch.object(review_repair, "rejection_for_assignment", return_value=None):
            self.assertEqual(owner_park.needed_stage(state, 413, entry), "development")
            # comments read on another head, or none at all, leave the PR at QA
            self.assertEqual(owner_park.needed_stage(dict(state, reviewThreads={"440": dict(head=NEXT, threads=[thread("T1")])}),
                                                     413, entry), "qa")
        # once a developer was sent this head's comments, the turn is not owed a second time
        state["actions"]["sent"] = dict(threadRejection="d", repairPr=440, inputHead=HEAD, status="settled",
                                        disposition="referred-to-owner")
        state["stages"]["413/development"] = ["sent"]
        self.assertFalse(review_repair.thread_turn_due(state, 413, entry))

    def test_a_pr_parked_on_a_referred_merge_takes_a_seat_for_its_comments_without_asking_its_owner(self):
        store = store_of(issueTeams={"413": "lead"}, tasks={}, stages={"413/development": ["merge"]},
                         migrationInventory={"413": existing(delivery=dict(mergeable="CONFLICTING"), ownerDecision=dict(
                             pr=440, head=HEAD, stage="development", reason=owner_park.REFERRED, at=1, noticed=True, alert="q"))},
                         reviewThreads={"440": dict(head=HEAD, threads=[thread("T1"), thread("T2")])})
        store.state["actions"].update(
            lead=dict(id="lead", epoch=1, issue=413, stage="issue-team", status="settled", disposition="owner-decision"),
            merge=dict(id="merge", epoch=1, issue=413, stage="development", status="settled", disposition="referred-to-owner",
                       baseMerge=dict(base="x"), repairPr=440, inputHead=HEAD, cause="base-merge/x"))
        entry = store.state["migrationInventory"]["413"]
        self.assertTrue(review_repair.merge_referred(store.state, 413, entry))
        ask = Mock()
        with patch("sys.stderr", io.StringIO()) as log:
            self.assertTrue(park_pass(store, ask))
        entry = store.read()[1]["migrationInventory"]["413"]
        self.assertEqual(("ownerDecision" in entry, entry["slotWait"], entry.get("slotResumed"), entry["row"]["resumedBy"]),
                         (False, 900, None, "review-comments"))
        self.assertIn("PR #440 has 2 review comments no developer has been sent", log.getvalue())
        ask.assert_not_called()
        # it is not parked again while that turn is owed, and its owner's own choice to keep it parked stands
        self.assertFalse(park_pass(store, ask))
        self.assertFalse(owner_park.parked(store.read()[1]["migrationInventory"]["413"]))
        kept = store_of(issueTeams={}, tasks={}, stages={}, reviewThreads=dict(store.state["reviewThreads"]),
                        migrationInventory={"413": existing(ownerDecision=dict(pr=440, head=HEAD, stage="development", held=True,
                                                                               reason=owner_park.LIMIT, at=1, noticed=True, alert="q",
                                                                               checkedAt=900))})
        park_pass(kept, ask)
        self.assertTrue(owner_park.parked(kept.read()[1]["migrationInventory"]["413"]))

    def test_a_seated_pr_whose_development_turns_are_used_up_gets_the_one_turn_its_comments_are_owed(self):
        turns = [f"dev{n}" for n in range(5)]
        store = store_of(issueTeams={"413": "lead"}, tasks={}, stages={"413/development": turns},
                         migrationInventory={"413": existing()}, reviewThreads={"440": dict(head=HEAD, threads=[thread("T1")])})
        store.state["actions"].update({key: dict(id=key, epoch=1, issue=413, stage="development", status="settled", terminal="t",
                                                 disposition="approved", repairPr=440, inputHead=NEXT, cause=key) for key in turns})
        store.state["actions"]["lead"] = dict(id="lead", epoch=1, issue=413, stage="issue-team", status="acknowledged",
                                              idleReminders=dict(step="s", count=2, at=1))
        entry = store.state["migrationInventory"]["413"]
        # the comments keep the PR from being parked, and the budget refuses their turn: nothing could move
        self.assertTrue(review_repair.thread_turn_due(store.state, 413, entry))
        ask = Mock()
        with patch("sys.stderr", io.StringIO()) as log:
            self.assertTrue(park_pass(store, ask))
            self.assertFalse(park_pass(store, ask))  # one turn more, once
        state = store.read()[1]
        entry = state["migrationInventory"]["413"]
        self.assertEqual((entry["ownerTurns"], owner_park.parked(entry)), ({"development": 1}, False))
        # its lead keeps the seat and is told again, though it was told twice before
        self.assertEqual((state["actions"]["lead"]["status"], "idleReminders" in state["actions"]["lead"], "slotWait" in entry),
                         ("acknowledged", False, False))
        self.assertEqual(log.getvalue().count("Existing Task #413: PR #440 has review comments no developer has been sent and its "
                                              "development turns are used up; the comments get one turn more"), 1)
        ask.assert_not_called()

    def test_comments_ride_another_correction_of_the_same_head(self):
        state = dict(migrationInventory={"413": existing()}, actions={}, stages={},
                     reviewThreads={"440": dict(head=HEAD, threads=[thread("T1")])})
        full = [dict(thread="T1", path="src/a.ts", line=3, author="copilot", body="Leaks the token.")]
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(witness=tmp + "/head")
            def rider(live):
                return review_repair.thread_rider(cfg, dict(slug="o/r"), live, 413, live["migrationInventory"]["413"],
                                                  comments=lambda binding, rows: full, inspect=Mock(return_value=dict(unresolved=full)))
            digest, numbered, brief = rider(state)
            packet = json.loads(read_plan(Path(tmp) / "head.pr-evidence", digest))
            self.assertEqual((packet["threads"], packet["numbered"], numbered), (full, True, [dict(full[0], number=1)]))
            for words in ("Answer every one in the same commit", "Thread <number>: handled elsewhere", "[R1], [R2] or [R3]"):
                self.assertIn(words, brief)
            self.assertIsNone(rider(dict(state, reviewThreads={})))


class RegisteredTaskTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.storage = Path(scratch.name) / "head.pr-evidence"
        self.comments = lambda binding, rows: [dict(row, body="Leaks the token.") for row in rows]

    def route(self, state):
        return review_threads.route_registered(dict(slug="o/r", branch="main"), state, "160", state["tasks"]["160"], self.storage,
                                               comments=self.comments)

    def test_comments_on_the_published_head_return_the_task_to_development_from_any_waiting_stage(self):
        for stage in review_threads.WAITING:
            with self.subTest(stage=stage):
                changes = self.route(registered(stage))
                packet = json.loads(read_plan(self.storage, changes["correction"]))
                self.assertEqual((changes["stage"], packet["gate"], [row["number"] for row in packet["threads"]], packet["numbered"]),
                                 ("development", "threads", [1, 2], True))
        # a worker out, a correction in hand, a head ahead of the PR or a park leaves it alone
        for held in (dict(active="a1"), dict(correction="c"), dict(gateCorrection=dict(digest="d")), dict(ownerDecision=dict(stage="qa")),
                     dict(artifact="other"), dict(stage="development")):
            with self.subTest(held=held):
                self.assertIsNone(self.route(registered(**held)))
        self.assertIsNone(self.route(dict(registered(), reviewThreads={})))
        # 14:37Z: three published pull requests had passed their hosted checks 30 to 110 minutes before, each with
        # unresolved comments, and stood at the completion check's security review with no seat. The comments are
        # answered before that review, which the answer's new head would otherwise need a second time.
        waits = registered("verify-task-completion")
        task = waits["tasks"]["160"]
        task["completionCheck"] = dict(next="review-task-security", head=task["publication"]["head"], pr=task["publication"]["pr"])
        self.assertEqual(self.route(waits)["stage"], "development")
        for other in (dict(next="await-task-checks", head=task["publication"]["head"]), dict(next="review-task-security", head="0" * 40)):
            task["completionCheck"] = other
            self.assertIsNone(self.route(waits), "the completion check reads the comments itself, or stands on another head")

    def test_comments_are_added_to_a_correction_its_developer_has_not_started(self):
        state = registered("development", correction="finding")
        def ride(live):
            return review_threads.ride(live, "160", live["tasks"]["160"], self.storage, comments=self.comments, binding=dict(slug="o/r"))
        packet = json.loads(read_plan(self.storage, ride(state)["threadRider"]))
        self.assertEqual(([row["number"] for row in packet["threads"]], packet["numbered"], packet["head"]), ([1, 2], True, HEAD))
        # comments it was already sent, a turn in flight and a correction that already carries them add nothing
        sent = save_bytes(self.storage, canonical(dict(threads=[dict(thread="T1"), dict(thread="T2")])))
        for held in (dict(gateFindings=[sent]), dict(active="a1"), dict(threadRider="d"), dict(correction=None)):
            with self.subTest(held=held):
                self.assertIsNone(ride(registered("development", **dict(dict(correction="finding"), **held))))
        # the developer's turn takes the rider as its own evidence
        from kit.runtime import workflow
        task = dict(state["tasks"]["160"], threadRider="rider", stage="development")
        action = {}
        with patch.object(workflow, "reserve", return_value=action), patch.object(workflow, "current", return_value=task), \
                patch.object(workflow, "check_epoch"), patch.object(workflow, "owed_recheck", return_value=None), \
                patch.object(workflow, "stage_cause", return_value="correction/x"), \
                patch.object(workflow, "failed_turn", return_value=(None, "correction/x")):
            action.update(id="a9")
            workflow.authorize_stage(dict(stages={}), 160, "development", 1)
        self.assertEqual((action["threadEvidence"], "threadRider" in task), ("rider", False))

    def answered(self, numbered=True, conformance=True):
        digest = save_bytes(self.storage, canonical(dict(head=HEAD, threads=[thread("T1"), thread("T2"), thread("T3")],
                                                         **({"numbered": True} if numbered else {}))))
        state = registered("qa", artifact="fix", gateFindings=[digest], resolved=[digest])
        state["actions"]["fix"] = dict(id="fix", gateEvidence=digest, status="settled", disposition="approved", inputHead=HEAD, head=NEXT)
        state["stages"]["160/development"] = ["fix"]
        if conformance:
            state["actions"]["ok"] = dict(id="ok", status="settled", disposition="approved", inputHead=NEXT)
            state["stages"]["160/conformance"] = ["ok"]
        return state, digest

    def test_a_head_that_answers_comments_is_published_once_conformance_approved_it(self):
        state, digest = self.answered(conformance=False)
        task = state["tasks"]["160"]
        self.assertIsNone(review_threads.unpublished_answer(state, 160, task, self.storage))
        state, digest = self.answered()
        task = state["tasks"]["160"]
        self.assertEqual(review_threads.unpublished_answer(state, 160, task, self.storage), NEXT)
        # the publication pass pushes it, records it beside the handoff's head, and says so
        from kit.runtime import task_publication as tp
        service = tp.TaskPublication(dict(machine="m", witness=str(self.storage.with_suffix("")), worktree="."), Mock(), lambda: True)
        self.addCleanup(service.close)
        push = Mock(return_value=dict(publication=dict(task["publication"], pushed=NEXT)))
        turn = tp._Turn(binding=dict(slug="o/r", branch="main"), state=state, key="160", task=task, issue=160,
                        witness=self.storage.with_suffix(""), funcs=dict(materialize=Mock(return_value=dict(revision=NEXT))),
                        fence=Mock(), measured_tip=None)
        with patch.object(service, "_record") as record, patch("sys.stderr", io.StringIO()) as log:
            service._review_comments(turn, push=push)
        self.assertEqual(record.call_args.args[1]["publication"]["pushed"], NEXT)
        self.assertIn(f"head {NEXT[:12]} answers review comments and conformance approved it; it is now on PR #586", log.getvalue())
        # a head already on the PR, or one that answers no comment, is not pushed again
        task["publication"]["pushed"] = NEXT
        self.assertIsNone(review_threads.unpublished_answer(state, 160, task, self.storage))
        task["publication"].pop("pushed")
        task["threadsResolved"] = [digest]
        self.assertIsNone(review_threads.unpublished_answer(state, 160, task, self.storage))

    def test_answered_comments_are_closed_by_their_case_once_the_answer_is_on_the_pr(self):
        state, digest = self.answered()
        task = state["tasks"]["160"]
        answers = {1: "corrected - redacted", 2: "not an issue - the value is public"}
        resolve = Mock(return_value=["T1", "T2"])
        def close(live_head, on_pr, said=answers, live=state):
            return review_threads.close_registered(dict(slug="o/r"), live, 160, live["tasks"]["160"], self.storage, Mock(), live_head,
                                                   answers=Mock(return_value=said), resolve=resolve,
                                                   read=Mock(return_value=dict(status="ahead" if on_pr else "diverged")))
        self.assertIsNone(close(HEAD, False))
        resolve.assert_not_called()
        self.assertEqual(close("c" * 40, True), dict(threadsResolved=[digest], closedThreads=["T1", "T2"]))
        self.assertEqual((resolve.call_args.args[1:5], resolve.call_args.kwargs["confirmed"]),
                         ((586, "c" * 40, [thread("T1"), thread("T2"), thread("T3")], answers), True))
        # a correction sent before answer lines were asked for answered every comment with its commit
        legacy, old = self.answered(numbered=False)
        close(NEXT, True, said={}, live=legacy)
        self.assertEqual(sorted(resolve.call_args.args[4]), [1, 2, 3])
        self.assertTrue(all(review_threads.answer_case(text) == "corrected" for text in resolve.call_args.args[4].values()))


    def test_a_comment_the_resolve_passed_over_is_tried_again_and_not_marked_done(self):
        state, digest = self.answered()
        task = state["tasks"]["160"]
        answers = {1: "corrected - redacted", 2: "not an issue - the value is public"}
        resolve = Mock(return_value=["T1"])                      # T2 left the head the resolve expected
        def close():
            return review_threads.close_registered(dict(slug="o/r"), state, 160, task, self.storage, Mock(), "c" * 40,
                                                   answers=Mock(return_value=answers), resolve=resolve,
                                                   read=Mock(return_value=dict(status="ahead")))
        for tries in (1, 2, 3):
            change = close()
            self.assertEqual((digest in change["threadsResolved"], change["threadsTried"]), (False, {digest: tries}))
            task["threadsTried"] = change["threadsTried"]
        change = close()                                         # the bound: the next read owes it as a new round
        self.assertEqual((change["threadsResolved"], change["threadsTried"]), ([digest], None))


class ReviewRequestTests(unittest.TestCase):
    def test_the_review_is_requested_only_after_the_ruleset_had_its_time_then_asked_again_with_backoff_for_as_long_as_it_takes(self):
        said, request = [], Mock(return_value="copilot")
        W, M = review_threads.REVIEW_WAIT, review_threads.REVIEW_MAX
        def ask(record, now, head=HEAD):
            return review_threads.ask_review(record, head, now, request, said.append, "Task #160: PR #586")
        first = ask(None, 1000)
        # the repository reviews every push by itself: nothing is requested at the first sight of a head
        self.assertEqual((first["count"], request.call_count, said), (0, 0, []))
        self.assertEqual(ask(first, 1000 + W - 1), first)
        record = ask(first, 1000 + W)
        self.assertEqual((record["count"], request.call_count, len(said)), (1, 1, 1))
        at = 1000 + W
        record = ask(record, at + W - 1)
        self.assertEqual(request.call_count, 1)
        at += W
        record = ask(record, at)
        self.assertEqual(request.call_count, 2)
        # then every REVIEW_MAX, forever: never a defect, never waived, one line only
        for _ in range(50):
            self.assertEqual(ask(record, at + M - 1), record)
            at += M
            record = ask(record, at)
        self.assertEqual((request.call_count, len(said), "defect" in record, "waived" in record), (52, 1, False, False))
        # a failing request is asked again and said once per distinct failure
        failing = Mock(side_effect=review_threads.Refused("no"))
        record = None
        for n in range(8):
            record = review_threads.ask_review(record, HEAD, 1000 + M * n, failing, said.append, "x")
        self.assertEqual((failing.call_count, sum(1 for line in said if line.startswith("x"))), (7, 1))
        # a new head starts over
        self.assertEqual((ask(record, 99999, head=NEXT)["count"], ask(record, 99999, head=NEXT)["head"]), (0, NEXT))
        state = registered("verify-task-completion")
        seen = {}
        result = dict(next="resolve-task-gates", head=HEAD, failed=["reviewed"])
        with tempfile.TemporaryDirectory() as tmp:
            for now in (0, gate_findings.STALLED_SECONDS + 1):
                self.assertIsNone(gate_findings.stalled(state, 160, Path(tmp) / "e", result, seen, now))
            gate_findings.stalled(state, 160, Path(tmp) / "e", dict(result, failed=["qa", "reviewed"]), seen, 0)
            self.assertEqual(gate_findings.stalled(state, 160, Path(tmp) / "e", dict(result, failed=["qa", "reviewed"]), seen,
                                                   gate_findings.STALLED_SECONDS + 1)["stage"], "adjudicate-delivery-gate")


if __name__ == "__main__":
    unittest.main()
