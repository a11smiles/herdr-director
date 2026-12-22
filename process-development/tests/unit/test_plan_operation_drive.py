"""After the corrected plan is approved the real passes carry the Task back to its delivered state on the same head and owe it a new delivery review."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime import task_publication as tp
from kit.runtime.delivery_review import rerun_owed, ruled_since
from kit.runtime.dispatch import acknowledge, settle
from kit.runtime.workflow import authorize_draft, authorize_stage, carry_held_verdicts, finish_stage
from test_plan_operation_remeasure import NEW, turn, with_history
from test_plan_operation_return import HEAD, ISSUE, PR, RETURN, stop, world
from test_stop_rulings import ruled



def approve_corrected_plan(cfg, store):
    """The architect's corrected plan is drafted, reviewed and approved the way the broker records it."""
    from kit.runtime import operational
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
    task["approvedPlan"] = NEW
    operational.park(state, review, 30)
    store.append(store.read()[0], state)


class DriveTests(unittest.TestCase):
    def test_the_passes_carry_the_returned_task_to_complete_on_the_same_head_and_owe_it_one_new_review(self):
        cfg, store = world(self)
        with_history(cfg, store)
        _, state = store.read()
        state["actions"]["lead"]["reviewVerdict"] = dict(action="rev-1", status="Not Ready", pr=PR, head=HEAD)
        state["tasks"][str(ISSUE)]["started"]["head"] = "c" * 40  # the commit the task branch began from
        store.append(store.read()[0], state)
        stop(cfg, store)
        ruled(cfg, store, RETURN, closure="Correct operation O2.")
        approve_corrected_plan(cfg, store)
        self.assertEqual(carry_held_verdicts(store, "m"), {ISSUE and "7": ["development"]})
        _, state = store.read()
        task = state["tasks"][str(ISSUE)]
        self.assertEqual(task["stage"], "conformance", "the old plan's verdicts do not stand: the first stage without one")
        for stage in ("conformance", "qa", "completion"):
            handed = turn(state, stage)
        self.assertEqual(task["stage"], "publish-task-pr")
        handed.update(inputHead=HEAD)
        task.update(prReceipt=handed["id"])
        store.append(store.read()[0], state)
        patches = [patch.object(tp, "project_binding", return_value=dict(slug="o/r")), patch.object(tp, "advance_migrations"),
                   patch.object(tp, "link_task"), patch.object(tp, "check_iteration")]
        for each in patches:
            each.start()
            self.addCleanup(each.stop)
        store.state["project"] = "o/r"
        job = tp.TaskPublication(dict(cfg, worktree=cfg["witness"]), store, lambda: True)
        self.addCleanup(job.close)
        passes = []
        for step in range(3):
            job.advance(publish=Mock(return_value=dict(pr=PR, head=HEAD, merged=False)), materialize=Mock(),
                        complete=Mock(return_value=dict(next="complete", head=HEAD)))
            passes.append(store.read()[1]["tasks"][str(ISSUE)]["stage"])
        _, state = store.read()
        task = state["tasks"][str(ISSUE)]
        # TaskPublication.advance: publish-task-pr -> verify-task-completion (_publish_changes), -> complete (_completion_changes),
        # and at complete the returned Not Ready verdict is measured again (_changes `returned`), which records gateRechecked.
        self.assertEqual((passes[0], passes[1:], task["publication"]["head"], task.get("gateRechecked")),
                         ("verify-task-completion", ["complete", "complete"], HEAD, "rev-1"))
        # ScheduledReview.continue_prepared: the review of this head is owed again, and the stop the Governor ruled on is not counted.
        last = state["actions"]["rev-1"]
        self.assertTrue(rerun_owed(state, ISSUE, last, "slot-2"), "a new delivery review of the same head is owed")
        self.assertEqual([run for run in [last] if not ruled_since(state, ISSUE, run)], [])


if __name__ == "__main__":
    unittest.main()
