"""The schedule the owner sets for a managed job in the automation window: taken, kept, checked, and never a stranded train."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from kit.runtime import schedule_overrides as overrides
from kit.runtime.scheduler import due
from kit.runtime.settings import project_settings, schedule_settings
from kit.runtime.train_slots import next_promotion

SLUG = "o/r"
NOW = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)  # 10:00 in New York
PROJECT = {"repository": {"slug": SLUG, "defaultBranch": "main"}}


class OwnerSchedule(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        patcher = patch.dict(os.environ, {"PROCESS_SCHEDULE_DIR": directory.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.said = []

    def edit(self, **crons):
        effective = overrides.apply(project_settings(PROJECT), SLUG, NOW)
        return overrides.reconcile(SLUG, effective, crons, now=NOW, log=self.said.append)

    def test_a_default_project_keeps_the_shared_schedule_and_a_row_shows_it(self):
        jobs = schedule_settings(PROJECT, SLUG)["jobs"]
        self.assertEqual(overrides.row_schedule(jobs["train-promotion"]),
                         {"cron": "30 1,13 * * *", "times": ["01:30", "13:30"]})
        self.assertEqual(overrides.row_schedule(jobs["train-build"])["cron"], "17 * * * *")
        self.assertEqual(overrides.row_schedule(jobs["coaching"])["cron"], "43 9 * * *")
        self.assertEqual(overrides.row_schedule(jobs["stall-watchdog"])["cron"], "7,37 * * * *")

    def test_an_owner_edit_is_taken_said_once_and_survives_every_later_reading(self):
        self.assertEqual(self.edit(**{"train-build": "47 8-18 * * *"}), {"train-build": None})
        self.assertEqual(self.said, ["Schedule of train-build changed by the owner in the automation window: "
                                     "17 * → 47 8-18"])
        self.assertEqual(self.edit(**{"train-build": "47 8-18 * * *"}), {"train-build": None})
        self.assertEqual(len(self.said), 1)
        job = schedule_settings(PROJECT, SLUG)["jobs"]["train-build"]
        self.assertEqual((job["minutes"], job["hours"]), ([47], list(range(8, 19))))
        self.assertEqual(overrides.row_schedule(job)["cron"], "47 8-18 * * *")
        self.assertEqual(schedule_settings(PROJECT)["jobs"]["train-build"]["minutes"], [17])

    def test_an_edit_that_means_every_hour_removes_the_projects_hour_limit(self):
        self.edit(coaching="43 * * * *")
        job = schedule_settings(PROJECT, SLUG)["jobs"]["coaching"]
        self.assertEqual(overrides.row_schedule(job)["cron"], "43 * * * *")

    def test_an_invalid_edit_is_not_applied_and_says_why_in_one_line(self):
        for job, cron, words in (("train-promotion", "30 * * * *", "explicit times"),
                                 ("train-promotion", "*/30 1,13 * * *", "explicit times"),
                                 ("progress", "* * * * *", "explicit minutes"),
                                 ("progress", "17 * * * 1-5", "every day"),
                                 ("progress", "75 * * * *", "between 0 and 59"),
                                 ("progress", "soon", "five cron fields"),
                                 ("progress", None, "five cron fields"),
                                 ("nothing", "1 * * * *", "not a job")):
            answer = self.edit(**{job: cron})[job]
            self.assertIn(words, answer)
            self.assertNotIn("\n", answer)
        self.assertEqual(self.said, [])
        self.assertFalse(overrides.path_of(SLUG).exists())

    def test_a_promotion_edit_sets_explicit_times_in_the_trains_time_zone(self):
        self.edit(**{"train-promotion": "0,30 3,15 * * *"})
        job = schedule_settings(PROJECT, SLUG)["jobs"]["train-promotion"]
        self.assertIn("03:00", job["times"])
        self.assertEqual(overrides.load(SLUG)["promotions"], ["03:00", "03:30", "15:00", "15:30"])
        self.assertEqual(self.said[0].split(" → ")[1], "03:00, 03:30, 15:00, 15:30")

    def test_a_removed_promotion_time_keeps_its_one_slot_so_an_open_train_is_promoted(self):
        self.edit(**{"train-promotion": "0 3 * * *"})
        # 13:30 New York is 18:30 UTC today, still to come: its draft train is named for it and is promoted then.
        slot = "o/r/train-promotion/2026-12-21T18:30:00+00:00"
        project = overrides.apply(project_settings(PROJECT), SLUG, NOW)
        self.assertEqual(project["train"]["promotions"], ["01:30", "03:00", "13:30"])
        self.assertEqual(next_promotion(dict(slug=SLUG, project=project), NOW)[0], slot)
        self.assertIn(slot, [s for _, s in due(SLUG, datetime(2026, 12, 21, 18, 30, tzinfo=timezone.utc),
                                               schedules=schedule_settings(project), train_enabled=True)])
        self.assertIn("kept once more", overrides.retiring_note(SLUG, NOW))
        # Once that slot has passed nothing of the old times is left.
        later = datetime(2026, 12, 22, 22, 0, tzinfo=timezone.utc)
        project = overrides.apply(project_settings(PROJECT), SLUG, later)
        self.assertEqual(project["train"]["promotions"], ["03:00"])
        self.assertEqual(overrides.apply(project_settings(PROJECT), SLUG, NOW.replace(hour=22))["train"]["promotions"],
                         ["01:30", "03:00"])
        self.assertIsNone(overrides.retiring_note(SLUG, later))

    def test_one_slot_fires_one_job_and_a_changed_minute_never_fires_the_old_one_too(self):
        self.edit(**{"train-build": "47 * * * *"})
        plan = schedule_settings(PROJECT, SLUG)
        at = lambda minute: datetime(2026, 12, 21, 16, minute, tzinfo=timezone.utc)
        names = lambda minute: [name for name, _ in due(SLUG, at(minute), schedules=plan, train_enabled=True)]
        self.assertEqual(names(47).count("train-build"), 1)
        self.assertNotIn("train-build", names(17))
        self.assertEqual(len({slot for _, slot in due(SLUG, at(47), schedules=plan, train_enabled=True)}), 1)


if __name__ == "__main__":
    unittest.main()
