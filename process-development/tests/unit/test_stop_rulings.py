"""A stop with no open review finding is decided by a Governor ruling: no turn budget or referral asks the owner."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import convergence, dispatch, owner_park, owner_stop, stop_rulings
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.stop_rulings import DISMISS, HOLD, PRODUCT, RESUME_TURNS
from test_effects import MemoryStore
from test_owner_park import HEAD, spent as spent_pr
from test_spent_stage import spent

REFERRAL = dict(thread=1, path="compose.dev.yml", line=5, comment="The description says CU28.",
                reason="The description is not a file in my scope.")


def harness(test, state):
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    root = Path(folder.name)
    cfg = dict(machine="m", project="r", witness=str(root / "head"), governorEvidence=str(root / "evidence"),
               targets=dict(convergence=dict(harness="claude", model="opus")))
    store = MemoryStore()
    store.state = state
    return cfg, store


def ruled(cfg, store, choice, *, closure="Answer the comment with its reason.", indeterminate=False, now=20, **options):
    """Run the stop-ruling pass with a Governor that answers `choice`; returns the cases it was given."""
    seen = []

    def evaluate(case):
        seen.append(dict(json.loads(case["evidence"]), options=case["options"], action=case["action"]))
        ruling = dict(case, actor="claude-governor", model="opus", indeterminate=indeterminate, choice=choice,
                      criterion=case["criteria"][0], nextActor="developer", closure=closure)
        return dict(ruling=ruling, signature="signed")

    words = lambda cfg, key: json.dumps(REFERRAL)
    thread = lambda *args: stop_rulings.referred_thread(*args, words=words)
    build = lambda *args, **more: stop_rulings.case(*args, **dict(more, words=words, load=lambda action: dict(observed="x")))
    with patch("builtins.print"):
        stop_rulings.rule(cfg, store, Mock(), evaluate=evaluate, clock=lambda: now, build=build,
                          **dict(dict(thread=thread, binding=dict(slug="o/r")), **options))
    return seen


def held_ruling(cfg, store, **options):
    """A Governor ruling of hold-for-process-repair recorded as an earlier release recorded it (a row that closes the stop):
    the shape of the holds already in a journal. A hold ruled now takes the forward route (hold_forward)."""
    with patch.object(stop_rulings, "hold_forward", lambda cfg, state, issue, row, packet, now: row):
        return ruled(cfg, store, HOLD, **options)


def stopped_task():
    state = spent()
    state["actions"]["c1"].pop("finding")
    with patch("kit.runtime.director_channel.correction_for_head", return_value=dict(id="c1")):
        owner_stop.route_spent(state, 7, state["tasks"]["7"], 9)
    return state


def referred_pr(test):
    """Existing PR #81 of issue 7 parked because its developer referred one review comment without a change."""
    store = MemoryStore()
    state = spent_pr(store, stage="development", disposition="referred-to-owner", repairPr=81, inputHead=HEAD)
    cfg, _ = harness(test, state)
    threads = dict(threads=[dict(thread="T_1", path="compose.dev.yml", line=5, author="bot", body="The description says CU28.")])
    last = state["actions"]["development4"]
    last.update(threadRejection=save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"), json.dumps(threads).encode()),
                criteria=["AC1"])
    state.update(project="r", epoch=1)
    state["owner"]["terminal"] = "t1"
    park(cfg, store)
    return cfg, store


def park(cfg, store, clock=10):
    return owner_park.park_exhausted(cfg, store, dict(slug="o/r", root="."), store.read()[1], lambda: True, post=Mock(),
                                     head=Mock(return_value=HEAD), clock=lambda: clock, ask=Mock(side_effect=AssertionError))


class HoldForwardTests(unittest.TestCase):
    def test_a_hold_ruling_is_filed_as_debt_and_the_task_goes_on_with_turns_never_parked(self):
        cfg, store = harness(self, stopped_task())
        ruled(cfg, store, HOLD, closure="The handoff for gate corrections cannot take an unchanged head.")
        task = store.state["tasks"]["7"]
        row = task["governorRulings"][-1]
        self.assertEqual((row["choice"], "defect" in task.get("ownerDecision", {}), task["stage"] != "owner-decision"),
                         (RESUME_TURNS, False, True))
        self.assertIn("filed as backlog debt", row["statement"])
        found = store.state["incidentalFindings"][row["debt"]]
        self.assertEqual((found["issue"], found["status"]), (7, "awaiting-architect"))
        self.assertEqual(dispatch.process_fault_turns(store.state, 7, "governor"), 0, "no free Governor turn for a hold")
        self.assertEqual(ruled(cfg, store, RESUME_TURNS), [], "the stop is over: nothing is asked again")


