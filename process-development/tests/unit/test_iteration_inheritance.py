from datetime import date
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch


class IterationInheritanceTests(unittest.TestCase):
    def test_only_direct_tasks_can_inherit_a_requirements_current_iteration(self):
        root = Path(__file__).resolve().parents[2]
        scripts = (root / "kit" if (root / "kit").is_dir() else root.parent / ".process") / "scripts"
        writer = runpy.run_path(str(scripts / "edit_issue.py"))
        tracker = writer["new_issue"]
        field = [dict(title="Current", startDate="2026-12-01", duration=14)]
        day = date(2026, 12, 7)
        for child, parent, iteration, permitted in (
            ("Task", "Requirement", "Current", True),
            ("Task", "Requirement", "Later", False),
            ("Task", "Feature", "Current", False),
            ("Question", "Requirement", "Current", False),
        ):
            with self.subTest(child=child, parent=parent, iteration=iteration):
                task = tracker.Parent(8, child, "Later", 9)
                direct_parent = tracker.Parent(9, parent, iteration)
                with patch.object(tracker, "read_issue", return_value=task) as read, \
                     patch.object(tracker, "read_parent", return_value=direct_parent) as read_parent:
                    if permitted:
                        writer["check_iteration"](field, "Current", day, 8)
                    else:
                        with self.assertRaises(tracker.Refusal):
                            writer["check_iteration"](field, "Current", day, 8)
                    read.assert_called_once_with(8)
                    if child == "Task":
                        read_parent.assert_called_once_with(9)
