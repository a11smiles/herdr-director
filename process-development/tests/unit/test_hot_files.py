import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
IDENTITY = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


class HotFilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.module = runpy.run_path(str(SCRIPTS / "hot-files.py"))
        self.main = self.module["main"]
        self.addCleanup(os.chdir, os.getcwd())
        patcher = patch.dict(os.environ, IDENTITY)
        patcher.start()
        self.addCleanup(patcher.stop)
        for number in self.module["SIGNALS"]:
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, signal.pthread_sigmask(signal.SIG_BLOCK, []))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / ".process").mkdir()
        self.project({"hotFiles": ["shared.txt", "docs/guide.md"]})
        (self.repo / "shared.txt").write_text("x")
        self.git("add", ".")
        self.git("commit", "-qm", "start")
        os.chdir(self.repo)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout

    def project(self, value):
        (self.repo / ".process/project.json").write_text(value if isinstance(value, str) else json.dumps(value))

    def call(self, *argv):
        out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.main(list(argv))
        return code, out.buffer.getvalue().decode(), err.getvalue()

    def claim(self, task, session="s", path="shared.txt"):
        return self.call("claim", path, "--task", str(task), "--session", session)

    def store(self):
        return self.repo / ".git/hot-files.json"

    def test_main_claims_lists_reclaims_and_releases_for_the_holding_task_only(self):
        self.git("checkout", "-qb", "task-1")
        self.assertEqual(self.claim(1, "alpha"), (0, "claimed shared.txt for task #1 (branch task-1, session alpha)\n", ""))
        self.assertEqual(self.claim(1, "beta")[1], "claimed shared.txt for task #1 (branch task-1, session beta)\n")
        self.assertEqual(self.claim(1, "g", "docs/guide.md")[0], 0)
        self.assertEqual(self.call("list"), (0, "docs/guide.md\ttask #1\tbranch task-1\tsession g\n"
                                                "shared.txt\ttask #1\tbranch task-1\tsession beta\n", ""))
        self.git("checkout", "-qb", "task-2")
        code, out, err = self.claim(2)
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "hot-files: refused: shared.txt is held by task #1 (branch task-1, session beta)\n")
        self.assertEqual(self.call("release", "shared.txt", "--task", "2")[0], 1)
        self.assertEqual(self.call("release", "shared.txt", "--task", "1"), (0, "released shared.txt (task #1)\n", ""))
        self.assertEqual(self.call("release", "shared.txt", "--task", "1"), (0, "shared.txt was not claimed\n", ""))
        self.assertEqual([c["file"] for c in json.loads(self.store().read_text())["claims"]], ["docs/guide.md"])
        self.assertEqual(self.call("list")[1].count("\n"), 1)

    def test_main_refuses_bad_arguments_and_unusable_projects_or_claim_files_with_exit_two(self):
        usage = self.module["USAGE"]
        for argv in ([], ["claim"], ["list", "x"], ["claim", "f", "--task", "1"], ["claim", "f", "--session", "s", "--task", "1"],
                     ["claim", "f", "--task", "0", "--session", "s"], ["claim", "f", "--task", "1234567890", "--session", "s"],
                     ["claim", "f", "--task", "1", "--session", "a b"], ["release", "f", "--task", "x"],
                     ["release", "f", "--task", "1", "--session", "s"], ["other", "f"]):
            with self.subTest(argv):
                self.assertEqual(self.call(*argv), (2, "", "hot-files: %s\n" % usage))
        self.assertEqual(self.claim(1, path="other.txt")[2], "hot-files: other.txt is not in project.json's hotFiles\n")
        self.git("checkout", "-qb", "task-1")
        for text, message in (("{", "can't read"), ("[]", "it isn't a JSON object"),
                              ('{"hotFiles": [1]}', "hotFiles isn't a list of paths"), ('{"hotFiles": "x"}', "hotFiles isn't")):
            self.project(text)
            code, _, err = self.call("list")
            self.assertEqual(code, 2)
            self.assertIn(message, err)
        self.project({})
        self.assertEqual(self.call("list"), (0, "", ""))
        self.assertEqual(self.claim(1), (0, "", ""))
        self.assertFalse(self.store().exists())
        self.project({"hotFiles": ["shared.txt"]})
        for text, message in (("{", "can't read"), ("[]", "can't read"), ('{"claims": 3}', "its claims aren't a list"),
                              ('{"claims": [{"file": "a", "task": true, "branch": "b", "session": "s"}]}',
                               "a claim isn't a file, task, branch and session")):
            self.store().write_text(text)
            with self.subTest(text):
                code, _, err = self.call("list")
                self.assertEqual(code, 2)
                self.assertIn(message, err)
        self.store().unlink()
        self.store().mkdir()
        self.assertIn("can't read", self.call("list")[2])
        os.chdir(self.root)
        self.assertIn("not in a git worktree", self.call("list")[2])

    def test_main_ends_a_signalled_or_closed_command_with_its_documented_code_and_line(self):
        for number in self.module["SIGNALS"]:
            def stopped(argv, number=number):
                self.module["accepted"].clear()
                self.module["interrupt"](number, None)
            with self.subTest(number), patch.dict(self.main.__globals__, run=stopped):
                self.assertEqual(self.call("list"), (128 + number, "", "hot-files: interrupted by %s\n" % signal.Signals(number).name))
        self.module["accepted"].clear()
        self.module["accepted"].append(signal.SIGHUP)
        self.assertIsNone(self.module["interrupt"](signal.SIGTERM, None))  # a later signal never cuts the clean-up short
        self.module["accepted"].clear()

        reader, writer = os.pipe()
        os.close(reader)  # the reader has gone, as in `hot-files list | head -1`
        closed = io.TextIOWrapper(io.FileIO(writer, "w"), write_through=True)
        self.addCleanup(closed.close)
        with patch.dict(self.main.__globals__, run=lambda argv: ["line"]), patch("sys.stdout", closed):
            self.assertEqual(self.main(["list"]), 0)

    def test_run_takes_over_a_claim_whose_branch_is_gone_or_merged_but_not_a_live_one(self):
        run = self.module["run"]
        self.git("checkout", "-qb", "task-1")
        run(["claim", "shared.txt", "--task", "1", "--session", "a"])
        self.git("checkout", "-qb", "task-2")
        self.git("branch", "-D", "task-1")
        self.assertEqual(run(["claim", "shared.txt", "--task", "2", "--session", "b"]), [
            "took over the stale claim of task #1 (branch task-1 is gone)",
            "claimed shared.txt for task #2 (branch task-2, session b)"])
        self.git("checkout", "-q", "main")
        self.git("branch", "-D", "task-2")
        (self.repo / "work.txt").write_text("w")
        self.git("checkout", "-qb", "task-3")
        self.git("add", "work.txt")
        self.git("commit", "-qm", "work")
        run(["claim", "shared.txt", "--task", "3", "--session", "c"])
        self.git("checkout", "-q", "main")
        self.git("merge", "--no-ff", "-qm", "merge", "task-3")
        remote = self.root / "origin.git"
        self.git("init", "-q", "--bare", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", "main")
        self.git("fetch", "-q", "origin")
        self.git("remote", "set-head", "origin", "main")
        self.git("checkout", "-qb", "task-4")
        self.assertEqual(run(["claim", "shared.txt", "--task", "4", "--session", "d"])[0],
                         "took over the stale claim of task #3 (branch task-3 is merged into origin/main)")
        self.git("checkout", "-qb", "task-5", "main")  # a new branch with no commits of its own: not started, not merged
        with self.assertRaises(self.module["Refused"]) as raised:
            run(["claim", "shared.txt", "--task", "5", "--session", "e"])
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("held by task #4", str(raised.exception))

    def test_run_refuses_a_claim_from_a_detached_head_a_control_branch_or_an_unusable_lock(self):
        run = self.module["run"]
        self.git("checkout", "-q", "--detach")
        with self.assertRaises(self.module["Refused"]) as raised:
            run(["claim", "shared.txt", "--task", "1", "--session", "s"])
        self.assertIn("HEAD is detached", str(raised.exception))
        self.git("checkout", "-q", "main")
        real = self.module["run_git"]

        def odd_branch(*args):
            done = real(*args)
            return done if args[0] != "symbolic-ref" else subprocess.CompletedProcess(args, 0, "refs/heads/a\x01b\n", "")
        with patch.dict(run.__globals__, run_git=odd_branch), self.assertRaises(self.module["Refused"]) as raised:
            run(["claim", "shared.txt", "--task", "1", "--session", "s"])
        self.assertIn("control character", str(raised.exception))
        (self.repo / ".git/hot-files.lock").unlink()
        (self.repo / ".git/hot-files.lock").symlink_to(self.root / "elsewhere")
        with self.assertRaises(self.module["Refused"]) as raised:
            run(["list"])
        self.assertIn("can't lock", str(raised.exception))
        self.assertFalse((self.root / "elsewhere").exists())

    def test_save_replaces_the_claim_file_whole_and_leaves_no_temporary_file(self):
        save = self.module["save"]
        target = self.root / "claims.json"
        save(str(target), [{"file": "a"}])
        save(str(target), [{"file": "b"}])
        self.assertEqual(json.loads(target.read_text()), {"claims": [{"file": "b"}]})
        self.assertEqual([p.name for p in self.root.glob("hot-files.json.*")], [])
        with patch("os.replace", side_effect=OSError("read-only")), self.assertRaises(OSError):
            save(str(target), [])
        self.assertEqual([p.name for p in self.root.glob("hot-files.json.*")], [])
        self.assertEqual(json.loads(target.read_text()), {"claims": [{"file": "b"}]})
        self.assertNotIn(signal.SIGINT, signal.pthread_sigmask(signal.SIG_BLOCK, []))