class TaskStopTests(unittest.TestCase):
    def test_a_task_stop_is_given_turns_with_a_statement_or_becomes_a_product_question(self):
        cfg, store = harness(self, stopped_task())
        seen = ruled(cfg, store, RESUME_TURNS, closure="Rename the header.")
        task = store.state["tasks"]["7"]
        self.assertEqual((seen[0]["options"], seen[0]["stop"]["stage"], len(seen[0]["turns"])), ([RESUME_TURNS, PRODUCT, HOLD], "development", 6))
        self.assertIn("Nobody is asked to resume it", seen[0]["question"])
        self.assertEqual((task["stage"], task["ownerTurns"]["development"], task["slotWait"], "slotResumed" in task, "ownerDecision" in task),
                         ("conformance", stop_rulings.GRANT, 20, False, False))
        self.assertEqual((task["governorBinding"]["kind"], task["governorBinding"]["statement"]), ("stop", "Rename the header."))
        with self.subTest("a product decision is filed as a Question and the Task is held on it"):
            cfg, store = harness(self, stopped_task())
            ruled(cfg, store, PRODUCT, closure="May the header change?", parent=lambda issue: 9)
            own = store.state["tasks"]["7"]["ownerDecision"]
            row = store.state["productQuestions"][own["productQuestion"]]
            self.assertEqual((row["status"], row["issue"], row["source"].startswith("governor-ruling/stop/task/c1/")), ("pending", 7, True))
            self.assertEqual(ruled(cfg, store, RESUME_TURNS), [])
        with self.subTest("a Question that cannot be filed is no ruling"):
            cfg, store = harness(self, stopped_task())
            ruled(cfg, store, PRODUCT, parent=Mock(side_effect=OSError))
            self.assertNotIn("choice", store.state["tasks"]["7"]["governorRulings"][0])

    def test_a_stop_the_governor_cannot_move_is_asked_again_later_then_held_as_a_defect_without_an_alert(self):
        cfg, store = harness(self, stopped_task())
        task = lambda: store.state["tasks"]["7"]
        first = task()["ownerDecision"]["receipt"]
        self.assertEqual(len(ruled(cfg, store, RESUME_TURNS, indeterminate=True)), 1)
        own = task()["ownerDecision"]
        self.assertEqual((len(task()["governorRulings"]), own["governor"], own["asked"], own["receipt"] != first), (1, "stop", "c1", True))
        self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=20 + stop_rulings.RETRY - 1), [])
        now = 20
        for count in range(2, stop_rulings.CASES + 1):
            now += stop_rulings.RETRY
            self.assertEqual(len(ruled(cfg, store, RESUME_TURNS, indeterminate=True, now=now)), 1)
        own = task()["ownerDecision"]
        self.assertEqual((own["defect"], own["ask"], "noticed" in own, task()["stage"]), (True, False, False, "owner-decision"))
        self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=now + 10 * stop_rulings.RETRY), [])
        self.assertTrue(stop_rulings.spent(task(), "stop/task/c1/"))
        self.assertFalse(stop_rulings.spent(task(), "stop/task/another/"), "a later stop has its own bound")
        self.assertEqual(store.state.get("questions", {}), {})
        with self.subTest("a hold, or a Governor with no turn left, ends the stop at that one case"):
            for closing in (dict(choice=HOLD), dict(reason=stop_rulings.NO_TURNS)):
                held_cfg, held = harness(self, stopped_task())
                if "choice" in closing:
                    self.assertEqual(len(held_ruling(held_cfg, held)), 1)
                else:
                    state = held.state
                    state["tasks"]["7"]["governorRulings"] = [dict(stage="stop", case="stop/task/c1/0", at=20, **closing)]
                    state["tasks"]["7"]["ownerDecision"] = stop_rulings.task_stop(state, 7, state["tasks"]["7"], state["tasks"]["7"]["ownerDecision"], 20)
                    held.state = state
                own = held.state["tasks"]["7"]["ownerDecision"]
                # A hold is the process's defect. A Governor with no turn left is a case it rules on again: nobody is asked.
                self.assertEqual((own.get("defect"), own.get("ask"), own.get("governorSpent"), own.get("governor"),
                                  len(held.state["tasks"]["7"]["governorRulings"])),
                                 (True, False, None, "stop", 1) if "choice" in closing else (None, False, None, "stop", 1))
                self.assertIn("held it for process repair" if "choice" in closing else "the Governor decides how it goes on", own["reason"])
                if "choice" in closing:
                    self.assertEqual(ruled(held_cfg, held, RESUME_TURNS, now=20 + 10 * stop_rulings.RETRY), [])
        with self.subTest("a park an earlier release asked the owner about is withdrawn for the Governor"):
            state = stopped_task()
            task = state["tasks"]["7"]
            task["ownerDecision"] = dict(stage="plan", resume="plan", receipt="p" * 64, reason="the plan turn budget is used up",
                                         ask=True, at=1, noticed=True, question="q" * 64)
            self.assertTrue(convergence.reroute(state, 7, task, 30))
            own = task["ownerDecision"]
            self.assertEqual((own["governor"], own["asked"], own["ask"], "question" in own), ("stop", "p" * 64, False, False))
            self.assertTrue(owner_stop.stale(state, dict(issue=7), dict(action="owner-stop/" + "p" * 64)))
            self.assertFalse(stop_rulings.asks_owner(own))


