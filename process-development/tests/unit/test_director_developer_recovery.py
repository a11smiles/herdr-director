from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.director_channel import DirectorChannel
from kit.runtime.dispatch import Refused


class DirectorDeveloperRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.area = Path(folder.name)
        self.channel = Mock(cfg={"project": "org/project"})
        self.task = {"stage": "recover-development", "interruptedWorker": "original"}
        self.state = {"tasks": {"7": self.task}, "actions": {}}

    def recover(self):
        return DirectorChannel.recover_development(self.channel, self.area, 7, self.state, "terminal")

    def test_resume_dispatches_the_recovered_state_and_reuses_the_original_dispatch_on_replay(self):
        updated = {"tasks": {"7": dict(self.task, stage="development")}, "actions": {}}
        self.channel.store.read.return_value = ("commit", updated)
        with patch("kit.runtime.refill.recover_evidence") as capture:
            self.recover()
            _, packet, state = self.channel.dispatch.call_args.args
            self.assertEqual(packet["issue"], 7)
            self.assertIs(state, updated)
            (self.area / ("dispatch-" + packet["nonce"])).touch()
            self.state = updated
            self.recover()
            self.channel.dispatch.assert_called_with(self.area, packet, updated)
            capture.assert_called_once_with(self.channel.cfg, self.channel.store, "original", "terminal",
                                            self.channel.enabled)

    def test_missing_interrupted_receipt_or_a_finished_recovery_cannot_launch_a_developer(self):
        for task in ({}, {"stage": "development", "interruptedWorker": "original"}):
            self.state["tasks"]["7"] = task
            with self.subTest(task=task), self.assertRaises(Refused):
                self.recover()
        self.channel.dispatch.assert_not_called()
