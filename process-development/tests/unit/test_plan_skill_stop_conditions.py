from pathlib import Path
import unittest

from kit.runtime import skills


class PlanSkillStopTests(unittest.TestCase):
    def test_assigned_skill_and_workflow_check_both_stop_codes_before_allowing_revision(self):
        kit = Path(skills.__file__).resolve().parents[1]
        for path in (kit / "skills/plan-approval/SKILL.md", kit / "workflows/plan-approval.md"):
            with self.subTest(path=path.relative_to(kit)):
                guide = " ".join(path.read_text().split())
                steps = guide.split("On exit 5, stop automatic review immediately.", 1)[1]
                stop, retry = steps.split("On a completed rejection", 1)
                self.assertIn("in Needs Review for human review", stop)
                self.assertIn("On exit 4", stop)
                self.assertIn("unavailable verdict", stop)
                self.assertIn("gate <n>", retry)
