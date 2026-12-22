"""Review comment rounds converge: reasons without a commit, repeats by reference, the Governor from the third round."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj, comment_rounds as cr, gate_findings
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.workflow import begin_task, finish_stage
from test_adjudication_routes import RacingStore

HEAD = "a" * 40
BINDING = dict(slug="o/r", branch="main")


class CommentRoundFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = dict(machine="m", project="r", witness=str(self.root / "head"), governorEvidence=str(self.root / "gov"))
        self.storage = self.root / "head.pr-evidence"
        self.store = RacingStore()
        self.state["owner"] = dict(machine="m", terminal="t1")
        begin_task(self.state, 1, ["AC1"])
        self.state["stages"]["1/development"] = []
        self.task.update(stage="verify-task-completion", publication=dict(pr=7, head=HEAD), prReceipt="pr1")
        self.turn("first", head=HEAD)
        self.task["artifact"] = "first"

    @property
    def state(self):
        return self.store.state

    @property
    def task(self):
        return self.store.state["tasks"]["1"]

    def turn(self, key, **fields):
        row = dict(id=key, issue=1, stage="development", status="settled", disposition="approved", inputHead="0" * 40, **fields)
        self.state["actions"][key] = row
        self.state["stages"]["1/development"].append(key)
        return row

    def packet(self, *bodies):
        return save_bytes(self.storage, json.dumps(dict(gate="threads", pr=7, head=HEAD, checks=[], numbered=True, threads=[
            dict(thread=f"T{index}", path="a.ts", line=index, body=body, number=index) for index, body in enumerate(bodies, 1)])).encode())

    def route(self):
        evidence = save_bytes(self.storage, json.dumps(dict(pull=dict(unresolved=[dict(thread="T9", path="a.ts", line=9)]))).encode())
        return gate_findings.route(
            BINDING, self.state, 1, self.storage, dict(failed=["threads"], head=HEAD, evidence=evidence),
            comments=lambda binding, rows: [dict(thread="T9", path="a.ts", line=9, author="reviewer", body="Harden it more.")],
            answers=lambda binding, base, head: {1: "corrected - the guard", 2: "not an issue - cannot occur"})


class RoundRouteTests(CommentRoundFixture):
    def test_a_thread_the_process_resolved_after_the_measurement_that_listed_it_is_not_owed_again(self):
        # Task #367's shape: round 4 answered and resolved PRRT_...USj, and the completion check's older evidence
        # still listed it, so it came back as round 5 on the same head.
        nodes = {"T1": dict(id="T1", isResolved=True, comments=dict(nodes=[dict(author=dict(login="reviewer"), body="Gone.")])),
                 "T2": dict(id="T2", isResolved=False, comments=dict(nodes=[dict(author=dict(login="reviewer"), body="Open.")]))}
        read = lambda args: dict(data=dict(node=nodes[args[-1].removeprefix("id=")]))
        found = gate_findings.thread_comments(BINDING, [dict(thread="T1", path="a.ts", line=1), dict(thread="T2", path="a.ts", line=2)], read=read)
        self.assertEqual([(row["thread"], row["body"]) for row in found], [("T2", "Open.")])

    def test_two_rounds_go_to_the_developer_with_every_comment_and_the_third_goes_to_the_governor_as_one_case(self):
        changes = self.route()
        sent = json.loads(read_plan(self.storage, changes["correction"]))
        self.assertEqual((changes["stage"], len(sent["threads"]), "answeredBefore" in sent), ("development", 1, False))
        for said in ("answer all of them in this turn", "answered with a reason and no code change", "make no commit at all",
                     "handled elsewhere - <that answer and its head>", "/run/process-outbox/answers.json"):
            self.assertIn(said, sent["instruction"])
        self.turn("round1", gateEvidence=self.packet("Guard it.", "Rename it."), head="b" * 40)
        changes = self.route()
        sent = json.loads(read_plan(self.storage, changes["correction"]))
        self.assertEqual(changes["stage"], "development")
        self.assertEqual([(row["line"], row["answer"], row["head"]) for row in sent["answeredBefore"]],
                         [(1, "corrected - the guard", "b" * 12), (2, "not an issue - cannot occur", "b" * 12)])
        self.turn("round2", threadEvidence=self.packet("Guard it again."), head="c" * 40)
        changes = self.route()
        decision = changes["gateDecision"]
        self.assertEqual((changes["stage"], decision["reason"], decision["round"], decision["gate"], decision["exhausted"]),
                         ("adjudicate-delivery-gate", cr.REASON, 3, "threads", []))
        self.assertNotIn("correction", changes)
        said = Mock()
        gate_findings.announce(1, changes, self.storage, out=said)
        self.assertIn("review comments go to the Governor as one case: round 3", said.write.call_args_list[0].args[0])
        with self.subTest("a round the Governor answered without a turn counts, and its reason is one to refer to"):
            self.task["commentCases"] = [dict(digest=self.packet("Again."), head=HEAD, round=3, choice=cr.ANSWER, statement="No defect.")]
            self.assertEqual(self.route()["gateDecision"]["round"], 4)
            self.assertEqual(cr.answered_before(BINDING, self.state, 1, self.task, self.storage, answers=lambda *a: {})[-1]["answer"],
                             "Governor ruling: No defect.")
        with self.subTest("after a round the Governor could not rule on, the developer's turn and the Task's limit apply"):
            self.task["commentCases"] = [dict(digest="d", head=HEAD, round=3, unruled=True)]
            self.turn("round3", gateEvidence=self.packet("More."), head="d" * 40)
            self.assertEqual(self.route()["stage"], "development")
            self.task["gateFindings"] = ["x", "y", "z"]
            self.assertEqual(self.route()["gateDecision"]["reason"], "stage limit")
        with self.subTest("failed checks beside the comments stay a developer's correction, with a commit"):
            self.assertNotIn("make no commit", gate_findings.instruction([dict(name="verify")], [dict(number=1)], "main"))


class UnchangedHeadTests(CommentRoundFixture):
    def checks_packet(self, *rows, threads=()):
        return save_bytes(self.storage, json.dumps(dict(gate="checks", pr=7, head=HEAD, checks=list(rows), threads=list(threads))).encode())

    def action(self, digest):
        return dict(id="now", issue=1, stage="development", status="acknowledged", inputHead=HEAD, gateEvidence=digest)

    def test_what_an_unchanged_head_still_owes_is_one_concrete_thing_or_nothing(self):
        silent = dict(name="validate", excerpt="", failing=[])
        said = dict(name="verify", excerpt="FAIL a.test.ts", failing=["FAIL a.test.ts"])
        self.assertEqual(cr.gate_owed(self.cfg, self.action(self.checks_packet(silent))), dict(nothing=True))
        owed = cr.gate_owed(self.cfg, self.action(self.checks_packet(silent, said)))
        self.assertIn("commit the fix for the failures named under checks", owed["said"])
        self.assertIn("(verify)", owed["said"])
        owed = cr.gate_owed(self.cfg, self.action(self.packet("Guard it.", "Rename it.")))
        self.assertIn("no answers.json is in your outbox with a reason for each of the 2 review comments", owed["said"])
        self.assertIsNone(cr.gate_owed(self.cfg, self.action("f" * 64)))

    def test_a_check_only_correction_the_worker_was_refused_three_times_for_is_taken_as_no_change(self):
        said = dict(name="verify", excerpt="FAIL a.test.ts", failing=["FAIL a.test.ts"])
        action = self.action(self.checks_packet(said))
        self.assertIn("said", cr.gate_owed(self.cfg, action))
        action["receiptRefusal"] = dict(reason="delivery gate correction: the head is unchanged", count=3)
        self.assertEqual(cr.gate_owed(self.cfg, action), dict(nothing=True))
        action["receiptRefusal"] = dict(reason="invalid developer head", count=3)
        self.assertIn("said", cr.gate_owed(self.cfg, action))

    def test_an_answers_file_that_does_not_reason_names_the_entries_to_fix(self):
        from kit.runtime.worker_receipts import action_area
        self.cfg["checkoutRoot"] = str(self.root / "co")
        action = self.action(self.packet("Guard it.", "Rename it."))
        action["id"] = "a" * 64
        outbox = action_area(self.cfg, action["id"]) / "outbox"
        outbox.mkdir(parents=True)
        (outbox / "answers.json").write_text(json.dumps({"1": "The comment is wrong", "2": "not an issue - cannot occur"}))
        said = cr.gate_owed(self.cfg, action)["said"]
        self.assertIn("does not answer review comment(s) 1 with a reason", said)
        self.assertNotIn("no answers.json is in your outbox", said)

    def test_the_broker_refuses_an_unchanged_head_with_what_is_missing_and_takes_one_that_owes_nothing(self):
        from kit.runtime.broker import Broker
        from kit.runtime.governor import Refused
        silent = dict(name="validate", excerpt="", failing=[])
        said = dict(name="verify", excerpt="FAIL a.test.ts", failing=["FAIL a.test.ts"])
        broker = Mock(verify_head=Mock(), premise_config=self.cfg)
        action = self.action(self.checks_packet(silent))
        Broker._verify_developer_head(broker, self.state, action, dict(head=HEAD))
        broker.verify_head.assert_called_once()
        with self.assertRaisesRegex(Refused, "delivery gate correction: the head aaaaaaaaaaaa is unchanged.*new commit on top of"):
            Broker._verify_developer_head(broker, self.state, self.action(self.checks_packet(silent, said)), dict(head=HEAD))
        with self.assertRaisesRegex(Refused, "delivery gate correction: .*write answers.json as"):
            Broker._verify_developer_head(broker, self.state, self.action(self.packet("Guard it.")), dict(head=HEAD))


class AnswersOnlyTests(CommentRoundFixture):
    def out(self, answers=None, **fields):
        digest = self.packet("Rename it.", "Harden it.")
        self.task.update(stage="development", active="now", correction=digest, gateCorrection=dict(head=HEAD, digest=digest))
        action = self.turn("now", gateEvidence=digest, **fields)
        action.update(status="acknowledged", disposition=None, inputHead=HEAD)
        cr.note_answers(self.cfg, self.store, self.state, action, dict(target="approved", head=HEAD), read=lambda cfg, key: answers)
        return digest, self.state["actions"]["now"]

    def test_a_turn_that_answers_every_comment_with_a_reason_keeps_its_head_and_goes_to_the_governor_not_to_review(self):
        for name, answers in (("a comment has no reason", {1: "not an issue - a preference"}),
                              ("a comment is said to be corrected", {1: "not an issue - x", 2: "corrected - changed"}),
                              ("nothing was written", None)):
            with self.subTest(name):
                self.assertNotIn("answersOnly", self.out(answers)[1])
                self.state["stages"]["1/development"].remove("now")
        digest, action = self.out({1: "not an issue - a preference", 2: "handled elsewhere - the guard in b.ts"})
        self.assertEqual(action["answersOnly"], {"1": "not an issue - a preference", "2": "handled elsewhere - the guard in b.ts"})
        from kit.runtime.broker import Broker
        from kit.runtime.governor import Refused
        broker = Mock(verify_head=Mock())
        Broker._verify_developer_head(broker, self.state, action, dict(head=HEAD))
        self.assertEqual((action["head"], self.task["artifact"]), (HEAD, "now"))
        with self.assertRaisesRegex(Refused, "requires a new commit.*answers.json"):
            Broker._verify_developer_head(broker, self.state, dict(action, answersOnly=None), dict(head=HEAD))
        finish_stage(self.state, 1, "now", self.state["epoch"], "approved")
        decision = self.task["gateDecision"]
        self.assertEqual((self.task["stage"], self.task["correction"], decision["reason"], decision["digest"], decision["answers"],
                          "gateCorrection" in self.task),
                         ("adjudicate-delivery-gate", None, cr.REASON, digest, action["answersOnly"], False))
        self.assertNotIn(digest, self.task["resolved"])
        from kit.runtime.review_threads import answering_actions
        self.assertEqual(answering_actions(self.state, 1, self.task, self.storage), [])
        self.turn("ordered", gateEvidence=digest, head="e" * 40)
        self.assertEqual([row[2]["id"] for row in answering_actions(self.state, 1, self.task, self.storage)], ["ordered"])
        with self.subTest("the outbox file is read by comment number"):
            (self.root / "now" / "outbox").mkdir(parents=True)
            (self.root / "now" / "outbox" / cr.FILE).write_text(json.dumps({"1": " not an issue -  x ", "note": "y", "2": 3}))
            self.assertEqual(cr.written(self.cfg, "now", area=lambda cfg, key: self.root / key), {1: "not an issue - x"})
            self.assertIsNone(cr.written(self.cfg, "gone", area=lambda cfg, key: self.root / key))


class GovernorCaseTests(CommentRoundFixture):
    def case(self, ruling, *, answers=None, close=True, passes=1):
        digest = self.packet("Rename it.", "Harden it.")
        self.task.update(stage="adjudicate-delivery-gate", gateDecision=dict(
            gate="threads", head=HEAD, digest=digest, receipt="pr1", exhausted=[], reason=cr.REASON,
            **(dict(answers=answers) if answers else dict(round=3))))
        closing = Mock(return_value=close)
        now = [1000]
        with patch.object(adj, "decide_case", return_value=ruling) as decide, patch("kit.runtime.stop_rulings.close_comment", closing), \
                patch("builtins.print") as said:
            for _ in range(passes):
                _, state = self.store.read()
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda: now[0], binding=lambda cfg: BINDING)
                now[0] += 1000
        return digest, decide, closing, said

    def test_the_governor_answers_a_round_with_a_reason_or_binds_the_developer_and_no_ruling_falls_to_the_developer(self):
        with self.subTest("answered with a reason: every comment gets it and is resolved, and the head is not reviewed again"):
            digest, decide, closing, said = self.case(dict(route="implement", choice=cr.ANSWER, criterion="AC1", closure="No defect  named."))
            packet = decide.call_args.args[3]
            facts = json.loads(packet["evidence"])
            self.assertEqual(packet["options"], [cr.ANSWER, cr.CORRECT])
            self.assertIn("round 3 of comments", facts["question"])
            self.assertEqual([row["body"] for row in json.loads(facts["gate"])["threads"]], ["Rename it.", "Harden it."])
            self.assertEqual([(call.args[:4], call.kwargs["body"]) for call in closing.call_args_list],
                             [((BINDING, 7, HEAD, f"T{n}"), f"Governor ruling for this pull request at {HEAD[:12]}: No defect named.")
                              for n in (1, 2)])
            case = self.task["commentCases"][-1]
            self.assertEqual((self.task["stage"], case["choice"], case["closed"], case["round"], "gateDecision" in self.task),
                             ("verify-task-completion", cr.ANSWER, ["T1", "T2"], 3, False))
            self.assertIn("the Governor answered 2 with a reason and the process resolved them on PR #7", said.call_args.args[0])
        with self.subTest("the developer's own reasons are confirmed and posted comment by comment"):
            _, decide, closing, _ = self.case(dict(route="implement", choice=cr.ANSWER, criterion="AC1", closure="They hold."),
                                              answers={"1": "not an issue - a preference", "2": "handled elsewhere - b.ts"})
            self.assertEqual(json.loads(decide.call_args.args[3]["evidence"])["developerAnswers"]["2"], "handled elsewhere - b.ts")
            self.assertEqual(closing.call_args_list[1].kwargs["body"],
                             f"Answered with a reason at {HEAD[:12]}, which the Governor confirmed: handled elsewhere - b.ts "
                             "The Governor's ruling: They hold.")
        with self.subTest("a comment that left the head keeps the round open: nothing is recorded as answered"):
            before = len(self.task["commentCases"])
            self.case(dict(route="implement", choice=cr.ANSWER, criterion="AC1", closure="No defect."), close=False)
            self.assertEqual((self.task["stage"], len(self.task["commentCases"])), ("adjudicate-delivery-gate", before))
        with self.subTest("correct in code: the developer is sent once, bound to the ruling"):
            self.task.pop("gateFindings", None)
            turns = dict(self.task.get("ownerTurns", {}))
            digest, _, closing, said = self.case(dict(route="implement", choice=cr.CORRECT, criterion="AC1", closure="Correct 2; 1 is a preference."))
            case = self.task["commentCases"][-1]
            self.assertEqual((self.task["stage"], self.task["correction"], self.task["gateCorrection"], self.task["gateFindings"],
                              case["choice"], closing.called),
                             ("development", digest, dict(head=HEAD, digest=digest), [digest], cr.CORRECT, False))
            self.assertEqual(self.task["ownerTurns"]["development"], turns.get("development", 0) + 1)
            self.assertIn("The Governor ruled on these comments: Correct 2; 1 is a preference. That ruling is binding", cr.ruling(self.task, digest))
            self.assertEqual(cr.ruling(self.task, "other"), "")
            self.assertIn("the Governor ruled that the developer corrects in code", said.call_args.args[0])
        with self.subTest("no ruling after its cases: the developer answers within the approved scope, and it is marked unruled"):
            digest, decide, _, said = self.case(dict(route="owner", reason="governor invocation failed"), passes=adj.GATE_CASES)
            case = self.task["commentCases"][-1]
            self.assertEqual((decide.call_count, self.task["stage"], case.get("unruled"), "choice" in case, cr.ruling(self.task, digest)),
                             (adj.GATE_CASES, "development", True, False, ""))
            self.assertIn("the Governor returned no ruling", said.call_args.args[0])


class RoundLimitTests(GovernorCaseTests):
    BOT = "copilot-pull-request-reviewer"

    def authored(self, *rows):
        return save_bytes(self.storage, json.dumps(dict(gate="threads", pr=7, head=HEAD, checks=[], numbered=True, threads=[
            dict(thread=f"T{index}", path="a.ts", line=index, body=body, number=index, author=author, **extra)
            for index, (author, body, extra) in enumerate(rows, 1)])).encode())

    def decide(self, digest, *, passes=1, **fields):
        self.task.update(stage="adjudicate-delivery-gate", gateDecision=dict(
            gate="threads", head=HEAD, digest=digest, receipt="pr1", exhausted=[], reason=cr.REASON, **fields))
        closing = Mock(return_value=True)
        now = [1000]
        with patch.object(adj, "decide_case", return_value=dict(route="owner", reason="governor invocation failed")) as decide, \
                patch("kit.runtime.stop_rulings.close_comment", closing), patch("builtins.print") as said:
            for _ in range(passes):
                _, state = self.store.read()
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda: now[0], binding=lambda cfg: BINDING)
                now[0] += 1000
        return decide, closing, said

    def test_only_an_automated_reviewers_comment_is_ended_by_the_limit_and_only_when_a_reason_stands(self):
        bot, person, finding = dict(author=self.BOT, body="Harden."), dict(author="someone", body="Harden."), dict(author=self.BOT, body="[R1] Harden.")
        decision = dict(digest="d", head=HEAD)
        self.assertEqual([cr.automated(row) for row in (bot, person, finding, dict(body="x"))], [True, False, False, False])
        self.assertIsNone(cr.ending(self.task, decision, [bot], cr.LIMIT))
        self.assertTrue(cr.ending(self.task, decision, [bot, bot], cr.LIMIT + 1)["bound"])
        for rows in ([bot, person], [finding]):
            self.assertIsNone(cr.ending(self.task, decision, rows, cr.LIMIT + 1))
        self.assertIsNone(cr.ending(self.task, decision, [bot], 3, forced=True))
        self.task["commentCases"] = [dict(digest="d", head=HEAD, unruled=True, round=3)]
        self.assertIsNone(cr.ending(self.task, dict(decision, answers={}), [bot], 3, forced=True))
        self.assertEqual(cr.ending(self.task, dict(decision, answers={"1": "not an issue - x"}), [bot], 3, forced=True)["choice"], cr.ANSWER)
        self.assertEqual(cr.ending(self.task, dict(decision, answers={"1": "not an issue - x"}), [finding], 3, forced=True)["final"], True)

    def test_the_round_after_the_limit_answers_an_automated_reviewers_threads_on_the_train_too_and_asks_nobody(self):
        digest = self.authored((self.BOT, "Harden.", {}), (self.BOT, "Rename.", dict(train=dict(pr=9))))
        decide, closing, said = self.decide(digest, round=cr.LIMIT + 1)
        self.assertFalse(decide.called)
        self.assertEqual([(call.args[:4], "recorded reason" in call.kwargs["body"]) for call in closing.call_args_list],
                         [((BINDING, 7, HEAD, "T1"), True), ((BINDING, 9, None, "T2"), True)])
        case = self.task["commentCases"][-1]
        self.assertEqual((self.task["stage"], case["choice"], case["bound"], case["closed"], "gateDecision" in self.task),
                         ("verify-task-completion", cr.ANSWER, True, ["T1", "T2"], False))
        self.assertIn("the round limit ended it: 2 comments answered with a recorded reason and resolved on PR #7", said.call_args.args[0])

    def test_the_same_threads_on_the_same_head_are_not_sent_to_a_developer_again_after_the_governor_gave_no_ruling(self):
        reasons = {"1": "not an issue - a preference"}
        with self.subTest("the live shape: an automated reviewer's comment, a round of passes with no ruling, the reason stands"):
            digest = self.authored((self.BOT, "Harden.", {}))
            self.task["commentCases"] = [dict(digest=digest, head=HEAD, unruled=True, round=3)]
            decide, closing, _ = self.decide(digest, passes=adj.GATE_CASES, answers=reasons)
            self.assertEqual((decide.call_count, self.task["stage"], len(self.task["commentCases"]), self.task.get("correction")),
                             (adj.GATE_CASES, "verify-task-completion", 2, None))
            self.assertEqual(closing.call_args.kwargs["body"].split(": ")[0], f"Answered with a reason at {HEAD[:12]}")
        with self.subTest("a delivery review's finding is settled as a correction in code: nobody is parked, no answer is taken again"):
            digest = self.authored(("a11smiles", "[R2] Harden.", {}))
            self.task["commentCases"] = [dict(digest=digest, head=HEAD, unruled=True, round=3)]
            decide, closing, _ = self.decide(digest, passes=adj.GATE_CASES, answers=reasons)
            self.assertEqual((self.task["stage"], closing.called, self.task["correction"], cr.final(self.task, digest)),
                             ("development", False, digest, True))
            self.assertIn("The process settled these comments", cr.ruling(self.task, digest))
            turn = dict(id="now", issue=1, stage="development", status="acknowledged", inputHead=HEAD, gateEvidence=digest)
            self.state["actions"]["now"] = turn
            self.state["stages"]["1/development"].append("now")
            self.task.update(active="now", publication=dict(pr=7, head=HEAD))
            cr.note_answers(self.cfg, self.store, self.state, turn, dict(target="approved", head=HEAD),
                            read=lambda cfg, key: {1: "not an issue - a preference"})
            self.assertNotIn("answersOnly", self.state["actions"]["now"])
            said = cr.gate_owed(self.cfg, turn, settled=True)["said"]
            self.assertIn("an answers-only result is refused", said)
            from kit.runtime.broker import Broker
            from kit.runtime.governor import Refused
            broker = Mock(verify_head=Mock(), premise_config=self.cfg)
            with self.assertRaisesRegex(Refused, "answers-only result is refused"):
                Broker._verify_developer_head(broker, self.state, turn, dict(head=HEAD))
            self.task["commentCases"].append(dict(digest=digest, head=HEAD, unruled=True, round=4))
            self.assertIsNone(cr.owed(self.state, 1, self.task, dict(head=HEAD, threads=[1]), digest, self.storage))
        with self.subTest("a round already ruled on the same head is not opened as another one"):
            self.task.update(active=None)
            self.task.pop("gateDecision", None)
            self.task["commentCases"] = [dict(digest="d", head=HEAD, round=3, choice=cr.CORRECT, statement="x")]
            self.task["resolved"] = []
            self.turn("r1", gateEvidence=self.packet("a"), head="b" * 40)
            self.turn("r2", gateEvidence=self.packet("b"), head="c" * 40)
            self.assertIsNone(cr.owed(self.state, 1, self.task, dict(head=HEAD, threads=[1]), "d", self.storage))
            self.assertTrue(cr.owed(self.state, 1, self.task, dict(head=HEAD, threads=[1]), "e", self.storage))


class UnrulableRoundTests(RoundLimitTests):
    def test_automated_threads_seen_before_on_the_same_head_are_still_opened_for_the_round_limit_to_end_them(self):
        # Live shape: Task #793, two Copilot threads, the same digest and head in every round, the developer's handoff
        # refused until the Task was stopped: past the limit the round must still reach the process's bound.
        digest = self.authored((self.BOT, "Harden.", {}), (self.BOT, "Rename.", {}))
        for n in (1, 2, 3):
            self.turn(f"t{n}", gateEvidence=digest, head=HEAD)
        self.turn("t4", gateEvidence=digest, head=HEAD)
        self.turn("t5", gateEvidence=digest, head=HEAD)
        self.task["commentCases"] = [dict(digest=digest, head=HEAD, unruled=True, round=n) for n in (1, 2, 3)]
        packet = dict(head=HEAD, threads=[dict(author=self.BOT, body="x")] * 2)
        self.assertIsNone(cr.owed(self.state, 1, self.task, dict(packet, threads=[dict(author="someone", body="x")]), digest, self.storage))
        change = cr.owed(self.state, 1, self.task, packet, digest, self.storage)
        self.assertEqual((change["stage"], change["gateDecision"]["round"]), ("adjudicate-delivery-gate", cr.LIMIT + 1))
        self.task.update(change)
        decide, closing, _ = self.decide(digest, round=cr.LIMIT + 1)
        self.assertEqual((decide.called, len(closing.call_args_list), self.task["stage"]), (False, 2, "verify-task-completion"))

    def test_a_governor_ruling_to_correct_after_the_limit_is_final_and_before_it_is_not(self):
        digest = self.authored(("someone", "Harden.", {}))
        for count, final in ((cr.LIMIT, False), (cr.LIMIT + 1, True)):
            row = cr.record(self.task, dict(digest=digest, head=HEAD), dict(route="implement", choice=cr.CORRECT, closure="Do x."), count, 1)
            self.assertEqual(bool(row.get("final")), final)
        self.assertIn("The process settled these comments", cr.ruling(self.task, digest))

    def test_thirty_pushes_that_each_draw_new_copilot_comments_end_with_every_thread_resolved_and_nobody_parked(self):
        resolved, stages = [], set()
        closing = Mock(return_value=True)
        refuse = dict(route="owner", reason="governor invocation failed")
        for push in range(30):
            digest = self.authored((self.BOT, f"Comment of push {push}.", {}))
            _, state = self.store.read()
            count = cr.rounds(state, 1, self.task, self.storage)
            if cr.owed(state, 1, self.task, dict(head=HEAD, threads=[dict(author=self.BOT, body="x")], checks=[]), digest, self.storage) is None:
                self.turn(f"t{push}", gateEvidence=digest, head=HEAD)  # a developer turn answers it
                continue
            self.task.update(stage="adjudicate-delivery-gate", gateDecision=dict(
                gate="threads", head=HEAD, digest=digest, receipt="pr1", exhausted=[], reason=cr.REASON, round=count + 1))
            now = [1000]
            with patch.object(adj, "decide_case", return_value=refuse), patch("kit.runtime.stop_rulings.close_comment", closing), \
                    patch("builtins.print"):
                for _ in range(adj.GATE_CASES + 1):
                    _, state = self.store.read()
                    if "gateDecision" not in self.task:
                        break
                    adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda: now[0], binding=lambda cfg: BINDING)
                    now[0] += 1000
            stages.add(self.task["stage"])
            if self.task["stage"] == "development":  # the developer is sent it once; its turn settles
                self.turn(f"d{push}", gateEvidence=digest, head=HEAD)
                self.task.update(stage="verify-task-completion", correction=None)
                self.task.pop("gateCorrection", None)
            if closing.call_count > len(resolved):
                resolved.append(push)
        self.assertNotIn("owner-decision", stages)
        self.assertTrue(all(p in resolved for p in range(cr.LIMIT + 1, 30)), resolved)


class CorrectionBriefTest(unittest.TestCase):
    def test_the_brief_gives_one_correction_push_rule_and_not_the_old_real_defect_rule(self):
        self.assertIn("One correction push answers every open comment. Re-run \"Before every push\" on the whole diff. "
                      "When a comment shows a class of defect, find every other instance in the diff and fix them in the same push.", cr.BRIEF)
        self.assertNotIn("names a real defect", cr.BRIEF)
        self.assertNotIn("change code only where", cr.BRIEF)


if __name__ == "__main__":
    unittest.main()
