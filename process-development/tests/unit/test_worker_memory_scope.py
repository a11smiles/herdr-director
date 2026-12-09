import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import admission


SCRIPTS = Path(admission.__file__).resolve().parents[1] / "scripts"


class WorkerMemoryScopeTests(unittest.TestCase):
    def test_explicit_selection_of_every_row_checks_memory_before_running_rows(self):
        import json
        import os
        import shutil
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "project"
            subprocess.run(["git", "init", "-q", repo], check=True)
            (repo / ".process").mkdir()
            config = {"matrix": [{"id": name, "command": ["echo", name]} for name in ("api", "web")],
                      "director": {"settings": {"memoryFloorGiB": 1000000}}}
            (repo / ".process/project.json").write_text(json.dumps(config))
            def git(*args):
                return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()
            git("add", ".")
            git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "matrix")
            git("remote", "add", "origin", str(repo))
            scripts = Path(folder) / "kit/scripts"
            shutil.copytree(SCRIPTS, scripts)
            result = subprocess.run([scripts / "qa-matrix.sh", "--ref", git("rev-parse", "HEAD"),
                                     "--rows", "api,web"], cwd=repo, capture_output=True, text=True,
                                    env=dict(os.environ, PROCESS_PROJECT_ROOT=str(repo), TMPDIR=folder,
                                             DIRECTOR_SETTINGS_DIR=str(Path(folder) / "settings")), timeout=45)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("full matrix floor", result.stderr)

    def test_only_full_matrix_execution_applies_the_free_memory_floor(self):
        matrix = runpy.run_path(str(SCRIPTS / "qa-matrix.py"))
        check = matrix["check_matrix_memory"]
        policy = Mock(return_value=(3, 8))
        entries = [{"id": "api"}, {"id": "web"}]
        with patch.dict(check.__globals__, matrix_memory=policy):
            check(entries, entries[:1])
            policy.assert_not_called()
            with self.assertRaisesRegex(matrix["Failure"], "free memory"):
                check(entries, entries)
            policy.return_value = (8, 8)
            check(entries, entries)

    def test_task_admission_never_samples_memory_even_when_heavy_work_is_planned(self):
        decide = runpy.run_path(str(SCRIPTS / "launch-rules.py"))["decide"]
        sample = Mock(return_value=0)
        limits = dict(openPrLimit=3, apiFloorPoints=1000, memoryFloorGiB=8)
        with patch.dict(decide.__globals__, free_memory=sample, open_prs=lambda _: 0,
                        task_cap=lambda _: None, machine_load=lambda: (0, None),
                        heavy_free=lambda: 1, api_points=lambda: 2000, hot_conflicts=lambda *_: []):
            for heavy in (False, True):
                with self.subTest(heavy=heavy):
                    self.assertEqual(decide(413, False, heavy, [], {}, limits), (0, []))
        sample.assert_not_called()

    def test_low_memory_alone_does_not_make_the_director_wait(self):
        decide = runpy.run_path(str(SCRIPTS / "director-state.py"))["decide"]
        limits = dict(openPrLimit=3, apiFloorPoints=1000, memoryFloorGiB=8)
        with patch.dict(decide.__globals__, read_settings=lambda *_: limits), \
                patch.object(decide.__globals__["HEAVY_LOCK"], "ceiling", return_value=None):
            result, _ = decide(dict(openPrs=0, load=0, freeMemoryGiB=0, apiPoints=2000), None)
        self.assertEqual(result, "launch")
