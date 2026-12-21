"""Work an owner's answer needs outside its Task is reported, filed as its own Task and made the Task's blocker."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import question_hold
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from test_question_hold import BINDING, Store, asking

BODY = "### Outcome\n\nSign-in returns the user.\n\n### Acceptance criteria\n\n- [ ] 1. The verify response carries user id and role.\n\n### Scope\n\n`services/auth/verify.py` only.\n"


def answered():
    """Issue 7 carries the owner's answer to Question 518 and waits for nothing."""
    state = asking()
    state["tasks"]["7"]["active"] = None
    state["actions"]["c1"].update(status="settled", disposition="revision-required")
    state["productQuestions"]["q"].update(applied=True, answer="d" * 64)
    return state


def resumed(state, task):
    """The owner resumes parked issue 7."""
    from kit.runtime import owner_stop
    owner_stop.resume(state, 7, task)


class AnswerScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(machine="m", project="r", witness=str(Path(self.tmp.name) / "w.json"), worktree=self.tmp.name)

    def test_a_report_is_a_scope_gap_only_by_its_title_on_a_task_that_carries_an_answer(self):
        state = answered()
        self.assertTrue(question_hold.scope_report(state, 7, dict(title=" Answer scope: sign-in returns the user")))
        self.assertFalse(question_hold.scope_report(state, 7, dict(title="Flaky test")))
        self.assertFalse(question_hold.scope_report(asking(), 7, dict(title="Answer scope: x")))
        for word in ("process-worker incidental", "Answer scope: ", "holds this Task"):
            self.assertIn(word, question_hold.SCOPE_REPORT)

    def test_the_filing_session_reads_the_question_answer_task_requirement_and_every_open_task(self):
        state = answered()
        issues = {7: dict(number=7, title="Web", body="web only"), 3: dict(number=3, title="Req", body="r", state="open", type=dict(name="Requirement"))}
        def read(args):
            path = args[-1]
            if path.endswith("/issues/7/parent"):
                return issues[3]
            if path.endswith("/issues/3/parent"):
                return dict(number=1)
            if path.endswith("/issues/7"):
                return issues[7]
            if "sub_issues" in path:
                return [[dict(number=7, title="Web", body="b", state="open", type=dict(name="Task")), dict(number=518, title="Q", body="", state="open", type=dict(name="Question"))]]
            return [[dict(number=7, title="Web", body="b", type=dict(name="Task")),
                     dict(number=546, title="Return consent inputs from the sign-in user lookup", body="verify " + "x" * 900, type=dict(name="Task")),
                     dict(number=600, title="Tune the map tiles", body="unrelated", type=dict(name="Task")),
                     dict(number=3, title="Req", body="r", type=dict(name="Requirement"))]]
        report = dict(title="Answer scope: sign-in verify returns user", observed="the verify response lacks the user", outcome="sign-in returns id and role")
        item = dict(state["productQuestions"]["q"], digest=save_bytes(Path(self.cfg["witness"]).with_suffix(".incidental-evidence"), json.dumps(report).encode()))
        size = Mock(return_value=dict(overLimit=False))
        with patch("kit.runtime.product_questions.report_for", lambda cfg, row: dict(title="Where", body="Q body", parent=3)), \
                patch.object(question_hold, "answers_for", lambda cfg, state, issue: ["Option 2."]):
            packet = question_hold.scope_packet(self.cfg, state, BINDING, item, read=read, size=size)
        size.assert_called_once_with(BINDING, 3, adding="new")
        self.assertEqual((packet["feature"], packet["requirement"]["full"]), (1, False))
        self.assertEqual((packet["task"]["number"], packet["requirement"]["number"], [row["number"] for row in packet["requirement"]["tasks"]]), (7, 3, [7]))
        self.assertEqual((packet["questions"], packet["answers"]), ([dict(title="Where", body="Q body")], ["Option 2."]))
        self.assertEqual(packet["openTasks"], [dict(number=546, title="Return consent inputs from the sign-in user lookup"), dict(number=600, title="Tune the map tiles")])
        self.assertEqual([(row["number"], len(row["body"])) for row in packet["shortlisted"]], [(546, 907)])
        self.assertEqual(question_hold.shortlist("nothing shared here", [dict(number=1, title="Other", body="words")]), set())
        issues[3]["state"] = "closed"
        with self.assertRaises(Refused):
            question_hold.scope_packet(self.cfg, state, BINDING, item, read=read, size=size)

    def test_a_filing_names_an_existing_open_task_or_gives_one_task_with_criteria(self):
        packet = dict(finding="f", answerScope=dict(openTasks=[dict(number=546)], requirement=dict(full=False)), context=dict(milestones=["MVP1"], labels=["api", "auth"]))
        action = dict(cause="f")
        question_hold.verify_scope(packet, action, dict(finding="f", existing=546, why="its criterion 2 returns the user"), "approved")
        question_hold.verify_scope(packet, action, dict(finding="f", milestone="MVP1", labels=["api"], tasks=[dict(title="Return user", body=BODY), dict(title="Share user", body=BODY, labels=["auth"], after=[1])]), "approved")
        several = lambda *tasks: dict(finding="f", milestone="MVP1", labels=["api"], tasks=list(tasks))
        one = dict(title="T", body=BODY)
        for reason, spec in (("six Tasks", several(*(dict(one, title=f"T{n}") for n in range(6)))), ("no Task", several()),
                             ("the same title twice", several(one, dict(one))), ("after itself", several(dict(one, after=[1]))),
                             ("an unregistered label", several(dict(one, labels=["web"]))), ("the old single shape", dict(finding="f", milestone="MVP1", labels=["api"], task=one))):
            with self.subTest(reason=reason), self.assertRaises(Refused):
                question_hold.verify_scope(packet, action, spec, "approved")
        with self.assertRaisesRegex(Refused, "takes only 1 more Tasks"):
            question_hold.verify_scope(dict(packet, answerScope=dict(packet["answerScope"], requirement=dict(full=False, room=1))), action, several(one, dict(one, title="U")), "approved")
        for label, spec, outcome in (("not approved", dict(finding="f", existing=546, why="w"), "revision-required"),
                                     ("unknown task", dict(finding="f", existing=9, why="w"), "approved"),
                                     ("another finding", dict(finding="g", existing=546, why="w"), "approved"),
                                     ("no criteria", dict(finding="f", milestone="MVP1", labels=["api"], tasks=[dict(title="T", body="text")]), "approved"),
                                     ("unknown label", dict(finding="f", milestone="MVP1", labels=["web"], tasks=[dict(title="T", body=BODY)]), "approved"),
                                     ("debt shape", dict(finding="f", feature=1, milestone="MVP1", labels=["api"], requirement={}, tasks=[]), "approved")):
            with self.subTest(label), self.assertRaises(Refused):
                question_hold.verify_scope(packet, action, spec, outcome)
        packet["answerScope"]["requirement"]["full"] = True
        question_hold.verify_scope(packet, action, dict(finding="f", existing=546, why="covers it"), "approved")
        with self.assertRaises(Refused):
            question_hold.verify_scope(packet, action, dict(finding="f", milestone="MVP1", labels=["api"], tasks=[dict(title="T", body=BODY)]), "approved")

    def filed(self, spec, **options):
        state = answered()
        digest = save_bytes(Path(self.cfg["witness"]).with_suffix(".incidental-evidence"), json.dumps(spec).encode())
        state["incidentalFindings"] = {"f": dict(issue=7, source="c1", status="ready-to-file", digest="e" * 64, assessment=digest, answerScope=True)}
        store = Store(state)
        with patch("kit.runtime.pull_review.review_checkout") as checkout:
            checkout.return_value.__enter__.return_value = dict(root=self.tmp.name)
            options.setdefault("measure", lambda binding, parent, adding: dict(proposedCount=4))
            number = question_hold.file_scope(self.cfg, store, BINDING, "f", lambda: True, read=lambda args: dict(number=3), **options)
        return store.state, number

    def test_the_missing_task_is_filed_under_the_requirement_or_reused_and_recorded_as_the_blocker(self):
        write, link = Mock(return_value=900), Mock()
        spec = dict(finding="f", milestone="MVP1", labels=["api"], tasks=[dict(title="Return user", body=BODY)])
        state, number = self.filed(spec, write=write, child=lambda binding, parent, body: None, link=link)
        self.assertEqual((number, write.call_args.args[1:]), (900, ("f", dict(milestone="MVP1", labels=["api"]), "Task", 3, spec["tasks"][0])))
        link.assert_called_once_with(BINDING, "blocked-by", 7, 900, answer=True)
        self.assertEqual((state["tasks"]["7"]["answerBlockers"], state["incidentalFindings"]["f"]["status"], state["incidentalFindings"]["f"]["number"]), ([900], "filed", 900))
        # the Task may join a Requirement of the current iteration: the creation check finds it as the settled answer Task
        self.assertEqual(state["incidentalFindings"]["f"]["scopeParent"], 3)
        self.assertTrue(question_hold.answer_task(self.cfg, state, 3, dict(title="Return user", body=BODY + "\n")))
        for parent, title in ((4, "Return user"), (3, "Return more")):
            self.assertFalse(question_hold.answer_task(self.cfg, state, parent, dict(title=title, body=BODY)))
        write = Mock()
        state, number = self.filed(spec, write=write, child=lambda binding, parent, body: 901, link=Mock())
        write.assert_not_called()
        self.assertEqual((number, state["tasks"]["7"]["answerBlockers"]), (901, [901]))
        state, number = self.filed(dict(finding="f", existing=546, why="covers it"), write=write, link=Mock(side_effect=Refused("another Requirement")))
        finding = state["incidentalFindings"]["f"]
        self.assertEqual((number, state["tasks"]["7"]["answerBlockers"], finding["status"], finding["linkRefused"]), (546, [546], "filed", "another Requirement"))
        state, number = self.filed(dict(finding="f", notFiled="in scope after all"), write=write, link=link)
        self.assertEqual((state["incidentalFindings"]["f"]["notFiled"], "answerBlockers" in state["tasks"]["7"]), ("in scope after all", False))

    def test_a_full_requirement_sends_the_work_to_a_new_requirement_whose_tasks_then_block_the_task(self):
        spec = dict(finding="f", feature=1, milestone="MVP1", labels=["debt"], requirement=dict(title="R", body="b"), tasks=[dict(title="T", body=BODY)])
        with patch("kit.runtime.debt_filing.advance_filing") as ordinary:
            state, _ = self.filed(spec, write=Mock(side_effect=AssertionError("the full Requirement is never written to")))
        self.assertEqual(ordinary.call_args.args[3], "f")
        self.assertNotIn("answerBlockers", state["tasks"]["7"])
        state["incidentalFindings"]["f"].update(status="filed", requirement=950, tasks=[951])
        store, link = Store(state), Mock()
        self.assertTrue(question_hold.adopt_filed(store, store.read()[1], lambda: True, BINDING, link))
        link.assert_called_once_with(BINDING, "blocked-by", 7, 951, answer=True)
        self.assertEqual((store.state["tasks"]["7"]["answerBlockers"], store.state["incidentalFindings"]["f"]["blocking"]), ([951], [951]))
        self.assertFalse(question_hold.adopt_filed(store, store.read()[1], lambda: True, BINDING, link))

    def test_a_recorded_blocker_holds_the_task_ends_its_turn_and_is_selected_first(self):
        state = answered()
        state["tasks"]["7"]["answerBlockers"] = [546]
        report = lambda binding, issue: dict(relationships=[])
        opened = dict(state="open")
        self.assertEqual(question_hold.open_task_blockers(BINDING, 7, report, recorded=[546], read=lambda args: opened), [546])
        opened["state"] = "closed"
        self.assertEqual(question_hold.open_task_blockers(BINDING, 7, report, recorded=[546], read=lambda args: opened), [])
        state["tasks"]["7"]["active"] = "c1"
        state["actions"]["c1"].update(status="acknowledged", disposition=None)
        store, run = Store(state), Mock()
        with patch("kit.runtime.worker_receipts.release_worker_grant"), patch("kit.runtime.worker_receipts.action_area"):
            self.assertTrue(question_hold.end_active(self.cfg, store, store.read()[1], lambda: True, "7", clock=lambda: 9, run=run))
        self.assertEqual((store.state["actions"]["c1"]["disposition"], store.state["tasks"]["7"]["active"], run.call_args.args[0]), ("interrupted", None, ["hc", "kill", "w1"]))
        self.assertEqual(question_hold.task_blockers(store.state), [])
        question_hold.hold_on_tasks(store.state, 7, store.state["tasks"]["7"], [546], 10)
        self.assertEqual(question_hold.task_blockers(store.state), [546])

    def test_an_answer_reaches_a_task_parked_for_another_reason_and_binds_it_when_that_park_ends(self):
        from kit.runtime import owner_stop
        state = asking(stage="owner-decision")
        task = state["tasks"]["7"]
        task["active"] = None
        state["actions"]["c1"].update(status="settled", disposition="exhausted", ordinal=5)
        task["ownerDecision"] = dict(stage="conformance", resume="conformance", receipt="c1", reason="x", ask=True, at=1)
        self.assertTrue(question_hold.apply_answer(state, "q", "d" * 64, 5))
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["resume"], task["ownerReopened"], task["ownerTurns"]["conformance"], state["productQuestions"]["q"]["applied"]),
                         ("owner-decision", "conformance", ["c1"], 2, True))
        state["actions"]["c1"].update(finding="f" * 64, inputHead="h" * 40)
        task["reviewStop"] = dict(stage="conformance", receipt="c1", finding="f" * 64)
        self.assertIsNone(owner_stop.closed_rejection(state, task))
        resumed(state, task)
        self.assertEqual((task["stage"], "c1" in task["ownerReopened"], bool(task["slotWait"])), ("conformance", True, True))
        self.assertEqual((state["actions"]["c1"]["disposition"], state["actions"]["c1"]["lastTurn"]), ("revision-required", True))
        state["actions"]["c1"]["disposition"] = "exhausted"
        self.assertEqual(owner_stop.closed_rejection(state, task)["id"], "c1")


