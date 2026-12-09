from subprocess import CompletedProcess
import unittest
from unittest.mock import Mock, patch

from kit.runtime.bootstrap import deliver_handoff
from test_effects import MemoryStore


class DirectorWakeDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.owner = dict(machine="host", terminal="current")
        self.store.state.update(owner=self.owner, directorLaunch={"id": "launch"})
        self.channel = Mock(store=self.store, cfg={"worktree": "/project"})
        self.channel.enabled.return_value = True
        launch = patch("kit.runtime.herdr.find_director", return_value="current")
        self.locate = launch.start()
        self.addCleanup(launch.stop)
        send = patch("kit.runtime.bootstrap.subprocess.run", return_value=CompletedProcess([], 0))
        self.send = send.start()
        self.addCleanup(send.stop)

    def wake(self):
        deliver_handoff(self.channel, self.owner, 1, "settled-qa")

    def test_a_settled_handoff_sends_only_start_to_the_owning_terminal_once(self):
        self.wake()
        self.wake()
        self.send.assert_called_once_with(["hc", "send", "current", "start"], capture_output=True, timeout=15)
        self.assertEqual(self.store.state["directorHandoffs"]["1"]["settled-qa"], "delivered")

    def test_a_replaced_terminal_never_receives_the_old_handoff(self):
        self.locate.return_value = "replacement"
        self.wake()
        self.send.assert_not_called()
        self.assertEqual(self.store.tip, 0)

    def test_a_failed_transport_leaves_the_handoff_available_to_retry(self):
        self.send.side_effect = [CompletedProcess([], 3), CompletedProcess([], 0)]
        self.wake()
        self.assertNotIn("settled-qa", self.store.state["directorHandoffs"]["1"])
        self.wake()
        self.assertEqual(self.store.state["directorHandoffs"]["1"]["settled-qa"], "delivered")
