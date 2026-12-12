"""Exercise project cleanup using the adopted preflight and isolated process observations."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from release_snapshot import staged_project
from test_matrix_tools import BASELINE, DEVELOPMENT


class NativeCleanupTests(unittest.TestCase):
    def test_preflight_runs_cleanup_suite_and_public_commands_observe_project_scope(self):
        with tempfile.TemporaryDirectory() as tmp, staged_project(
                DEVELOPMENT, os.environ["PROCESS_VETTING_MULTIPLI_CLONE"], BASELINE) as checkout:
            home = Path(tmp)
            env = dict(os.environ, HOME=tmp)
            probe = """import runpy, sys
preflight = runpy.run_path(".claude/scripts/preflight.py")
name = "run_cleanup_processes.py"
assert name in preflight["runner_names"](".")
passed, detail = preflight["run_runner"](".", name)
print(detail)
sys.exit(0 if passed else 1)
"""
            result = subprocess.run([sys.executable, "-IB", "-c", probe], cwd=checkout, env=env,
                                    capture_output=True, text=True, timeout=90)
            self.assertEqual((0, "exited 0\n"), (result.returncode, result.stdout), result.stderr)
            commands = home / "bin"
            commands.mkdir()
            for command, fixture in {
                "ps": "10 1 10 02:00:00 0.0 yes\n11 1 11 02:00:00 0.0 yes\n",
                "lsof": f"p10\nfcwd\nn{checkout.resolve()}\np11\nfcwd\nn{home.resolve()}\n",
                "git": f"worktree {checkout.resolve()}\nHEAD deadbeef\nbranch refs/heads/main\n",
            }.items():
                (home / command).write_text(fixture)
                path = commands / command
                path.write_text('#!/bin/sh\nexec cat "$HOME/' + command + '"\n')
                path.chmod(0o755)
            env["PATH"] = str(commands) + os.pathsep + env["PATH"]
            for spec in sorted((DEVELOPMENT / "tests/contracts").glob("overlay__.claude__scripts__cleanup*.json")):
                contract = json.loads(spec.read_bytes())
                target = checkout / contract["entry"]
                argv = [sys.executable, "-IB", target] if target.suffix == ".py" else [target]
                for case in contract["cases"]:
                    with self.subTest(entry=target.name, args=case["argv"]):
                        result = subprocess.run([*argv, *case["argv"]], cwd=checkout, env=env,
                                                capture_output=True, text=True, timeout=15)
                        self.assertEqual(result.returncode, case["status"], result.stderr)
                        for line in case["contains"]:
                            self.assertIn(line, result.stdout + result.stderr)
                        self.assertNotIn("Stop PID 11", result.stdout)
