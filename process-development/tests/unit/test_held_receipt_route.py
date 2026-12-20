"""The step the lead is named is a step the dispatch's admission accepts, or a wait that names what is owed."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import itertools
import tempfile
import unittest
from types import SimpleNamespace

from kit.runtime.director_channel import dispatch_error
from kit.runtime.dispatch import new_state
from kit.runtime.issue_team import team_status as routed_status
from kit.runtime.workflow import advance_held, held_stage, reviewed_head

HEAD, PLAN = "a" * 40, "p" * 64
REVIEWS = ("conformance", "qa", "completion")
VERDICT = {"none": None, "approved": "approved", "rejected": "revision-required"}


def synthetic(at, held, dispute, answered):
    """Task #123 at stage `at`, its delivered head holding the verdicts in `held`, with a pending dispute or a correction
    answered without a change of head as asked."""
    state = new_state("org/repo")
    state.update(epoch=1, owner=dict(machine="local"))
    state.setdefault("tasks", {})
    state["actions"]["dev"] = dict(id="dev", issue=123, stage="development", status="settled", disposition="approved", head=HEAD,
                                   inputHead=HEAD if answered else "b" * 40, plan=PLAN)
    rechecks = {}
    for stage in REVIEWS:
        kind = held[stage]
        state["stages"][f"123/{stage}"] = []
        if VERDICT[kind]:
            key = f"{stage}-1"
            state["actions"][key] = dict(id=key, issue=123, stage=stage, status="settled", disposition=VERDICT[kind],
                                         inputHead=HEAD, plan=PLAN, **({"finding": "f" * 64} if kind == "rejected" else {}))
            state["stages"][f"123/{stage}"].append(key)
        if answered:
            rechecks[stage] = "dev"
    state["stages"]["123/development"] = ["dev"]
    state["tasks"]["123"] = dict(stage=at, active=None, artifact="dev", approvedPlan=PLAN, criteria=["AC1"], correction=None,
                                 resolved=[], rechecks=rechecks, ownerReopened=[])
    if dispute:
        state["tasks"]["123"]["disputeCase"] = dict(state="pending", receipt=f"{at}-1", head=HEAD, stage=at)
    channel = SimpleNamespace(cfg=dict(machine="local", targets={name: {"role": name} for name in (*REVIEWS, "development")}),
                              enabled=lambda: True, broker=None)
    return channel, state


def held_task(state, stage):
    """The Task as admission reads it for `stage`: moved past the verdicts its head holds."""
    task = copy.deepcopy(state["tasks"]["123"])
    advance_held(state, 123, task)
    assert task["stage"] == stage
    return task


class HeldReceiptRouteTests(unittest.TestCase):
    def named_is_admitted(self, channel, state, label):
        """The step the router names for Task #123 is a dispatch its admission accepts, or a wait that names what is owed."""
        status = routed_status(channel, state, 123)
        named = status["stage"]
        if status["nextAction"] or named not in (*REVIEWS, "development"):
            return status
        if status["wait"]:
            self.assertEqual((status["wait"]["next"], status["wait"]["stage"]), ("await-admission", named), label)
            self.assertTrue(status["wait"]["owedBy"] and status["wait"]["owed"], label)
            self.assertIsNotNone(dispatch_error(channel, state, 123, named), label)
            return status
        self.assertIsNone(dispatch_error(channel, state, 123, named), label)
        if named in REVIEWS:
            self.assertIsNone(reviewed_head(state, 123, named, held_task(state, named)), label)
        return status

    def test_the_stage_the_router_names_is_admitted_or_the_router_names_a_wait(self):
        names = {}
        for at, kinds, dispute, answered in itertools.product(REVIEWS, itertools.product(VERDICT, repeat=3), (False, True), (False, True)):
            held = dict(zip(REVIEWS, kinds))
            channel, state = synthetic(at, held, dispute, answered)
            named = self.named_is_admitted(channel, state, f"{at} {held} dispute={dispute} answered={answered}")["stage"]
            names[named] = names.get(named, 0) + 1
        self.assertGreater(len(names), 3)

    def test_a_delivery_gate_correction_bound_to_a_replaced_head_is_never_named_as_a_dispatch_the_admission_refuses(self):
        from test_gate_answer_head import stale_gate
        with tempfile.TemporaryDirectory() as folder:
            for answered in (True, False):
                state, task = stale_gate(answered)
                channel = SimpleNamespace(cfg=dict(machine="local", witness=folder + "/witness",
                                                   targets={name: {"role": name} for name in (*REVIEWS, "development")}),
                                          enabled=lambda: True, broker=None)
                status = self.named_is_admitted(channel, state, f"answered={answered}")
                # answered: the review of its head is named; not: the lead is told what the process owes, no dispatch
                self.assertEqual((status["stage"], status["nextAction"], bool(status["wait"])),
                                 ("conformance", None, False) if answered else ("development", None, True))
                if not answered:
                    self.assertIn("answer the gate correction", status["wait"]["owed"])

    def test_a_head_that_holds_approving_verdicts_is_routed_past_them_and_a_rejecting_one_is_not(self):
        channel, state = synthetic("conformance", dict(conformance="approved", qa="approved", completion="approved"), False, True)
        task = state["tasks"]["123"]
        self.assertEqual(held_stage(state, 123, task), "publish-task-pr")
        self.assertEqual((task["stage"], sorted(task["rechecks"])), ("conformance", ["completion", "conformance", "qa"]))
        channel, state = synthetic("conformance", dict(conformance="approved", qa="none", completion="none"), False, True)
        self.assertEqual(advance_held(state, 123, state["tasks"]["123"]), ["conformance"])
        self.assertEqual(state["tasks"]["123"]["stage"], "qa")
        channel, state = synthetic("conformance", dict(conformance="approved", qa="rejected", completion="none"), False, False)
        self.assertEqual(held_stage(state, 123, state["tasks"]["123"]), "qa")
        # the rejecting verdict is the developer's to correct until the correction is answered without a new head
        self.assertIsNone(dispatch_error(channel, state, 123, "development"))
        state["tasks"]["123"]["correctionReceipts"] = {"qa-1": "dev"}
        self.assertIn("review receipt", str(dispatch_error(channel, state, 123, "qa")))

    def test_an_owner_resume_of_the_newest_turn_reopens_the_head_over_the_verdicts_before_it(self):
        from kit.runtime.workflow import held_receipt
        channel, state = synthetic("qa", dict(conformance="approved", qa="rejected", completion="none"), False, False)
        task = state["tasks"]["123"]
        state["actions"]["qa-2"] = dict(id="qa-2", issue=123, stage="qa", status="settled", disposition="referred-to-owner",
                                        inputHead=HEAD, plan=PLAN)
        state["stages"]["123/qa"].append("qa-2")
        self.assertEqual(held_receipt(state, 123, "qa", task)["id"], "qa-2")
        task["ownerReopened"] = ["qa-2"]
        self.assertIsNone(held_receipt(state, 123, "qa", task))
        self.assertIsNone(dispatch_error(channel, state, 123, "qa"))

    def test_the_pass_records_the_stage_after_the_verdicts_a_head_holds_for_the_tasks_of_its_machine(self):
        from kit.runtime.workflow import carry_held_verdicts
        from test_effects import MemoryStore
        store = MemoryStore()
        _, state = synthetic("conformance", dict(conformance="approved", qa="approved", completion="none"), False, True)
        store.state = state
        self.assertEqual(carry_held_verdicts(store, "elsewhere"), {})
        self.assertEqual(carry_held_verdicts(store, "local"), {"123": ["conformance", "qa"]})
        self.assertEqual(store.state["tasks"]["123"]["stage"], "completion")
        self.assertEqual(carry_held_verdicts(store, "local"), {})


