from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch


class BlockerBoundaryWriterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[2]
        kit = root / "kit" if (root / "kit").is_dir() else root.parent / ".process"
        with patch.object(sys, "path", sys.path.copy()):
            cls.writer = runpy.run_path(str(kit / "scripts/new_issue.py"))

    def test_a_later_milestones_bug_cannot_be_written_as_an_mvp1_task_blocker(self):
        record = self.writer["Parent"]
        parent = record(2280, "Requirement", "MVP1")
        bug = record(3030, "Bug", "MVP3", parent.number)
        kept, promoted, refusal = self.writer["boundary"]("Task", parent, [bug], {parent.number: parent}, 2359)
        self.assertEqual((kept, promoted), ([], []))
        self.assertIn("remove --blocked-by 3030", refusal)

    def test_an_owner_question_blocks_only_the_existing_task_it_explicitly_names(self):
        record = self.writer["Parent"]
        parent = record(2280, "Requirement", "MVP1")
        question = record(100, "Question", "MVP1", parent.number, question_targets=(2359,))
        boundary = self.writer["boundary"]
        self.assertEqual(boundary("Task", parent, [question], {parent.number: parent}, 2359),
                         ([100], [], None))
        self.assertIn("remove --blocked-by 100",
                      boundary("Task", parent, [question], {parent.number: parent}, 2363)[2])

    def test_cross_feature_requirements_generate_one_feature_link_without_task_dependencies(self):
        record = self.writer["Parent"]
        source = record(8, "Feature", "MVP1")
        other = record(9, "Feature", "MVP2")
        blockers = [record(12, "Requirement", "MVP2", 9), record(13, "Requirement", "MVP2", 9)]
        self.assertEqual(self.writer["boundary"]("Requirement", source, blockers, {9: other}),
                         ([], [(8, 9, False)], None))
