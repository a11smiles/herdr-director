import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@x.invalid"}


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_ENV)
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


class QueueSimTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.sim = runpy.run_path(str(SCRIPTS / "queue-sim.py"))
        self.scratch_parent = self.tmp / "scratch"
        self.scratch_parent.mkdir()
        self.repo = self.tmp / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        (self.repo / ".process").mkdir()
        self.write_project({"repository": {"slug": "o/r", "defaultBranch": "main"}})
        (self.repo / "a.txt").write_text("one\ntwo\nthree\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "remote", "add", "origin", str(self.repo))
        self.prs = []

    def write_project(self, value):
        (self.repo / ".process/project.json").write_text(json.dumps(value))

    def make_pr(self, number, text, name, created, base="main", mergeable="MERGEABLE", state="CLEAN"):
        git(self.repo, "checkout", "-q", "-B", "pr%d" % number, base)
        (self.repo / name).write_text(text)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "pr %d" % number)
        head = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "update-ref", "refs/pull/%d/head" % number, head)
        git(self.repo, "checkout", "-q", "main")
        self.prs.append({"number": number, "title": "t", "headRefName": "pr%d" % number, "headRefOid": head,
                         "createdAt": created, "mergeable": mergeable, "mergeStateStatus": state})
        return head

    def gh(self, payload=None, code=0, stderr=""):
        fake = self.tmp / "bin" / "gh"
        fake.parent.mkdir(exist_ok=True)
        data = self.tmp / "gh.json"
        data.write_text(json.dumps(self.prs if payload is None else payload))
        fake.write_text("#!/bin/sh\ncat '%s'\necho '%s' >&2\nexit %d\n" % (data, stderr, code))
        fake.chmod(0o755)
        return self.tmp / "bin"

    def run_main(self, argv=(), payload=None, gh_code=0, gh_stderr="", tmpdir=None, raw=None):
        bin_dir = self.gh(payload, gh_code, gh_stderr)
        if raw is not None:
            (self.tmp / "gh.json").write_text(raw)
        env = {"PATH": "%s%s%s" % (bin_dir, os.pathsep, os.environ["PATH"]),
               "TMPDIR": str(tmpdir or self.scratch_parent)}
        out, err = io.StringIO(), io.StringIO()
        old = os.getcwd()
        os.chdir(self.repo)
        try:
            with patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = self.sim["main"](list(argv))
        finally:
            os.chdir(old)
        return code, out.getvalue(), err.getvalue()

    def test_replay_reports_clean_conflict_inherited_and_github_dirty_flags(self):
        self.make_pr(1, "one\nTWO-A\nthree\n", "a.txt", "2026-01-01T00:00:00Z")
        self.make_pr(2, "one\nTWO-B\nthree\n", "a.txt", "2026-01-02T00:00:00Z")
        # PR 3 builds on PR 2, so it only inherits PR 2's conflict
        git(self.repo, "checkout", "-q", "-B", "pr3", "pr2")
        (self.repo / "b.txt").write_text("b\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "pr 3")
        head3 = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "update-ref", "refs/pull/3/head", head3)
        git(self.repo, "checkout", "-q", "main")
        self.prs.append({"number": 3, "headRefName": "pr3", "createdAt": "2026-01-03T00:00:00Z",
                         "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"})
        self.make_pr(4, "d\n", "d.txt", "2026-01-04T00:00:00Z", mergeable="CONFLICTING", state="DIRTY")
        self.prs.reverse()
        code, out, err = self.run_main()
        self.assertEqual(code, 1, err)
        lines = out.splitlines()
        self.assertIn("4 open PRs onto main", lines[0])
        self.assertIn("#1 ", lines[1])
        self.assertIn("replay=clean onto-main=clean github=MERGEABLE/CLEAN", lines[1])
        self.assertIn("replay=conflict onto-main=clean", lines[2])
        self.assertEqual(lines[3], "  conflict files: a.txt")
        self.assertIn("replay=conflict onto-main=clean", lines[4])
        self.assertIn("inherited=#2", lines[4])
        self.assertIn("replay=clean onto-main=clean github=CONFLICTING/DIRTY", lines[-3])
        self.assertIn("flag: GitHub DIRTY, git clean: merge current main into pr4", lines[-2])
        self.assertEqual(lines[-1], "4 PRs: 2 clean, 1 conflict, 1 inherited, 1 GitHub DIRTY with git clean")
        self.assertEqual(list(self.scratch_parent.iterdir()), [])

    def test_all_clean_queue_exits_zero_and_default_branch_comes_from_origin(self):
        self.write_project({})
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "no repository key")
        git(self.repo, "remote", "set-url", "origin", "./.")
        git(self.repo, "symbolic-ref", "HEAD", "refs/heads/main")
        self.make_pr(7, "x\n", "x.txt", "2026-02-01T00:00:00Z")
        code, out, err = self.run_main()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("onto main at", out)
        self.assertTrue(out.endswith("1 PRs: 1 clean, 0 conflict, 0 inherited, 0 GitHub DIRTY with git clean\n"))

    def test_bad_input_exits_two_with_one_line(self):
        cases = [
            ("arguments", dict(argv=["x"]), "usage: queue-sim"),
            ("gh failure", dict(gh_code=3, gh_stderr="boom"), "gh pr list failed: boom"),
            ("gh not json", dict(raw="nope"), "not JSON"),
            ("gh not list", dict(payload={"a": 1}), "not a JSON list"),
            ("gh bad pr", dict(payload=[{"number": True, "createdAt": "x"}]), "without an integer number"),
            ("tmpdir", dict(tmpdir=self.tmp / "missing"), "TMPDIR is not an existing folder"),
        ]
        for name, kwargs, text in cases:
            with self.subTest(name):
                code, out, err = self.run_main(**kwargs)
                self.assertEqual(code, 2)
                self.assertIn(text, err)
        for name, writer, text in (
                ("not object", lambda p: p.write_text("[]"), "is not a JSON object"),
                ("bad json", lambda p: p.write_text("{"), "cannot read .process/project.json"),
                ("repository type", lambda p: p.write_text('{"repository": 3}'), "repository is not an object"),
                ("slug type", lambda p: p.write_text('{"repository": {"slug": ""}}'), "repository.slug"),
                ("missing", lambda p: p.unlink(), "no .process/project.json")):
            with self.subTest(name):
                writer(self.repo / ".process/project.json")
                code, out, err = self.run_main()
                self.assertEqual(code, 2)
                self.assertIn(text, err)

    def test_signal_during_replay_removes_scratch_and_reports_exit_code(self):
        self.make_pr(1, "x\n", "x.txt", "2026-02-01T00:00:00Z")
        saved = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in saved.items()])
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signum.name):
                original = self.sim["replay"]
                self.sim["simulate"].__globals__["replay"] = lambda *a: self.sim["interrupt"](signum, None)
                try:
                    code, out, err = self.run_main()
                finally:
                    self.sim["simulate"].__globals__["replay"] = original
                self.assertEqual(code, 128 + signum)
                self.assertEqual(err, "queue-sim: interrupted by %s\n" % signum.name)
                self.assertEqual(list(self.scratch_parent.iterdir()), [])

    def test_scratch_env_drops_git_local_variables_and_run_failures_name_the_command(self):
        with patch.dict(os.environ, {"GIT_DIR": "/nowhere", "KEEP_ME": "1"}):
            self.sim["_SCRATCH_ENV"].clear()
            env = self.sim["scratch_env"]()
            self.sim["_SCRATCH_ENV"].clear()
        self.assertNotIn("GIT_DIR", env)
        self.assertEqual(env["KEEP_ME"], "1")
        with self.assertRaises(self.sim["Failure"]) as caught:
            self.sim["git"](str(self.repo), "rev-parse", "--verify", "nothing-here")
        self.assertIn("git -C", str(caught.exception))
        with patch.dict(self.sim["local_env_names"].__globals__,
                        {"subprocess": type("S", (), {"run": staticmethod(
                            lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "")),
                            "PIPE": -1})}):
            with self.assertRaises(self.sim["Failure"]):
                self.sim["local_env_names"]()
