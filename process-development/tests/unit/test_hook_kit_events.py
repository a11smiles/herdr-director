"""lib/kit.py, the shared core of the commit-check, done-guard and hot-files hooks: event checks, working-folder
resolution, script results and claim parsing, run in-process against fake kit scripts and a real repository."""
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

KIT = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/lib/kit.py"
IDENTITY = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
CLAIM = "app.txt\ttask #5\tbranch issue-5-x\tsession s1"


def git(folder, *args):
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, env={**os.environ, **IDENTITY})
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout.strip()


class KitCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", "-b", "issue-5-x", str(self.repo)], check=True, env={**os.environ, **IDENTITY})
        (self.repo / "app.txt").write_text("x\n")
        (self.repo / "sub").mkdir()
        (self.repo / "sub/other.txt").write_text("y\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "base")
        self.scripts = self.repo / ".process/scripts"
        self.scripts.mkdir(parents=True)
        (self.repo / ".process/project.json").write_text(json.dumps({"commitCheck": {"branch": "issue-([0-9]+)-.*"}}))
        self.fake = self.root / "fake-kit"  # a kit root with no policy/executables.json, so scripts come from the project
        (self.fake / "adapters/claude/hooks/lib").mkdir(parents=True)
        self.log = self.root / "calls.log"

    def script(self, name, body):
        path = self.scripts / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def run_hook(self, name, event, env=None, popen=None, project=True):
        """Run kit.main(name) on the event: (exit code, stdout, stderr)."""
        loaded = runpy.run_path(str(KIT))
        loaded["main"].__globals__["DIRECTORY"] = str(self.fake / "adapters/claude/hooks/lib")
        raw = event if isinstance(event, bytes) else json.dumps(event).encode()
        out, err = io.StringIO(), io.StringIO()
        environment = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        if project:
            environment["CLAUDE_PROJECT_DIR"] = str(self.repo)
        environment.update(env or {})
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")), \
                patch.object(sys, "dont_write_bytecode", True), patch.dict(os.environ, environment, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), contextlib.ExitStack() as stack:
            if popen is not None:
                stack.enter_context(patch.object(subprocess, "Popen", popen))
            code = loaded["main"](name)
        return code, out.getvalue(), err.getvalue()

    def bash(self, command, cwd=None):
        return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd or self.repo)}


