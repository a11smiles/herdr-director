import unittest
from unittest.mock import Mock

from kit.runtime.admission import LaunchHeld
from kit.runtime.context import recovery_brief
from kit.runtime.task_recovery import assignment, launch_pending
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class WorkerAdmissionHoldTests(unittest.TestCase):
    def test_a_resource_hold_is_visible_after_director_context_is_cleared_without_spending_a_turn(self):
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
