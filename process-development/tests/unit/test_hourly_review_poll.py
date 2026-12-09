import unittest
from concurrent.futures import Future
from unittest.mock import Mock, patch

from kit.runtime.scheduled_review import ScheduledReview


class HourlyReviewPollTests(unittest.TestCase):
    def setUp(self):
        self.enabled = Mock(return_value=True)
        self.pool = Mock()
        with patch("kit.runtime.scheduled_review.ThreadPoolExecutor", return_value=self.pool):
            self.job = ScheduledReview({}, Mock(), self.enabled)

    def test_stopped_director_submits_no_hourly_work_and_restart_reenables_it(self):
        self.enabled.return_value = False
        self.job.poll()
        self.pool.submit.assert_not_called()
        self.enabled.return_value = True
        self.job.poll()
        self.pool.submit.assert_called_once_with(self.job.advance)

    def test_an_unfinished_hourly_review_has_only_one_worker(self):
        self.job.future = Future()
        self.job.poll()
        self.pool.submit.assert_not_called()
        self.job.future.set_result(True)
        self.job.poll()
        self.pool.submit.assert_called_once_with(self.job.advance)

    def test_no_work_waits_until_the_next_poll_before_looking_again(self):
        self.job.future = Future()
        self.job.future.set_result(False)
        with patch("kit.runtime.scheduled_review.time.monotonic", return_value=10) as clock:
            self.job.poll()
            clock.return_value = 69
            self.job.poll()
            self.pool.submit.assert_not_called()
            clock.return_value = 70
            self.job.poll()
        self.pool.submit.assert_called_once_with(self.job.advance)
