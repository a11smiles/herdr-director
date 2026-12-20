"""The step the lead is named is a step the dispatch's admission accepts, or a wait that names what is owed."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import itertools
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
    def test_the_stage_the_router_names_is_admitted_or_the_router_names_a_wait(self):
        names, trail = {}, []
        for at, kinds, dispute, answered in itertools.product(REVIEWS, itertools.product(VERDICT, repeat=3), (False, True), (False, True)):
            held = dict(zip(REVIEWS, kinds))
            channel, state = synthetic(at, held, dispute, answered)
            label = f"{at} {held} dispute={dispute} answered={answered}"
            status = routed_status(channel, state, 123)
            trail.append(status)
            named = status["stage"]
            names[named] = names.get(named, 0) + 1
            if status["nextAction"] or named not in (*REVIEWS, "development"):
                continue
            if status["wait"]:
                self.assertEqual((status["wait"]["next"], status["wait"]["stage"]), ("await-admission", named), label)
                self.assertTrue(status["wait"]["owedBy"] and status["wait"]["owed"], label)
                self.assertIsNotNone(dispatch_error(channel, state, 123, named), label)
                continue
            self.assertIsNone(dispatch_error(channel, state, 123, named), label)
            if named in REVIEWS:
                self.assertIsNone(reviewed_head(state, 123, named, held_task(state, named)), label)
        self.assertGreater(len(names), 3)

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
