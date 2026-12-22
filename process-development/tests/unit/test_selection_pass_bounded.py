"""Bounds of the carried coverage step and of the pass's shared reads.

A wait that expires as the step finishes still answers the step's answer; an interrupt of the waiting thread is not "awaiting
review"; a step that outlives its pass writes nothing under the pass's id; ending a pass walks a snapshot while other threads
insert; an answer nobody collected is pruned after KEPT_AFTER_END; at most CAP steps run at once."""
import concurrent.futures
import sys
import threading
import time
import unittest
from unittest.mock import patch

from kit.runtime import coverage_wait, pass_reads, tracker


def ask(project, issue, step, wait, **kwargs):
    return coverage_wait.bounded(project, issue, step, wait, **kwargs)


def passing(work):
    return pass_reads.during(work)()


class EdgeFuture(concurrent.futures.Future):
    """A future whose wait expires, as the step finishes, with the answer there at the moment it is looked at again."""
    def __init__(self, error, *, done_after, answer=None):
        super().__init__()
        self.error, self.after, self.answer = error, done_after, answer
        self.looked = 0

    def result(self, timeout=None):
        self.looked += 1
        if self.looked == 1:
            raise self.error
        return self.answer

    def done(self):
        return self.after


class WaitEdgeTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(coverage_wait.RUNNING.clear)

    def test_an_interrupt_of_the_waiting_thread_is_not_an_awaited_review(self):
        for error in (KeyboardInterrupt(), SystemExit(3)):
            with self.subTest(error=type(error).__name__), patch.object(coverage_wait, "_submit", lambda work, issue: EdgeFuture(error, done_after=False)):
                coverage_wait.RUNNING.clear()
                with self.assertRaises(type(error)):
                    ask("p", 5, lambda issue: {}, 0.01)

    def test_a_wait_that_expires_as_the_step_finishes_answers_the_step_and_drops_it(self):
        made = []
        def submit(work, issue):
            made.append(EdgeFuture(TimeoutError(), done_after=True, answer=dict(issue=issue, ready=True, next="ready")))
            return made[-1]
        with patch.object(coverage_wait, "_submit", submit):
            answer = ask("p", 6, lambda issue: {}, 0.01)
        self.assertEqual((answer["next"], coverage_wait.RUNNING), ("ready", {}))

    def test_a_step_that_raised_its_own_error_as_the_wait_expired_raises_it(self):
        class Failed(EdgeFuture):
            def result(self, timeout=None):
                raise ValueError("its own")
        with patch.object(coverage_wait, "_submit", lambda work, issue: Failed(TimeoutError(), done_after=True)):
            with self.assertRaises(ValueError):
                ask("p", 7, lambda issue: {}, 0.01)
        self.assertEqual(coverage_wait.RUNNING, {})


class KeptAndCapTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(coverage_wait.RUNNING.clear)

    def test_an_answer_nobody_collected_is_pruned_after_nine_hundred_seconds(self):
        now = [0.0]
        ask("p", 8, lambda issue: dict(issue=issue, ready=True, next="ready"), 0.01, clock=lambda: now[0])
        deadline = time.monotonic() + 5
        while not coverage_wait.settled(("p", 8)) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(list(coverage_wait.RUNNING), [])     # collected at once: nothing kept

        release = threading.Event()
        self.addCleanup(release.set)
        ask("p", 9, lambda issue: release.wait(5) or dict(issue=issue, ready=True, next="ready"), 0.01, clock=lambda: now[0])
        release.set()
        while not coverage_wait.settled(("p", 9)) and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)
        now[0] = 899
        ask("p", 10, lambda issue: dict(issue=issue, ready=True, next="ready"), 1, clock=lambda: now[0])
        self.assertIn(("p", 9), coverage_wait.RUNNING)
        now[0] = 1000
        ask("p", 11, lambda issue: dict(issue=issue, ready=True, next="ready"), 1, clock=lambda: now[0])
        self.assertNotIn(("p", 9), coverage_wait.RUNNING)

    def test_no_more_than_eight_steps_run_at_once_and_the_rest_run_after_them(self):
        running, peak, done, lock = [], [0], [], threading.Lock()
        release = threading.Event()
        self.addCleanup(release.set)
        def step(issue):
            with lock:
                running.append(issue)
                peak[0] = max(peak[0], len(running))
            release.wait(5)
            with lock:
                running.remove(issue)
                done.append(issue)
            return dict(issue=issue, ready=True, next="ready")
        for issue in range(20, 30):
            ask("p", issue, step, 0.01)
        time.sleep(0.2)
        self.assertEqual(peak[0], 8)
        release.set()
        deadline = time.monotonic() + 5
        while len(done) < 10 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual((len(done), peak[0]), (10, 8))


class PassEndTests(unittest.TestCase):
    def test_ending_a_pass_while_other_threads_insert_keeps_the_pass_result(self):
        stop = threading.Event()
        self.addCleanup(stop.set)
        self.addCleanup(sys.setswitchinterval, sys.getswitchinterval())
        sys.setswitchinterval(1e-6)
        for n in range(100000):
            pass_reads.MEMO[("other", "w", "p", n)] = (0, n)
        self.addCleanup(lambda: [pass_reads.MEMO.pop(key, None) for key in [key for key in list(pass_reads.MEMO) if key[0] in ("other", "late")]])
        def insert():
            n = 0
            while not stop.is_set():
                pass_reads.MEMO[("late", "w", "p", n)] = (0, n)
                n += 1
                if n % 2000 == 0:
                    for key in [key for key in list(pass_reads.MEMO) if key[0] == "late"]:
                        pass_reads.MEMO.pop(key, None)
        thread = threading.Thread(target=insert, daemon=True)
        thread.start()
        results = [passing(lambda: "result") for _ in range(10)]
        stop.set()
        thread.join()
        self.assertEqual(results, ["result"] * 10)

    def test_a_step_that_outlives_its_pass_writes_nothing_under_the_dead_pass(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.addCleanup(coverage_wait.RUNNING.clear)
        def step(issue):
            return pass_reads.once("x", dict(slug="p"), issue, tracker.query, lambda: (gate.wait(5), "big")[1])
        answer = passing(lambda: ask("p", 9, step, 0.1))
        self.assertEqual(answer["next"], "await-requirement-review")
        gate.set()
        deadline = time.monotonic() + 5
        while not coverage_wait.settled(("p", 9)) and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.1)
        self.assertEqual(([key for key in pass_reads.MEMO if key[1] == "x"], [key for key in pass_reads.LOCKS if key[1] == "x"], len(pass_reads.LIVE)),
                         ([], [], 0))


    def test_a_step_that_outlives_its_pass_and_then_fails_leaves_no_turn_behind(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.addCleanup(coverage_wait.RUNNING.clear)
        def boom():
            gate.wait(5)
            raise ValueError("late failure")
        def step(issue):
            return pass_reads.once("y", dict(slug="p"), issue, tracker.query, boom)
        passing(lambda: ask("p", 12, step, 0.1))
        gate.set()
        deadline = time.monotonic() + 5
        while not coverage_wait.settled(("p", 12)) and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.1)
        self.assertEqual([key for key in pass_reads.LOCKS if key[1] == "y"], [])


if __name__ == "__main__":
    unittest.main()