if __name__ == "__main__":
    unittest.main()


class FullRequirementTests(unittest.TestCase):
    """Live shape: Task #480's answer to #821 needs a Task and its Requirement #479 holds 13. The filing cannot be made, nobody
    is asked about it, and the Task waited on it for good."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(machine="m", project="r", witness=str(Path(self.tmp.name) / "w.json"), worktree=self.tmp.name)

    def test_a_full_requirement_asks_the_owner_one_question_and_the_held_task_waits_on_it_until_it_is_answered(self):
        write = Mock()
        spec = dict(finding="f", milestone="MVP1", labels=["api"], tasks=[dict(title="Return user", body=BODY)])
        state = answered()
        state["tasks"]["7"].update(stage="owner-decision", ownerDecision=dict(waitsOnFiling="f", waitsOnTasks=[], reason="it waits on the Task being filed"))
        digest = save_bytes(Path(self.cfg["witness"]).with_suffix(".incidental-evidence"), json.dumps(spec).encode())
        state["incidentalFindings"] = {"f": dict(issue=7, source="c1", status="ready-to-file", digest="e" * 64, assessment=digest, answerScope=True)}
        from test_question_hold import Store
        store = Store(state)
        measure = lambda binding, parent, adding: dict(proposedCount=14)
        with patch("kit.runtime.pull_review.review_checkout"):
            for _ in range(2):
                question_hold.file_scope(self.cfg, store, BINDING, "f", lambda: True, read=lambda args: dict(number=3), write=write,
                                         child=lambda *a: None, link=Mock(), measure=measure)
        write.assert_not_called()
        asked = [row for row in store.state["productQuestions"].values() if row["status"] == "pending" and row["issue"] == 7 and "source" in row and row["source"] == "f"]
        self.assertEqual(len(asked), 1, "one Question however many passes")
        finding = store.state["incidentalFindings"]["f"]
        self.assertEqual(finding["status"], "asked-owner")
        self.assertIn("Requirement #3, which has 13 Tasks", store.state["tasks"]["7"]["ownerDecision"]["reason"])
        self.assertEqual(question_hold.release_asked(self.cfg, store, store.state, lambda: True), [])
        store.state["productQuestions"][finding["asked"]].update(applied=True)
        self.assertEqual(question_hold.release_asked(self.cfg, store, store.state, lambda: True), ["f"])
        self.assertEqual(store.state["incidentalFindings"]["f"]["status"], "filed")
        self.assertIsNone(question_hold.scope_pending(store.state, 7))
