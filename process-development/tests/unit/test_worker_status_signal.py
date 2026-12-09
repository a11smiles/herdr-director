import hashlib
import os
from pathlib import Path
import tempfile
import unittest

from kit.runtime.refill import legacy_signal


class WorkerStatusSignalTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.area = Path(scratch.name)
        self.path = self.area/"checkout/.plans/director/status.md"
        self.path.parent.mkdir(parents=True)

    def test_only_the_current_status_line_identifies_the_worker_hold(self):
        for kind in ("WAITING", "BLOCKED"):
            line = f"{kind}: dependency readback pending\n".encode()
            self.path.write_bytes(line + b"Earlier progress follows.\n")
            self.assertEqual(legacy_signal(self.area), dict(kind=kind, digest=hashlib.sha256(line).hexdigest()))
        self.path.write_text("RUNNING\nPreviously BLOCKED: unavailable input\n")
        self.assertIsNone(legacy_signal(self.area))

    def test_an_absent_worker_status_does_not_release_a_slot(self):
        self.assertIsNone(legacy_signal(self.area))
        self.assertIsNone(legacy_signal(self.area/"absent-worker"))

    def test_other_files_and_pipes_cannot_supply_a_worker_hold(self):
        independent=self.area/"independent-status"
        independent.write_text("WAITING: from another worker\n")
        self.path.symlink_to(independent)
        self.assertIsNone(legacy_signal(self.area))
        self.path.unlink()
        os.mkfifo(self.path)
        self.assertIsNone(legacy_signal(self.area))
