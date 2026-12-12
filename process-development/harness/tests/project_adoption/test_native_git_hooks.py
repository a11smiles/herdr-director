"""Run the project's original Git hook suites against the staged delivery."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from release_snapshot import staged_project
from test_matrix_tools import BASELINE, DEVELOPMENT


class NativeGitHookTests(unittest.TestCase):
    def test_commit_check_reads_its_fixture_config_and_verifies_the_ref_from_the_push(self):
        repository=os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout,tempfile.TemporaryDirectory() as home:
            scripts=checkout/".process/scripts"
            runner=scripts/"tests/run_commit_check.py"
            self.assertIn('bash "$script" push-notes', (checkout / ".githooks/pre-push").read_text())
            self.assertIn("commit-check --pre-push", runner.read_text())
            result=subprocess.run([sys.executable,"-IB",runner,"CleanPushTests.test_the_wrapper_runs_the_check",
                                   "HeadMismatchTests.test_pre_push_uses_pushed_commit_instead_of_checkout","HookTests"],
                                  cwd=checkout,env=dict(os.environ,HOME=home,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1"),
                                  text=True,capture_output=True,timeout=120)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertRegex(result.stderr,r"Ran [1-9]\d* tests in [\d.]+s\s+OK\s*$")

    def test_project_commit_guards_and_attribution_notes(self):
        repository = os.environ["PROCESS_VETTING_MULTIPLI_CLONE"]
        with staged_project(DEVELOPMENT,repository,BASELINE) as checkout, tempfile.TemporaryDirectory() as home:
            contracts = DEVELOPMENT/"tests/contracts"
            native = DEVELOPMENT/"tests/carried/scripts/tests"
            for name in ("run_githooks_notes.py","attribution_fixtures.py","run_agent_ledger.py","run_agent_note.py"):
                shutil.copy2(native/name,checkout/".process/scripts/tests"/name)
            readme = ".githooks/README.md"
            guide = (checkout/readme).read_bytes()
            self.assertEqual(guide,subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+readme]))
            for target in (".claude/scripts/check-mirrors.sh",".process/scripts/agent-note"):
                self.assertIn(target.encode(),guide)
            runners = {}
            for hook in ("pre-commit","commit-msg","post-commit","pre-push"):
                contract = json.loads((contracts/f"overlay__.githooks__{hook}.json").read_bytes())
                entry = checkout/contract["entry"]
                self.assertEqual(entry.read_bytes(),subprocess.check_output(["git","-C",repository,"show",BASELINE+":"+contract["entry"]]))
                self.assertTrue(os.access(entry,os.X_OK))
                runners[contract["runner"]] = contract["tests"]
            for name in ("agent-ledger","agent-note","agent_note.py"):
                contract = json.loads((contracts/f"overlay__.process__scripts__{name}.json").read_bytes())
                self.assertEqual((checkout/contract["entry"]).read_bytes(), (DEVELOPMENT/"kit/scripts"/name).read_bytes())
                runners[contract["runner"]] = contract["tests"]
            env = dict(HOME=home,PATH=os.environ["PATH"],GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
            for runner,count in runners.items():
                with self.subTest(runner=runner):
                    entry = checkout/runner
                    if runner.startswith(".process/"):
                        suite_contract = json.loads((contracts/f"T__carried__scripts__tests__{entry.name}.json").read_bytes())
                        self.assertEqual(entry.read_bytes(), (DEVELOPMENT/"tests/carried"/suite_contract["entry"]).read_bytes())
                        self.assertEqual(count,suite_contract["tests"])
                    result = subprocess.run([sys.executable,"-IB",entry],cwd=checkout,env=env,
                                            text=True,capture_output=True,timeout=300)
                    self.assertEqual(result.returncode,0,result.stderr[-5000:])
                    self.assertRegex(result.stderr,rf"Ran {count} tests in [\d.]+s\n\nOK\s*$")
