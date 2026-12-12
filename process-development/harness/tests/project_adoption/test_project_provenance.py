"""Verify both provenance entry points against a real project delivery module and local Git history."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from release_snapshot import staged_project
from test_matrix_tools import BASELINE, DEVELOPMENT


class ProjectProvenanceTests(unittest.TestCase):
    def test_local_claims_through_installed_kit_and_project_delivery(self):
        with tempfile.TemporaryDirectory() as tmp, staged_project(
                DEVELOPMENT, os.environ["PROCESS_VETTING_MULTIPLI_CLONE"], BASELINE) as checkout:
            home = Path(tmp)
            env = dict(os.environ, HOME=tmp, PROCESS_PROJECT_ROOT=str(checkout),
                       PATH=str(home) + os.pathsep + os.environ["PATH"])
            gh = home / "gh"
            gh.write_text('#!/bin/sh\ntouch "$HOME/network-called"\nexit 99\n')
            gh.chmod(0o755)
            git = ["git", "-C", checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
                   "-c", "core.hooksPath=/dev/null"]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "commit", "--allow-empty", "-qm", "Published baseline"], check=True)
            commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            subprocess.run([*git, "update-ref", "refs/remotes/origin/main", commit], check=True)
            for stem in ("criteria", "provenance-claims", "provenance-check", "provenance-locate"):
                for suffix in ("", ".py"):
                    name = stem + suffix
                    contract = json.loads((DEVELOPMENT/"tests/contracts"/f"K__scripts__{name}.json").read_bytes())
                    portable = DEVELOPMENT / "kit/scripts" / name
                    spec = DEVELOPMENT / "tests/contracts" / f"overlay__.process__scripts__{name}.json"
                    hosted = json.loads(spec.read_bytes())
                    project_target = checkout / hosted["entry"]
                    self.assertEqual(hosted["uses"], "K__scripts__" + name + ".json")
                    self.assertEqual(project_target.read_bytes(), portable.read_bytes())
                    for case in contract["cases"]:
                        with self.subTest(name=name, case=case["name"]):
                            if "claims" in case:
                                claims = home / "claims file.json"
                                claims.write_text(json.dumps(case["claims"]).replace("CURRENT_COMMIT", commit))
                                args = ["--claims", claims, "--json"]
                            else:
                                for filename, content in case.get("files", {}).items():
                                    (checkout / filename).write_text(content)
                                args = case["argv"]
                            for target in (portable, project_target):
                                argv = [sys.executable, "-IB", target] if suffix else [target]
                                run = subprocess.run([*argv, *args], cwd=checkout, env=env,
                                                     text=True, capture_output=True, timeout=20)
                                self.assertEqual(run.returncode, case["status"], run.stderr)
                                self.assertEqual(run.stdout, case["stdout"].replace("CURRENT_COMMIT", commit))
                                self.assertEqual(run.stderr, case["stderr"])
                                self.assertFalse((home / "network-called").exists())
