"""A Task held for process repair: the turns its releases gave it that the unchanged rule spent are given back, the hold
lifts in the re-examination with no ruling, the board stops asking its owner, and the work goes on to its delivery."""
import contextlib
import copy
import json
import unittest
from unittest.mock import patch

from kit.runtime import dispatch, plan_limit, stop_rulings, workflow

HOLD = "hold-for-process-repair"
STOPPED = "the plan turn budget is used up"


def turn(key, stage, how, cause, at, **more):
    return dict(dict(id=key, issue=123, stage=stage, status="settled", disposition=how, epoch=1, cause=cause, terminal="t1",
                     ordinal=1, settledAt=at), **more)


def held():
    """Task #123 as #350 stood: a successor draft kept a file the reviews required removed because the recorded decision
    listed it; a release gave the held Task a draft turn and the plan review that followed used the stage's last turn."""
    actions = {
        "f1": turn("f1", "refinement", "approved", "initial", 10),
        "f2": turn("f2", "refinement", "approved", "after/p1", 30),
        "f3": turn("f3", "refinement", "approved", "after/p3", 60),
        "f4": turn("f4", "refinement", "referred-to-owner", "after/p4", 80),
        "f5": turn("f5", "refinement", "approved", "return/k1", 100, plan="c5"),
        "p1": turn("p1", "plan", "revision-required", "initial", 20, plan="c1", finding="x"),
        "p2": turn("p2", "plan", "approved", "after/p1", 40, plan="c2"),
        "p3": turn("p3", "plan", "revision-required", "successor/d1", 50, plan="c3", finding="x"),
        "p4": turn("p4", "plan", "revision-required", "after/p3", 70, plan="c4", finding="x"),
        "p5": turn("p5", "plan", "exhausted", "after/p4", 110, plan="c5", finding="x"),
    }
    rulings = [dict(stage="stop", case="stop/task/f4/0", choice=HOLD, at=90, kit="k0"),
               dict(stage="stop", case="stop/task/p5/0", choice=HOLD, at=120, kit="k1")]
    own = dict(governor="stop", defect=True, ask=False, stage="plan", resume="plan", receipt="p5", asked="a1", stopped=STOPPED,
               reason=STOPPED + ", and the Governor held it for process repair", examined=dict(kit="k1", mark="m"))
    task = dict(stage="owner-decision", criteria=["AC1"], active=None, candidatePlan="c5", governorRulings=rulings,
                ownerDecision=own, reviewStop=dict(receipt="p5", stage="plan"), historyBaseline=dict(remaining={}))
    task.pop("historyBaseline")
    return dict(project="r", epoch=1, owner=dict(machine="m"), actions=actions, tasks={"123": task}, issueTeams={}, landedTasks={},
                stages={"123/refinement": ["f1", "f2", "f3", "f4", "f5"], "123/plan": ["p1", "p2", "p3", "p4", "p5"],
                        "123/governor": []})


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 0, json.loads(json.dumps(self.state))

    def append(self, tip, state):
        self.state = state


