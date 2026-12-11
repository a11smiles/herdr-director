import unittest
from unittest.mock import Mock, patch

from kit.runtime.monitor import DeliveryWatch


class DeliveryWatchPollTests(unittest.TestCase):
    def setUp(self):
        executor = patch("kit.runtime.monitor.ThreadPoolExecutor")
        self.pool = executor.start().return_value
        self.addCleanup(executor.stop)
        clock = patch("kit.runtime.monitor.time.monotonic", return_value=100)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.watch = DeliveryWatch({}, Mock(), Mock(), Mock())

    def test_inactive_project_without_workers_or_timers_schedules_no_inspection(self):
        self.watch.poll()
        self.pool.submit.assert_not_called()

    def test_elapsed_deadline_never_starts_another_inspection_while_one_is_running(self):
        self.watch.cfg["acknowledgmentDeadlineSeconds"] = 5
        self.watch.poll()
        self.pool.submit.return_value.done.return_value = False
        self.clock.return_value = 120
        self.watch.poll()
        self.pool.submit.assert_called_once_with(self.watch.advance)

    def test_finished_inspection_can_run_again_only_after_the_next_deadline(self):
        self.watch.cfg["acknowledgmentDeadlineSeconds"] = 5
        self.watch.poll()
        self.pool.submit.return_value.done.return_value = True
        self.clock.return_value = 104
        self.watch.poll()
        self.pool.submit.assert_called_once()
        self.clock.return_value = 105
        self.watch.poll()
        self.assertEqual(self.pool.submit.call_count, 2)
        self.pool.submit.return_value.result.assert_called_once()
