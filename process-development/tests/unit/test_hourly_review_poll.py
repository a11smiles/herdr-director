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

    def test_a_failed_hourly_review_is_reported_without_its_message_and_retried_after_a_pause(self):
        self.job.future = Future()
        self.job.future.set_exception(RuntimeError("private detail"))
        with patch("kit.runtime.scheduled_review.time.monotonic", return_value=10), \
                patch("sys.stderr") as err:
            self.job.poll()
        self.assertEqual(self.job.next_at,70)
        self.assertIsNone(self.job.future)
        written = "".join(call.args[0] for call in err.write.call_args_list)
        self.assertIn("RuntimeError",written)
        self.assertNotIn("private detail",written)
        self.pool.submit.assert_not_called()