class ReadinessReadTests(unittest.TestCase):
    def test_evidence_the_tracker_could_not_give_is_read_again_before_the_task_is_held(self):
        from unittest.mock import patch
        from kit.runtime.analyst import measured_readiness
        held = dict(issue=456, ready=False, next="restore-readiness-evidence",
                    gaps=[dict(issue=456, reason="cannot verify current readiness evidence: requirement sizing inventory changed")])
        ready = dict(issue=456, ready=True, next="project-readiness")
        with patch("kit.runtime.analyst.task_review", side_effect=[held, held, ready]) as measured:
            self.assertEqual(measured_readiness(sleep=lambda seconds: None), ready)
        self.assertEqual(measured.call_count, 3)
        with patch("kit.runtime.analyst.task_review", return_value=held) as measured:
            self.assertEqual(measured_readiness(sleep=lambda seconds: None), dict(held, reread=True))
        self.assertEqual(measured.call_count, 3)
        with patch("kit.runtime.analyst.task_review", return_value=dict(held, next="correct-requirement")) as measured:
            self.assertEqual(measured_readiness(sleep=lambda seconds: None)["next"], "correct-requirement")
        self.assertEqual(measured.call_count, 1)

    def test_a_hold_the_process_lifts_by_reading_again_is_not_kept_between_passes(self):
        from kit.runtime.admission import LaunchHeld
        from kit.runtime.broker import kept_gate
        answers = []
        def gate(issue):
            answers.append(issue)
            error = LaunchHeld("Task #456 requires restore-readiness-evidence")
            error.reread = len(answers) == 1
            raise error
        ask = kept_gate({}, "iteration", gate, lambda: 100, fresh=False)
        for _ in range(3):
            with self.assertRaises(LaunchHeld):
                ask(456)
        self.assertEqual(len(answers), 2)