class CreditTests(unittest.TestCase):
    def test_a_release_turn_that_ended_held_again_and_a_last_turn_that_was_held_are_lost_to_the_process(self):
        state = held()
        self.assertEqual([dispatch.process_fault_turns(state, 123, stage) for stage in ("refinement", "plan")], [2, 1])
        # The same turn with no hold standing after it, or one still in flight, is a turn.
        state["tasks"]["123"]["governorRulings"][1]["at"] = 99
        self.assertEqual(dispatch.process_fault_turns(state, 123, "refinement"), 1)
        state["tasks"]["123"]["governorRulings"][1]["at"] = 120
        state["actions"]["f5"].update(status="acknowledged")
        self.assertEqual(dispatch.process_fault_turns(state, 123, "refinement"), 1)
        # a turn the process noted on the Task as spoiled by its own fault (a review that judged without its issue text) is lost too
        noted = held()
        noted["tasks"]["123"]["processFaultTurns"] = ["f1"]
        self.assertEqual(dispatch.process_fault_turns(noted, 123, "refinement"), dispatch.process_fault_turns(held(), 123, "refinement") + 1)

    def test_the_re_examination_lifts_the_hold_with_no_ruling_and_the_corrected_draft_is_owed(self):
        store = Store(held())
        with patch.object(stop_rulings, "examined", return_value=dict(kit="k2", mark="m")):
            self.assertTrue(stop_rulings.reopen(store, 1, "123", 500, False))
        state = store.state
        task = state["tasks"]["123"]
        self.assertEqual((task["stage"], task.get("ownerDecision"), task["slotWait"]), ("plan", None, 500))
        self.assertFalse(state["stages"]["123/governor"] or state.get("questions"))
        # The plan review that used the stage's last turn is the finding the next draft corrects.
        self.assertEqual(workflow.owed_draft_cause(state, 123), "after/p5")
        self.assertFalse(plan_limit.stopped(state, 123))

    def test_a_hold_whose_release_credit_does_not_reopen_the_stage_still_goes_to_its_governor(self):
        state = held()
        task = state["tasks"]["123"]
        state["actions"]["f5"]["cause"] = "after/p5"
        state["actions"]["p5"]["cause"] = "c"
        task["governorRulings"] = task["governorRulings"][:1]
        task["ownerDecision"]["stopped"] = "the refinement worker referred it without delivering a change"
        store = Store(state)
        with patch.object(stop_rulings, "examined", return_value=dict(kit="k2", mark="m")):
            stop_rulings.reopen(store, 1, "123", 500, False)
        self.assertEqual(store.state["tasks"]["123"]["stage"], "owner-decision")


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.state = held()
        self.state["planLimitHandoffs"] = {"123": dict(status="complete", digest="d", comment=77)}
        self.store = Store(self.state)
        self.board = ["Needs Review"]
        self.calls = []
        marker = plan_limit.marker_for(123)
        self.note = dict(id=77, body=marker + "\nAutomatic plan review ended after 5 consumed turns.")

        def read(args):
            self.calls.append(args)
            if args == ["api", "user"]:
                return dict(login="process")
            if "PATCH" in args:
                self.note["body"] = args[-1][len("body="):]
            return self.note

        def write(binding, issue, target, fence):
            fence()
            self.board[0] = target

        self.run_args = dict(read=read, status=lambda binding, issue: self.board[0], write=write, working="In Progress")
        for name, value in (("owned_state", lambda cfg, store, binding, enabled: store.read()),
                            ("requirement_lock", lambda cfg, name: contextlib.nullcontext()),
                            ("authorized_authors", lambda binding, author: {author}),
                            ("review_target", lambda binding: "Needs Review")):
            patcher = patch.object(plan_limit, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_defect_hold_is_never_handed_to_the_owner_and_the_hand_off_it_got_is_lifted_once(self):
        self.assertFalse(plan_limit.stopped(self.state, 123))
        self.assertTrue(plan_limit.liftable(self.state, 123))
        self.assertTrue(plan_limit.lift_limit({}, self.store, {"slug": "o/r"}, 123, lambda: True, **self.run_args))
        self.assertEqual((self.board[0], "planLimitHandoffs" in self.store.state), ("In Progress", False))
        self.assertIn("No answer is needed", self.note["body"])
        self.assertFalse(plan_limit.lift_limit({}, self.store, {"slug": "o/r"}, 123, lambda: True, **self.run_args))

    def test_a_hand_off_stands_for_a_task_truly_out_of_turns_a_landed_one_or_an_approved_plan(self):
        for name, edit in (("landed", lambda state: state["landedTasks"].update({"123": True})),
                           ("approved", lambda state: state["tasks"]["123"].update(approvedPlan="p")),
                           ("unknown", lambda state: state["tasks"].pop("123"))):
            with self.subTest(name):
                state = copy.deepcopy(self.state)
                edit(state)
                self.assertFalse(plan_limit.liftable(state, 123))


class ResumeToDeliveryTests(unittest.TestCase):
    def test_the_merge_turn_after_the_corrected_plan_may_touch_the_files_in_conflict_whatever_the_narrowed_scope_names(self):
        from pathlib import Path
        from kit.runtime import worker_receipts
        task = dict(stage="development", criteria=["AC1"], approvedPlan="c6", gateCorrection=dict(digest="g", head="h1"),
                    baseMerge=dict(digest="g", head="h1", merge="m1", base="b", files=["pkg/gen.ts", "lock.yaml"]))
        state = dict(tasks={"123": task}, actions={}, stages={})
        action = dict(id="d", issue=123, stage="development", gateEvidence="g")
        seen = {}
        with patch("kit.runtime.reviews.handoff_scope", return_value=["pkg/icons.ts"]), \
                patch.object(worker_receipts, "source_for", return_value=dict(revision="m1")), \
                patch.object(worker_receipts, "developer_rounds", return_value=[]), \
                patch.object(worker_receipts, "witness_area", return_value=Path("/nowhere")), \
                patch("kit.runtime.instruction_sources.protected_files", return_value=()), \
                patch.object(worker_receipts, "import_head", lambda *a, **kw: seen.update(kw)):
            worker_receipts.verify_worker_head({}, Path("/nowhere"), state, action, "h2")
        self.assertEqual(seen["scope"], ["pkg/icons.ts", "pkg/gen.ts", "lock.yaml"])


if __name__ == "__main__":
    unittest.main()
