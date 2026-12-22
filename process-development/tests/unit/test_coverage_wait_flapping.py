"""A step that hangs every time keeps its fault raised for as long as it is asked about; it clears when the Task leaves the queue.

Once the growing wait reached its cap, the record of the hangs used to expire the first pass after the wait ended, before the next
ask read it: the abandon count restarted at 0, the fault was said cleared while the step was still hung, and the step was run
three times back to back again. A row now expires only when nobody could be about to retry it: it was neither abandoned nor asked
about for BACKOFF."""
import threading
import time
import unittest

from kit.runtime import coverage_wait
from test_coverage_wait_sweep import World, until

PASS = 61               # seconds between selection passes
SIX_HOURS = 6 * 3600
STARTS = 18             # 61, 122, 183, then +60, +120, +240, +480, +960, then one per BACKOFF (each at the first pass that is due)
MOST_THREADS = 18       # one hung thread per start; none is started beyond the schedule


def hung_threads():
    return sum(1 for thread in threading.enumerate() if thread.name == "requirement-coverage" and thread.is_alive())


class HangsEveryTime(World):
    def setUp(self):
        super().setUp()
        self.now = [0.0]
        self.cleared = []

    def work(self, issue):
        self.calls.append(issue)
        self.release.wait(60)
        return dict(issue=issue, ready=True, next="ready")

    def one_pass(self, present):
        self.now[0] += PASS
        before = len(self.calls)
        coverage_wait.sweep_all(lambda: self.now[0], project="p", present=present)
        if present:
            coverage_wait.bounded("p", 7, self.work, 0, clock=lambda: self.now[0])
            if coverage_wait.RUNNING.get(("p", 7)) is not None and len(self.calls) == before:
                until(lambda: len(self.calls) > before and coverage_wait.RUNNING[("p", 7)][4].started is not None, 0.5)
        return [fault for fault in coverage_wait.hung_faults(time.time()) if fault["issue"] == 7]

    def test_six_hours_of_a_step_that_hangs_every_time_never_clears_the_fault_and_follows_the_schedule(self):
        for _ in range(SIX_HOURS // PASS):
            fault = self.one_pass({7})
            if len(self.calls) >= 4 and not fault:
                self.cleared.append(self.now[0])
        self.assertEqual((self.cleared, len(self.calls)), ([], STARTS))
        self.assertLessEqual(hung_threads(), MOST_THREADS)

    def test_the_same_task_leaving_the_queue_drops_the_row_and_clears_the_fault_on_the_next_pass(self):
        for _ in range(SIX_HOURS // PASS // 4):
            self.one_pass({7})
        self.assertTrue(coverage_wait.hung_faults(time.time()))
        self.one_pass(set())
        self.one_pass(set())
        self.assertEqual((coverage_wait.HUNG, coverage_wait.hung_faults(time.time())), ({}, []))


if __name__ == "__main__":
    unittest.main()
