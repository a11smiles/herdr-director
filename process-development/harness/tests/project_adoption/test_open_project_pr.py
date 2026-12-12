"""Check task and performance-review PR entry points with the project's isolated tracker."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

from release_snapshot import staged_project
from test_matrix_tools import BASELINE, DEVELOPMENT


class ProjectPullRequestTests(unittest.TestCase):
    def test_task_and_coaching_pr_contracts_on_the_staged_project(self):
        with staged_project(DEVELOPMENT,os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            env = dict(HOME=home,PATH=os.environ["PATH"],GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
            contracts = DEVELOPMENT/"tests/contracts"
            suites = set()
            for name in ("open-pr.sh","open_pr.py"):
                case = json.loads((contracts/f"overlay__.claude__scripts__{name}.json").read_bytes())
                entry = checkout/case["entry"]
                command = [sys.executable,"-IB",entry] if name.endswith(".py") else [entry]
                rejected = subprocess.run(command,cwd=checkout,env=env,capture_output=True,text=True,timeout=30)
                self.assertEqual(rejected.returncode,case["usageExit"],rejected.stderr)
                self.assertIn("--review <title> <body-file>",rejected.stderr)
                suites.add((case["suite"],case["tests"]))
            self.assertEqual(len(suites),1)
            suite_name,expected = suites.pop()
            # The shared kit now cites rule 7 of branching-and-queue.md; the baseline fixture still cites rule 10.
            fixture = checkout/".claude/scripts/tests/task_only.py"
            fixture.write_text(fixture.read_text().replace("rule 10, \"One PR","rule 7, \"One PR"))
            suite = checkout/suite_name
            run = subprocess.run([sys.executable,"-IB",suite],cwd=checkout,env=env,capture_output=True,text=True,timeout=600)
            self.assertEqual(run.returncode,0,run.stderr[-6000:])
            self.assertRegex(run.stderr,rf"Ran {expected} tests in [\d.]+s\n\nOK\s*$")
