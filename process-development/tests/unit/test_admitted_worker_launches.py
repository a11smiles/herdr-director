import threading
import unittest
from unittest.mock import Mock, patch

from kit.runtime.task_recovery import assignment, launch_admitted, recovery_capacity
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class AdmittedWorkerLaunchTests(unittest.TestCase):
    def test_parallel_recovery_dispatches_only_admitted_issues_and_only_when_the_project_allows_parallel_workers(self):
        for scenario in (self.dispatches_only_admitted_issues, self.single_issue_project_launches_nothing):
            with self.subTest(scenario.__name__):
                scenario()

    def dispatches_only_admitted_issues(self):
        channel = Mock()
        channel.broker.capacity.return_value = (3, {41, 42, 44})
        state = {"epoch": 1, "owner": {"machine": "host", "terminal": "director"}}
        pending = {"41": {"issue": 41, "next": "dispatch"},
                   "42": {"issue": 42, "next": "recover-development"},
                   "43": {"issue": 43, "next": "dispatch"},
                   "44": {"issue": 44, "next": "observe-owner-release"}}
        with patch("kit.runtime.task_recovery.launch_pending", return_value=True) as launch:
            self.assertEqual(launch_admitted(channel, "/requests", state, pending), {"41": True, "42": True})
        self.assertCountEqual([call.args[-1]["issue"] for call in launch.call_args_list], [41, 42])

    def single_issue_project_launches_nothing(self):
        channel = Mock()
        channel.broker.capacity.return_value = (1, {41, 42})
        pending = {str(issue): {"issue": issue, "next": "dispatch"} for issue in (41, 42)}
        with patch("kit.runtime.task_recovery.launch_pending") as launch:
            self.assertEqual(launch_admitted(channel, "/requests", {"epoch": 1}, pending), {})
        launch.assert_not_called()

    def test_capacity_observation_failure_leaves_each_issue_for_individual_recovery(self):
        channel = Mock()
        channel.broker.capacity.side_effect = OSError("Herdr temporarily unavailable")
        self.assertEqual(recovery_capacity(channel, {}), (0, set()))
        channel.dispatch.assert_not_called()

    def test_slow_worker_startup_does_not_serialize_other_admitted_issues(self):
        store = MemoryStore()
        state = store.state
        owner = dict(machine="host", terminal="director")
        state.update(owner=owner, directorBootstrap=dict(epoch=1),
                     directorLaunch=dict(owner, id="a" * 64, state="launched"))
        for issue in (41, 42, 43):
            begin_task(state, issue, ["Deliver the written result."])
            state["tasks"][str(issue)].update(stage="development", scope_evidence="accepted", slotEpoch=1)  # registered for a seat, as the process does
            previous = f"plan-{issue}"
            state["actions"][previous] = dict(id=previous, issue=issue, stage="plan", epoch=1,
                                              status="settled", disposition="approved")
        channel = Mock(store=store, cfg=dict(project="r", machine="host", worktree="/project", witness="/journal/head"))
        channel.enabled.return_value = True
        channel.broker.capacity.return_value = (3, set())
        ready = threading.Barrier(3, timeout=3)
        def launch(area, packet, current):
            ready.wait()
            return {"terminal": f"t{packet['issue']}"}
        channel.dispatch.side_effect = launch
        pending = {key: assignment(state, key, task) for key, task in state["tasks"].items()}
        results = launch_admitted(channel, "/journal/requests", state, pending)
        self.assertEqual(results, {"41": True, "42": True, "43": True})
        self.assertCountEqual([call.args[1]["issue"] for call in channel.dispatch.call_args_list], [41, 42, 43])
