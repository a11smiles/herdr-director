"""What a selection pass shares belongs to that pass and its own threads: the start gate and every other thread read afresh.

A shared answer is kept for FRESH seconds inside a pass. The start gate of a Task (broker_cli.ensure_current → analyst.
require_task_review) runs on other threads and must never take a kept answer: a blocker or Question added in that window would
be missed and a Task with a blocker would start."""
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

from kit.runtime import analyst, coverage_wait, pass_reads, tracker

READY = b"Condition 1 holds.\nReady: every checked condition holds.\n"
BLOCKED = b"Condition 5 failed: blockers not merged or in the change the branch starts from: #9.\nNot ready: condition 5 failed.\n"


class Script:
    """The readiness script of the project, answering from a list, counting its runs."""

    def __init__(self, *answers):
        self.answers, self.ran = list(answers), []

    def __call__(self, argv, **kwargs):
        self.ran.append(int(argv[-1]))
        code, out = self.answers[min(len(self.ran), len(self.answers)) - 1]
        return subprocess.CompletedProcess(argv, code, out, b"")

    def ask(self, issue=7, **options):
        options.setdefault("assign", lambda *a: False)
        return tracker.task_readiness("/nowhere", issue, **options)


def installed(script):
    return patch.multiple(tracker, argv_for=lambda executable: [str(executable)]), patch.object(subprocess, "run", script)


class ThreadTests(unittest.TestCase):
    def run_in_pass(self, script, work):
        one, two = installed(script)
        with one, two:
            return pass_reads.during(work)()

    def test_another_thread_never_takes_what_a_pass_kept(self):
        script = Script((0, READY), (1, BLOCKED))
        seen = []
        def work():
            first = script.ask()["ready"]
            other = threading.Thread(target=lambda: seen.append(script.ask()["ready"]))
            other.start()
            other.join()
            return first
        self.assertTrue(self.run_in_pass(script, work))
        self.assertEqual((seen, script.ran), ([False], [7, 7]))

    def test_the_start_gate_reads_afresh_even_on_the_thread_of_a_pass(self):
        script = Script((0, READY), (1, BLOCKED))
        def work():
            first = script.ask()["ready"]
            with pass_reads.fresh():
                gate = script.ask()["ready"]
            return first, gate
        self.assertEqual(self.run_in_pass(script, work), (True, False))

    def test_the_start_gate_of_a_task_is_measured_without_the_pass(self):
        inside = []
        def measure(*args, **kwargs):
            inside.append(bool(pass_reads.active()))
            return dict(issue=7, ready=True, next="ready")
        with patch.object(analyst, "measured_readiness", measure):
            pass_reads.during(lambda: analyst.require_task_review())()
        self.assertEqual(inside, [False])

    def test_the_pass_is_known_to_the_step_it_carries_beside_it_and_not_after_it_ended(self):
        seen, gate = [], threading.Event()
        def step(issue):
            seen.append(bool(pass_reads.active()))
            gate.wait(5)
            seen.append(bool(pass_reads.active()))
            return dict(issue=issue, ready=True, next="ready")
        self.addCleanup(coverage_wait.RUNNING.clear)
        pass_reads.during(lambda: coverage_wait.bounded("p", 7, step, 0.1))()
        gate.set()
        deadline = time.monotonic() + 5
        while len(seen) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(seen, [True, False])


class KeptAnswerTests(unittest.TestCase):
    def test_a_failed_measurement_is_not_kept_and_a_default_lane_written_during_the_check_leaves_the_fresh_answer(self):
        failing = Script((2, b"can't read #7: gh api failed"), (0, READY))
        def fails():
            try:
                failing.ask()
            except Exception as error:
                failed = type(error).__name__
            return failed, failing.ask()["ready"]
        lane = Script((1, b"Condition 6 failed: lane found 0.\nNot ready: condition 6 failed.\n"), (0, READY), (1, BLOCKED))
        def written():
            return [lane.ask(assign=lambda *a: True)["ready"], lane.ask()["ready"]]
        for script, work, expected in ((failing, fails, ("Refused", True)), (lane, written, [True, True])):
            one, two = installed(script)
            with self.subTest(script=expected), one, two:
                self.assertEqual(pass_reads.during(work)(), expected)
                self.assertEqual(script.ran, [7, 7])


class RealReviewOnTwoThreadsTests(unittest.TestCase):
    def test_two_siblings_asked_together_run_the_real_task_review_one_after_the_other(self):
        from test_effects import MemoryStore
        store = MemoryStore()
        store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        binding = dict(slug="r", root="/nowhere", project=dict(tracker=dict(requirementCoverage=True)))
        running, peak, lock, done, gate = [], [0], threading.Lock(), [], threading.Event()
        self.addCleanup(gate.set)
        def ready(root, issue):
            return dict(issue=issue, ready=True, gaps=[], notes=[], size=dict(requirement=9, ready=True))
        def review(cfg, store, binding, requirement, enabled, capacity):
            with lock:
                running.append(requirement)
                peak[0] = max(peak[0], len(running))
            gate.wait(5)
            with lock:
                running.remove(requirement)
            return dict(requirement=requirement, ready=True, next="ready", taskCriteria={"30": "x", "31": "y"})
        def step(issue):
            return analyst.task_review(dict(machine="m"), store, binding, issue, lambda: True, lambda: (3, set()), ready=ready, review=review)
        self.addCleanup(coverage_wait.RUNNING.clear)
        def ask(n):
            return coverage_wait.bounded("r", n, step, 5, group=9)
        answers = {}
        first = threading.Thread(target=lambda: answers.update({30: ask(30)}))
        first.start()
        deadline = time.monotonic() + 5
        while not running and time.monotonic() < deadline:
            time.sleep(0.01)
        sibling = ask(31)           # asked while its sibling's review runs: not waited for, answered as awaiting it
        gate.set()
        first.join()
        self.assertEqual((answers[30]["ready"], sibling["ready"], sibling["next"], sibling.get("preparing")),
                         (True, False, "await-requirement-review", True))
        deadline = time.monotonic() + 5
        while not all(coverage_wait.settled(("r", n)) for n in (30, 31)) and time.monotonic() < deadline:
            time.sleep(0.01)
        later = {n: ask(n)["ready"] for n in (30, 31)}      # a sibling of a step that was running is taken by the pass after it ends
        self.assertEqual((later, peak[0]), ({30: True, 31: True}, 1))


if __name__ == "__main__":
    unittest.main()
