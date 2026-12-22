"""The two broker events that replace a Task's scope (a plan scope decision, a refined plan with new resources) drop the
claims of files that left it in the same step."""
import unittest
from unittest.mock import Mock

from kit.runtime.broker import record_successor
from test_broker_settle import SettleCase


def row(**over):
    base = dict(stage="development", active=None, approvedPlan="plan1", criteria=["c1"], slotEpoch=1,
                resources=dict(files=["a.ts", "b.ts"], sql=False, heavy=False),
                launchAdmission=dict(policy="launch-rules", hotFiles=["b.ts"], writeFiles=["a.ts", "b.ts"]))
    base.update(over)
    return base


class SuccessorTrimsClaims(unittest.TestCase):
    def test_a_scope_decision_that_narrows_the_task_drops_the_claims_of_the_files_that_left(self):
        state = dict(epoch=1, owner=dict(machine="m"), landedTasks={}, tasks={"12": row()})
        request = dict(epoch=1, issue=12, approved="plan1", criteria=["c2"], source="lead", reason="r",
                       resources=dict(files=["a.ts"], sql=False, heavy=False))
        record_successor(state, request, machine="m", read_plan_text=Mock(return_value=""), check_registration=None)
        task = state["tasks"]["12"]
        self.assertEqual((task["stage"], task["launchAdmission"]["writeFiles"], task["launchAdmission"]["hotFiles"]),
                         ("plan", ["a.ts"], []))


class RefinementTrimsClaims(SettleCase):
    def test_a_refined_plan_with_new_resources_drops_the_claims_of_the_files_that_left(self):
        task = self.state["tasks"]["1"]
        task.update(row(stage="plan", active="a1", candidatePlan="p0"))
        self.action(stage="refinement", previousPlan="p0")
        self.broker.verify_assessment = Mock(return_value=dict(plan="p1", resources=dict(files=["a.ts"], sql=False, heavy=False)))
        request = self.request(stage="refinement", assessment="digest")
        shape = self.shape(request, self.state)
        shape.bind(self.state["actions"]["a1"])
        self.broker._settle_action(self.state, self.state["actions"]["a1"], request, shape)
        self.assertEqual((task["launchAdmission"]["writeFiles"], task["launchAdmission"]["hotFiles"]), (["a.ts"], []))