class ExistingPrStopTests(unittest.TestCase):
    def test_a_referred_comment_is_filed_as_debt_and_closed_or_sent_again_with_the_ruling(self):
        cfg, store = referred_pr(self)
        own = store.state["migrationInventory"]["7"]["ownerDecision"]
        self.assertEqual((own["governor"], own["stopped"]), ("stop", owner_park.REFERRED))
        close = Mock(return_value=True)
        seen = ruled(cfg, store, DISMISS, closure="The description is corrected as its own work.", close=close)
        entry = store.state["migrationInventory"]["7"]
        self.assertEqual(seen[0]["options"], [RESUME_TURNS, DISMISS, PRODUCT, HOLD])
        self.assertEqual((seen[0]["referredComment"]["path"], seen[0]["referredComment"]["developerReason"]),
                         ("compose.dev.yml", REFERRAL["reason"]))
        self.assertEqual(seen[0]["turns"][-1]["workerWrote"], json.dumps(REFERRAL))
        self.assertEqual(close.call_args.args[1:], (81, HEAD, "T_1", "The description is corrected as its own work."))
        debt, = store.state["incidentalFindings"].values()
        self.assertEqual((debt["status"], debt["issue"], debt["source"]), ("awaiting-architect", 7, f"governor-ruling/stop/pr/81-{HEAD}/0"))
        self.assertEqual((entry.get("ownerDecision"), entry["ruledReferral"], entry["slotWait"], "slotResumed" in entry,
                          entry["ownerTurns"]["development"], entry["row"]["resumedBy"]),
                         (None, "development4", 20, False, stop_rulings.GRANT, f"stop/pr/81-{HEAD}/0"))
        governor, = [row for row in store.state["actions"].values() if row["stage"] == "governor"]
        self.assertEqual((governor["issue"], governor["status"]), (7, "settled"))
        self.assertFalse(park(cfg, store, clock=30), "the ruled referral does not park the head again")
        with self.subTest("a comment that left the pull request is no ruling, and the next case waits"):
            cfg, store = referred_pr(self)
            ruled(cfg, store, DISMISS, close=Mock(return_value=False))
            entry = store.state["migrationInventory"]["7"]
            self.assertEqual((entry["ownerDecision"]["governor"], "choice" in entry["governorRulings"][0]), ("stop", False))
            self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=30), [])
        with self.subTest("more turns carry the Governor's statement to the developer"):
            cfg, store = referred_pr(self)
            ruled(cfg, store, RESUME_TURNS, closure="Answer thread 1 as not an issue.")
            entry = store.state["migrationInventory"]["7"]
            self.assertEqual((entry["governorBinding"]["statement"], entry["governorBinding"]["head"], "ownerDecision" in entry),
                             ("Answer thread 1 as not an issue.", HEAD, False))
            self.assertFalse(park(cfg, store, clock=30))

    def test_a_product_question_holds_the_pr_until_it_is_closed_and_the_bound_ends_in_a_defect(self):
        cfg, store = referred_pr(self)
        ruled(cfg, store, PRODUCT, closure="Is CU28 the supported update?")
        entry = lambda: store.state["migrationInventory"]["7"]
        identity = entry()["ownerDecision"]["productQuestion"]
        row = store.state["productQuestions"][identity]
        self.assertEqual((row["status"], row["issue"]), ("pending", 7))
        closed = Mock(return_value=False)
        self.assertEqual(ruled(cfg, store, RESUME_TURNS, closed=closed), [])
        closed.assert_not_called()
        store.state["productQuestions"][identity].update(status="filed", number=55)
        ruled(cfg, store, RESUME_TURNS, closed=closed, now=400)
        self.assertEqual((closed.call_args.args[1], entry()["ownerDecision"]["checkedAt"]), (55, 400))
        ruled(cfg, store, RESUME_TURNS, closed=closed, now=500)
        self.assertEqual(closed.call_count, 1)
        closed.return_value = True
        ruled(cfg, store, RESUME_TURNS, closed=closed, now=800)
        self.assertEqual((entry().get("ownerDecision"), entry()["slotWait"], entry()["ruledReferral"]), (None, 800, "development4"))
        with self.subTest("after the bound the head is held as a process defect and told once"):
            cfg, store = referred_pr(self)
            store.state["migrationInventory"]["7"]["row"].pop("parent")
            ruled(cfg, store, PRODUCT)
            entry = store.state["migrationInventory"]["7"]
            self.assertIn("no recorded parent", entry["governorRulings"][0]["reason"])
            entry["governorRulings"] = [dict(stage="stop", case=f"stop/pr/81-{HEAD}/{n}", at=n, choice=RESUME_TURNS)
                                        for n in range(stop_rulings.RULINGS)]
            entry["ownerDecision"] = stop_rulings.entry_stop(store.state, 7, entry, entry["ownerDecision"], 40)
            own = entry["ownerDecision"]
            self.assertEqual((own["defect"], "quiet" in own), (True, False))
            self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9000), [])
            self.assertIn("That is a defect in the process", owner_park.notice(entry, own, None))


