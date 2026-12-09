import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from kit.runtime.hosted_worker import wait_for_assignment


class InteractiveWorkerExitTests(unittest.TestCase):
    def test_durable_settlement_and_reports_release_the_live_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            (area / "received-settle").touch()
            (area / "received-reports").touch()
            with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)"]) as child:
                self.assertEqual(wait_for_assignment(child, area), 0)
                self.assertLess(child.returncode, 0)

    def test_pending_reports_leave_the_provider_running_through_its_own_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            (area / "received-settle").touch()
            with subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"]) as child:
                self.assertEqual(wait_for_assignment(child, area), 7)

    def test_worker_submitted_settlement_alone_cannot_end_the_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            (area / "outbox").mkdir()
            (area / "outbox/settle.json").write_text("{}")
            with subprocess.Popen([sys.executable, "-c", "raise SystemExit(9)"]) as child:
                self.assertEqual(wait_for_assignment(child, area), 9)
