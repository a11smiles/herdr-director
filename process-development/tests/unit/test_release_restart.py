import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
import unittest.mock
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
                                      steps=lambda: dict(promotions="merge-verified-train"), out=said.append, leave=left.append)
        self.assertEqual(len(said), 2)
        self.assertRegex(said[1], r"^Restart on the new release goes ahead after \d+ seconds with adjudicator, promotions at "
                                  "merge-verified-train still at work: each step is fenced by the journal")
        self.assertEqual(left, [broker_cli.RELEASE_RELOAD_EXIT])
        # a Task publication step is waited for; only when it ends are the others left behind
        fake = services(busy=("assemblies", "publications"), close=hold.wait)
        said.clear(); left.clear()
        def finish_publication():
            fake.publications.future.done.return_value = True
        timer = threading.Timer(0.6, finish_publication)
        timer.start()
        self.addCleanup(timer.cancel)
        broker_cli.restart_on_release(fake, wait=0.2, uncut_wait=30, steps=lambda: dict(assemblies="publish-train"),
                                      out=said.append, leave=left.append)
        self.assertEqual(len(said), 3)
        self.assertRegex(said[1], r"^Restart on the new release waits for publications, \d+ seconds so far: a Task publication "
                                  "is not cut off, and a build or matrix run would go on beside the one the new broker starts. "
                                  "It is waited for at most 0 minutes$")
        self.assertIn("with assemblies at publish-train still at work", said[2])
        self.assertEqual(left, [broker_cli.RELEASE_RELOAD_EXIT])

    def test_a_build_or_matrix_run_is_never_left_beside_the_one_a_new_broker_would_start(self):
        hold = threading.Event()
        self.addCleanup(hold.set)
        fake = services(busy=("adjudicator", "promotions"), close=hold.wait)
        said, left = [], []
        def finish_matrix():
            fake.promotions.future.done.return_value = True
        timer = threading.Timer(0.6, finish_matrix)
        timer.start()
        self.addCleanup(timer.cancel)
        broker_cli.restart_on_release(fake, wait=0.2, uncut_wait=30, steps=lambda: dict(promotions="verify-train-matrix"),
                                      out=said.append, leave=left.append)
        self.assertEqual(len(said), 3)
        self.assertIn("waits for promotions at verify-train-matrix,", said[1])
        # the matrix ended; only then is the ordinary service left behind
        self.assertIn("with adjudicator still at work", said[2])
        self.assertEqual(left, [broker_cli.RELEASE_RELOAD_EXIT])
        # a train step the journal could not name is treated as one that runs a container, up to the bound
        said.clear(); left.clear()
        broker_cli.restart_on_release(services(busy=("assemblies",), close=hold.wait), wait=0.1, uncut_wait=0.3,
                                      steps=lambda: None, out=said.append, leave=left.append)
        self.assertIn("waits for assemblies,", said[1])
        self.assertIn("with assemblies still at work", said[2])
        self.assertEqual(left, [broker_cli.RELEASE_RELOAD_EXIT])

    def test_the_train_steps_are_read_from_the_journal(self):
        state = dict(jobs={"a": dict(job="train-build", state="reserved", next="publish-train", candidates=[1]),
                           "a2": dict(job="train-build", state="reserved", candidates=[1]),
                           "a3": dict(job="train-build", state="reserved", next="verify-build"),
                           "b": dict(job="train-promotion", state="reserved", preparation=dict(next="merge-verified-train")),
                           "c": dict(job="train-build", state="complete", next="x", candidates=[1])})
        store = Mock(read=Mock(return_value=("tip", state)))
        self.assertEqual(broker_cli.train_steps(store), dict(assemblies="screen-train", promotions="merge-verified-train"),
                         "a build with no step yet is at its assembly, which runs a container")
        self.assertIsNone(broker_cli.train_steps(Mock(read=Mock(side_effect=OSError("gone")))))
        self.assertLessEqual({"verify-build", "verify-train-matrix", "assemble-promotion"}, broker_cli.HEAVY_STEPS)

    def test_steps_that_end_within_the_bound_need_no_forced_exit(self):
        said, left = [], []
        broker_cli.restart_on_release(services(busy=("publications",)), wait=5, out=said.append, leave=left.append)
        self.assertEqual((len(said), left), (1, []))


