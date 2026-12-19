"""The step a lead is told is decided by the admission its dispatch will face, with every gate."""
import copy
from types import SimpleNamespace
import unittest

from kit.runtime import broker, director_channel
from kit.runtime.admission import LaunchHeld
from kit.runtime.dispatch import Refused, acknowledge, new_state
from kit.runtime.workflow import authorize_stage, begin_task, finish_stage

TARGETS = {stage: dict(role=stage + "-role") for stage in ("refinement", "plan", "development", "conformance", "qa")}
MOVED = "task belongs to Sprint 1; selected iteration is Sprint 2"


def channel(**gates):
    admission = broker.Broker("project", None, None, {}, clock=gates.pop("clock", lambda: 100),
                              archive_plan=lambda *_: None, targets=TARGETS, **gates)
    return SimpleNamespace(cfg=dict(targets=TARGETS), broker=admission)


def developing():
    """A registered Task whose plan is approved and whose development is the next dispatch."""
    state = new_state("project"); state["epoch"] = 1
    begin_task(state, 31, ["AC-1"])
    action = authorize_stage(state, 31, "plan", 1)
    acknowledge(state, action["id"], 1, "t1")
    finish_stage(state, 31, action["id"], 1, "approved")
    task = state["tasks"]["31"]
    task.update(approvedPlan="plan1", launchAdmission=dict(policy="test"))
    return state, task


class LeadStepTests(unittest.TestCase):
    def test_a_gate_the_stage_rule_does_not_know_refuses_the_step(self):
        state, task = developing()
        asked = []
        def moved(issue):
            asked.append(issue)
            raise LaunchHeld(MOVED)
        before = copy.deepcopy(state)
        held = channel(check_iteration=moved)
        # The stage rule alone, which a channel with no broker admission falls back to, sees nothing wrong.
        self.assertIsNone(director_channel.dispatch_refusal(SimpleNamespace(cfg=dict(targets=TARGETS)), state, 31, "development"))
        self.assertEqual(director_channel.dispatch_refusal(held, state, 31, "development"), MOVED)
        self.assertEqual(director_channel.dispatch_refusal(held, state, 31, "development"), MOVED)
        # Nothing was reserved, and one pass that asks twice measured the outside gate once.
        self.assertEqual((state, asked), (before, [31]))
        # The start gate and a stage nobody is configured for are refused the same way.
        task["launchAdmission"]["requiresStart"] = True
        self.assertIn("task-start gate", director_channel.dispatch_refusal(channel(), state, 31, "development"))
        task["launchAdmission"].pop("requiresStart")
        self.assertIsNone(director_channel.dispatch_refusal(channel(), state, 31, "development"))
        bare = channel()
        bare.cfg = dict(targets={})
        self.assertEqual(director_channel.dispatch_refusal(bare, state, 31, "development"), "task has no eligible worker stage")

    def test_a_refinement_dispatch_is_checked_and_an_unreadable_gate_hides_nothing(self):
        state = new_state("project"); state["epoch"] = 1
        begin_task(state, 31, ["AC-1"])
        def moved(issue):
            raise LaunchHeld(MOVED)
        self.assertEqual(director_channel.bound_stage(state, 31, state["tasks"]["31"]), "refinement")
        self.assertEqual(director_channel.dispatch_refusal(channel(check_iteration=moved), state, 31, "refinement"), MOVED)
        def unread(issue):
            raise OSError("tracker unreachable")
        self.assertIsNone(director_channel.dispatch_refusal(channel(check_iteration=unread), state, 31, "refinement"))
        # A channel with no broker admission falls back to the stage rule.
        self.assertIsNone(director_channel.dispatch_refusal(SimpleNamespace(cfg=dict(targets=TARGETS)), state, 31, "refinement"))

    def test_the_dispatch_asks_its_gates_again_and_the_lead_step_reuses_the_answer_for_five_minutes(self):
        now = [100]
        calls = []
        def gate(issue):
            calls.append(issue)
            if len(calls) == 2:
                raise LaunchHeld(MOVED)
        kept = {}
        step = broker.kept_gate(kept, "iteration", gate, lambda: now[0], fresh=False)
        dispatch = broker.kept_gate(kept, "iteration", gate, lambda: now[0], fresh=True)
        step(31); step(31)
        self.assertEqual(calls, [31])
        with self.assertRaisesRegex(LaunchHeld, MOVED):
            dispatch(31)
        # The lead's step now reads the dispatch's refusal, until it is five minutes old.
        with self.assertRaisesRegex(Refused, MOVED):
            step(31)
        self.assertEqual(len(calls), 2)
        now[0] += broker.GATE_KEPT
        step(31)
        self.assertEqual(len(calls), 3)
        self.assertIsNone(broker.kept_gate(kept, "resources", None, lambda: now[0], fresh=False))


if __name__ == "__main__":
    unittest.main()
