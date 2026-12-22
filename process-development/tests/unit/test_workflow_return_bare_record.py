import unittest

from kit.runtime.workflow import begin_task, current


class BareRecordTests(unittest.TestCase):
    """A record that has no stage history yet (no `stages`, no `actions`) holds no Task that was returned to the backlog."""

    def test_a_task_in_a_record_without_stage_history_reads_as_it_is(self):
        state = dict(tasks={"7": dict(stage="plan", criteria=["AC-1"])})
        self.assertEqual(current(state, 7)["stage"], "plan")
        self.assertNotIn("replanned", state["tasks"]["7"])

    def test_a_task_registered_in_a_record_without_stage_history_is_not_a_returned_task(self):
        state = dict(project="p", epoch=1, tasks={}, actions={})
        begin_task(state, 7, ["AC-1"])
        self.assertNotIn("returnedPlan", state["tasks"]["7"])
        self.assertEqual(current(state, 7)["stage"], state["tasks"]["7"]["stage"])
