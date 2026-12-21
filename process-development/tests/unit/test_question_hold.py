"""A Task that raised a product Question is held until the owner's answer is recorded, then resumes bound by it."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import owner_stop, question_hold
from kit.runtime.dispatch import new_state
from kit.runtime.plans import save_bytes
from kit.runtime.question_hold import QuestionHolds, held, held_issues, prompt_sweep, without_held

HEAD = "h" * 40
BINDING = dict(slug="r", project=dict(productOwnerLogin="po"))
ASKED = [dict(number=518, title="Where does the web app get the user", url="https://github.com/r/issues/518")]


class Store:
    def __init__(self, state):
        self.state, self.writes = state, 0

    def read(self):
        return self.writes, copy.deepcopy(self.state)

    def append(self, tip, state):
        self.state, self.writes = copy.deepcopy(state), self.writes + 1
        return self.writes


def asking(stage="conformance", status="filed"):
    """Issue 7 delivered a head, then its conformance reviewer filed Question 518 during its turn."""
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="m", terminal="t1"))
    state["actions"].update(
        d1=dict(id="d1", issue=7, stage="development", ordinal=1, status="settled", epoch=1, disposition="approved", head=HEAD),
        c1=dict(id="c1", issue=7, stage="conformance", ordinal=1, status="acknowledged", epoch=1, inputHead=HEAD, terminal="w1"),
        lead=dict(id="lead", issue=7, stage="issue-team", epoch=1, status="acknowledged"))
    state["stages"].update({"7/development": ["d1"], "7/conformance": ["c1"]})
    state["issueTeams"] = {"7": "lead"}
    state["tasks"] = {"7": dict(stage=stage, active="c1", artifact="d1", criteria=["AC1"], approvedPlan="p")}
    state["productQuestions"] = {"q": dict(issue=7, source="c1", status=status, digest="e" * 64, number=518, parent=3)}
    return state


def seated(state):
    """The Tasks that hold a team slot when no worker terminal is open."""
    from kit.runtime import director
    return director.occupied_issues(state, set())


class QuestionHoldTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(machine="m", project="r", witness=str(Path(self.tmp.name) / "w.json"), worktree=self.tmp.name)
        described = patch.object(question_hold, "describe", lambda cfg, state, rows: ASKED)
        described.start()
        self.addCleanup(described.stop)

    def sweep(self, store, **options):
        options.setdefault("write", Mock())
        options.setdefault("read", lambda args: dict(body="### What it blocks\n\n#7\n"))
        with patch("kit.runtime.worker_receipts.release_worker_grant"), patch("kit.runtime.worker_receipts.action_area"):
            return question_hold.advance(self.cfg, store, BINDING, store.read()[1], lambda: True,
                                         run=options.pop("run", Mock()), clock=lambda: 50, **options)

    def test_a_filed_question_ends_the_turn_uncharged_links_the_blocker_and_holds_the_whole_task(self):
        store, write, run = Store(asking()), Mock(), Mock()
        self.assertEqual(held_issues(store.state), {7})
        self.sweep(store, write=write, run=run)
        action, task = store.state["actions"]["c1"], store.state["tasks"]["7"]
        write.assert_called_once_with(BINDING, "blocked-by", 7, 518)
        self.assertEqual(run.call_args.args[0], ["hc", "kill", "w1"])
        self.assertEqual((action["status"], action["disposition"], task["active"]), ("settled", "interrupted", None))
        self.assertTrue(action["idleClosed"]["question"])  # the turn is closed for a Question: test_refunded_turns counts it refunded
        self.assertFalse(held(task))
        self.sweep(store, write=write)
        own, lead = store.state["tasks"]["7"]["ownerDecision"], store.state["actions"]["lead"]
        self.assertEqual((store.state["tasks"]["7"]["stage"], own["resume"], own["waitsOn"]), ("owner-decision", "conformance", [518]))
        self.assertEqual((lead["status"], lead["disposition"], write.call_count), ("settled", "owner-decision", 1))
        self.assertFalse(self.sweep(store, write=write))
        for label, change in (("not filed yet", lambda s: s["productQuestions"]["q"].update(status="pending")),
                              ("already landed", lambda s: s.update(landedTasks={"7": {}})),
                              ("answer applied", lambda s: s["productQuestions"]["q"].update(applied=True))):
            with self.subTest(label):
                other = asking()
                change(other)
                self.assertEqual(held_issues(other), set())

    def test_the_notice_and_the_alert_name_the_question_and_ask_no_decision(self):
        state = asking()
        task = state["tasks"]["7"]
        task["active"] = None
        self.assertTrue(question_hold.hold(state, 7, task, ASKED, 9))
        own = task["ownerDecision"]
        text = owner_stop.notice(own)
        self.assertIn("- Question #518: Where does the web app get the user (https://github.com/r/issues/518)", text)
        self.assertNotIn("five more turns", text)
        packet = question_hold.alert(state, 7, task, own)
        self.assertEqual((packet["options"], packet["action"]), (["noted"], "owner-stop/" + own["receipt"]))
        self.assertIn('Task #7 waits on Question #518 "Where does the web app get the user" https://github.com/r/issues/518',
                      packet["evidence"])
        title, text = question_hold.alert_text(7, packet)
        self.assertEqual(title, "Task #7 waits on your answer to a Question")
        self.assertTrue(text.startswith("Task #7 waits on Question #518") and "\n" not in text)
        rec = dict(issue=7)
        owner_stop.apply(state, rec, dict(action=packet["action"], options=["noted"]), task, "noted")
        self.assertTrue(rec["applied"] and held(task))
        self.assertIsNone(owner_stop.refundable(state, 7, task))
        parked = asking()
        parked["tasks"]["7"].update(stage="owner-decision", active=None)
        self.assertFalse(question_hold.hold(parked, 7, parked["tasks"]["7"], ASKED, 9))

    def test_a_recorded_answer_binds_the_task_unblocks_it_and_returns_delivered_work_to_conformance(self):
        state = asking(stage="verify-task-completion")
        state["tasks"]["7"]["active"] = None
        state["actions"]["c1"].update(status="settled", disposition="approved")
        question_hold.hold(state, 7, state["tasks"]["7"], ASKED, 9)
        state["productQuestions"]["q"]["linked"] = True
        archive = Path(self.cfg["witness"]).with_suffix(".question-evidence")
        packet = dict(issue=518, parent=3, title="Where", answer=dict(id=99, body="Option 2. Return user from sign-in."))
        state["actions"]["s1"] = dict(id="s1", issue=518, stage="question-sweep", status="settled", epoch=1,
                                      evidence=save_bytes(archive, json.dumps(packet).encode()))
        store, write = Store(state), Mock()
        self.assertFalse(self.sweep(store, write=write))
        store.state["questionPublications"] = {"518": dict(action="s1", destination="Resolved")}
        self.assertTrue(self.sweep(store, write=write))
        task, row = store.state["tasks"]["7"], store.state["productQuestions"]["q"]
        write.assert_called_once_with(BINDING, "unblock", 7, 518)
        self.assertEqual((task["stage"], task["ownerReopened"], task["ownerTurns"]["conformance"], "ownerDecision" in task),
                         ("conformance", ["c1"], 2, False))
        self.assertEqual((row["applied"], row["unlinked"], store.state["actions"]["lead"]["disposition"]), (True, True, "interrupted"))
        answers = question_hold.answers_for(self.cfg, store.state, 7)
        self.assertEqual(len(answers), 1)
        self.assertIn("binding requirement", answers[0])
        self.assertTrue(answers[0].endswith("The owner's words: Option 2. Return user from sign-in."))
        self.assertIn("filed as its own Task under #3 that blocks this one", answers[0])
        from kit.runtime.directions import effective
        self.assertEqual(len(effective(self.cfg, store.state, 7, "conformance/" + "a" * 64)), 1)
        self.assertEqual(effective(self.cfg, store.state, 8, "conformance"), [])
        self.assertEqual(held_issues(store.state), set())

    def test_the_question_lists_the_task_it_blocks_before_the_tracker_link_is_written(self):
        body = "<!-- process-question:t -->\n\n### Question\n\nWhere?\n\n### What it blocks\n\n#157 (criterion 1 only).\n\n### Context\n\n- Parent: #32\n"
        fixed = question_hold.declared_body(body, 157)
        self.assertEqual(fixed, body.replace("#157 (criterion 1 only).", "#157"))
        self.assertIsNone(question_hold.declared_body(fixed, 157))
        self.assertIn("### What it blocks\n\n#5 #160\n\n### Context", question_hold.declared_body(body.replace("#157 (criterion 1 only).", "#5"), 160))
        self.assertTrue(question_hold.declared_body("### Question\n\nWhere?\n", 9).endswith("### What it blocks\n\n#9\n"))
        state = asking()
        state["tasks"]["7"]["active"] = None
        store, write = Store(state), Mock()
        self.sweep(store, write=write, read=lambda args: dict(body="### What it blocks\n\nnothing\n"))
        self.assertEqual([call.args[1:] for call in write.call_args_list], [("body", 518, "-"), ("blocked-by", 7, 518)])
        self.assertEqual(write.call_args_list[0].kwargs, dict(text="### What it blocks\n\n#7\n\n"))
        self.assertTrue(store.state["productQuestions"]["q"]["linked"])
        from kit.runtime.dispatch import Refused
        refused = Store(asking())
        self.sweep(refused, write=Mock(side_effect=Refused("no")), read=lambda args: dict(body=""))
        self.assertEqual(refused.state["productQuestions"]["q"]["linkRefused"], "no")

    def test_a_closed_question_gives_the_owners_own_comment_or_keeps_the_task_held_and_asks_again(self):
        state = asking(stage="development")
        state["tasks"]["7"].update(active=None, artifact=None)
        question_hold.hold(state, 7, state["tasks"]["7"], ASKED, 9)
        state["tasks"]["7"]["ownerDecision"].update(noticed=True, question="k")
        first = state["tasks"]["7"]["ownerDecision"]["receipt"]
        notes = [[dict(id=1, updated_at="1", html_url="u1", user=dict(login="PO"), body="<!-- process-question-review:x -->\nClosed."),
                  dict(id=2, updated_at="2", html_url="u2", user=dict(login="dev"), body="I think option 1")]]
        store = Store(state)
        with patch("kit.runtime.product_questions.report_for", lambda cfg, row: dict(title="Where")):
            self.assertTrue(self.sweep(store, closed={518}, read=lambda args: notes if "--paginate" in args else dict(body="### What it blocks\n\n#7\n")))
            own = store.state["tasks"]["7"]["ownerDecision"]
            self.assertEqual((own["waitsOn"], own["closed"], own["ask"], "noticed" in own, "question" in own, own["receipt"] == first),
                             ([518], True, True, False, False, False))
            self.assertIn("closed without an answer from you", owner_stop.notice(own))
            self.assertIn("closed without an answer from you", question_hold.alert(store.state, 7, store.state["tasks"]["7"], own)["evidence"])
            self.assertFalse(self.sweep(store, closed={518}, read=lambda args: notes if "--paginate" in args else dict(body="### What it blocks\n\n#7\n")))
            notes[0].append(dict(id=3, updated_at="3", html_url="u3", user=dict(login="po"), body="Fail the build."))
            self.assertTrue(self.sweep(store, closed={518}, read=lambda args: notes if "--paginate" in args else dict(body="### What it blocks\n\n#7\n")))
        task = store.state["tasks"]["7"]
        self.assertEqual((task["stage"], task["slotWait"], store.state["productQuestions"]["q"]["applied"]), ("development", 50, True))
        self.assertTrue(question_hold.answers_for(self.cfg, store.state, 7)[0].endswith("The owner's words: Fail the build."))
        self.assertNotIn("ownerTurns", task)

    def test_an_answer_that_is_already_there_still_holds_first_quietly_and_then_sends_the_work_back(self):
        state = asking(stage="qa")
        state["tasks"]["7"]["active"] = None
        state["actions"]["c1"].update(status="settled", disposition="approved")
        store = Store(state)
        self.sweep(store, answered={518})
        own = store.state["tasks"]["7"]["ownerDecision"]
        self.assertEqual((own["waitsOn"], own["ask"], own["noticed"], store.state["tasks"]["7"]["stage"]), ([518], False, True, "owner-decision"))
        self.assertNotIn("applied", store.state["productQuestions"]["q"])
        self.assertTrue(self.sweep(store, answered=set()))
        own = store.state["tasks"]["7"]["ownerDecision"]
        self.assertEqual((own["ask"], "noticed" in own), (True, False))
        answer = dict(number=518, title="Where", text="Option 2.", parent=3, url="u")
        with patch.object(question_hold, "recorded_answer", lambda cfg, state, row: answer):
            self.assertTrue(self.sweep(store))
        task = store.state["tasks"]["7"]
        self.assertEqual((task["stage"], task["ownerReopened"], task["slotWait"]), ("conformance", ["c1"], 50))

    def test_the_leads_own_stage_is_ended_too_and_a_task_waits_for_the_task_its_answer_needs(self):
        state = asking()
        state["actions"]["c1"].update(stage="completion", architectRequest=dict(selfStage="completion"))
        store, run = Store(state), Mock()
        self.sweep(store, run=run)
        action = store.state["actions"]["c1"]
        self.assertEqual((action["status"], action["disposition"], store.state["tasks"]["7"]["active"]), ("settled", "interrupted", None))
        run.assert_not_called()
        self.sweep(store)
        self.assertTrue(held(store.state["tasks"]["7"]))
        state = asking()
        task = state["tasks"]["7"]
        task["active"] = None
        state["productQuestions"]["q"].update(applied=True, answer="d" * 64)
        self.assertEqual(question_hold.answered_tasks(state), {7})
        self.assertEqual(question_hold.open_task_blockers(BINDING, 7, lambda binding, issue: dict(relationships=[
            dict(number=9, state="open", type="Task", repository="R"), dict(number=8, state="closed", type="Task", repository="r"),
            dict(number=518, state="open", type="Question", repository="r")])), [9])
        self.assertTrue(question_hold.hold_on_tasks(state, 7, task, [9], 5))
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["waitsOnTasks"], own["ask"], state["actions"]["lead"]["disposition"]),
                         ("owner-decision", [9], False, "owner-decision"))
        self.assertIn("Task #9 blocks it and is delivered first", owner_stop.notice(own))
        self.assertFalse(question_hold.hold_on_tasks(state, 7, task, [9], 6))
        self.assertTrue(question_hold.hold_on_tasks(state, 7, task, [], 7))
        self.assertEqual((task["stage"], task["slotWait"], state["actions"]["lead"]["disposition"]), ("conformance", 7, "interrupted"))

    def test_released_tasks_take_the_next_free_slots_in_turn_and_never_exceed_the_cap(self):
        from kit.runtime.broker import CapacityFull
        from kit.runtime.director import require_slot, slot_queue
        state = new_state("r")
        state.update(epoch=1, owner=dict(machine="m", terminal="t1"))
        state["tasks"] = {str(n): dict(stage="development", active=None, slotEpoch=1, scope_evidence="e") for n in (1, 2, 3)}
        state["tasks"].update({"8": dict(stage="conformance", active=None, slotEpoch=1, scope_evidence="e", slotWait=20),
                               "7": dict(stage="conformance", active=None, slotEpoch=1, scope_evidence="e", slotWait=10)})
        take = lambda issue: require_slot(state, seated(state), 3, issue)
        self.assertEqual((seated(state), slot_queue(state)), ({1, 2, 3}, [7, 8]))
        for issue in (7, 8, 99):
            with self.assertRaises(CapacityFull):
                take(issue)
        take(1)
        state["tasks"]["1"]["stage"] = "done"
        take(7)
        for issue in (8, 99):
            with self.assertRaises(CapacityFull):
                take(issue)
        state["tasks"]["7"].pop("slotWait")
        state["tasks"]["2"]["stage"] = "done"
        take(8)
        with self.assertRaises(CapacityFull):
            take(99)
        state["tasks"]["8"].pop("slotWait")
        state["tasks"]["3"]["stage"] = "done"
        take(99)

    def test_an_answered_question_is_swept_within_the_minute_and_a_held_pull_request_stays_off_the_train(self):
        state = asking()
        store = Store(state)
        board = dict(project="P", status="Answered", scanned=4, items=[dict(issue=518, node="n", item="i"), dict(issue=600, node="m", item="j")])
        prompted = {}
        record = prompt_sweep(self.cfg, store, state, board, {518}, prompted, 1000, wall=lambda: 1797580805)
        self.assertEqual((record["issues"], record["decisions"], record["slot"]), ([518], {}, "r/question-sweep/2026-12-18T08:00:00+00:00"))
        self.assertIsNone(prompt_sweep(self.cfg, store, state, board, {518}, prompted, 1300))
        self.assertIsNotNone(prompt_sweep(self.cfg, store, state, board, {518}, prompted, 1600, wall=lambda: 1797581400))
        self.assertTrue(question_hold.swept(store.state, 518, 1797581400 - 600))
        self.assertFalse(question_hold.swept(store.state, 600, 0))
        self.assertIsNone(prompt_sweep(self.cfg, store, store.state, board, {518}, {}, 5000, wall=lambda: 1797581500))
        clock = Mock(return_value=100)
        holds = QuestionHolds(self.cfg, store, lambda: True, clock=clock, read=lambda args: dict(state="closed"), queue=Mock())
        self.assertIsNone(holds.look(BINDING, state))
        self.assertEqual((holds.closed, holds.answered), ({518}, set()))
        holds.queue.assert_not_called()
        holds.read = lambda args: dict(state="open")
        self.assertIsNone(holds.look(BINDING, state))
        self.assertEqual(holds.closed, {518})
        clock.return_value = 200
        holds.queue.return_value = board
        self.assertEqual((holds.look(BINDING, state), holds.closed, holds.answered), (board, set(), {518}))
        ready = dict(items=[], candidates=[dict(pr=586, head=HEAD, issues=[7]), dict(pr=9, head=HEAD, issues=[8])], excluded=[])
        kept = without_held(state, ready)
        self.assertEqual(([row["pr"] for row in kept["candidates"]], kept["excluded"]),
                         ([9], [dict(issue=7, pr=586, head=HEAD, reason="waits-on-question")]))


if __name__ == "__main__":
    unittest.main()