class CommitCheckTests(KitCase):
    def checker(self, code, text=""):
        self.script("commit-check", 'echo "$PWD $#" >> %s\nprintf %%s "%s"\nexit %d\n' % (self.log, text, code))

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_each_push_runs_the_script_in_its_own_folder_and_other_commands_do_not(self):
        self.checker(0)
        quiet = ("git status", "echo git push", "git commit -m push", "ls && git log", "")
        for command in quiet:
            with self.subTest(command):
                self.assertEqual(self.run_hook("commit-check", self.bash(command) if command else self.bash("true")), (0, "", ""))
        self.assertEqual(self.calls(), [])
        sub = str(self.repo / "sub")
        pushes = {
            "git push": [str(self.repo)], "cd sub && git push origin x": [sub], "git -C sub push": [sub], "git -Csub push": [sub],
            "git -c x=y push": [str(self.repo)], "git -cx=y push": [str(self.repo)], "git -C sub -C .. push": [str(self.repo)],
            "env -C sub git push": [sub], "sudo --chdir=sub git push": [sub], "env -D sub git push": [sub],
            "git push; cd sub; git push": [str(self.repo), sub],
            "git -C '' push": [str(self.repo)],
        }
        for command, folders in pushes.items():
            with self.subTest(command):
                self.log.unlink(missing_ok=True)
                self.assertEqual(self.run_hook("commit-check", self.bash(command)), (0, "", ""))
                self.assertEqual([line.rsplit(" ", 1)[0] for line in self.calls()], folders)
        self.assertTrue(all(line.endswith(" 0") for line in self.calls()))

    def test_script_results_and_malformed_requests_block_the_push(self):
        refusals = (("1", "commit-check: dirty tree\n", "commit-check: dirty tree\n"), ("2", "", "commit-check refused\n"),
                    ("1", "bad", "bad"))
        for code, text, expected in refusals:
            with self.subTest(code=code, text=text):
                self.checker(int(code), text)
                self.assertEqual(self.run_hook("commit-check", self.bash("git push")), (2, "", expected))
        self.checker(3)
        self.assertEqual(self.run_hook("commit-check", self.bash("git push"))[1:], ("", "commit-check hook: undefined script exit 3; blocking\n"))
        unusable = {
            "git --git-dir=x push": "unsupported git repository option: --git-dir=x",
            "git --no-pager push": "unsupported git repository option: --no-pager", "git -C nodir push": "not a directory:",
            "cd nodir && git push": "not a directory:", "git push 'open": "unterminated single quote",
            "env -C nodir git push": "not a directory:",
        }
        for command, detail in unusable.items():
            with self.subTest(command):
                code, out, err = self.run_hook("commit-check", self.bash(command))
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("commit-check hook: ") and err.endswith("; blocking\n"), err)
                self.assertIn(detail, err)
        (self.scripts / "commit-check").chmod(0o644)
        self.assertIn("missing or nonexecutable script", self.run_hook("commit-check", self.bash("git push"))[2])
        (self.scripts / "commit-check").unlink()
        self.assertIn("missing or nonexecutable script", self.run_hook("commit-check", self.bash("git push"))[2])
        self.checker(0)
        malformed = (b"nope", b"[]", {"tool_name": "Bash"}, {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": []},
                     {**self.bash("git push"), "hook_event_name": "SessionStart"}, {**self.bash("git push"), "cwd": "relative"},
                     {**self.bash("git push"), "cwd": str(self.root / "gone")}, {**self.bash("git push"), "cwd": ""},
                     {**self.bash("git push"), "tool_input": {"command": ""}}, {**self.bash("git push"), "tool_input": {"command": "a\0b"}})
        for event in malformed:
            with self.subTest(event):
                code, out, err = self.run_hook("commit-check", event)
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("commit-check hook: ") and err.endswith("; blocking\n"), err)
        self.assertEqual(self.run_hook("commit-check", {**self.bash("git push"), "tool_name": "Write"}), (0, "", ""))

    def test_the_project_folder_comes_from_the_environment_or_the_events_git_root(self):
        self.checker(0)
        self.assertEqual(self.run_hook("commit-check", self.bash("git push", self.repo / "sub"), project=False), (0, "", ""))
        self.assertEqual(self.calls()[0], "%s 0" % (self.repo / "sub"))  # found through the git root, run in the event's folder
        self.assertEqual(self.run_hook("commit-check", self.bash("git push"), env={"CLAUDE_PROJECT_DIR": "repo"})[0], 2)
        outside = self.root / "plain"
        outside.mkdir()
        code, out, err = self.run_hook("commit-check", self.bash("git push", outside), project=False)
        self.assertEqual(code, 2)
        self.assertIn("git failed in", err)
        self.script("commit-check", "sleep 30\n")
        code, out, err = self.run_hook("commit-check", self.bash("git push"), env={"KIT_HOOK_DEADLINE_SECONDS": "0.3"})
        self.assertEqual(code, 2)
        self.assertIn("timed out", err)
        code, out, err = self.run_hook("commit-check", self.bash("git push"), env={"KIT_HOOK_DEADLINE_SECONDS": "0"})
        self.assertIn("commit-check hook: deadline; blocking", err)

        class Interrupting(subprocess.Popen):
            def communicate(self, input=None, timeout=None):
                signal.raise_signal(signal.SIGTERM)  # the handler kit installs turns the signal into an exception
                return super().communicate(input, timeout)

        before = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        self.checker(0)
        code, out, err = self.run_hook("commit-check", self.bash("git push"), popen=Interrupting)
        self.assertEqual(code, 2)
        self.assertIn("interrupted by SIGTERM", err)
        self.assertEqual({number: signal.getsignal(number) for number in before}, before)  # handlers are restored


class DoneGuardTests(KitCase):
    def session(self, **extra):
        return {"hook_event_name": "SessionStart", "cwd": str(self.repo), **extra}

    def test_done_guard_reports_script_output_as_context_and_never_blocks(self):
        for code, text, expected in ((0, "", ""), (0, "all done", "all done"), (1, "unfinished: #5", "unfinished: #5")):
            with self.subTest(code=code, text=text):
                self.script("done-guard", 'printf %%s "%s"\nexit %d\n' % (text, code))
                result = self.run_hook("done-guard", self.session())
                self.assertEqual((result[0], result[2]), (0, ""))
                self.assertEqual(json.loads(result[1])["systemMessage"] if expected else result[1], expected or "")
        self.script("done-guard", "echo oops >&2\nexit 2\n")
        code, out, err = self.run_hook("done-guard", self.session())
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {"systemMessage": "done-guard hook failed: script exit 2"})
        (self.scripts / "done-guard").unlink()
        self.assertIn("done-guard hook failed: missing or nonexecutable script", json.loads(self.run_hook("done-guard", self.session())[1])["systemMessage"])
        for event in (b"nope", {"hook_event_name": "PreToolUse", "cwd": str(self.repo)}, {"hook_event_name": "SessionStart"},
                      {"hook_event_name": "SessionStart", "cwd": "rel"}):
            with self.subTest(event):
                code, out, err = self.run_hook("done-guard", event)
                self.assertEqual((code, err), (0, ""))
                self.assertTrue(json.loads(out)["systemMessage"].startswith("done-guard hook failed: "))


