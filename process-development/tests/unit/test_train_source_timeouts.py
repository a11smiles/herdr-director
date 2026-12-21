import subprocess
import unittest
from unittest.mock import patch

from kit.runtime import train_source


class TrainSourceTimeoutTests(unittest.TestCase):
    def test_a_hung_remote_is_an_unreachable_remote_not_a_raw_timeout(self):
        error = subprocess.TimeoutExpired(["git"], 300)
        with patch("kit.runtime.train_source.remote_retry.run", side_effect=error):
            with self.assertRaises(train_source.Unreachable):
                train_source.git("/repo", "fetch", "origin")

    def test_asking_for_a_ref_does_not_wait_as_long_as_a_fetch(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        with patch("kit.runtime.train_source.remote_retry.run", return_value=done) as run:
            train_source.git("/repo", "-c", "x=y", "ls-remote", "origin")
            train_source.git("/repo", "fetch", "origin")
            train_source.git("/repo", "rev-parse", "HEAD")
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [60, 300, 300])


if __name__ == "__main__":
    unittest.main()
