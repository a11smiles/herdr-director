import datetime
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from kit.runtime import settings

DAY = datetime.date(2026, 12, 9)


class IterationPlacementTests(unittest.TestCase):
    """Criteria 2930/1-2, 2933/3, 2927/6: debt, security and capacity placement follow the normal new-issue rules,
    outside the current iteration, with Tasks inheriting their Requirement's placement."""
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.native = runpy.run_path(str(scripts / "new_issue.py"))
        self.ordered = [dict(title="MVP%d" % n, startDate=(datetime.date(2026, 12, 7) + datetime.timedelta(days=14 * (n - 1))).isoformat(),
                             duration=14) for n in range(1, 8)]
        self.parent = self.native["Parent"](500, "Feature", "MVP1")

    def place(self, kind, labels, held=None, parent=None, tasks=1):
        return self.native["iteration_for"](kind, labels, parent or self.parent, self.ordered, DAY,
                                            lambda: held or {}, self.native["Caps"](15, 150), tasks)[0]

    def test_debt_requirement_is_placed_three_ahead_and_security_one_ahead_never_in_the_current_iteration(self):
        self.assertEqual(self.place("Requirement", ["debt"]), "MVP4")
        self.assertEqual(self.place("Requirement", ["debt", "stream:security"]), "MVP2")

    def test_a_full_iteration_rolls_a_debt_requirement_forward_and_no_room_means_the_backlog(self):
        held = self.native["Held"]
        self.assertEqual(self.place("Requirement", ["debt"], {"MVP4": held(2, 150)}), "MVP5")
        self.assertEqual(self.place("Requirement", ["debt"], {"MVP4": held(15, 3)}), "MVP5")
        self.assertIsNone(self.place("Requirement", ["debt"], {t: held(15, 150) for t in ("MVP4", "MVP5", "MVP6", "MVP7")}))

    def test_a_debt_task_inherits_its_requirements_placement_whatever_the_source_iteration(self):
        requirement = self.native["Parent"](901, "Requirement", "MVP4")
        self.assertEqual(self.place("Task", ["debt"], parent=requirement), "MVP4")
        unscheduled = self.native["Parent"](902, "Requirement", None)
        self.assertIsNone(self.place("Task", ["debt"], parent=unscheduled))

    def test_an_agent_files_no_more_than_ten_tasks_under_one_bug_or_requirement(self):
        check, status, refusal = self.native["check_task_parent"], self.native["set_status"], self.native["Refusal"]
        rows = [{"type": {"name": "Task"}}] * 9 + [{"type": {"name": "Question"}}, {"type": None}]
        with patch.object(status, "sub_issues", lambda number: rows):
            check(7, "Bug")
            rows.append({"type": {"name": "Task"}})
            with self.assertRaisesRegex(refusal, "Bug #7 already holds 10 Tasks: an agent files no more than 10"):
                check(7, "Bug")
            check(7, "Requirement")
        with self.assertRaisesRegex(refusal, "a Task needs a native Requirement or Bug parent"):
            check(7, "Feature")
