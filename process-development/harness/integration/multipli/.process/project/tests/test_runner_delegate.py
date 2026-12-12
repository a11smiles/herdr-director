"""Focused project-runner delegation checks; run directly with python3 -I -B.

The isolated tree includes the real runner's protection imports. A cheap
selection first proves that the original body can run there; delegation rows
then replace only the project target, which the original kit body ignores.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
KIT = Path(".process/scripts/tests/run_heavy_lane.py")
PROJECT = Path(".process/project/tests/run_heavy_lane.py")
SELECTION = ["-k", "ProjectVariablesTests"]
FAKE_RUNNER = (
    "import json, os, sys\n"
    "print(json.dumps([__name__, sys.argv[1:], os.getcwd(), sys.dont_write_bytecode]))\n"
)


class ProjectRunnerTests(unittest.TestCase):
    """The kit entry delegates exactly once and refuses unusable project targets."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        self.tree = self.tmp / "tree"
        self.wrapper = self.tree / KIT
        self.moved = self.tree / PROJECT
        files = [KIT, Path(".process/project.json"), Path(".claude/scripts/tests/run_write_protection.py"),
                 Path(".claude/scripts/tests/probe_write_protection.py"),
                 Path(".claude/scripts/write_protection.py")]
        if (ROOT / PROJECT).is_file():
            files.append(PROJECT)
        for relative in files:
            target = self.tree / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, target)
        self.moved.parent.mkdir(parents=True, exist_ok=True)

    def run_wrapper(self, args=SELECTION, path=None, cwd=None):
        done = subprocess.run([sys.executable, "-I", str(path or self.wrapper), *args],
                              cwd=cwd or self.tmp, capture_output=True, text=True, timeout=10)
        return done.returncode, done.stdout, done.stderr

    def test_complete_fixture_runs_the_original_selection(self):
        code, out, err = self.run_wrapper()
        self.assertEqual(0, code, err)
        self.assertEqual("", out)
        self.assertIn("Ran 6 tests", err)
        self.assertTrue(err.endswith("OK\n"), err)

    def test_it_preserves_dispatch_arguments_folder_and_exit(self):
        link = self.wrapper.with_name("linked.py")
        link.symlink_to(self.wrapper)
        relative = os.path.relpath(self.wrapper, self.tmp)
        for path in (self.wrapper, relative, link):
            for code in (None, 7):
                for argument in ("", "scripts/a café.sh"):
                    with self.subTest(path=str(path), code=code, argument=argument):
                        args = [argument, *SELECTION]
                        self.moved.write_text(FAKE_RUNNER + ("" if code is None else "sys.exit(7)\n"))
                        self.moved.chmod(0o400)
                        try:
                            expected = json.dumps(["__main__", args, str(self.tmp), True]) + "\n"
                            self.assertEqual((code or 0, expected, ""), self.run_wrapper(args, path))
                            self.assertEqual([], list(self.tree.rglob("__pycache__")))
                        finally:
                            self.moved.chmod(0o600)

    def test_it_refuses_each_unusable_target(self):
        if self.moved.exists():
            self.moved.unlink()
        for kind in ("missing", "broken link", "directory", "unreadable"):
            with self.subTest(kind=kind):
                if kind == "broken link":
                    self.moved.symlink_to(self.tmp / "absent.py")
                elif kind == "directory":
                    self.moved.mkdir()
                elif kind == "unreadable":
                    self.moved.write_text(FAKE_RUNNER + "sys.exit(7)\n")
                    self.moved.chmod(0)
                try:
                    reason = "can't be read" if kind == "unreadable" else "is not a file"
                    said = "run_heavy_lane.py: the moved runner %s %s\n" % (self.moved, reason)
                    self.assertEqual((2, "", said), self.run_wrapper())
                finally:
                    if kind == "unreadable":
                        self.moved.chmod(0o600)
                    if kind == "directory":
                        self.moved.rmdir()
                    elif self.moved.exists() or self.moved.is_symlink():
                        self.moved.unlink()


if __name__ == "__main__":
    unittest.main(verbosity=2)