class ProcessOwedStageTests(unittest.TestCase):
    def test_comments_get_their_owed_turn_first_and_only_then_stop_for_the_governor(self):
        store = MemoryStore()
        state = spent_pr(store, stage="development")
        state.update(project="r", epoch=1, reviewThreads={"81": dict(head=HEAD, threads=[dict(thread="T_1"), dict(thread="T_2")])})
        state["owner"]["terminal"] = "t1"
        state["actions"]["development4"]["criteria"] = ["AC1"]
        cfg, _ = harness(self, state)
        with patch("builtins.print"):
            self.assertTrue(park(cfg, store))
        entry = store.state["migrationInventory"]["7"]
        self.assertEqual((entry.get("ownerDecision"), entry["ownerTurns"]), (None, dict(development=1)), "the one owed turn comes first")
        # That turn was sent the comments of this head, changed nothing, and the comments are still open.
        sent = dict(id="sent", epoch=1, issue=7, stage="development", status="settled", disposition="approved", cause="thread-correction/" + HEAD,
                    repairPr=81, inputHead=HEAD, head=HEAD, threadRejection="d" * 64, repairPublication="published",
                    threadsResolved=[], settledAt=9, criteria=["AC1"])
        store.state["actions"]["sent"] = sent
        store.state["stages"]["7/development"].append("sent")
        self.assertTrue(park(cfg, store, clock=12))
        own = store.state["migrationInventory"]["7"]["ownerDecision"]
        self.assertEqual((own["governor"], own["stopped"], store.state["actions"]["lead"]["disposition"]),
                         ("stop", "the development turn budget is used up and 2 review comments on this head are still open after "
                          "the turn they were owed", "owner-decision"))
        self.assertFalse(park(cfg, store, clock=14), "it stays stopped until the ruling")
        seen = ruled(cfg, store, RESUME_TURNS, closure="Answer both comments.")
        entry = store.state["migrationInventory"]["7"]
        self.assertEqual((seen[0]["options"], entry.get("ownerDecision"), entry["ownerTurns"]["development"], entry["slotWait"]),
                         ([RESUME_TURNS, PRODUCT, HOLD], None, 1 + stop_rulings.GRANT, 20))
        self.assertFalse(park(cfg, store, clock=30))
        self.assertNotIn("ownerDecision", store.state["migrationInventory"]["7"])

    def test_a_delivery_review_and_qa_that_disagree_on_an_unchanged_head_stop_for_the_governor(self):
        state = spent()
        cfg, store = harness(self, state)
        found = dict(pr=12, head=HEAD, criteria=[dict(number=1, result="passed", evidence="read"), dict(number=2, result="unverified", evidence="no plan run")],
                     findings=["Criterion 2 lacks native Terraform evidence."])
        digest = save_bytes(Path(cfg["witness"]).with_suffix(".review-evidence"), json.dumps(found).encode())
        task = state["tasks"]["7"]
        task.update(stage="complete", active=None, publication=dict(pr=12, head=HEAD))
        state["actions"].update(r1=dict(id="r1", issue=7, stage="delivery-review", ordinal=1, status="settled", epoch=1,
                                        disposition="revision-required", head=HEAD, assessment=digest),
                                q2=dict(id="q2", issue=7, stage="qa", ordinal=2, status="settled", epoch=1, disposition="approved",
                                        inputHead=HEAD, cause="recheck/r1"))
        state["stages"].update({"7/delivery-review": ["r1"], "7/qa": ["q2"]})
        self.assertEqual(stop_rulings.review_loop(state, 7, task)["id"], "r1")
        for label, change in (("QA has not checked it again", lambda: state["actions"]["q2"].update(cause="initial")),
                              ("the head moved", lambda: task["publication"].update(head="b" * 40)),
                              ("the Task is at work", lambda: task.update(stage="qa"))):
            with self.subTest(label):
                before = (dict(state["actions"]["q2"]), dict(task["publication"]), task["stage"])
                change()
                self.assertIsNone(stop_rulings.review_loop(state, 7, task))
                state["actions"]["q2"], task["publication"] = before[0], before[1]
                task["stage"] = before[2]
        post, ask = Mock(), Mock()
        before_park = copy.deepcopy(store.state)
        self.assertTrue(owner_stop.advance(cfg, store, None, store.read()[1], lambda: True, post=post, ask=ask))
        task = store.state["tasks"]["7"]
        own = task["ownerDecision"]
        self.assertEqual((task["stage"], own["governor"], own["stage"], own["resume"], own["asked"], own["head"], own["ask"]),
                         ("owner-decision", "stop", "delivery-review", "development", "r1", HEAD, False))
        self.assertIn("The review found: Criterion 2 lacks native Terraform evidence.", own["stopped"])
        self.assertEqual(store.state["actions"]["lead"]["disposition"], "owner-decision")
        with self.subTest("a lead stood down for the review is released too, so the ruling recalls a team"):
            from kit.runtime.review_wait import STOOD_DOWN
            other = copy.deepcopy(before_park)
            other["actions"]["lead"].update(status="settled", disposition=STOOD_DOWN)
            stop_rulings.park_review_loop(other, 7, other["tasks"]["7"], "x", "c" * 64, 9)
            self.assertEqual(other["actions"]["lead"]["disposition"], "owner-decision")
            owner_stop.resume(other, 7, other["tasks"]["7"])
            self.assertEqual(other["actions"]["lead"]["disposition"], "interrupted")
        self.assertFalse(owner_stop.advance(cfg, store, None, store.read()[1], lambda: True, post=post, ask=ask))
        self.assertEqual((post.call_count, ask.call_count), (0, 0))
        packet = json.loads(read_plan(Path(cfg["witness"]).with_suffix(".pr-evidence"), own["correction"]))
        self.assertEqual((packet["gate"], [row["number"] for row in packet["criteria"]], packet["findings"]),
                         ("delivery-review", [2], found["findings"]))
        ruled(cfg, store, RESUME_TURNS, closure="Run the root plans in hosted CI.")
        task = store.state["tasks"]["7"]
        self.assertEqual((task["stage"], task["correction"], task["gateCorrection"], task["governorBinding"]["statement"]),
                         ("development", own["correction"], dict(head=HEAD, digest=own["correction"]), "Run the root plans in hosted CI."))


