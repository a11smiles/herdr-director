import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import unittest
from unittest.mock import Mock, patch

from kit.runtime.refill import resume_released_dependency
from test_effects import MemoryStore


class DependencyResumeTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.owner = dict(machine="host", terminal="t1")
        self.receipt = "interrupted"
        self.store.state.update(owner=self.owner, directorLaunch=dict(id="a"*64),
                                tasks={"8": dict(stage="recover-development", interruptedWorker=self.receipt)},
                                workerRefills={self.receipt: dict(issue=8, dependencies=dict(
                                    observedPrerequisites=True, leaves=[8]))})
        self.channel = Mock(store=self.store, cfg=dict(project="r", worktree="/repo", witness="/repo/head"))
        self.channel.broker.capacity.return_value = (3, [])
        lookup = patch("kit.runtime.herdr.find_director", return_value="t1")
        lookup.start()
        self.addCleanup(lookup.stop)
        ready = patch("kit.runtime.tracker.ready_in_checkout", return_value=True)
        self.ready = ready.start()
        self.addCleanup(ready.stop)

    def resume(self):
        return resume_released_dependency(self.channel, self.receipt, self.owner, 1)

    def test_released_prerequisites_route_the_interrupted_issue_back_to_its_director(self):
        self.resume()
        self.ready.assert_called_once_with("/repo", 8)
        _, issue, state, terminal = self.channel.recover_development.call_args.args
        self.assertEqual((issue, terminal, state["tasks"]["8"]["interruptedWorker"]), (8, "t1", self.receipt))

    def test_a_reported_blocker_without_an_observed_dependency_cannot_trigger_recovery(self):
        self.store.state["workerRefills"][self.receipt]["dependencies"]["observedPrerequisites"] = False
        self.resume()
        self.ready.assert_not_called()
        self.channel.recover_development.assert_not_called()

    def test_an_issue_that_still_fails_its_own_readiness_check_stays_in_recovery(self):
        self.ready.return_value = False
        self.resume()
        self.ready.assert_called_once_with("/repo", 8)
        self.channel.recover_development.assert_not_called()
