import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import promotion_record as pr


class HostedCheckFailureOnTheTrain(unittest.TestCase):
    """F7. A failed hosted check on the train head ends the promotion at once (TrainRejected -> reject-train). The slot is
    reopened at most 3 times, but nothing re-runs the failed job, so every reopen sees the same failed run and the slot is
    lost to the next one (12 h) and the next train fails the same way when the cause was a flake. The trusted-train
    validation, by contrast, is re-run up to VALIDATION_RERUNS times (recover_train_validation)."""
    def test_a_first_failure_of_a_hosted_check_is_run_again_before_the_train_is_rejected(self):
        link = "https://github.com/o/r/actions/runs/123/job/9"
        checks = [dict(name="verify", bucket="fail", workflow="ci", link=link)]
        calls = []
        def run(command, **kw):
            calls.append(command)
            if "rerun-failed-jobs" in " ".join(map(str, command)):
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=1, stdout=json.dumps(checks), stderr="")
        binding = dict(slug="o/r", branch="main", project=dict(matrix=[]))
        train = dict(pr=7, head="a" * 40)
        info = dict(status="completed", run_attempt=1)
        with patch.object(pr, "host_refused", return_value=False):
            try:
                self.assertFalse(pr.current_train_checks(binding, train, run, read=lambda args: info))
            except pr.TrainRejected:
                self.fail("rejected at the first failure of a hosted check, with no re-run of the failed job")
        self.assertTrue(any("rerun-failed-jobs" in " ".join(map(str, call)) for call in calls), calls)
        # a run that is still running is waited for, and one that failed after every re-run is rejected
        calls.clear()
        info.update(status="in_progress")
        with patch.object(pr, "host_refused", return_value=False):
            self.assertFalse(pr.current_train_checks(binding, train, run, read=lambda args: info))
        self.assertEqual([c for c in calls if "rerun" in " ".join(map(str, c))], [])
        info.update(status="completed", run_attempt=pr.VALIDATION_RERUNS + 1)
        with patch.object(pr, "host_refused", return_value=False), self.assertRaisesRegex(pr.TrainRejected, "re-runs"):
            pr.current_train_checks(binding, train, run, read=lambda args: info)

    def test_a_job_the_host_never_started_is_a_wait_not_a_rejection_or_a_rerun(self):
        link = "https://github.com/o/r/actions/runs/123/job/9"
        checks = [dict(name="verify", bucket="fail", workflow="ci", link=link)]
        calls = []
        def run(command, **kw):
            calls.append(command)
            return SimpleNamespace(returncode=1, stdout=json.dumps(checks), stderr="")
        binding = dict(slug="o/r", branch="main", project=dict(matrix=[]))
        with patch.object(pr, "host_refused", return_value=True):
            self.assertFalse(pr.current_train_checks(binding, dict(pr=7, head="a" * 40), run, read=lambda a: {}))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
