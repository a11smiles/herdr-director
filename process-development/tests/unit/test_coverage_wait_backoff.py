"""A step that hung is left alone for a time that grows from a minute, and the record of it follows the queue.

After the third abandon of one Task's step the wait is 60 s, then 120, 240 and so on up to BACKOFF: a systemic slowdown that has
passed costs a Task a minute, not half an hour. A collected answer starts the count again. The fault names when the next step is
tried. A Task that left the queue, or was not asked about for a whole BACKOFF, keeps no fault."""
import time
import unittest

from kit.runtime import coverage_wait, wait_faults
from test_coverage_wait_sweep import World, until


class Growth(World):
    def setUp(self):
        super().setUp()
        self.now = [0.0]

    def work(self, issue):
        self.calls.append(issue)
        self.release.wait(5)
        return dict(issue=issue, ready=True, next="ready")

    def ask(self):
        return coverage_wait.bounded("p", 7, self.work, 0, clock=lambda: self.now[0])

    def hang(self, runs):
        for run in range(runs):                 # each run is started, runs past STUCK_AFTER, and is abandoned by the next pass's sweep
            before = len(self.calls)
            if run:
                self.now[0] += (60 * 2 ** (run - 3) if run >= 3 else 0) + 1     # the wait the earlier abandons earned has passed
            self.ask()
            self.assertTrue(until(lambda: len(self.calls) == before + 1))
            self.now[0] += 1
            coverage_wait.sweep_all(lambda: self.now[0])

    def started_after(self, seconds):
        before = len(self.calls)
        self.now[0] += seconds
        self.ask()
        return until(lambda: len(self.calls) > before, 0.5)

    def test_the_wait_is_a_minute_after_the_third_abandon_then_doubles_and_the_cap_is_backoff(self):
        self.hang(3)
        self.assertFalse(self.started_after(59))
        self.assertTrue(self.started_after(2), "a minute after the third abandon the step is tried again")
        self.now[0] += 1
        coverage_wait.sweep_all(lambda: self.now[0])        # the fourth is abandoned
        self.assertFalse(self.started_after(119))
        self.assertTrue(self.started_after(2), "two minutes after the fourth")
        coverage_wait.RUNNING.pop(("p", 7), None)
        coverage_wait.HUNG[("p", 7)].update(count=12, at=self.now[0])
        self.assertFalse(self.started_after(coverage_wait.BACKOFF - 1))
        self.assertTrue(self.started_after(2), "never longer than BACKOFF")

    def test_a_collected_answer_starts_the_count_again(self):
        self.hang(4)                            # four abandons: the next wait is two minutes
        self.assertTrue(self.started_after(121))
        self.release.set()
        self.assertTrue(until(lambda: self.ask().get("ready")))
        self.assertNotIn(("p", 7), coverage_wait.HUNG)
        self.release.clear()
        self.hang(3)
        self.assertFalse(self.started_after(59))
        self.assertTrue(self.started_after(2), "three abandons again: a minute, not two")

    def test_the_fault_names_when_the_next_step_is_tried(self):
        coverage_wait.HUNG[("p", 7)] = dict(count=3, at=0.0, wall=1000000.0, since=1000000.0)
        found = [fault for fault in coverage_wait.hung_faults(1000100.0) if fault["issue"] == 7]
        self.assertIn("13:47:40 UTC", found[0]["text"])      # the last abandon plus a minute


class FollowsTheQueue(World):
    def hung(self, *issues):
        for issue in issues:
            coverage_wait.HUNG[("p", issue)] = dict(count=3, at=0.0, wall=time.time(), since=time.time())

    def test_a_task_that_left_the_queue_keeps_no_fault_after_the_next_pass(self):
        self.hung(7, 8)
        coverage_wait.sweep_all(lambda: 1.0, project="p", present={8})
        self.assertEqual([fault["issue"] for fault in wait_faults.faults({}, [], time.time()) if fault["kind"] == "review-hung"], [8])

    def test_a_task_not_asked_about_for_a_backoff_keeps_no_fault(self):
        self.hung(7)
        coverage_wait.sweep_all(lambda: coverage_wait.BACKOFF + 1)
        self.assertEqual(coverage_wait.HUNG, {})


if __name__ == "__main__":
    unittest.main()
