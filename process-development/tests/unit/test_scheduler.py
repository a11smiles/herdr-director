import unittest
from datetime import datetime

from kit.runtime.scheduler import due
from kit.runtime.settings import schedule_settings


class SchedulerTests(unittest.TestCase):
    def test_paused_train_and_separate_session_timers(self):
        instant = datetime.fromisoformat("2026-12-02T18:17:00+00:00")
        policy = schedule_settings({})
        for train, timers, expected in (
            (False, False, set()),
            (False, True, {"progress"}),
            (True, False, {"train-build"}),
            (True, True, {"train-build", "progress"}),
        ):
            with self.subTest(train=train, timers=timers):
                jobs = due("owner/project", instant, schedules=policy,
                           train_enabled=train, session_timers=timers)
                self.assertEqual(set(jobs), {
                    (job, f"owner/project/{job}/2026-12-02T18:17:00+00:00") for job in expected
                })

    def test_slot_identity_idempotent(self):
        policy = schedule_settings({})
        expected = [("completed-work-review", "owner/project/completed-work-review/2026-12-02T18:00:00+00:00")]
        for stamp in ("2026-12-02T18:00:00+00:00", "2026-12-02T13:00:55-05:00"):
            with self.subTest(stamp=stamp):
                self.assertEqual(due("owner/project", datetime.fromisoformat(stamp),
                                     schedules=policy, train_enabled=True), expected)
