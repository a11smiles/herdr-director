import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.inference import release


class InferenceCleanupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.area = Path(directory.name)
        self.folder = self.area / "inference"
        self.folder.mkdir()
        self.peer = "a" * 64
        self.receipt = self.folder / "receipt.json"
        self.receipt.write_text(json.dumps({"container": self.peer}))
        for name in ("worker.env", "server-key"):
            (self.folder / name).write_text("fixture")

    def test_teardown_removes_only_the_action_owned_peer_and_its_local_files(self):
        with patch("kit.runtime.inference.subprocess.check_output", return_value=self.peer + "\n") as lookup, \
             patch("kit.runtime.inference.subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as remove:
            release(self.area, "org/project", "action-1")
        filters = lookup.call_args.args[0]
        for selector in ["id=" + self.peer, "label=process.project=org/project", "label=process.action=action-1"]:
            self.assertIn(selector, filters)
        self.assertEqual(remove.call_args.args[0], ["docker", "rm", "-f", self.peer])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_already_absent_peer_releases_local_files_and_repeated_cleanup_is_safe(self):
        with patch("kit.runtime.inference.subprocess.check_output", return_value="") as lookup, \
             patch("kit.runtime.inference.subprocess.run") as remove:
            release(self.area, "org/project", "action-1")
            release(self.area, "org/project", "action-1")
        lookup.assert_called_once()
        remove.assert_not_called()
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_failed_removal_preserves_the_receipt_until_the_peer_is_confirmed_gone(self):
        with patch("kit.runtime.inference.subprocess.check_output", return_value=self.peer + "\n"), \
             patch("kit.runtime.inference.subprocess.run", return_value=subprocess.CompletedProcess([], 1)):
            with self.assertRaisesRegex(Refused, "cleanup needs retry"):
                release(self.area, "org/project", "action-1")
        self.assertEqual(json.loads(self.receipt.read_text()), {"container": self.peer})