class ReleasedWorkTests(unittest.TestCase):
    def test_a_head_that_moved_under_a_park_ends_it_and_queues_the_pr_for_a_seat(self):
        cfg, store = referred_pr(self)
        entry = store.state["migrationInventory"]["7"]
        self.assertEqual((entry["ownerDecision"]["head"], store.state["actions"]["lead"]["status"]), (HEAD, "settled"))
        # A published correction moved the recorded head; nothing else ended the park or recalled a team.
        entry["head"] = "b" * 40
        with patch("builtins.print") as said:
            self.assertTrue(park(cfg, store, clock=40))
        entry = store.state["migrationInventory"]["7"]
        self.assertEqual((entry.get("ownerDecision"), entry["slotWait"], entry["row"]["resumedHead"], entry["row"]["resumedBy"]),
                         (None, 40, "b" * 40, "head-moved"))
        self.assertIn("Existing Task #7 is no longer parked: PR #81 moved to bbbbbbbbbbbb under the park", said.call_args.args[0])
        self.assertFalse(park(cfg, store, clock=41))

    def test_a_launch_that_finished_after_its_assignment_was_stood_down_records_the_terminal_to_close(self):
        from kit.runtime.dispatch import Refused, record_launch
        state = dict(epoch=1, actions=dict(lead=dict(id="lead", epoch=1, issue=7, stage="issue-team", status="settled",
                                                     disposition="owner-decision", transport="send-claimed")))
        record_launch(state, "lead", 1, "t9")
        self.assertEqual((state["actions"]["lead"]["status"], state["actions"]["lead"]["terminal"]), ("settled", "t9"))
        record_launch(state, "lead", 1, "t9")
        for change in (dict(terminal="t9"), dict(terminal=None, disposition="approved")):
            state["actions"]["lead"].update(change)
            with self.assertRaisesRegex(Refused, "conflicting launch receipt"):
                record_launch(state, "lead", 1, "t8")


