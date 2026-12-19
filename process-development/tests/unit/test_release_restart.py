import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import broker_cli


def services(busy=(), close=lambda: None):
    """A stand-in for the serving services: `busy` names those with a step in flight."""
    names = ("publications", "adjudicator", "promotions")
    fake = SimpleNamespace(close=close)
    for name in names:
        future = Mock(done=Mock(return_value=name not in busy))
        setattr(fake, name, SimpleNamespace(future=future))
    return fake


class ReleaseRestart(unittest.TestCase):
    def test_a_release_change_restarts_at_once_when_nothing_is_in_flight(self):
        said, left = [], []
        broker_cli.restart_on_release(services(), wait=5, out=said.append, leave=left.append)
        self.assertEqual((said, left), ([], []), "the ordinary close ran and the broker exits by itself")

    def test_steps_in_flight_are_named_waited_for_a_bounded_time_and_then_left_to_the_new_broker(self):
        hold = threading.Event()
        self.addCleanup(hold.set)
        said, left = [], []
        broker_cli.restart_on_release(services(busy=("adjudicator", "promotions"), close=hold.wait), wait=0.2,
                                      out=said.append, leave=left.append)
        self.assertEqual(said, [
            "Restart on the new release waits up to 0 seconds for the steps in flight: adjudicator, promotions",
            "Restart on the new release goes ahead with adjudicator, promotions still at work: each step is fenced by the "
            "journal and the new broker takes it up again"])
        self.assertEqual(left, [broker_cli.RELEASE_RELOAD_EXIT])

    def test_steps_that_end_within_the_bound_need_no_forced_exit(self):
        said, left = [], []
        broker_cli.restart_on_release(services(busy=("publications",)), wait=5, out=said.append, leave=left.append)
        self.assertEqual((len(said), left), (1, []))


if __name__ == "__main__":
    unittest.main()
