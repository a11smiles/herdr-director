import hashlib
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused
from kit.runtime.stall_watch import terminal_signal


class WorkerStallSignalTests(unittest.TestCase):
    def setUp(self):
        self.state = {"actions": {"receipt": {"status": "acknowledged"}}}
        self.view = {"herdr": "live", "terminal": "t2"}
        self.read = Mock(return_value=Mock(stdout=b"private worker screen"))

    def signal(self):
        return terminal_signal({}, self.state, {"machine": "local"}, "receipt", self.read)

    def test_live_observation_records_only_the_screen_digest_and_sends_no_input(self):
        with patch("kit.runtime.stall_watch.owned_session", return_value=self.view):
            result = self.signal()
        self.assertEqual(result, dict(self.view, delivery="acknowledged",
                         screenSha256=hashlib.sha256(b"private worker screen").hexdigest()))
        self.assertEqual(self.read.call_args.args[0], ["hc", "read", "--lines", "0", "t2"])
        self.read.assert_called_once()

    def test_reused_terminal_address_cannot_supply_another_workers_stall_evidence(self):
        with patch("kit.runtime.stall_watch.owned_session", side_effect=[self.view, dict(self.view, herdr="absent")]):
            with self.assertRaisesRegex(Refused, "worker changed"):
                self.signal()

    def test_finished_session_needs_no_screen_read(self):
        with patch("kit.runtime.stall_watch.owned_session", return_value=dict(self.view, herdr="finished")):
            self.assertEqual(self.signal(), {"terminal": "t2", "herdr": "finished", "delivery": "acknowledged"})
        self.read.assert_not_called()