class GrantedTurnTests(unittest.TestCase):
    def test_turns_given_after_an_exhausted_turn_open_the_stage_for_the_park_and_for_dispatch_alike(self):
        from kit.runtime.dispatch import BudgetExhausted, reserve
        store = MemoryStore()
        state = spent_pr(store, disposition="exhausted")
        state.update(project="r", epoch=1)
        state["owner"]["terminal"] = "t1"
        state["actions"]["qa4"]["criteria"] = ["AC1"]
        cfg, _ = harness(self, state)
        with self.assertRaises(BudgetExhausted):
            reserve(copy.deepcopy(state), 7, "qa", "existing-pr-qa/next", 1, existing_qa=HEAD)
        self.assertTrue(park(cfg, store))
        ruled(cfg, store, RESUME_TURNS, closure="Judge only the written criteria.")
        entry = store.state["migrationInventory"]["7"]
        self.assertEqual((entry.get("ownerDecision"), entry["ownerTurns"]), (None, dict(qa=stop_rulings.GRANT)))
        self.assertFalse(park(cfg, store, clock=30), "the turn that used the budget no longer closes the stage")
        self.assertNotIn("ownerDecision", store.state["migrationInventory"]["7"])
        turn = reserve(store.state, 7, "qa", "existing-pr-qa/next", 1, existing_qa=HEAD)
        self.assertEqual((turn["ordinal"], turn["status"]), (6, "reserved"))

    def test_a_stop_that_comes_back_with_no_turn_run_since_its_ruling_is_a_defect_and_gets_no_second_case(self):
        cfg, store = referred_pr(self)
        ruled(cfg, store, RESUME_TURNS)
        state = store.state
        entry = state["migrationInventory"]["7"]
        self.assertEqual(entry["governorRulings"][0]["ran"], stop_rulings.ran(state, 7))
        asked = dict(pr=81, head=HEAD, stage="development", reason="the development turn budget is used up")
        own = stop_rulings.entry_stop(state, 7, entry, asked, 50)
        self.assertEqual((own["defect"], own["reason"]),
                         (True, "the development turn budget is used up, and the Governor's ruling resume-with-turns produced no turn"))
        entry["ownerDecision"] = own
        self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9000), [], "no case is opened for the unchanged state")
        state = store.state
        state["actions"]["more"] = dict(id="more", issue=7, stage="development", status="settled", disposition="revision-required", epoch=1)
        again = stop_rulings.entry_stop(state, 7, state["migrationInventory"]["7"], asked, 60)
        self.assertNotIn("defect", again)


