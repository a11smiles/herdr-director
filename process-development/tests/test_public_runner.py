"""Check which shipped adapter suites the public retained command invokes."""
from pathlib import Path
import json
import runpy
import subprocess
import sys
import unittest
from unittest.mock import patch


class RetainedCommandTests(unittest.TestCase):
    def test_release_inventory_contains_every_shipped_runtime_file(self):
        development = Path(__file__).resolve().parents[1]
        kit = development.parent / ".process"
        allowlist = json.loads((development / "packaging/bundle-files.json").read_bytes())
        runtime_files = [path.relative_to(kit).as_posix() for path in kit.rglob("*")
                         if path.is_file() and "__pycache__" not in path.parts]
        self.assertCountEqual(allowlist, runtime_files)

    def test_focused_unit_case_runs_once_and_unknown_method_fails(self):
        runner = Path(__file__).resolve().parents[1] / "run-tests.py"
        cli = [sys.executable,"-B",runner,"--suite","unit","--case"]
        case = "test_dispatch.DispatchTests.test_five_per_stage"
        result = subprocess.run([*cli,case,"--case",case],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("Ran 1 test ",result.stderr)
        missing = subprocess.run([*cli,"test_dispatch.DispatchTests.test_missing"],capture_output=True,text=True)
        self.assertNotEqual(missing.returncode,0)

    def test_full_commands_run_the_public_runner_suite_from_its_source(self):
        runner = Path(__file__).resolve().parents[1] / "run-tests.py"
        for suite in ("unit", "offline", "all", "retained"):
            with self.subTest(suite=suite), patch.object(sys, "argv", [str(runner), "--suite", suite]), \
                    patch("subprocess.check_output", return_value="[]"), patch("subprocess.run") as invoke:
                runpy.run_path(str(runner), run_name="__main__")
                calls = [call for call in invoke.call_args_list if "test_public_runner.py" in call.args[0]]
                self.assertEqual(len(calls), int(suite != "retained"))
                if calls:
                    self.assertEqual(calls[0].kwargs["cwd"], runner.parent)

    def test_runs_both_shipped_codex_suites_once(self):
        runner = Path(__file__).resolve().parents[1] / "run-tests.py"
        observed = []

        def record(argv, **kwargs):
            path = Path(argv[-1])
            self.assertTrue(path.is_file(), path)
            if path.parent.parts[-4:] == ("adapters", "codex", "scripts", "tests"):
                observed.append(path.name)

        with patch.object(sys, "argv", [str(runner), "--suite", "retained"]):
            with patch("subprocess.run", side_effect=record):
                runpy.run_path(str(runner), run_name="__main__")
        self.assertCountEqual(observed, ["run_loop_usage.py", "run_set_verdict.py"])
