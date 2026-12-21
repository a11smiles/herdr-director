import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime import github_gateway as gateway


class GatewayPriorityTests(unittest.TestCase):
    def shared(self):
        self.slept = []
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return gateway.Shared(folder.name, clock=lambda: 1000.0, sleep=self.slept.append)

    def test_a_hold_on_one_resource_does_not_delay_reads_of_another(self):
        shared = self.shared()
        shared.block("search", 4000.0)
        shared.turn("search", "read")
        self.assertEqual(self.slept, [3000.0])
        shared.turn("core", "read")
        self.assertLess(self.slept[-1], 1, "a core read waits for the search reset")

    def test_spacing_between_reads_still_holds(self):
        shared = self.shared()
        shared.turn("core", "read")
        shared.turn("graphql", "read")
        self.assertEqual(len(self.slept), 1)
        self.assertAlmostEqual(self.slept[0], 0.1)

    def test_a_write_is_sent_without_waiting_for_the_floor_hold(self):
        shared = self.shared()
        shared.hold_under_floor = Mock()
        done = Mock(returncode=0)
        gateway.send(["gh", "pr", "merge"], ("graphql", "write"), shared, "gh", run=Mock(return_value=done))
        shared.hold_under_floor.assert_not_called()
        gateway.send(["gh", "pr", "list"], ("graphql", "read"), shared, "gh", run=Mock(return_value=done))
        shared.hold_under_floor.assert_called_once()


class GatewayRetryAfterBoundTests(unittest.TestCase):
    def test_a_limit_that_keeps_naming_a_retry_after_is_returned_to_the_caller(self):
        slept = []
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        shared = gateway.Shared(folder.name, clock=lambda: 1000.0, sleep=slept.append, spacing=dict.fromkeys(gateway.SPACING, 0))
        refused = Mock(returncode=1, stderr=b"HTTP 403: API rate limit exceeded. retry-after: 1")
        run = Mock(return_value=refused)
        done = gateway.send(["gh", "pr", "list"], ("core", "read"), shared, None, run=run, sleep=slept.append, clock=lambda: 1000.0)
        self.assertIs(done, refused)
        self.assertEqual(run.call_count, gateway.STATED_TRIES + 1)


if __name__ == "__main__":
    unittest.main()
