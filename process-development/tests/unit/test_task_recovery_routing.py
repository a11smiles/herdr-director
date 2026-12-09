import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.task_recovery import reconcile_task_actions
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class RecoveryRoutingTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        state = self.store.state
        owner = dict(machine="host", terminal="director")
        state.update(owner=owner, directorBootstrap=dict(epoch=1),
                     directorLaunch=dict(owner, id="a" * 64, state="launched"))
        for issue in (41, 42):
            begin_task(state, issue, ["Verify the written criterion."])
            state["tasks"][str(issue)].update(stage="development", scope_evidence="accepted")
        self.channel = Mock(store=self.store, cfg=dict(project="r", machine="host",
                            worktree="/project", witness="/journal/head"))
        self.channel.enabled.return_value = True
        self.channel.broker.capacity.return_value = (3, set())

    def test_an_unavailable_issue_does_not_prevent_another_eligible_issue_from_starting(self):
        self.channel.dispatch.side_effect = [Refused("missing prerequisite"), {"terminal": "worker"}]
        reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "director")
        self.assertEqual([call.args[1]["issue"] for call in self.channel.dispatch.call_args_list], [41, 42])

    def test_replaced_director_terminal_cannot_dispatch_using_its_old_receipt(self):
        reconcile_task_actions(self.channel, clock=lambda: 10, locate=lambda *_: "replacement")
        self.channel.dispatch.assert_not_called()
        self.assertEqual(self.store.tip, 0)