if __name__ == "__main__":
    unittest.main()


class ServingThroughARestartWait(unittest.TestCase):
    """A release installed while the train verifies its build: the broker serves on until that step ends."""

    def serving(self, root, now):
        manifest = Path(root) / "release-manifest.json"
        manifest.write_text("one")
        polled = []
        fake = object.__new__(broker_cli.ServeServices)
        for name in ("snapshot", "worker_image", "collector", "delivery_watch", "director_channel", "publications", "owner_stops",
                     "question_holds", "question_alerts", "structure", "debts", "adjudicator", "promotions", "assemblies", "scheduled_reviews", "context",
                     "tab_names", "places", "wait_faults", "cleanup"):
            setattr(fake, name, SimpleNamespace(poll=lambda name=name: polled.append(name), future=None))
        fake.release = broker_cli.ReleaseWatch(manifest, clock=lambda: now[0], interval=5)
        build = dict(job="train-build", state="open", candidates=[123], next="verify-build")
        fake.watch_release(SimpleNamespace(read=lambda: (1, dict(jobs=dict(build=build)))))
        return fake, manifest, polled

    def test_receipts_and_selection_go_on_while_a_build_is_verified_and_the_broker_restarts_when_it_ends(self):
        now, said = [0.0], []
        with tempfile.TemporaryDirectory() as root, unittest.mock.patch("sys.stderr", SimpleNamespace(
                write=lambda text: said.append(text) if text.strip() else None, flush=lambda: None)):
            fake, manifest, polled = self.serving(root, now)
            fake.assemblies.future = Mock(done=Mock(return_value=False))  # the verify-build container is running
            manifest.write_text("two")
            for second in range(6, 190, 6):  # three minutes of passes after the install
                now[0] = second
                fake.poll()
            # every pass collected receipts and ran the Director's pass (selection, dispatch, seats); nothing new was
            # started on the train or published, and the wait was said once a minute
            self.assertEqual((polled.count("collector"), polled.count("director_channel"), polled.count("adjudicator")), (31, 31, 31))
            self.assertEqual([polled.count(name) for name in ("publications", "assemblies", "promotions")], [0, 0, 0])
            self.assertEqual(len(said), 4)
            self.assertRegex(said[0], r"^Process release changed: the restart on the new release waits for assemblies at verify-build, "
                                      r"0 minute\(s\) so far\. Receipts, selection, dispatch and seats go on as usual; no new Task "
                                      r"publication or train step is started\. The broker restarts the moment that step ends, and "
                                      r"after 120 minutes at most$")
            self.assertIn("3 minute(s) so far", said[3])
            # the build ends: the next check restarts the broker on the new release
            fake.assemblies.future.done.return_value = True
            now[0] += 6
            with self.assertRaises(SystemExit) as stopped:
                fake.poll()
            self.assertEqual((stopped.exception.code, said[-1]), (broker_cli.RELEASE_RELOAD_EXIT,
                             "Process release changed; restarting the broker on the new release"))

    def test_a_release_change_restarts_at_once_beside_a_step_that_may_be_left_and_after_the_longest_wait(self):
        now = [0.0]
        with tempfile.TemporaryDirectory() as root, unittest.mock.patch("sys.stderr"):
            fake, manifest, polled = self.serving(root, now)
            fake.adjudicator.future = Mock(done=Mock(return_value=False))  # a review: fenced by the journal, never waited for
            manifest.write_text("two")
            now[0] = 6
            self.assertRaises(SystemExit, fake.poll)
            fake, manifest, polled = self.serving(root, now)
            fake.publications.future = Mock(done=Mock(return_value=False))
            manifest.write_text("two")
            now[0] = 12
            fake.poll()
            now[0] = 12 + broker_cli.UNCUT_WAIT
            self.assertRaises(SystemExit, fake.poll)
