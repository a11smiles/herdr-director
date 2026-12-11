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
                                            lambda: held or {}, 150, tasks)[0]

    def test_debt_requirement_is_placed_three_ahead_and_security_one_ahead_never_in_the_current_iteration(self):
        self.assertEqual(self.place("Requirement", ["debt"]), "MVP4")
        self.assertEqual(self.place("Requirement", ["debt", "stream:security"]), "MVP2")

    def test_a_full_iteration_rolls_a_debt_requirement_forward_and_no_room_means_the_backlog(self):
        self.assertEqual(self.place("Requirement", ["debt"], {"MVP4": 150}), "MVP5")
        self.assertIsNone(self.place("Requirement", ["debt"], {"MVP4": 150, "MVP5": 150, "MVP6": 150, "MVP7": 150}))

    def test_a_debt_task_inherits_its_requirements_placement_whatever_the_source_iteration(self):
        requirement = self.native["Parent"](901, "Requirement", "MVP4")
        self.assertEqual(self.place("Task", ["debt"], parent=requirement), "MVP4")
        unscheduled = self.native["Parent"](902, "Requirement", None)
        self.assertIsNone(self.place("Task", ["debt"], parent=unscheduled))
