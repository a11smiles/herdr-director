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
            return SimpleNamespace(returncode=1, stdout=json.dumps(checks), stderr="")
        binding = dict(slug="o/r", branch="main", project=dict(matrix=[]))
        train = dict(pr=7, head="a" * 40)
        with patch.object(pr, "host_refused", return_value=False):
            try:
                pr.current_train_checks(binding, train, run)
            except pr.TrainRejected:
                self.fail("rejected at the first failure of a hosted check, with no re-run of the failed job")
        self.assertTrue(any("rerun" in " ".join(map(str, call)) for call in calls), calls)


if __name__ == "__main__":
    unittest.main()
