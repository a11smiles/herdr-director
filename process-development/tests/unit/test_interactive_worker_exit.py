import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from kit.runtime.hosted_worker import wait_for_assignment


class InteractiveWorkerExitTests(unittest.TestCase):
    def test_only_durable_settlement_and_reports_release_the_provider_otherwise_its_own_exit_decides(self):
        sleeper, exits = "import time; time.sleep(4)", "raise SystemExit(%d)"
        cases = (
            ("durable settlement and reports release the live provider", ("received-settle", "received-reports"), sleeper, 0, True),
            ("pending reports leave the provider running through its own exit", ("received-settle",), exits % 7, 7, False),
            ("worker-submitted settlement alone cannot end the session", ("outbox/settle.json",), exits % 9, 9, False),
        )
        for label, files, code, expected, killed in cases:
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                area = Path(tmp)
                for name in files:
                    (area / name).parent.mkdir(parents=True, exist_ok=True)
                    (area / name).write_text("{}" if name.endswith(".json") else "")
                with subprocess.Popen([sys.executable, "-c", code]) as child:
                    self.assertEqual(wait_for_assignment(child, area), expected)
                    if killed:
                        self.assertLess(child.returncode, 0)
