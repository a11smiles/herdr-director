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
        label = writer["set_status"].QUESTION_LABEL
        for child, parent, iteration, child_labels, parent_labels, permitted in (
            ("Task", "Requirement", "Current", [], [], True),
            ("Task", "Requirement", "Later", [], [], False),
            ("Task", "Feature", "Current", [], [], False),
            ("Question", "Requirement", "Current", [], [], False),
            ("Task", "Requirement", "Current", [label], [], False),
            ("Task", "Requirement", "Current", [], [label], False),
        ):
            with self.subTest(child=child, parent=parent, iteration=iteration):
                task = dict(Type=child, Iteration="Later", Parent=9, Labels=child_labels)
                direct_parent = dict(Type=parent, Iteration=iteration, Labels=parent_labels)
                with patch.object(tracker, "read_back", side_effect=[task, direct_parent]) as read:
                    if permitted:
                        writer["check_iteration"](field, "Current", day, 8)
                    else:
                        with self.assertRaises(tracker.Refusal):
                            writer["check_iteration"](field, "Current", day, 8)
                    self.assertEqual(read.call_args_list[0].kwargs, {"require_local_parent": True})
        foreign = {"data": {"repository": {"issue": {"parent": {"number": 9,
                   "repository": {"nameWithOwner": "elsewhere/project"}}}}}}
        with patch.multiple(tracker.set_status, REPOSITORY="owner/project", STATUS_FIELD="Status",
                            ITERATION_FIELD="Iteration"), patch.object(tracker.set_status, "gh", return_value=foreign):
            with self.assertRaisesRegex(tracker.Refusal, "#8's direct parent"):
                writer["check_iteration"](field, "Current", day, 8)
