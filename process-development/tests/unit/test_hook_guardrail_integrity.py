"""The guardrail-integrity hook core: it stops the session when a guardrail file differs from HEAD, run in-process."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

CORE = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/guardrail-integrity.py"
IDENTITY = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
FILES = {".claude/hooks/stub.sh": "stub\n", ".claude/settings.json": "{}\n", ".claude/settings.local.json": "{}\n",
         ".process/adapters/claude/hooks/core.py": "core\n", ".githooks/pre-commit": "hook\n", "src/app.py": "app\n"}


def git(folder, *args, stdin=None):
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, input=stdin,
                          env={**os.environ, **IDENTITY})
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout.strip()


def run_integrity(project, event="PreToolUse", env=None, raw=None, popen=None):
    """Run the core in-process: (exit code, parsed stdout or None)."""
    stdin = raw if raw is not None else json.dumps({"hook_event_name": event} if event else {})
    environment = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR" and not k.startswith("GUARDRAIL_")}
    if project is not None:
        environment["CLAUDE_PROJECT_DIR"] = str(project)
    environment.update(env or {})
    out, code = io.StringIO(), 0
    with patch.object(sys, "stdin", io.StringIO(stdin)), patch.object(sys, "dont_write_bytecode", True), \
            patch.dict(os.environ, environment, clear=True), contextlib.redirect_stdout(out), \
            contextlib.ExitStack() as stack:
        if popen is not None:
            stack.enter_context(patch.object(subprocess, "Popen", popen))
        try:
            runpy.run_path(str(CORE), run_name="__main__")
        except SystemExit as stop:
            code = stop.code
    text = out.getvalue()
    return code, (json.loads(text) if text else None)


class Sleeper(subprocess.Popen):
    """A git stand-in: a long sleep in its own session, whose communicate fails as the class says."""
    failure = None

    def __init__(self, command, **options):
        super().__init__(["sleep", "30"], **options)

    def communicate(self, input=None, timeout=None):
        if self.failure is not None:
            raise self.failure
        return super().communicate(input, timeout)


class IntegrityCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name).resolve() / "repo"
        self.make(self.repo)

    def make(self, repo, *options):
        subprocess.run(["git", "init", "-q", *options, str(repo)], check=True, env={**os.environ, **IDENTITY})
        for name, text in FILES.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "base")
        git(repo, "config", "core.hooksPath", ".githooks")

    def stop_reason(self, output):
        self.assertFalse(output["continue"])
        return output["stopReason"]


class IntegrityTests(IntegrityCase):
    def test_a_clean_project_passes_and_each_kind_of_difference_stops_the_session(self):
        self.assertEqual(run_integrity(self.repo), (0, None))
        (self.repo / "src/app.py").write_text("changed\n")
        (self.repo / ".claude/settings.local.json").write_text('{"rewritten": true}\n')
        self.assertEqual(run_integrity(self.repo), (0, None))  # user-owned and unguarded files never count

        def difference(label, mutate, expected, undo):
            mutate()
            code, output = run_integrity(self.repo)
            self.assertEqual(code, 0, label)
            self.assertIn(expected, self.stop_reason(output), label)
            self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny", label)
            self.assertIn("restore it from HEAD", output["systemMessage"])
            undo()
            self.assertEqual(run_integrity(self.repo), (0, None), label)

        stub, core, setting = (self.repo / ".claude/hooks/stub.sh", self.repo / ".process/adapters/claude/hooks/core.py",
                               self.repo / ".claude/settings.json")
        difference("content", lambda: stub.write_text("evil\n"), "1 guardrail file differs from HEAD: .claude/hooks/stub.sh (modified)",
                   lambda: stub.write_text("stub\n"))
        difference("mode", lambda: stub.chmod(0o755), ".claude/hooks/stub.sh (modified)", lambda: stub.chmod(0o644))
        difference("deleted", lambda: core.unlink(), ".process/adapters/claude/hooks/core.py (deleted)",
                   lambda: core.write_text("core\n"))
        difference("new", lambda: (self.repo / ".githooks/post-commit").write_text("x"), ".githooks/post-commit (new)",
                   lambda: (self.repo / ".githooks/post-commit").unlink())
        difference("a new settings file", lambda: (self.repo / ".claude/settings.team.json").write_text("{}"),
                   ".claude/settings.team.json (new)", lambda: (self.repo / ".claude/settings.team.json").unlink())
        (self.repo / ".claude/hooks/sub").mkdir()
        difference("nested", lambda: (self.repo / ".claude/hooks/sub/deep.sh").write_text("x"), ".claude/hooks/sub/deep.sh (new)",
                   lambda: (self.repo / ".claude/hooks/sub/deep.sh").unlink())
        difference("a symlink in a guardrail folder", lambda: os.symlink("stub.sh", self.repo / ".claude/hooks/link.sh"),
                   ".claude/hooks/link.sh (new)", lambda: (self.repo / ".claude/hooks/link.sh").unlink())

        def stage():
            stub.write_text("staged\n")
            git(self.repo, "add", ".claude/hooks/stub.sh")
            stub.write_text("stub\n")

        difference("staged only", stage, ".claude/hooks/stub.sh (staged)", lambda: git(self.repo, "reset", "-q", "--", ".claude/hooks/stub.sh"))

        def conflict():
            blob = git(self.repo, "hash-object", "-w", "--stdin", stdin="other\n")
            git(self.repo, "update-index", "--index-info", stdin="0 %s\t.claude/hooks/stub.sh\n100644 %s 2\t.claude/hooks/stub.sh\n"
                % ("0" * 40, blob))

        difference("an unmerged index entry", conflict, ".claude/hooks/stub.sh (staged)", lambda: git(self.repo, "reset", "-q"))

    def test_symlinked_folders_oversize_files_and_long_lists_are_reported(self):
        hooks = self.repo / ".claude/hooks"
        for index in range(12):
            (hooks / ("n%d.sh" % index)).write_text("x")
        reason = self.stop_reason(run_integrity(self.repo, "PostToolUse")[1])
        self.assertIn("12 guardrail files differ from HEAD", reason)
        self.assertIn("and 2 more", reason)
        for index in range(12):
            (hooks / ("n%d.sh" % index)).unlink()
        with open(hooks / "big.bin", "wb") as big:
            big.truncate(10 * 1024 * 1024 + 1)
        self.assertIn(".claude/hooks/big.bin (over size cap)", self.stop_reason(run_integrity(self.repo)[1]))
        (hooks / "big.bin").unlink()
        for victim in (self.repo / ".githooks", self.repo / ".claude"):
            moved = victim.with_name(victim.name + "-real")
            victim.rename(moved)
            os.symlink(moved, victim)
            code, output = run_integrity(self.repo, "SessionStart")
            self.assertIn("%s (symlinked folder)" % victim.name, self.stop_reason(output))
            self.assertNotIn("hookSpecificOutput", output)
            victim.unlink()
            moved.rename(victim)
        adapter = self.repo / ".process/adapters"
        adapter.rename(adapter.with_name("real-adapters"))
        os.symlink(adapter.with_name("real-adapters"), adapter)
        self.assertIn(".process/adapters (symlinked folder)", self.stop_reason(run_integrity(self.repo)[1]))

    def test_core_hooks_path_is_enforced_once_the_githooks_folder_is_committed(self):
        git(self.repo, "config", "--unset", "core.hooksPath")
        reason = self.stop_reason(run_integrity(self.repo)[1])
        self.assertIn("core.hooksPath is unset; it must be .githooks (git config core.hooksPath .githooks)", reason)
        git(self.repo, "config", "core.hooksPath", "elsewhere")
        self.assertIn("core.hooksPath is 'elsewhere'", self.stop_reason(run_integrity(self.repo)[1]))
        (self.repo / ".githooks/pre-commit").write_text("evil\n")
        both = self.stop_reason(run_integrity(self.repo)[1])
        self.assertIn("1 guardrail file differs from HEAD", both)
        self.assertIn("; core.hooksPath is 'elsewhere'", both)
        # before .githooks/ is in HEAD, only a SessionStart notes the setting and tool calls get nothing
        bare = Path(self.temp.name) / "bare"
        bare.mkdir()
        subprocess.run(["git", "init", "-q", str(bare)], check=True)
        (bare / ".claude").mkdir()
        (bare / ".claude/settings.json").write_text("{}")
        git(bare, "add", "-A")
        git(bare, "commit", "-qm", "base")
        self.assertEqual(run_integrity(bare, "PreToolUse"), (0, None))
        code, output = run_integrity(bare, "SessionStart")
        self.assertEqual(code, 0)
        self.assertNotIn("continue", output)
        self.assertIn("core.hooksPath is unset", output["systemMessage"])
        self.assertIn("isn't in HEAD yet", output["hookSpecificOutput"]["additionalContext"])
        git(bare, "config", "core.hooksPath", ".githooks")
        self.assertEqual(run_integrity(bare, "SessionStart"), (0, None))

    def test_sha256_repositories_are_compared_with_their_own_object_names(self):
        sha256 = Path(self.temp.name) / "sha256"
        try:
            self.make(sha256, "--object-format=sha256")
        except AssertionError:
            self.skipTest("this git has no sha256 object format")
        self.assertEqual(run_integrity(sha256), (0, None))
        (sha256 / ".githooks/pre-commit").write_text("evil\n")
        self.assertIn(".githooks/pre-commit (modified)", self.stop_reason(run_integrity(sha256)[1]))


class IntegrityFailureTests(IntegrityCase):
    def test_a_check_that_cannot_run_stops_the_session_and_denies_the_tool_call(self):
        denied = lambda output: output["hookSpecificOutput"]["permissionDecision"] == "deny"
        code, output = run_integrity(None)
        self.assertEqual(code, 0)
        self.assertIn("the check couldn't run (Failure: CLAUDE_PROJECT_DIR isn't set)", self.stop_reason(output))
        self.assertTrue(denied(output))
        code, output = run_integrity(None, "SessionStart")
        self.assertNotIn("hookSpecificOutput", output)
        plain = Path(self.temp.name) / "plain"
        plain.mkdir()
        self.assertIn("git ls-tree failed in", self.stop_reason(run_integrity(plain)[1]))
        for fault in ("MemoryError", "RecursionError", "KeyError", "KeyboardInterrupt"):
            with self.subTest(fault):
                reason = self.stop_reason(run_integrity(self.repo, env={"GUARDRAIL_INTEGRITY_FAULT": fault})[1])
                self.assertIn("simulated by GUARDRAIL_INTEGRITY_FAULT", reason)
        self.assertEqual(run_integrity(self.repo, env={"GUARDRAIL_INTEGRITY_FAULT": "Unlisted"}), (0, None))
        for raw in ("not json", "[]", "", "null"):
            with self.subTest(raw):
                self.assertEqual(run_integrity(self.repo, raw=raw), (0, None))
        code, output = run_integrity(self.repo, raw="not json")
        self.assertIsNone(output)
        self.assertEqual(run_integrity(self.repo, event="PreToolUse", env={"GUARDRAIL_INTEGRITY_DEADLINE_SECONDS": "bad"}), (0, None))

    def test_a_check_past_its_deadline_or_with_a_broken_git_stops_the_session(self):
        zero = run_integrity(self.repo, env={"GUARDRAIL_INTEGRITY_DEADLINE_SECONDS": "0"})[1]
        self.assertIn("integrity check couldn't finish in time (0 s)", self.stop_reason(zero))
        slow = run_integrity(self.repo, env={"GUARDRAIL_INTEGRITY_DEADLINE_SECONDS": "0.3"}, popen=Sleeper)[1]
        self.assertIn("couldn't finish in time (0.3 s)", self.stop_reason(slow))
        Sleeper.failure = KeyboardInterrupt()
        self.addCleanup(setattr, Sleeper, "failure", None)
        self.assertIn("the check couldn't run (KeyboardInterrupt", self.stop_reason(run_integrity(self.repo, popen=Sleeper)[1]))

        def missing(command, **options):
            raise FileNotFoundError(2, "No such file", "git")

        self.assertIn("can't run git:", self.stop_reason(run_integrity(self.repo, popen=missing)[1]))
        (self.repo / ".claude/hooks/stub.sh").chmod(0)
        self.assertIn("the check couldn't run (PermissionError", self.stop_reason(run_integrity(self.repo)[1]))
        (self.repo / ".claude/hooks/stub.sh").chmod(0o644)
        git(self.repo, "config", "core.hooksPath", "")
        self.assertIn("core.hooksPath is ''", self.stop_reason(run_integrity(self.repo)[1]))


if __name__ == "__main__":
    unittest.main()
