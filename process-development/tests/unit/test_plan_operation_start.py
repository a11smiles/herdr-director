"""The Task of a plan returned for an operation stays started under the corrected plan once it is approved."""
import unittest

from kit.runtime import admission, operational
from kit.runtime.dispatch import acknowledge
from kit.runtime.workflow import authorize_draft, authorize_stage, finish_stage
from kit.runtime.dispatch import settle
from test_plan_operation_remeasure import NEW, with_history
from test_plan_operation_return import HEAD, ISSUE, PLAN, stop, world
from test_plan_operation_return import RETURN
from test_stop_rulings import ruled


class StartTests(unittest.TestCase):
    def test_the_approved_corrected_plan_keeps_the_task_started_in_a_project_that_requires_the_start(self):
        cfg, store = world(self)
        with_history(cfg, store)
        _, state = store.read()
        state["tasks"][str(ISSUE)].update(launchAdmission=dict(requiresStart=True),
                                          started=dict(plan=PLAN, head=HEAD, branch="task/7"))
        store.append(store.read()[0], state)
        stop(cfg, store)
        ruled(cfg, store, RETURN, closure="Correct operation O2.")
        _, state = store.read()
        task = state["tasks"][str(ISSUE)]
        draft = authorize_draft(state, ISSUE, 1)
        acknowledge(state, draft["id"], 1, "t-draft")
        settle(state, draft["id"], 1, "approved")
        task.update(active=None, candidatePlan=NEW)
        operational.record_draft(task, dict(plan=NEW))
        review = authorize_stage(state, ISSUE, "plan", 1)
        review["plan"] = NEW
        acknowledge(state, review["id"], 1, "t-plan")
        finish_stage(state, ISSUE, review["id"], 1, "approved")
        review.update(disposition="approved", settledAt=30)
        # What broker._record_outcome does when a plan review is approved.
        task["approvedPlan"] = review["plan"]
        operational.park(state, review, review["settledAt"])
        self.assertEqual((task["stage"], task["started"], admission.awaits_start(task)),
                         ("development", dict(plan=NEW, head=HEAD, branch="task/7"), False))


if __name__ == "__main__":
    unittest.main()
