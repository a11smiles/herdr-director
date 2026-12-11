import unittest
from unittest.mock import Mock, patch

from kit.runtime.admission import LaunchHeld
from kit.runtime.context import recovery_brief
import subprocess

from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.task_recovery import assignment, launch_pending, launch_admitted, record_admission_hold, recovery_capacity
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
        channel, store, owner, row = self.channel, self.store, self.owner, self.row
        channel.dispatch.return_value = None
        self.assertFalse(launch_pending(channel, "/journal", owner, 1, "413", row))
        self.assertTrue(launch_pending(channel, "/journal", owner, 1, "999", row))
        self.assertTrue(launch_pending(channel, "/journal", owner, 1, "413", dict(row, source="changed")))
        store.state["reviewAssignments"] = {"r": dict(issue=413)}
        with patch("kit.runtime.task_recovery.current_assignment", return_value=True):
            self.assertTrue(launch_pending(channel, "/journal", owner, 1, "413", row))
        del store.state["reviewAssignments"]
        for failure, expected in ((CapacityFull("full"), True), (Refused("no"), False), (OSError("io"), False),
                                  (subprocess.TimeoutExpired("x", 1), False)):
            with self.subTest(failure=type(failure).__name__):
                channel.dispatch.side_effect = failure
                self.assertIs(launch_pending(channel, "/journal", owner, 1, "413", row), expected)
        channel.dispatch.side_effect = None
        recovering = dict(row, next="recover-development")
        store.state["tasks"]["413"].update(stage="recover-development", interruptedWorker="w")
        recovering = dict(assignment(store.state, "413", store.state["tasks"]["413"]), due=1800)
        store.state["taskRecovery"]["413"] = recovering
        channel.recover_development.return_value = {"terminal": "t9"}
        self.assertTrue(launch_pending(channel, "/journal", owner, 1, "413", recovering))
        channel.recover_development.assert_called_once()
        channel.recover_development.side_effect = CapacityFull("full")
        self.assertFalse(launch_pending(channel, "/journal", owner, 1, "413", recovering))


    def test_admission_hold_is_recorded_once_and_only_for_the_current_assignment(self):
        channel, store, owner, row = self.channel, self.store, self.owner, self.row
        record_admission_hold(channel, owner, 1, "413", dict(row, source="stale"), "held")
        record_admission_hold(channel, owner, 1, "999", row, "held")
        record_admission_hold(channel, dict(owner, terminal="old"), 1, "413", row, "held")
        self.assertEqual(store.tip, 0)
        record_admission_hold(channel, owner, 1, "413", row, "held")
        record_admission_hold(channel, owner, 1, "413", row, "held")
        self.assertEqual((store.tip, store.state["taskRecovery"]["413"]["admissionHold"]), (1, "held"))
        real = store.append
        store.append = Mock(side_effect=Conflict())
        record_admission_hold(channel, owner, 1, "413", row, "different")
        store.append = real
        self.assertEqual(store.state["taskRecovery"]["413"]["admissionHold"], "held")

    def test_recovery_capacity_and_parallel_admission_need_two_ready_issues(self):
        channel, store, owner = self.channel, self.store, self.owner
        for failure in (Refused("no"), Conflict(), OSError("io"), ValueError("v"), subprocess.TimeoutExpired("x", 1)):
            channel.broker.capacity.side_effect = failure
            self.assertEqual(recovery_capacity(channel, store.state), (0, set()))
        channel.broker.capacity.side_effect = None
        channel.broker.capacity.return_value = (3, {"t1"})
        cap, admitted = recovery_capacity(channel, store.state)
        self.assertEqual(cap, 3)
        pending = {"413": self.row, "414": dict(self.row, issue=414, source="s2")}
        self.assertEqual(launch_admitted(channel, "/journal", store.state, {"413": self.row}), {})
        self.assertEqual(launch_admitted(channel, "/journal", store.state, pending), {})
        channel.broker.capacity = None
        self.assertEqual(launch_admitted(channel, "/journal", store.state, pending), {})
