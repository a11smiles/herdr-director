import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import broker_cli


def services(busy=(), close=lambda: None):
    """A stand-in for the serving services: `busy` names those with a step in flight."""
    names = ("publications", "adjudicator", "promotions", "assemblies")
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

    def test_ordinary_steps_in_flight_are_named_waited_for_a_bounded_time_and_then_left_to_the_new_broker(self):
        hold = threading.Event()
        self.addCleanup(hold.set)
        said, left = [], []
        broker_cli.restart_on_release(services(busy=("adjudicator", "scheduled"), close=hold.wait), wait=0.2,
                                      out=said.append, leave=left.append)
        self.assertEqual(said[0], "Restart on the new release waits up to 0 seconds for the steps in flight: adjudicator")
        self.assertRegex(said[1], r"^Restart on the new release goes ahead after \d+ seconds with adjudicator still at work: each step "
                                  "is fenced by the journal and the new broker takes it up again$")
        self.assertEqual(left, [broker_cli.RELEASE_RELOAD_EXIT])

    def test_a_train_step_is_left_like_any_other_and_named_while_a_publication_is_waited_for(self):
        hold = threading.Event()
        self.addCleanup(hold.set)
        said, left = [], []
        broker_cli.restart_on_release(services(busy=("adjudicator", "promotions"), close=hold.wait), wait=0.2, uncut_wait=30,
                                      steps=lambda: dict(promotions="verify-train-matrix"), out=said.append, leave=left.append)
        self.assertEqual(len(said), 2)
        self.assertRegex(said[1], r"^Restart on the new release goes ahead after \d+ seconds with adjudicator, promotions at "
                                  "verify-train-matrix still at work: each step is fenced by the journal")
        self.assertEqual(left, [broker_cli.RELEASE_RELOAD_EXIT])
        # a Task publication step is waited for; only when it ends are the others left behind
        fake = services(busy=("assemblies", "publications"), close=hold.wait)
        said.clear(); left.clear()
        def finish_publication():
            fake.publications.future.done.return_value = True
        timer = threading.Timer(0.6, finish_publication)
        timer.start()
        self.addCleanup(timer.cancel)
        broker_cli.restart_on_release(fake, wait=0.2, uncut_wait=30, steps=lambda: dict(assemblies="verify-build"),
                                      out=said.append, leave=left.append)
        self.assertEqual(len(said), 3)
        self.assertRegex(said[1], r"^Restart on the new release waits for publications, \d+ seconds so far: a Task publication "
                                  "step is not cut off. It is waited for at most 0 minutes$")
        self.assertIn("with assemblies at verify-build still at work", said[2])
        self.assertEqual(left, [broker_cli.RELEASE_RELOAD_EXIT])
        # a publication step that outlasts its bound ends the wait, and that is said
        said.clear(); left.clear()
        broker_cli.restart_on_release(services(busy=("publications",), close=hold.wait), wait=0.1, uncut_wait=0.3,
                                      out=said.append, leave=left.append)
        self.assertIn("waits for publications,", said[1])
        self.assertIn("with publications still at work", said[2])
        self.assertEqual(left, [broker_cli.RELEASE_RELOAD_EXIT])

    def test_the_train_steps_are_read_from_the_journal(self):
        state = dict(jobs={"a": dict(job="train-build", state="reserved", next="verify-build"),
                           "b": dict(job="train-promotion", state="reserved", preparation=dict(next="merge-verified-train")),
                           "c": dict(job="train-build", state="complete", next="x")})
        store = Mock(read=Mock(return_value=("tip", state)))
        self.assertEqual(broker_cli.train_steps(store), dict(assemblies="verify-build", promotions="merge-verified-train"))
        self.assertEqual(broker_cli.train_steps(Mock(read=Mock(side_effect=OSError("gone")))), {})

    def test_steps_that_end_within_the_bound_need_no_forced_exit(self):
        said, left = [], []
        broker_cli.restart_on_release(services(busy=("publications",)), wait=5, out=said.append, leave=left.append)
        self.assertEqual((len(said), left), (1, []))


if __name__ == "__main__":
    unittest.main()
