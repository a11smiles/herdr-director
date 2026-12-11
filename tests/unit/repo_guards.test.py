from pathlib import Path
import os
import runpy
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
JUNK = runpy.run_path(str(SCRIPTS / "check-tracked-junk.py"))
PROCESS = runpy.run_path(str(SCRIPTS / "check-process-tracked.py"))
HOME_GUARD = SCRIPTS / "run-with-clean-home.py"


class TrackedJunkTests(unittest.TestCase):
    def test_bytecode_caches_and_finder_files_are_flagged_and_source_is_not(self):
        paths = ["a/__pycache__/x.cpython-314.pyc", "b/mod.pyc", "c/.DS_Store", "d/real.py", "e/pycache_notes.md"]
        self.assertEqual(JUNK["junk"](paths), paths[:3])


class ProcessTrackedTests(unittest.TestCase):
    def test_extra_and_missing_files_are_reported_and_the_manifest_itself_is_ignored(self):
        extra, missing = PROCESS["compare"](["a", "b", "release-manifest.json"], ["a", "c"])
        self.assertEqual((extra, missing), (["b"], ["c"]))


class CleanHomeTests(unittest.TestCase):
    def run_guard(self, real, code, *flags):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ, REAL=str(real))
            return subprocess.run([sys.executable, "-B", str(HOME_GUARD), "--real-home", str(real), *flags,
                                   "--", sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True)

    def test_clean_command_sees_a_throwaway_home_and_passes(self):
        with tempfile.TemporaryDirectory() as real:
            code = "import os,sys; sys.exit(0 if os.environ['HOME'] != os.environ['REAL'] and os.environ['XDG_CONFIG_HOME'].startswith(os.environ['HOME']) else 3)"
            self.assertEqual(self.run_guard(real, code).returncode, 0)

    def test_writing_into_the_real_home_fails(self):
        with tempfile.TemporaryDirectory() as real:
            code = "import os; os.makedirs(os.environ['REAL']+'/.process/state', exist_ok=True); open(os.environ['REAL']+'/.process/state/x.lock','w').close()"
            result = self.run_guard(real, code)
            self.assertEqual(result.returncode, 1)
            self.assertIn("real home", result.stderr)

    def test_leaving_files_in_the_throwaway_home_fails(self):
        with tempfile.TemporaryDirectory() as real:
            result = self.run_guard(real, "import os; open(os.environ['HOME']+'/stray.log','w').close()")
            self.assertEqual(result.returncode, 1)
            self.assertIn("throwaway home", result.stderr)

    def test_start_and_finish_report_a_stray_file_and_remove_the_throwaway_home(self):
        guard = runpy.run_path(str(HOME_GUARD))
        with tempfile.TemporaryDirectory() as real:
            state = guard["start"]([real])
            self.assertTrue(state["env"]["HOME"].startswith(state["throwaway"]))
            Path(state["env"]["XDG_STATE_HOME"], "stray").write_text("x")
            self.assertEqual(len(guard["finish"](state)), 1)
            self.assertFalse(os.path.exists(state["throwaway"]))


if __name__ == "__main__":
    unittest.main()
