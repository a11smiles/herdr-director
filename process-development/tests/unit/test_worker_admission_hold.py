import unittest
from unittest.mock import Mock

from kit.runtime.admission import LaunchHeld
from kit.runtime.context import recovery_brief
from kit.runtime.task_recovery import assignment, launch_pending
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class WorkerAdmissionHoldTests(unittest.TestCase):
    def setUp(self):
        store=MemoryStore()
        state=store.state
        owner={"machine":"host","terminal":"t1"}
        state.update(owner=owner,directorBootstrap={"epoch":1})
        begin_task(state,413,["Deliver the specified result"])
        task=state["tasks"]["413"]
        task.update(scope_evidence="accepted",stage="development")
        row=dict(assignment(state,"413",task),due=1800)
        state["taskRecovery"]={"413":row}
        channel=Mock(cfg={"project":"r","machine":"host"},store=store)
        channel.enabled.return_value=True
        channel.broker.capacity.return_value=(3,set())
        self.channel, self.store, self.owner, self.row = channel, store, owner, row

    def test_a_resource_hold_is_visible_after_director_context_is_cleared_without_spending_a_turn(self):
        channel, store, owner, row = self.channel, self.store, self.owner, self.row
        channel.dispatch.side_effect=LaunchHeld("launch held by free memory")
        for _ in range(2):
            launch_pending(channel,"/journal",owner,1,"413",row)
        recovered,=recovery_brief(store.state)["task_recovery"]
        self.assertEqual(recovered["admissionHold"],"launch held by free memory")
        self.assertEqual(store.tip,1)
        self.assertEqual(store.state["actions"],{})
        channel.dispatch.side_effect=LaunchHeld("the task failed its readiness checks")
        launch_pending(channel,"/journal",owner,1,"413",row)
        recovered,=recovery_brief(store.state)["task_recovery"]
        self.assertEqual(recovered["admissionHold"],"the task failed its readiness checks")
        self.assertEqual(store.tip,2)
        self.assertEqual(store.state["actions"],{})

    def test_recovery_retries_the_same_issue_assignment_after_memory_becomes_available(self):
        self.channel.dispatch.side_effect = [LaunchHeld("launch held by free memory"), {"receipt": "new"}]
        launch_pending(self.channel, "/journal", self.owner, 1, "413", self.row)
        self.assertTrue(launch_pending(self.channel, "/journal", self.owner, 1, "413", self.row))
        first, second = self.channel.dispatch.call_args_list
        self.assertEqual(first.args[1], second.args[1])
        self.assertEqual(second.args[1]["issue"], 413)

    def test_recovery_from_a_previous_director_terminal_cannot_launch_work(self):
        previous = dict(self.owner, terminal="closed")
        launch_pending(self.channel, "/journal", previous, 1, "413", self.row)
        self.channel.dispatch.assert_not_called()
        self.channel.recover_development.assert_not_called()