class HotFilesTests(KitCase):
    def claims(self, *lines, code=0):
        (self.scripts / "claims.tsv").write_text("".join(line + "\n" for line in lines))
        self.script("hot-files", 'echo "$@" >> %s\ncat "$(dirname "$0")/claims.tsv"\nexit %d\n' % (self.log, code))

    def edit(self, path="app.txt", tool="Edit", cwd=None, **extra):
        return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"file_path": path}, "cwd": str(cwd or self.repo), **extra}

    def blocked(self, event, detail):
        code, out, err = self.run_hook("hot-files", event)
        self.assertEqual((code, out), (2, ""), err)
        self.assertTrue(err.startswith("hot-files hook: ") and err.endswith("; blocking\n"), err)
        self.assertIn(detail, err)

    def test_an_edit_is_blocked_only_by_another_tasks_claim(self):
        self.claims(CLAIM, "sub/other.txt\ttask #9\tbranch b\tsession s2")
        for tool in ("Edit", "Write", "MultiEdit"):
            with self.subTest(tool):
                self.assertEqual(self.run_hook("hot-files", self.edit(tool=tool)), (0, "", ""))  # the branch's own task holds it
        self.assertEqual(self.log.read_text().split(), ["list"] * 3)
        self.assertEqual(self.run_hook("hot-files", self.edit("sub/../app.txt"))[0], 0)
        self.assertEqual(self.run_hook("hot-files", self.edit("other.txt", cwd=self.repo / "sub")), (2, "", "hot-files hook: claimed by sub/other.txt task #9 branch b session s2; blocking\n"))
        self.assertEqual(self.run_hook("hot-files", self.edit(str(self.repo / "sub/other.txt")))[0], 2)
        self.assertEqual(self.run_hook("hot-files", self.edit("unclaimed.txt")), (0, "", ""))
        self.assertEqual(self.run_hook("hot-files", {**self.edit(), "tool_name": "Bash"}), (0, "", ""))
        self.claims()
        self.assertEqual(self.run_hook("hot-files", self.edit("sub/other.txt")), (0, "", ""))

    def test_malformed_claims_and_unreadable_identity_block_the_edit(self):
        self.claims(CLAIM, code=3)
        self.blocked(self.edit(), "script exit 3: ")
        bad = {
            "wrong field count": "app.txt\ttask #5\tbranch b", "empty field": "app.txt\ttask #5\tbranch b\t", "control character": "app.txt\ttask #5\tbranch b\tsession s\x01",
            "absolute path": "/app.txt\ttask #5\tbranch b\tsession s", "bad task": "app.txt\ttask 5\tbranch b\tsession s",
            "zero task": "app.txt\ttask #0\tbranch b\tsession s", "bad branch": "app.txt\ttask #5\tb\tsession s",
            "empty branch": "app.txt\ttask #5\tbranch \tsession s", "bad session": "app.txt\ttask #5\tbranch b\ts", "session with spaces": "app.txt\ttask #5\tbranch b\tsession a b",
            "outside the repository": "../x\ttask #5\tbranch b\tsession s",
        }
        for name, line in bad.items():
            with self.subTest(name):
                self.claims(line)
                self.blocked(self.edit(), "malformed claim output" if name != "outside the repository" else "path outside repository")
        self.claims(CLAIM, "./app.txt\ttask #6\tbranch b\tsession s")
        self.blocked(self.edit(), "ambiguous duplicate claim output")
        self.claims(CLAIM)
        for event, detail in ((self.edit(".."), "path outside repository"), (self.edit(str(self.root)), "path outside repository"),
                              (self.edit(""), "missing or malformed input"), ({**self.edit(), "tool_input": {}}, "missing or malformed input"),
                              ({**self.edit(), "tool_input": []}, "missing tool_input")):
            with self.subTest(event):
                self.blocked(event, detail)
        project = self.repo / ".process/project.json"
        claimed_elsewhere = "app.txt\ttask #9\tbranch b\tsession s"
        identities = {
            "no commitCheck": {}, "empty pattern": {"commitCheck": {"branch": ""}}, "not a mapping": {"commitCheck": []},
            "two groups": {"commitCheck": {"branch": "(issue)-([0-9]+)-.*"}}, "no match": {"commitCheck": {"branch": "task-([0-9]+)"}},
            "not a number": {"commitCheck": {"branch": "(issue)-5-x"}}, "not an object": [],
        }
        self.claims(claimed_elsewhere)
        for name, config in identities.items():
            with self.subTest(name):
                project.write_text(json.dumps(config))
                self.blocked(self.edit(), "task identity")
        project.write_text("not json")
        self.assertEqual(self.run_hook("hot-files", self.edit())[0], 2)
        project.unlink()
        self.blocked(self.edit(), "No such file or directory")
