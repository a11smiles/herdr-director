"""Check the project's published schedule using only the assembled checkout."""
import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[3]


class PublishedScheduleTests(unittest.TestCase):
    def test_stall_watchdog_has_two_session_slots_and_one_deadline(self):
        schedule = json.loads((ROOT / ".process/project/schedules.json").read_text())
        watchdog = schedule["jobs"]["stall-watchdog"]
        self.assertEqual(watchdog, {"group": "session-timers", "minutes": [7, 37]})
        guide = (ROOT / ".claude/scheduled-jobs.md").read_text()
        self.assertIn("| Stall watchdog | Every hour at :07 and :37 |", guide)
        self.assertIn("one-shot deadline", guide)
        self.assertIn("recover a missed chain", guide)

    def test_both_startup_skills_select_the_registered_project_schedule(self):
        for adapter in (".claude", ".github"):
            with self.subTest(adapter=adapter):
                guide = (ROOT / adapter / "skills/start-timers/SKILL.md").read_text()
                target = re.search(r"job definitions from `([^`]+)`", guide)
                self.assertIsNotNone(target)
                self.assertEqual(target.group(1), ".process/project/schedules.json")
                self.assertTrue((ROOT / target.group(1)).is_file())
                self.assertIn("(/run/process-kit/skills/start-timers/SKILL.md)", guide)
                self.assertNotIn("CronCreate", guide)


if __name__ == "__main__":
    unittest.main()
