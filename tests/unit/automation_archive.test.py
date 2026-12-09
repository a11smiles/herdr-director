import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock, patch


ARCHIVE = runpy.run_path(str(Path(__file__).resolve().parents[2] / "director/bin/director-automation"))["archive_one"]


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.run = {"state": "live", "id": "scheduled-17", "address": "t4", "worktree": "/fixture/work"}

    def test_temporary_lookup_failure_preserves_the_run_for_reconciliation(self):
        hc = Mock(return_value=(1, "", "service unavailable"))
        before = dict(self.run)
        with patch.dict(ARCHIVE.__globals__, hc=hc):
            self.assertFalse(ARCHIVE("schedule", [self.run]))
        self.assertEqual(self.run, before)
        hc.assert_called_once_with("get", "t4", "--json")

    def test_reassigned_terminal_is_never_read_or_removed_and_the_worktree_is_preserved(self):
        terminal = {"address": "t4", "state": "finished", "exit_code": 0,
                    "labels": {"director.automation": "schedule", "director.run": "unrelated"}}
        hc = Mock(return_value=(0, json.dumps(terminal), ""))
        with patch.dict(ARCHIVE.__globals__, hc=hc):
            self.assertTrue(ARCHIVE("schedule", [self.run]))
        hc.assert_called_once_with("get", "t4", "--json")
        self.assertEqual((self.run["state"], self.run["kept"]), ("failed", True))


if __name__ == "__main__":
    unittest.main()
