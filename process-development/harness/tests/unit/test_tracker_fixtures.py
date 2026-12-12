"""Check the retained GitHub CLI doubles using only synthetic local state."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


class TrackerFixtureTests(unittest.TestCase):
    def test_attribution_fixtures_isolate_personal_credentials(self):
        fixture = Path(__file__).resolve().parents[1]/"carried/scripts/tests/attribution_fixtures.py"
        helpers = runpy.run_path(str(fixture))
        inherited = dict(GH_TOKEN="synthetic-host-token", OPENAI_API_KEY="synthetic-host-key",
                         SSH_AUTH_SOCK="/synthetic-host/socket", CLAUDE_CONFIG_DIR="/synthetic-host/config")
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ,inherited):
            env = helpers["environment"](home, {"PROCESS_STATE_DIR":home})
            self.assertFalse(inherited.keys() & env.keys())
            self.assertEqual(env["HOME"],home)
            self.assertEqual(env["PROCESS_STATE_DIR"],home)
            self.assertEqual(env["GIT_CONFIG_GLOBAL"],str(Path(home)/"gitconfig"))

    def test_command_and_python_entries_answer_from_local_state(self):
        from distribution_evidence import distribution_cases
        tests = Path(__file__).resolve().parents[1]
        declared = {entry for entry, case_id in distribution_cases().items() if case_id==self.id()}
        exercised = set()
        for spec in sorted((tests/"contracts").glob("T__carried__*scripts__tests__fake-gh*__gh.json")):
            case = json.loads(spec.read_bytes())
            if "reply" not in case:
                continue  # The manual-operations fixture verifies its distinct read-only contract separately.
            executable = tests / "carried" / case["entry"]
            commands = [[executable]]
            module = executable.with_name("fake_gh.py")
            if module.is_file():
                module_spec = spec.with_name(spec.name.removesuffix("__gh.json")+"__fake_gh.py.json")
                if module_spec.exists():
                    declared_module = json.loads(module_spec.read_bytes())
                    self.assertEqual(declared_module["uses"],spec.name)
                    self.assertEqual(tests/"carried"/declared_module["entry"],module)
                commands.append([sys.executable,"-IB",module])
            for command in commands:
                with self.subTest(entry=command[-1]), tempfile.TemporaryDirectory() as tmp:
                    state, log = Path(tmp)/"state.json", Path(tmp)/"calls"
                    state.write_text(json.dumps(case["state"]))
                    (Path(tmp)/"project.json").write_text(json.dumps({"repository":{"slug":"org/project"}}))
                    env = dict(HOME=tmp, PATH=os.environ["PATH"], FAKE_GH_STATE=str(state),
                               FAKE_GH_LOG=str(log), FAKE_GH_DATA=str(state), FAKE_GH_HEAD="a"*40,
                               FAKE_GH_SCENARIO=str(state), FAKE_GH_ISSUE=str(state), FAKE_GH_OUT=str(state),
                               FAKE_GH_PRS=str(state), FAKE_GH_REPO="org/project")
                    run = subprocess.run([*command,*case["argv"]],env=env,cwd=tmp,capture_output=True,timeout=10)
                    self.assertEqual(run.returncode,0,run.stderr)
                    self.assertEqual(json.loads(run.stdout),case["reply"])
                    first = log.read_text().splitlines()[0]
                    if case.get("callLog") == "words":
                        self.assertEqual(first, " ".join(case["argv"]))
                    else:
                        recorded = json.loads(first)
                        arguments = recorded[case.get("loggedArguments","argv")] if isinstance(recorded,dict) else recorded
                        self.assertEqual(arguments,case["argv"])
                    denied = subprocess.run([*command,"fixture-unsupported","view","7"],
                                            env=dict(env,**case.get("negativeEnv",{})),cwd=tmp,capture_output=True,timeout=10)
                    self.assertEqual(denied.returncode,case["unknownExit"],denied.stderr)
                    if "unknownStderr" in case:
                        self.assertEqual(denied.stderr.decode(),case["unknownStderr"])
                    else:
                        self.assertIn(b"fixture-unsupported",denied.stderr)
                    exercised.add(Path(command[-1]).relative_to(tests.parent).as_posix())
        self.assertTrue(declared)
        self.assertEqual(exercised,declared)
