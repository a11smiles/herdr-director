"""One selection pass runs the readiness check of a Task once, not once for each step that asks.

Selection's `ready` step and the coverage step (analyst.task_review) each ran scripts/ready-check for the same Task, a few
seconds apart: the same four to eight GitHub reads twice. Inside a pass the answer of the script is shared for FRESH seconds."""
import subprocess
import unittest
from unittest.mock import patch

from kit.runtime import pass_reads, tracker

READY = b"Condition 1 holds.\nReady: every checked condition holds.\n"


class SharedReadinessTests(unittest.TestCase):
    def run_checks(self, issues, *, inside=True, fresh=None):
        ran = []
        def fake(argv, **kwargs):
            ran.append(int(argv[-1]))
            return subprocess.CompletedProcess(argv, 0, READY, b"")
        def work():
            return [tracker.task_readiness("/nowhere", issue, assign=lambda *a: False)["ready"] for issue in issues]
        with patch.object(subprocess, "run", fake), patch.object(tracker, "argv_for", lambda executable: [str(executable)]), \
                patch.object(pass_reads, "FRESH", pass_reads.FRESH if fresh is None else fresh):
            answers = pass_reads.during(work)() if inside else work()
        return answers, ran

    def test_two_asks_for_one_task_in_a_pass_run_the_script_once(self):
        answers, ran = self.run_checks([7, 7])
        self.assertEqual((answers, ran), ([True, True], [7]))

    def test_each_task_is_checked_for_itself(self):
        self.assertEqual(self.run_checks([7, 8, 7, 8])[1], [7, 8])

    def test_outside_a_pass_every_ask_runs_the_script(self):
        self.assertEqual(self.run_checks([7, 7], inside=False)[1], [7, 7])

    def test_an_answer_older_than_its_lifetime_is_measured_again(self):
        self.assertEqual(self.run_checks([7, 7], fresh=0)[1], [7, 7])

    def test_the_default_lane_is_written_and_the_task_measured_again_not_answered_from_the_first_measurement(self):
        ran, wrote = [], []
        def fake(argv, **kwargs):
            ran.append(1)
            if len(ran) == 1:
                return subprocess.CompletedProcess(argv, 1, b"Condition 6 failed: lane found 0.\nNot ready: condition 6 failed.\n", b"")
            return subprocess.CompletedProcess(argv, 0, READY, b"")
        def work():
            return tracker.task_readiness("/nowhere", 7, assign=lambda *a: wrote.append(1) or True)["ready"]
        with patch.object(subprocess, "run", fake), patch.object(tracker, "argv_for", lambda executable: [str(executable)]):
            self.assertTrue(pass_reads.during(work)())
        self.assertEqual((len(ran), wrote), (2, [1]))

    def test_a_failed_measurement_is_not_kept(self):
        calls = []
        def fake(argv, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired(argv, 180)
            return subprocess.CompletedProcess(argv, 0, READY, b"")
        def work():
            try:
                tracker.task_readiness("/nowhere", 7, assign=lambda *a: False)
            except subprocess.TimeoutExpired:
                pass
            return tracker.task_readiness("/nowhere", 7, assign=lambda *a: False)["ready"]
        with patch.object(subprocess, "run", fake), patch.object(tracker, "argv_for", lambda executable: [str(executable)]):
            self.assertTrue(pass_reads.during(work)())
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
