import unittest
from types import SimpleNamespace

from kit.runtime import promotion_record as pr


class HostedCheckFailureOnTheTrain(unittest.TestCase):
    """F7. A failed hosted check on the train head ends the promotion at once (TrainRejected -> reject-train). The slot is
    reopened at most 3 times, but nothing re-runs the failed job, so every reopen sees the same failed run and the slot is
    lost to the next one (12 h) and the next train fails the same way when the cause was a flake. The trusted-train
    validation, by contrast, is re-run up to VALIDATION_RERUNS times (recover_train_validation)."""
    def test_a_first_failure_of_a_hosted_check_is_run_again_before_the_train_is_rejected(self):
        link = "https://github.com/o/r/actions/runs/123/job/9"
        rows = [dict(name="verify", bucket="fail", workflow="ci", link=link)]
        calls = []
        def run(command, **kw):
            calls.append(command)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        info = dict(status="completed", run_attempt=1)
        self.assertTrue(pr.rerun_failed_checks("o/r", rows, run, lambda args: info))
        self.assertTrue(any("rerun-failed-jobs" in " ".join(map(str, call)) for call in calls), calls)
        # a run that is still running is waited for, and one that failed after every re-run is rejected
        calls.clear()
        info.update(status="in_progress")
        self.assertTrue(pr.rerun_failed_checks("o/r", rows, run, lambda args: info))
        self.assertEqual(calls, [])
        info.update(status="completed", run_attempt=pr.VALIDATION_RERUNS + 1)
        with self.assertRaisesRegex(pr.TrainRejected, "re-runs"):
            pr.rerun_failed_checks("o/r", rows, run, lambda args: info)
        # a failed check with no run to re-run is judged as it stands
        self.assertFalse(pr.rerun_failed_checks("o/r", [dict(name="x", link="")], run, lambda args: info))


if __name__ == "__main__":
    unittest.main()