class DefectHoldTests(unittest.TestCase):
    def test_an_outage_of_the_governor_is_no_case_and_uses_none_of_its_turns(self):
        from kit.runtime.dispatch import turns_used
        cfg, store = harness(self, stopped_task())

        def down(case):
            raise OSError("provider unreachable")
        now = 20
        for _ in range(stop_rulings.CASES + 2):
            now += stop_rulings.RETRY
            with patch("builtins.print"):
                stop_rulings.rule(cfg, store, Mock(), evaluate=down, clock=lambda: now)
        task = store.state["tasks"]["7"]
        rows = task["governorRulings"]
        self.assertEqual((len(rows), {row.get("outage") for row in rows}, {row["reason"] for row in rows}),
                         (stop_rulings.CASES + 2, {True}, {stop_rulings.OUTAGE}))
        self.assertNotIn("defect", task["ownerDecision"])
        self.assertFalse(stop_rulings.spent(task, "stop/task/c1/"))
        self.assertEqual(turns_used(store.state, "7/governor"), 0)
        seen = ruled(cfg, store, RESUME_TURNS, now=now + stop_rulings.RETRY)
        self.assertEqual(len(seen), 1, "once the provider answers, the stop is ruled on")
        self.assertNotEqual(store.state["tasks"]["7"]["stage"], "owner-decision")

    def test_a_refused_start_held_as_a_defect_is_answered_by_running_the_start_again_with_no_governor_turn(self):
        from kit.runtime import kit_refresh
        cfg, store = harness(self, stopped_task())
        with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
            held_ruling(cfg, store)
        state = store.state
        task = state["tasks"]["7"]
        said = stop_rulings.START_REFUSED + " for 10 minutes (project start command refused Task 7 (exit 3, log aaaa)); no step is left"
        task["ownerDecision"].update(stopped=said, reason=said + ", and the Governor's own turns for this Task are used up",
                                     stage="development", resume="development")
        task["publicationError"] = dict(stage="development", error="Refused", detail="d", since=5)
        store.state = state
        spent = len(task["governorRulings"])
        with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
            self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9000), [], "nothing changed: the hold stands")
        with patch.object(kit_refresh, "manifest", return_value=("kit2", {})):
            probe = json.loads(json.dumps(store.state))
            what = stop_rulings.reexamine(probe, 7, probe["tasks"]["7"], 9100)
            seen = held_ruling(cfg, store, now=9100)
        task = store.state["tasks"]["7"]
        self.assertEqual(seen, [], "the Governor is not asked")
        self.assertEqual((task["stage"], task.get("ownerDecision"), task["publicationError"], task["slotWait"], task.get("active"),
                          len(task["governorRulings"])), ("development", None, None, 9100, None, spent))
        self.assertEqual(what, "the kit release changed: its refused project start is run again, and no Governor turn is spent on it")

    def test_a_refused_publication_step_held_as_a_defect_is_run_again_by_its_recorded_kind(self):
        from kit.runtime import kit_refresh
        for step in ("publish-task-pr", "verify-task-completion"):
            with self.subTest(step):
                cfg, store = harness(self, stopped_task())
                with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
                    held_ruling(cfg, store)
                state = store.state
                task = state["tasks"]["7"]
                said = step + " has been refused for 30 minutes for the same reason (words that may change)"
                task["ownerDecision"].update(stopped=said, reason=said, stage=step, resume=step, refused=step)
                store.state = state
                spent = len(task["governorRulings"])
                self.assertEqual(stop_rulings.refused_step(task["ownerDecision"]), step)
                self.assertFalse(stop_rulings.refused_start(task["ownerDecision"]))
                with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
                    self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9000), [], "nothing changed: the hold stands")
                with patch.object(kit_refresh, "manifest", return_value=("kit2", {})):
                    probe = json.loads(json.dumps(store.state))
                    what = stop_rulings.reexamine(probe, 7, probe["tasks"]["7"], 9100)
                    seen = held_ruling(cfg, store, now=9100)
                task = store.state["tasks"]["7"]
                self.assertEqual(seen, [], "the Governor is not asked")
                self.assertEqual((task["stage"], task.get("ownerDecision"), task.get("publicationError"), task["slotWait"],
                                  len(task["governorRulings"])), (step, None, None, 9100, spent))
                self.assertEqual(what, f"the kit release changed: its refused {step} is run again, and no Governor turn is spent on it")
        # a stop with other words and no recorded kind is not one of these
        self.assertIsNone(stop_rulings.refused_step(dict(stopped="the qa turn budget is used up")))

    def test_a_held_delivery_gate_gets_a_governor_case_and_a_resumption_measures_the_gates_again(self):
        cfg, store = harness(self, stopped_task())
        state = store.state
        task = state["tasks"]["7"]
        gate = dict(gate="checks", head="h" * 40, digest="g" * 64, reason="stage limit", exhausted=[], held="A required stage has spent its turns")
        task.update(stage="owner-decision", gateDecision=gate, gateFindings=["a", "b", "c"], active=None)
        task.pop("ownerDecision", None)
        owner_stop.forward_or_park(state, 7, task, 15)
        own = task["ownerDecision"]
        self.assertEqual((own["governor"], own["resume"]), ("stop", "verify-task-completion"))
        self.assertIn("its delivery gate is held and the process has no route left: A required stage has spent its turns", own["stopped"])
        store.state = state
        seen = ruled(cfg, store, RESUME_TURNS)
        self.assertEqual(len(seen), 1, "the Governor is asked once")
        task = store.state["tasks"]["7"]
        self.assertEqual((task["stage"], task.get("gateDecision"), task.get("gateFindings"), task.get("ownerDecision")),
                         ("verify-task-completion", None, None, None))

    def test_a_defect_hold_is_examined_again_when_the_kit_release_or_the_tasks_state_changes(self):
        from kit.runtime import kit_refresh, places
        cfg, store = harness(self, stopped_task())
        with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
            self.assertEqual(len(held_ruling(cfg, store)), 1)
            own = store.state["tasks"]["7"]["ownerDecision"]
            self.assertEqual((own["defect"], own["examined"]["kit"]), (True, "kit1"))
            self.assertEqual(places.held_note(own), "; held as a process defect with no team seat, examined again when the kit "
                                                    "release or the Task's state changes")
            self.assertEqual(places.held_note(dict(governor="stop")), "")
            self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9000), [], "nothing changed: the hold stands")
        with patch.object(kit_refresh, "manifest", return_value=("kit2", {})):
            seen = held_ruling(cfg, store, now=9100)
            own = store.state["tasks"]["7"]["ownerDecision"]
            self.assertEqual((len(seen), own["defect"], own["examined"]["kit"]), (1, True, "kit2"))
            self.assertNotEqual(seen[0]["action"].rsplit("/", 1)[0], "stop/task/c1", "the stop is asked under a new name, within fresh bounds")
            self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9200), [])
            state = store.state
            state["actions"]["more"] = dict(id="more", issue=7, stage="development", status="settled", disposition="approved", epoch=1)
            store.state = state
            self.assertEqual(len(ruled(cfg, store, RESUME_TURNS, now=9300)), 1, "a changed state is examined as well")
            self.assertNotEqual(store.state["tasks"]["7"]["stage"], "owner-decision")
        with self.subTest("an existing pull request held as a defect is examined again the same way"):
            cfg, store = referred_pr(self)
            with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
                held_ruling(cfg, store)
                own = store.state["migrationInventory"]["7"]["ownerDecision"]
                self.assertEqual((own["defect"], own["examined"]["kit"]), (True, "kit1"))
                self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9000), [])
            with patch.object(kit_refresh, "manifest", return_value=("kit2", {})):
                seen = ruled(cfg, store, RESUME_TURNS, now=9100)
                self.assertEqual(len(seen), 1)
                self.assertNotIn(HEAD, seen[0]["action"])
                self.assertNotIn("ownerDecision", store.state["migrationInventory"]["7"])


