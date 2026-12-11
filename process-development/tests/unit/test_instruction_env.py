import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


class InstructionEnvTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.env = runpy.run_path(str(SCRIPTS / "instruction_env.py"))
        self.Failure = self.env["Failure"]
        self.requirements = self.root / "requirements.txt"
        self.requirements.write_text("commonmark==0.9.1 --hash=sha256:00\n")
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.commands = []

    def fake_run(self, codes=(0, 0)):
        results = iter(codes)

        def run(command, **options):
            self.commands.append(command)
            code = next(results)
            if code == 0 and "venv" in command:
                (Path(command[-1]) / "bin").mkdir(parents=True)
            return subprocess.CompletedProcess(command, code, b"", None)
        return run

    def build(self, run, **more):
        return self.env["parser_python"](self.cache, python="/usr/bin/true", run=run,
                                         requirements=self.requirements, **more)

    def test_parser_python_builds_once_then_reuses_a_ready_environment_and_rebuilds_an_unfinished_one(self):
        interpreter = Path(self.build(self.fake_run()))
        self.assertEqual(interpreter.name, "python")
        folder = interpreter.parent.parent
        self.assertEqual((folder / "ready").read_text(), "ok\n")
        self.assertEqual(self.commands[0][1:4], ["-I", "-m", "venv"])
        self.assertEqual(self.commands[1][:5], [str(interpreter), "-I", "-m", "pip", "install"])
        self.assertIn("--require-hashes", self.commands[1])
        self.assertEqual(self.build(self.fake_run(())), str(interpreter))  # no command runs for a ready folder
        self.assertEqual(len(self.commands), 2)
        (folder / "ready").unlink()
        (folder / "stale").write_text("left by an interrupted install")
        self.assertEqual(self.build(self.fake_run()), str(interpreter))
        self.assertFalse((folder / "stale").exists())
        self.assertTrue((folder / "ready").is_file())
        self.requirements.write_text("commonmark==0.9.2 --hash=sha256:11\n")
        self.assertNotEqual(self.build(self.fake_run()), str(interpreter))  # a changed pin gets a new folder

    def test_parser_python_names_the_failed_step_and_leaves_no_ready_mark(self):
        with self.assertRaises(self.Failure) as raised:
            self.build(self.fake_run((3,)))
        self.assertIn("creating the environment", str(raised.exception))
        self.assertIn("exit 3", str(raised.exception))
        with self.assertRaises(self.Failure) as raised:
            self.build(self.fake_run((0, 1)))
        self.assertIn("installing the hash-pinned", str(raised.exception))
        self.assertEqual(list(self.cache.glob("*/*/ready")), [])
        with self.assertRaises(self.Failure) as raised:
            self.env["parser_python"](self.cache / "absent-parent/x", python="/usr/bin/true",
                                      run=self.fake_run(), requirements=self.root / "missing.txt")
        self.assertIn("can't prepare the parser environment", str(raised.exception))

    def test_parser_python_refuses_an_environment_folder_that_is_not_private(self):
        interpreter = Path(self.build(self.fake_run()))
        folder = interpreter.parent.parent
        folder.chmod(0o770)
        with self.assertRaises(self.Failure) as raised:
            self.build(self.fake_run(()))
        self.assertIn("writable by group or others", str(raised.exception))
        folder.chmod(0o700)

    def test_cache_root_requires_an_absolute_existing_tmpdir(self):
        self.assertEqual(self.env["cache_root"]({"TMPDIR": str(self.cache)}), str(self.cache))
        for environ in ({}, {"TMPDIR": "relative"}, {"TMPDIR": str(self.root / "absent")}):
            with self.subTest(environ), self.assertRaises(self.Failure):
                self.env["cache_root"](environ)

    def test_private_refuses_links_files_foreign_owners_and_writable_folders(self):
        private = self.env["private"]
        folder = self.root / "ok"
        folder.mkdir(mode=0o700)
        private(folder)
        link, plain = self.root / "link", self.root / "plain"
        link.symlink_to(folder)
        plain.write_text("")
        for path, message in ((link, "link or not a folder"), (plain, "link or not a folder")):
            with self.subTest(path), self.assertRaises(self.Failure) as raised:
                private(path)
            self.assertIn(message, str(raised.exception))
        with patch.object(os, "getuid", return_value=os.getuid() + 1), self.assertRaises(self.Failure) as raised:
            private(folder)
        self.assertIn("owned by another user", str(raised.exception))
        self.assertEqual(self.env["private_folder"](self.root / "made"), self.root / "made")
        self.assertEqual(oct((self.root / "made").stat().st_mode & 0o777), "0o700")

    def test_locked_refuses_a_linked_lock_and_an_unusable_one_without_writing_the_target(self):
        target = self.root / "target"
        target.write_text("keep")
        link = self.root / "lock"
        link.symlink_to(target)
        with self.assertRaises(self.Failure) as raised:
            self.env["locked"](link)
        self.assertIn("without following a link", str(raised.exception))
        self.assertEqual(target.read_text(), "keep")
        lock = self.env["locked"](self.root / "fresh.lock")
        lock.close()
        with patch.object(os, "getuid", return_value=os.getuid() + 1), self.assertRaises(self.Failure) as raised:
            self.env["locked"](self.root / "fresh.lock")
        self.assertIn("isn't an ordinary file this user owns", str(raised.exception))
