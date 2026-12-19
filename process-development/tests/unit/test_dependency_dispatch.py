import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import unittest
from unittest.mock import Mock, patch

from kit.runtime.refill import dispatch_dependency_leaf
from test_effects import MemoryStore


class DependencyDispatchTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.owner = dict(machine="host", terminal="t1")
        row = dict(issue=8, replacement=9, next="replacement-dispatched",
                   dependencies=dict(leaves=[8, 9, 10, 11, 12]))
        self.store.state.update(owner=self.owner, directorLaunch=dict(id="a"*64),
                                tasks={"8": dict(stage="recover-development"), "9": dict(stage="plan")},
                                landedTasks={"10": {}}, workerRefills={"wait": row})
        self.channel = Mock(store=self.store, cfg=dict(project="r", worktree="/repo", witness="/repo/head"))
        self.channel.broker.capacity.return_value = (3, [])
        lookup = patch("kit.runtime.herdr.find_director", return_value="t1")
        lookup.start()
        self.addCleanup(lookup.stop)

    def dispatch(self):
        return dispatch_dependency_leaf(self.channel, "wait", self.owner, 1)

    def test_free_issue_slot_goes_to_an_eligible_unfinished_prerequisite(self):
        self.channel.select.side_effect = [dict(next="no-eligible-task"), dict(next="dispatch", issue=12)]
        self.dispatch()
        self.assertEqual([call.kwargs["eligible"] for call in self.channel.select.call_args_list], [{11}, {12}])
        self.assertEqual(self.channel.dispatch.call_args.args[1]["issue"], 12)
        self.assertEqual(self.channel.dispatch.call_count, 1)

    def test_project_at_capacity_keeps_its_pending_prerequisites_queued(self):
        self.channel.broker.capacity.return_value = (3, [100, 101, 102])
        self.dispatch()
        self.channel.select.assert_not_called()
        self.channel.dispatch.assert_not_called()

    def test_losing_ownership_during_selection_prevents_the_old_director_from_dispatching(self):
        def change_owner(*args, **kwargs):
            self.store.state["owner"] = dict(machine="other", terminal="t2")
            return dict(next="dispatch", issue=11)
        self.channel.select.side_effect = change_owner
        self.dispatch()
        self.channel.select.assert_called_once()
        self.channel.dispatch.assert_not_called()
