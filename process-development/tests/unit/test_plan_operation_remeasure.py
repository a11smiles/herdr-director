"""After the Governor returns the plan for an operation, the corrected plan is reviewed like any plan and the held verdicts are measured
again on the published head, each once, with no developer turn."""
import unittest
from unittest.mock import patch  # noqa: F401

from kit.runtime import operational
from kit.runtime.dispatch import acknowledge, settle
from kit.runtime.workflow import authorize_draft, authorize_stage, finish_stage
from test_plan_operation_return import HEAD, ISSUE, PLAN, RETURN, stop, world
from test_stop_rulings import ruled

NEW = "n" * 64


def with_history(cfg, store):
    """The Task's earlier plan turns, as the process recorded them before its development."""
    _, state = store.read()
    state["actions"]["plan-1"] = dict(id="plan-1", issue=ISSUE, stage="plan", status="settled", disposition="approved", plan=PLAN,
                                      epoch=1, ordinal=1, cause="initial")
    state["stages"][f"{ISSUE}/plan"] = ["plan-1"]
    store.append(store.read()[0], state)


def turn(state, stage, **fields):
    action = authorize_stage(state, ISSUE, stage, 1)
    action.update(fields)
    acknowledge(state, action["id"], 1, "t-" + stage)
    finish_stage(state, ISSUE, action["id"], 1, "approved")
    return action


class RemeasureTests(unittest.TestCase):
    def test_the_corrected_plan_is_reviewed_and_conformance_qa_and_completion_are_measured_again_without_a_developer_turn(self):
        cfg, store = world(self)
        with_history(cfg, store)
        stop(cfg, store)
        ruled(cfg, store, RETURN, closure="Correct operation O2.")
        _, state = store.read()
        task = state["tasks"][str(ISSUE)]
        developed = list(state["stages"][f"{ISSUE}/development"])
        draft = authorize_draft(state, ISSUE, 1)
        acknowledge(state, draft["id"], 1, "t-draft")
        settle(state, draft["id"], 1, "approved")
        task.update(active=None, candidatePlan=NEW)
        operational.record_draft(task, dict(plan=NEW))
        self.assertNotIn("planReturn", task)
        review = authorize_stage(state, ISSUE, "plan", 1)
        review["plan"] = NEW
        acknowledge(state, review["id"], 1, "t-plan")
        finish_stage(state, ISSUE, review["id"], 1, "approved")
        task["approvedPlan"] = NEW
        self.assertEqual(task["stage"], "development")
        seen = []
        for stage in ("conformance", "qa", "completion"):
            from kit.runtime.workflow import advance_held
            advance_held(state, ISSUE, task)
            self.assertEqual(task["stage"], stage, "the verdicts of the old plan do not stand for the new one")
            seen.append(turn(state, stage)["stage"])
        self.assertEqual((seen, state["stages"][f"{ISSUE}/development"], task["started"]["plan"]), (
            ["conformance", "qa", "completion"], developed, PLAN))
        self.assertEqual(task["publication"]["head"], HEAD)


if __name__ == "__main__":
    unittest.main()