class StoppedHeldTests(unittest.TestCase):
    def stopped(self, held, at, answered=True):
        """Task #123 as the process left it: stopped as a defect because it named dispatching `at` and refused it."""
        channel, state = synthetic(at, held, False, answered)
        task = state["tasks"]["123"]
        said = "the process named dispatching %s as the lead's step and refused that dispatch (this head and plan already have a review receipt)" % at
        task.update(stage="owner-decision", ownerDecision=dict(
            ask=False, asked="a" * 64, at=1, defect=True, governor="stop", noticed=True, receipt="r" * 64, resume=at, stage=at,
            stopped=said + "; no step is left to the team, which is a defect in the process", reason=said,
            examined=dict(kit="old", mark="old")))
        return state, task

    def test_a_stop_for_a_review_its_head_already_holds_is_lifted_and_the_task_moves_to_the_first_stage_without_a_verdict(self):
        from kit.runtime.stop_rulings import held_forward, reexamine
        state, task = self.stopped(dict(conformance="approved", qa="approved", completion="approved"), "conformance")
        self.assertTrue(held_forward(state, 123, "conformance"))
        trail = [reexamine(state, 123, task, 5)]
        self.assertEqual((task["stage"], "ownerDecision" in task, task["rechecks"]), ("publish-task-pr", False, {}))
        state, task = self.stopped(dict(conformance="approved", qa="none", completion="none"), "conformance")
        trail.append(reexamine(state, 123, task, 5))
        self.assertEqual(task["stage"], "qa")
        self.assertEqual(sum("no Governor turn is spent" in line for line in trail), 2)
        # a head whose verdict rejects it is not passed: the stop goes to the Governor as it did
        state, task = self.stopped(dict(conformance="rejected", qa="none", completion="none"), "conformance")
        self.assertFalse(held_forward(state, 123, "conformance"))

    def test_a_task_back_at_development_after_its_turn_delivered_the_head_is_carried_to_the_review_after_it(self):
        channel, state = synthetic("development", dict(conformance="approved", qa="approved", completion="approved"), False, True)
        task = state["tasks"]["123"]
        self.assertEqual(held_stage(state, 123, task), "publish-task-pr")
        task["correction"] = "c" * 64
        self.assertEqual(held_stage(state, 123, task), "development")
        task["correction"] = None
        state["stages"]["123/completion"].clear()
        self.assertEqual(held_stage(state, 123, task), "completion")


class DefectParkLiftTests(unittest.TestCase):
    def parked(self, held, ask, said=None):
        """Task #123 parked on its owner (Governor spent) for a step the process named and then refused."""
        from kit.runtime.stop_rulings import reexamine
        channel, state = synthetic("conformance", held, False, True)
        task = state["tasks"]["123"]
        said = said or ("the process named dispatching conformance as the lead's step and refused that dispatch (stage is closed); "
                        "no step is left to the team, which is a defect in the process")
        task.update(stage="owner-decision", ownerDecision=dict(ask=ask, asked="a" * 64, asks=1, governorSpent=True, noticed=True,
                                                               question="q1", receipt="r" * 64, resume="conformance",
                                                               stage="conformance", stopped=said, reason=said))
        state.setdefault("questions", {})["q1"] = dict(action="owner-stop/" + "r" * 64, issue=123, state="open")
        return state, task, reexamine

    def test_an_owner_asked_defect_park_whose_head_holds_the_verdicts_is_lifted_and_its_alert_withdrawn(self):
        state, task, reexamine = self.parked(dict(conformance="approved", qa="approved", completion="approved"), True)
        trail = [reexamine(state, 123, task, 5)]
        self.assertEqual((task["stage"], "ownerDecision" in task, state["questions"]["q1"].get("withdrawn")), ("publish-task-pr", False, True))

    def test_a_park_that_is_a_decision_of_the_owner_or_whose_head_lacks_a_verdict_is_not_lifted(self):
        state, task, reexamine = self.parked(dict(conformance="approved", qa="approved", completion="approved"), True,
                                             said="the written criteria need a product decision about the empty state")
        trail = [reexamine(state, 123, task, 5)]
        self.assertEqual((task["stage"], "ownerDecision" in task, state["questions"]["q1"].get("withdrawn")), ("owner-decision", True, None))
        state, task, reexamine = self.parked(dict(conformance="rejected", qa="none", completion="none"), True)
        trail.append(reexamine(state, 123, task, 5))
        self.assertEqual((task["stage"], "ownerDecision" in task), ("owner-decision", True))
