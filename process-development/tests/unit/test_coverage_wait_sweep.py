"""A hung coverage step is found by the pass that asks about anything, not only by the pass that asks about it again.

A Task whose step hung and that then left the queue is never asked about again: its step must still be abandoned, its permit and
its Requirement's queue given back, and the steps queued behind it run. A step that hangs every time it is started leaves a thread
behind each time: after a few abandons it is started no more until a backoff passes, and the wait-fault path names it."""
import io
import threading
import time
import unittest
from unittest.mock import patch

from kit.runtime import coverage_wait


def until(condition, seconds=5):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


class World(unittest.TestCase):
    def setUp(self):
        self.cap = threading.BoundedSemaphore(2)
        self.said = io.StringIO()
        for patcher in (patch.object(coverage_wait, "CAP", self.cap), patch.object(coverage_wait, "STUCK_AFTER", 0.3),
                        patch("sys.stderr", self.said)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.addCleanup(coverage_wait.RUNNING.clear)
        self.addCleanup(coverage_wait.GROUPS.clear)
        self.addCleanup(getattr(coverage_wait, "HUNG", {}).clear)
        self.calls = []


class HungTaskLeftTheQueue(World):
    def test_the_requirements_other_steps_run_and_the_permit_returns_though_the_hung_task_is_never_asked_again(self):
        def work(issue):
            self.calls.append(issue)
            if issue == 1:
                self.release.wait(30)
            return dict(issue=issue, ready=True, next="ready")
        coverage_wait.bounded("p", 1, work, 0, group=9)         # #1 hangs; #2 and #3 of its Requirement queue behind it
        until(lambda: self.calls == [1])
        coverage_wait.bounded("p", 2, work, 0, group=9)
        coverage_wait.bounded("p", 3, work, 0, group=9)
        time.sleep(0.45)                                         # #1 has now run past STUCK_AFTER and leaves the queue: nobody asks about it
        answers = {}
        def ask(n):
            if n not in answers or not answers[n]["ready"]:
                answers[n] = coverage_wait.bounded("p", n, work, 0.2, group=9)
            return answers[n]["ready"]
        until(lambda: all([ask(2), ask(3)]))
        self.assertEqual((sorted(self.calls), [answers[n]["ready"] for n in (2, 3)]), ([1, 2, 3], [True, True]), self.said.getvalue())
        self.assertTrue(until(lambda: self.cap._value == 2), "the permit of the hung step is given back")
        self.assertNotIn(("p", 1), coverage_wait.RUNNING)


class StepThatHangsEveryTime(World):
    def test_after_a_few_abandons_no_further_thread_starts_until_a_backoff_passes_and_the_fault_is_named(self):
        now = [0.0]
        def clock():
            return now[0]
        def work(issue):
            self.calls.append(issue)
            self.release.wait(5)
            return dict(issue=issue, ready=True, next="ready")
        def ask():
            return coverage_wait.bounded("p", 7, work, 0, clock=clock)
        for run in range(1, 4):                                  # three starts, each hung past STUCK_AFTER
            ask()
            self.assertTrue(until(lambda: len(self.calls) == run))
            now[0] += 1
        held = ask()                                             # the third is abandoned: three abandons, no fourth start
        time.sleep(0.2)
        from kit.runtime import wait_faults
        found = [fault for fault in wait_faults.faults({}, [], time.time()) if fault["kind"] == "review-hung"]
        self.assertEqual((len(self.calls), held["next"], [fault["issue"] for fault in found]), (3, "await-requirement-review", [7]))
        self.assertIn("Wait fault: ", found[0]["text"])
        now[0] += 1801
        ask()
        self.assertTrue(until(lambda: len(self.calls) == 4), "a new step starts once the backoff has passed")


if __name__ == "__main__":
    unittest.main()
