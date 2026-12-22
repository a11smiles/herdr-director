"""The metadata sweep writes one pull request at a time under that pull request's own lock, never one lock for the whole sweep:
a step on one pull request never waits for a sweep over the others, and the sweep never writes a pull request a step is writing."""
import runtime_loaded  # noqa: F401
import threading
import unittest
from unittest.mock import Mock

from kit.runtime import metadata_assessment as assessment, task_publication as tp


class _Checkout:
    def __init__(self, binding):
        pass

    def __enter__(self):
        return dict(root="/r")

    def __exit__(self, *args):
        return False


class SweepLockTests(unittest.TestCase):
    def sweep(self, repaired, block=None):
        now = [0]
        sweep = assessment.MetadataSweep(dict(), None, lambda: True, clock=lambda: now[0], every=1800, batch=2)

        def task(cfg, state, source, pr, head, issue, **kw):
            repaired.append(pr)
            if block and pr == 836:
                block.wait(10)
            return "valid"
        pulls = lambda binding, state: [(836, "h1", 1, False), (900, "h2", 2, False)]
        self.now = now
        return lambda: sweep.run(dict(root="/r"), dict(actions={}, migrationInventory={}), pulls=pulls,
                                 checkout=lambda binding: _Checkout(binding), measure=Mock(), task=task, train=Mock())

    def test_the_sweep_waits_for_a_step_that_is_writing_a_pull_request_and_not_for_the_others(self):
        repaired, step = [], tp.pr_lock(836)
        run = self.sweep(repaired)
        step.acquire()
        self.addCleanup(lambda: step.release() if step._is_owned() else None)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        threading.Event().wait(0.5)
        self.assertEqual(repaired, [900], "the sweep wrote PR 836 while a step held it, or waited on PR 900 too")
        step.release()
        thread.join(5)
        self.now[0] = 61   # the next cycle
        run()
        self.assertEqual(sorted(repaired), [836, 900])

    def test_a_step_on_another_pull_request_is_never_held_by_a_sweep_in_the_middle_of_one(self):
        repaired, release = [], threading.Event()
        self.addCleanup(release.set)
        run = self.sweep(repaired, block=release)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        threading.Event().wait(0.5)
        other = tp.pr_lock(900)
        self.assertTrue(other.acquire(timeout=1), "a step on PR 900 waits for the sweep of PR 836")
        other.release()
        self.assertFalse(tp.pr_lock(836).acquire(timeout=0.2), "the sweep is writing PR 836 without its lock")
        release.set()
        thread.join(5)


if __name__ == "__main__":
    unittest.main()
