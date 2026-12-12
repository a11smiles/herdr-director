"""Exercise byte-preserving report storage through the adopted project commands."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

from release_snapshot import staged_project
from test_matrix_tools import BASELINE, DEVELOPMENT


class ProjectReportTests(unittest.TestCase):
    def test_public_report_and_session_state_commands(self):
        with tempfile.TemporaryDirectory() as tmp, staged_project(
                DEVELOPMENT, os.environ["PROCESS_VETTING_MULTIPLI_CLONE"], BASELINE) as checkout:
            env = dict(HOME=tmp, PATH=os.environ["PATH"], CLAUDE_PROJECT_DIR=str(checkout))
            folder = checkout / ".claude/scripts"
            for caller in (".claude/skills/team-orchestration/SKILL.md", ".process/project/manual-ops-checklist.md"):
                self.assertIn("`.claude/scripts/save-report.sh`", (checkout / caller).read_text())
            for directory in (".claude", ".github"):
                instructions = checkout / directory / "skills/team-orchestration/SKILL.md"
                self.assertIn("`.claude/scripts/save-verdict-comment.sh`", instructions.read_text())
            probe = """import json,runpy
preflight = runpy.run_path('.claude/scripts/preflight.py')
print(json.dumps(preflight['runner_names']('.')))
"""
            listed = subprocess.check_output([sys.executable, "-IB", "-c", probe], cwd=checkout, env=env)
            for suite in ("run_state.py", "run_save_report.py", "run_save_verdict_comment.py"):
                with self.subTest(suite=suite):
                    self.assertIn(suite, json.loads(listed))
                    run = subprocess.run([sys.executable, "-IB", folder / "tests" / suite], cwd=checkout,
                                         env=env, capture_output=True, text=True, timeout=360)
                    self.assertEqual(run.returncode, 0, run.stderr[-4000:])
                    self.assertRegex(run.stderr, r"Ran [1-9]\d* tests in [\d.]+s\s+OK")