class KeptGate(unittest.TestCase):
    def test_a_delivery_hold_the_governor_kept_is_measured_again_when_the_kit_release_or_the_task_changes(self):
        from kit.runtime import kit_refresh
        state = stopped_task()
        task = state["tasks"]["7"]
        gate = dict(gate="checks", head="h" * 40, digest="g" * 64, reason="outside scope", exhausted=[],
                    held="The Governor kept the delivery hold: Hold it")
        task.update(stage="owner-decision", gateDecision=gate, gateFindings=["a"], active=None)
        task.pop("ownerDecision", None)
        cfg, store = harness(self, state)
        with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
            owner_stop.forward_or_park(state, 7, task, 15)
            own = task["ownerDecision"]
            self.assertEqual((own["process"], own.get("governor"), own["examined"]["kit"]), (True, None, "kit1"))
            from kit.runtime import places
            self.assertEqual(places.held_note(own), "; the Governor kept its delivery hold, and its gates are measured again when "
                                                    "the kit release or the Task's state changes")
            store.state = state
            self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=9000), [], "the Governor is not asked again")
            self.assertEqual(store.state["tasks"]["7"]["ownerDecision"], own, "nothing changed: the hold stands")
        turns = dict(store.state["tasks"]["7"].get("ownerTurns", {}))
        with patch.object(kit_refresh, "manifest", return_value=("kit2", {})), patch("builtins.print") as said:
            stop_rulings.rule(cfg, store, Mock(), evaluate=Mock(side_effect=AssertionError("no case")), clock=lambda: 9100)
        task = store.state["tasks"]["7"]
        self.assertEqual((task["stage"], task.get("gateDecision"), task.get("gateFindings"), task.get("ownerDecision"), task["slotWait"]),
                         ("verify-task-completion", None, None, None, 9100))
        self.assertEqual({stage: count for stage, count in task.get("ownerTurns", {}).items() if count}, turns, "no stage gains a turn")
        self.assertEqual(said.call_args.args[0], "Task #7 was held as a process defect and is examined again: the kit release "
                         "changed: the delivery hold the Governor kept is lifted and its gates are measured again")
        with self.subTest("a hold an earlier release wrote, and one the Task moved under"):
            for name, before, what in (("earlier release", None, "the kit release changed"),
                                       ("moved", dict(kit="kit2", mark="another"), "the Task's state changed")):
                held = dict(copy.deepcopy(state["tasks"]["7"]), gateDecision=gate)
                held["ownerDecision"] = dict({key: value for key, value in own.items() if key != "examined"},
                                             **(dict(examined=before) if before else {}))
                with patch.object(kit_refresh, "manifest", return_value=("kit2", {})):
                    self.assertTrue(stop_rulings.kept_gate(held), name)
                    self.assertTrue(stop_rulings.remeasure_kept_gate(copy.deepcopy(state), 7, held, 9200).startswith(what), name)
                self.assertEqual(held["stage"], "verify-task-completion")
        self.assertFalse(stop_rulings.kept_gate(dict(ownerDecision=dict(own, governor="stop"), gateDecision=gate)))
        self.assertFalse(stop_rulings.kept_gate(dict(ownerDecision=own, gateDecision=dict(gate, ownerAnswer="hold"))))
        self.assertFalse(stop_rulings.kept_gate(dict(ownerDecision=own)))


class EvidenceTests(unittest.TestCase):
    def test_the_referred_comment_is_found_by_its_number_or_as_the_only_one_and_closed_with_the_ruling(self):
        cfg, store = referred_pr(self)
        state, entry = store.state, store.state["migrationInventory"]["7"]
        found = lambda text: stop_rulings.referred_thread(cfg, state, 7, entry, words=lambda cfg, key: text)
        self.assertEqual(found(json.dumps(REFERRAL))[1]["thread"], "T_1")
        self.assertEqual(found("It is not in my scope.")[2], dict(reason="It is not in my scope."))
        self.assertIsNone(found(json.dumps(dict(REFERRAL, thread=2))))
        self.assertIsNone(stop_rulings.referred_thread(cfg, state, 7, dict(entry, head="b" * 40), words=lambda cfg, key: "x"))
        self.assertIsNone(stop_rulings.worker_words(dict(cfg, checkoutRoot=cfg["witness"]), "a" * 64))
        calls = []
        node = dict(id="T_1", isResolved=False, pullRequest=dict(number=81, headRefOid=HEAD, state="OPEN"),
                    first=dict(nodes=[dict(fullDatabaseId=5)]), last=dict(nodes=[dict(body="The description says CU28.")]))

        def read(argv):
            calls.append(argv)
            return dict(data=dict(node=node)) if "id=T_1" in argv and len(calls) == 1 else {}

        self.assertTrue(stop_rulings.close_comment(dict(slug="o/r"), 81, HEAD, "T_1", "Decided.", read=read))
        self.assertEqual(calls[1][:4], ["api", "--method", "POST", "repos/o/r/pulls/81/comments/5/replies"])
        self.assertIn("Decided. The comment is filed as backlog debt.", calls[1][-1])
        self.assertEqual(len(calls), 3)
        node["pullRequest"]["headRefOid"] = "b" * 40
        calls.clear()
        self.assertFalse(stop_rulings.close_comment(dict(slug="o/r"), 81, HEAD, "T_1", "Decided.", read=read))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
