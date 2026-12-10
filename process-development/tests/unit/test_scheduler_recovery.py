import unittest
from datetime import datetime

from kit.runtime.scheduler import latest_due
from kit.runtime.settings import schedule_settings


class SchedulerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.policy = schedule_settings({"train": {"timeZone": "America/New_York",
                                                   "promotions": ["01:30", "13:30"]}})

    def missed_jobs(self, project, start, end):
        return dict(latest_due(project, datetime.fromisoformat(start), datetime.fromisoformat(end),
                               schedules=self.policy, train_enabled=True, session_timers=True))

    def test_repeated_wall_hour_does_not_promote_the_train_twice(self):
        first = self.missed_jobs("owner/project", "2026-11-01T05:29:00+00:00", "2026-11-01T05:31:00+00:00")
        repeated = self.missed_jobs("owner/project", "2026-11-01T06:29:00+00:00", "2026-11-01T06:31:00+00:00")
        self.assertEqual(first["train-promotion"], "owner/project/train-promotion/2026-11-01T05:30:00+00:00")
        self.assertNotIn("train-promotion", repeated)

    def test_recovery_after_missed_hours_returns_only_the_latest_build_for_each_project(self):
        for project in ("owner/glory", "owner/multipli"):
            jobs = latest_due(project, datetime.fromisoformat("2026-12-08T11:00:00+00:00"),
                              datetime.fromisoformat("2026-12-08T14:18:00+00:00"),
                              schedules=self.policy, train_enabled=True)
            builds = [slot for name, slot in jobs if name == "train-build"]
            self.assertEqual(builds, [project + "/train-build/2026-12-08T14:17:00+00:00"])
