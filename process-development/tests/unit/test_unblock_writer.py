import contextlib
import io
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch


class UnblockWriterTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2]
        kit = root / "kit" if (root / "kit").is_dir() else root.parent / ".process"
        with patch.object(sys, "path", sys.path.copy()):
            self.writer = runpy.run_path(str(kit / "scripts/edit_issue.py"))
        self.tracker = self.writer["set_status"]
        self.start_patch(patch.object(self.tracker, "REPOSITORY", "org/project"))
        self.listing = self.start_patch(patch.object(self.tracker, "api_listing"))
        self.write = self.start_patch(patch.object(self.tracker, "gh"))
        self.peer = {"number": 8, "id": 108}
        self.target = {"number": 9, "id": 109}

    def start_patch(self, change):
        self.addCleanup(change.stop)
        return change.start()

    def unblock(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return self.writer["main"](["unblock", "7", "9"])

    def test_removal_targets_only_the_named_edge_and_repeating_it_is_read_only(self):
        self.listing.side_effect = [[self.peer, self.target], [self.peer], [self.peer]]
        self.assertEqual(self.unblock(), 0)
        self.assertEqual(self.unblock(), 0)
        self.write.assert_called_once_with("api", "-X", "DELETE",
            "repos/org/project/issues/7/dependencies/blocked_by/109", parse=False)

    def test_a_successful_write_cannot_clear_a_blocker_still_in_the_readback(self):
        self.listing.return_value = [self.target]
        self.assertEqual(self.unblock(), 3)
        self.assertEqual(self.listing.call_count, 2)

    def test_concurrent_removal_is_confirmed_from_the_resulting_relationships(self):
        self.listing.side_effect = [[self.target], []]
        self.write.side_effect = self.tracker.NotFound("already removed")
        self.assertEqual(self.unblock(), 0)
        self.assertEqual(self.listing.call_count, 2)
