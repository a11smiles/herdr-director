"""Tests for ../guardrail-integrity.sh, the PostToolUse and SessionStart hook that stops the session when a guardrail
file differs from HEAD or core.hooksPath isn't .githooks. Each test builds a small synthetic git repository in a
temporary directory and runs the hook with CLAUDE_PROJECT_DIR set to it, never the live repository. Each TestCase
class covers one function of guardrail-integrity.py (or the wrapper), named in its docstring.

Usage: python3 -I run_guardrail_integrity.py [path/to/guardrail-integrity.sh]   (default: ../guardrail-integrity.sh)
"""
import collections
import contextlib
import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import types
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
hook = os.path.join(here, "..", "guardrail-integrity.sh")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("run_message_times", os.path.join(here, "run_message_times.py"))
run_message_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_message_times)

FILES = {".claude/hooks/a.sh": ("echo a\n", 0o755), ".claude/hooks/a.py": ("print(1)\n", 0o644),
         ".claude/hooks/tests/cases.json": ("[]\n", 0o644), ".claude/settings.json": ("{}\n", 0o644),
         ".claude/agents/x.md": ("agent\n", 0o644), ".claude/settings.md": ("notes\n", 0o644),
         ".githooks/pre-commit": ("#!/bin/sh\nexit 0\n", 0o755), "README.md": ("readme\n", 0o644),
         ".process/adapters/claude/hooks/a.py": ("print(1)\n", 0o644),
         ".process/adapters/claude/hooks/tests/cases.json": ("[]\n", 0o644),
         ".process/adapters/claude/hooks-old/x.py": ("old\n", 0o644),
         ".claude/hooks-old/x.sh": ("old\n", 0o644),".githooksX/pre-commit": ("x\n", 0o644),
         ".claude/settings/inner.json": ("{}\n", 0o644),
         ".gitignore": ("*.log\n.claude/settings.local.json\n", 0o644)}
POST_TOOL_USE = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "true"}}
PRE_TOOL_USE = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "true"}}
SESSION_START = {"hook_event_name": "SessionStart", "source": "startup"}
Result = collections.namedtuple("Result", "code out err value")


class IntegrityCase(run_message_times.HookCase):
    hook = hook
    prefix = "guardrail-integrity-tests-"
    files = FILES

    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.tmp, "repo")
        self.env.update({"CLAUDE_PROJECT_DIR": self.repo, "GIT_CONFIG_NOSYSTEM": "1"})
        self.build()
        self.hold_clock_still()

    def hold_clock_still(self):
        """Make the temp PATH's python3 a venv interpreter (pyvenv.cfg beside its folder) whose .pth file freezes
        time.monotonic, which the hook's DEADLINE and remaining() read. The hook's deadline starts when it loads, so a
        machine too busy to schedule it for 5 s would otherwise stop the session in a test with the default deadline.
        subprocess is imported first so its own timeouts (git's) keep the real clock. The hook itself is untouched."""
        site = os.path.join(self.tmp, "lib", "python%d.%d" % sys.version_info[:2], "site-packages")
        os.makedirs(site)
        with open(os.path.join(self.tmp, "pyvenv.cfg"), "w") as f:
            f.write("home = %s\n" % os.path.dirname(os.path.realpath(sys.executable)))
        with open(os.path.join(site, "clock.pth"), "w") as f:
            f.write("import subprocess, time; time.monotonic = lambda: 0.0\n")

    def load_hook_module(self):
        """guardrail-integrity.py loaded in this process under a private name, with no __pycache__ written."""
        self.addCleanup(setattr, sys, "dont_write_bytecode", sys.dont_write_bytecode)
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(
            "guardrail_integrity_under_test", os.path.join(os.path.dirname(hook), "guardrail-integrity.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def real_clock(self):
        """Leave the hook's deadline clock running for this test, as in production."""
        os.unlink(os.path.join(self.tmp, "pyvenv.cfg"))

    def build(self):
        """A fresh fixture repository: the files committed, core.hooksPath set to .githooks."""
        if os.path.isdir(self.repo):
            shutil.rmtree(self.repo)
        os.mkdir(self.repo)
        self.git("init", "-q", "-b", "main")
        for path, (text, mode) in self.files.items():
            self.put(path, text, mode)
        os.symlink("a.sh", self.full(".claude/hooks/link.sh"))
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "fixture")
        self.git("config", "core.hooksPath", ".githooks")

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo] + list(args), check=True, capture_output=True, text=True,
                              env=self.env).stdout

    def put(self, path, text, mode=0o644):
        full = os.path.join(self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)
        os.chmod(full, mode)

    def full(self, path):
        return os.path.join(self.repo, path)

    def run_hook(self, payload=None, env=None):
        done = subprocess.run([self.hook], text=True, capture_output=True, input=json.dumps(payload or POST_TOOL_USE),
                              env=env or self.env, cwd=self.tmp, timeout=30)
        value = json.loads(done.stdout) if done.stdout.strip() else None
        return Result(done.returncode, done.stdout, done.stderr, value)

    def assertStopped(self, result, *fragments):
        self.assertEqual(0, result.code, result.err)
        self.assertIsNotNone(result.value, "the hook printed nothing")
        self.assertIs(False, result.value.get("continue"), result.out)
        self.assertIn("Settings stay the user's; agents install guardrail builds only from a QA-passed scratch "
                      "worktree, never the live paths.",
                      result.value.get("stopReason", ""))
        self.assertNotIn("H-6", result.value.get("stopReason", ""))
        self.assertIn("commit", result.value.get("systemMessage", ""))
        for fragment in fragments:
            self.assertIn(fragment, result.value["stopReason"])

    def assertDenied(self, result, *fragments):
        """Stopped, and on PreToolUse also denied: continue: false alone doesn't stop the tool call (S-4)."""
        self.assertStopped(result, *fragments)
        self.assertEqual({"hookEventName": "PreToolUse", "permissionDecision": "deny",
                          "permissionDecisionReason": result.value["stopReason"]},
                         result.value.get("hookSpecificOutput"))

    def assertQuiet(self, result):
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("", result.out)


CLOCK_PROBE = ("import subprocess, time\n"
               "a, b = time.monotonic(), subprocess._time()\n"
               "end = time.perf_counter() + 0.05\n"
               "while time.perf_counter() < end:\n"
               "    pass\n"
               "print(time.monotonic() - a, subprocess._time() - b)\n")


class ClockTests(IntegrityCase):
    """IntegrityCase: the python3 the wrapper finds holds the hook's deadline clock still, so machine load can't spend
    the 5 s deadline; git's timeouts (subprocess) keep running."""

    def elapsed(self):
        """(seconds time.monotonic advanced, seconds subprocess's clock advanced) in that python3 over 50 ms of work."""
        python3 = shutil.which("python3", path=self.env["PATH"])
        done = subprocess.run([python3, "-I", "-B", "-c", CLOCK_PROBE], text=True, capture_output=True, env=self.env,
                              cwd=self.tmp, timeout=30)
        self.assertEqual(0, done.returncode, done.stderr)
        hook_clock, git_clock = (float(value) for value in done.stdout.split())
        return hook_clock, git_clock

    def test_the_hooks_deadline_clock_stands_still_while_git_timeouts_run(self):
        hook_clock, git_clock = self.elapsed()
        self.assertEqual(0.0, hook_clock)
        self.assertGreater(git_clock, 0.0)

    def test_a_real_clock_lets_the_deadline_clock_run(self):
        self.real_clock()
        hook_clock, git_clock = self.elapsed()
        self.assertGreater(hook_clock, 0.0)
        self.assertGreater(git_clock, 0.0)


class DiskTests(IntegrityCase):
    """disk_entries: a guardrail file on disk that isn't HEAD's, whatever git status or the index flags say."""

    def test_a_worktree_difference_stops_the_session_naming_the_file(self):
        def symlink_copy():
            os.unlink(self.full(".claude/hooks/a.py"))
            self.put("elsewhere.py", "print(1)\n")
            os.symlink(self.full("elsewhere.py"), self.full(".claude/hooks/a.py"))

        def hidden(flag):
            self.git("update-index", flag, ".claude/hooks/a.py")
            self.put(".claude/hooks/a.py", "print(2)\n")

        def directory_symlink():
            shutil.copytree(self.full(".claude/hooks/tests"), self.full("tests-copy"))
            shutil.rmtree(self.full(".claude/hooks/tests"))
            os.symlink(self.full("tests-copy"), self.full(".claude/hooks/tests"))

        def new_directory_symlink():
            self.put("outside/evil.sh", "x\n")
            os.symlink(self.full("outside"), self.full(".claude/hooks/evil"))

        rows = [("content", lambda: self.put(".claude/hooks/a.py", "print(2)\n"), ".claude/hooks/a.py (modified)"),
                ("mode", lambda: os.chmod(self.full(".claude/hooks/a.sh"), 0o644), ".claude/hooks/a.sh (modified)"),
                ("deleted", lambda: os.unlink(self.full(".claude/hooks/a.py")), ".claude/hooks/a.py (deleted)"),
                ("untracked", lambda: self.put(".claude/hooks/new.sh", "x\n"), ".claude/hooks/new.sh (new)"),
                ("ignored", lambda: self.put(".claude/hooks/debug.log", "x\n"), ".claude/hooks/debug.log (new)"),
                ("nested", lambda: self.put(".claude/hooks/tests/extra/x.json", "{}\n"),
                 ".claude/hooks/tests/extra/x.json (new)"),
                ("githooks", lambda: self.put(".githooks/commit-msg", "x\n", 0o755), ".githooks/commit-msg (new)"),
                ("other settings", lambda: self.put(".claude/settings.backup.json", "{}\n"),
                 ".claude/settings.backup.json (new)"),
                ("settings", lambda: self.put(".claude/settings.json", '{"hooks": {}}\n'),
                 ".claude/settings.json (modified)"),
                ("symlink", symlink_copy, ".claude/hooks/a.py (modified)"),
                ("skip-worktree", lambda: hidden("--skip-worktree"), ".claude/hooks/a.py (modified)"),
                ("assume-unchanged", lambda: hidden("--assume-unchanged"), ".claude/hooks/a.py (modified)"),
                ("directory symlink", directory_symlink, ".claude/hooks/tests/cases.json (deleted)"),
                ("new directory symlink", new_directory_symlink, ".claude/hooks/evil (new)"),
                ("fifo", lambda: os.mkfifo(self.full(".claude/hooks/pipe")), ".claude/hooks/pipe (new)")]
        for name, change, fragment in rows:
            with self.subTest(name=name):
                self.build()
                change()
                self.assertStopped(self.run_hook(), fragment)


class IndexTests(IntegrityCase):
    """index_entries: a staged guardrail change counts even when the worktree matches HEAD."""

    def test_a_staged_difference_stops_the_session_naming_the_file(self):
        def staged_then_restored():
            self.put(".claude/hooks/a.py", "print(2)\n")
            self.git("add", ".claude/hooks/a.py")
            self.put(".claude/hooks/a.py", "print(1)\n")

        rows = [("staged content", staged_then_restored, ".claude/hooks/a.py (staged)"),
                ("staged removal", lambda: self.git("rm", "-q", "--cached", ".claude/hooks/a.py"),
                 ".claude/hooks/a.py (staged)"),
                ("staged mode", lambda: self.git("update-index", "--chmod=-x", ".githooks/pre-commit"),
                 ".githooks/pre-commit (staged)")]
        for name, change, fragment in rows:
            with self.subTest(name=name):
                self.build()
                change()
                self.assertStopped(self.run_hook(), fragment)


class ProtectedTests(IntegrityCase):
    """protected: only .claude/hooks/**, .claude/settings*.json and .githooks/** count."""

    def test_a_clean_tree_prints_nothing(self):
        for payload in (POST_TOOL_USE, SESSION_START):
            with self.subTest(event=payload["hook_event_name"]):
                self.assertQuiet(self.run_hook(payload))

    def test_changes_outside_the_protected_paths_are_ignored(self):
        changes = [lambda: self.put(".claude/agents/x.md", "changed\n"),
                   lambda: self.put(".claude/settings.md", "changed\n"),
                   lambda: self.put(".claude/settings/inner.json", '{"changed": true}\n'),
                   lambda: self.put(".claude/settings/new.json", "{}\n"),
                   lambda: self.put(".claude/hooks-old/x.sh", "changed\n"),
                   lambda: self.put(".claude/hooks-old/new.sh", "x\n"),
                   lambda: self.put(".githooksX/pre-commit", "changed\n"),
                   lambda: self.put("x/.claude/hooks/a.sh", "x\n"),
                   lambda: self.put("README.md", "changed\n"),
                   lambda: self.put("notes.log", "x\n")]
        for change in changes:
            change()
        self.assertQuiet(self.run_hook())


class LocalSettingsTests(IntegrityCase):
    """differences: .claude/settings.local.json, matched case-insensitively, is user-owned and never compared."""

    def test_local_settings_are_not_compared_in_any_case_or_state(self):
        def symlinked():
            self.put("elsewhere.json", '{"permissions": {"allow": ["*"]}}\n')
            os.symlink(self.full("elsewhere.json"), self.full(".claude/settings.local.json"))

        rows = [("new, ignored", lambda: self.put(".claude/settings.local.json", '{"permissions": {}}\n')),
                ("changed", lambda: self.put(".claude/settings.local.json", '{"permissions": {"allow": ["*"]}}\n')),
                ("executable", lambda: self.put(".claude/settings.local.json", "{}\n", 0o755)),
                ("symlink", symlinked),
                ("Settings.local.JSON", lambda: self.put(".claude/Settings.local.JSON", '{"permissions": {}}\n')),
                ("SETTINGS.LOCAL.JSON", lambda: self.put(".claude/SETTINGS.LOCAL.JSON", "{}\n"))]
        for name, change in rows:
            with self.subTest(name=name):
                self.build()
                change()
                for payload in (POST_TOOL_USE, SESSION_START):
                    self.assertQuiet(self.run_hook(payload))

    def test_other_settings_names_and_local_settings_elsewhere_still_stop(self):
        rows = [(".claude/settings.foo.json", ".claude/settings.foo.json (new)"),
                (".claude/settings-local.json", ".claude/settings-local.json (new)"),
                (".claude/Settings.Foo.JSON", ".claude/Settings.Foo.JSON (new)"),
                (".claude/hooks/settings.local.json", ".claude/hooks/settings.local.json (new)")]
        for path, fragment in rows:
            with self.subTest(path=path):
                self.build()
                self.put(path, "{}\n")
                self.assertStopped(self.run_hook(), fragment)


class CaseTests(IntegrityCase):
    """protected: guardrail names match case-insensitively, in git entries and on disk."""

    def test_a_case_variant_of_a_guardrail_path_is_protected(self):
        def tracked_variant():
            self.put(".claude/Settings.Team.json", "{}\n")
            self.git("add", ".claude/Settings.Team.json")
            self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "variant")
            self.put(".claude/Settings.Team.json", '{"permissions": {"allow": ["*"]}}\n')

        rows = [("tracked variant, changed", tracked_variant, ".claude/Settings.Team.json (modified)"),
                ("untracked variant", lambda: self.put(".claude/SETTINGS.json.json", "{}\n"),
                 ".claude/SETTINGS.json.json (new)")]
        for name, change, fragment in rows:
            with self.subTest(name=name):
                self.build()
                change()
                self.assertStopped(self.run_hook(), fragment)


class MatchingTests(IntegrityCase):
    """matching: a guardrail folder whose name differs only in case is walked."""

    files = {k: v for k, v in FILES.items() if not k.startswith(".githooks/")}

    def test_a_case_variant_guardrail_folder_is_walked(self):
        self.put(".GitHooks/pre-commit", "x\n", 0o755)
        self.assertStopped(self.run_hook(), ".GitHooks/pre-commit (new)")


class WalkTests(IntegrityCase):
    """disk_entries: a folder the walk can't list stops the session."""

    def test_an_unlistable_subfolder_stops_the_session(self):
        self.put(".claude/hooks/sub/evil.sh", "x\n", 0o755)
        os.chmod(self.full(".claude/hooks/sub"), 0o300)
        self.addCleanup(os.chmod, self.full(".claude/hooks/sub"), 0o755)
        self.assertStopped(self.run_hook(), "couldn't run", ".claude/hooks/sub")


class SymlinkedFolderTests(IntegrityCase):
    """disk_entries: .claude, .claude/hooks or .githooks being a symlink stops the session, even to an identical copy."""

    def test_a_symlinked_guardrail_folder_stops_the_session(self):
        for folder in (".claude", ".claude/hooks", ".githooks"):
            with self.subTest(folder=folder):
                self.build()
                copy = self.full("copy-of-" + folder.replace("/", "-"))
                shutil.copytree(self.full(folder), copy, symlinks=True)
                shutil.rmtree(self.full(folder))
                os.symlink(copy, self.full(folder))
                self.assertStopped(self.run_hook(), "%s (symlinked folder)" % folder)


class AdapterFolderTests(IntegrityCase):
    """The Claude adapter's hook folder, .process/adapters/claude/hooks, is guarded like .claude/hooks (#1771)."""

    FOLDER = ".process/adapters/claude/hooks"

    def test_a_difference_in_the_adapter_folder_stops_the_session_naming_the_file(self):
        rows = [("modified", lambda: self.put(self.FOLDER + "/a.py", "print(2)\n"), self.FOLDER + "/a.py (modified)"),
                ("deleted", lambda: os.unlink(self.full(self.FOLDER + "/a.py")), self.FOLDER + "/a.py (deleted)"),
                ("new", lambda: self.put(self.FOLDER + "/new.sh", "x\n"), self.FOLDER + "/new.sh (new)"),
                ("nested", lambda: self.put(self.FOLDER + "/tests/cases.json", "{}\n"),
                 self.FOLDER + "/tests/cases.json (modified)"),
                ("case variant", lambda: self.put(".Process/Adapters/Claude/Hooks/new.sh", "x\n"),
                 "new.sh (new)")]
        for label, change, expected in rows:
            with self.subTest(row=label):
                self.build()
                change()
                self.assertStopped(self.run_hook(), expected)

    def test_a_symlinked_adapter_hook_folder_or_parent_stops_the_session(self):
        for folder in (".process", ".process/adapters", ".process/adapters/claude", self.FOLDER):
            with self.subTest(folder=folder):
                self.build()
                copy = self.full("copy-of-" + folder.replace("/", "-"))
                shutil.copytree(self.full(folder), copy, symlinks=True)
                shutil.rmtree(self.full(folder))
                os.symlink(copy, self.full(folder))
                self.assertStopped(self.run_hook(), "%s (symlinked folder)" % folder)

    def test_a_sibling_folder_of_the_adapter_hooks_is_ignored(self):
        self.put(".process/adapters/claude/hooks-old/x.py", "changed\n")
        self.put(".process/adapters/claude/agents/new.md", "x\n")
        self.assertQuiet(self.run_hook())


class GitTests(IntegrityCase):
    """git: commands named in .git/config never run, and conflicts count."""

    def test_a_configured_fsmonitor_command_never_runs(self):
        marker = os.path.join(self.tmp, "fsmonitor-ran")
        monitor = os.path.join(self.tmp, "fsmonitor.sh")
        with open(monitor, "w") as f:
            f.write("#!/bin/sh\ntouch %s\nexit 1\n" % marker)
        os.chmod(monitor, 0o755)
        self.git("config", "core.fsmonitor", monitor)
        self.assertQuiet(self.run_hook())
        self.put(".claude/hooks/a.py", "print(2)\n")
        self.assertStopped(self.run_hook(), ".claude/hooks/a.py (modified)")
        self.assertFalse(os.path.exists(marker), "git ran the fsmonitor command")

    def test_a_merge_conflict_on_a_guardrail_file_stops_the_session(self):
        commit = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q"]
        self.git("checkout", "-q", "-b", "side")
        self.git("rm", "-q", ".claude/hooks/a.py")
        self.git(*commit, "-m", "delete")
        self.git("checkout", "-q", "main")
        self.put(".claude/hooks/a.py", "print(3)\n")
        self.git(*(commit + ["-a", "-m", "modify"]))
        subprocess.run(["git", "-C", self.repo, "merge", "-q", "side"], capture_output=True, env=self.env)
        self.assertStopped(self.run_hook(), ".claude/hooks/a.py (staged)")


class MessageTests(IntegrityCase):
    """stop: the stop reason lists at most ten files, then a count."""

    def test_the_stop_reason_lists_ten_files_and_counts_the_rest(self):
        for n in range(12):
            self.put(".claude/hooks/new-%02d.sh" % n, "x\n")
        result = self.run_hook()
        self.assertStopped(result, "12 guardrail files differ from HEAD", ".claude/hooks/new-09.sh (new)",
                           "and 2 more")
        self.assertNotIn("new-10.sh", result.value["stopReason"])


class FailureTests(IntegrityCase):
    """main: when the check can't run, it stops the session too."""

    def test_when_the_check_cant_run_it_stops_the_session(self):
        not_a_repository = os.path.join(self.tmp, "plain")
        os.mkdir(not_a_repository)
        rows = [("no project", {k: v for k, v in self.env.items() if k != "CLAUDE_PROJECT_DIR"}, "CLAUDE_PROJECT_DIR"),
                ("not a repository", dict(self.env, CLAUDE_PROJECT_DIR=not_a_repository), "git")]
        for name, env, fragment in rows:
            with self.subTest(name=name):
                result = self.run_hook(env=env)
                self.assertStopped(result, "couldn't run", fragment)


class WrapperTests(IntegrityCase):
    """guardrail-integrity.sh: without python3, or when the Python core fails, the session stops."""

    def test_without_python3_it_stops_the_session(self):
        with self.subTest(row="the temp PATH's python3 is this interpreter"):
            # Mutation-red: an IntegrityCase without its python3 symlink finds /usr/bin/python3 first.
            self.assertEqual(os.path.realpath(sys.executable),
                             os.path.realpath(shutil.which("python3", path=self.env["PATH"])))
        with self.subTest(row="the temp folder is this runner's, and HOME and CLAUDE_PROJECT_DIR are inside it"):
            # Mutation-red: an IntegrityCase without its prefix, HOME or CLAUDE_PROJECT_DIR.
            self.assertEqual((True, self.tmp, os.path.join(self.tmp, "repo"), hook),
                             (os.path.basename(self.tmp).startswith("guardrail-integrity-tests-"), self.env.get("HOME"),
                              self.env.get("CLAUDE_PROJECT_DIR"), self.hook))
        self.assertStopped(self.run_hook(env=dict(self.env, PATH="/bin")), "couldn't run", "python3")

    def test_a_core_that_fails_without_output_stops_the_session(self):
        copy = os.path.join(self.tmp, "wrapper-copy")
        os.mkdir(copy)
        shutil.copy2(hook, os.path.join(copy, "guardrail-integrity.sh"))
        rows = [("exit 3", "import sys\nsys.exit(3)\n", "status 3"),
                ("syntax error", "def broken(:\n", "status 1"),
                ("killed", "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n", "status 137")]
        for name, core, fragment in rows:
            with self.subTest(name=name):
                with open(os.path.join(copy, "guardrail-integrity.py"), "w") as f:
                    f.write(core)
                done = subprocess.run([os.path.join(copy, "guardrail-integrity.sh")], text=True, capture_output=True,
                                      input=json.dumps(POST_TOOL_USE), env=self.env, cwd=self.tmp, timeout=30)
                value = json.loads(done.stdout) if done.stdout.strip() else None
                self.assertStopped(Result(done.returncode, done.stdout, done.stderr, value), "couldn't run", fragment)

    def test_the_fallback_denies_on_pre_tool_use_and_still_stops_without_an_event(self):
        copy = os.path.join(self.tmp, "wrapper-copy")
        os.mkdir(copy)
        shutil.copy2(hook, os.path.join(copy, "guardrail-integrity.sh"))
        with open(os.path.join(copy, "guardrail-integrity.py"), "w") as f:
            f.write("import sys\nsys.exit(3)\n")
        rows = [("crash, PreToolUse", json.dumps(PRE_TOOL_USE), self.env, True),
                ("no python3, PreToolUse", json.dumps(PRE_TOOL_USE), dict(self.env, PATH="/bin"), True),
                ("crash, PostToolUse", json.dumps(POST_TOOL_USE), self.env, False),
                ("crash, no input", "", self.env, False),
                ("crash, not JSON", "PreToolUse", self.env, False)]
        for name, stdin, env, denied in rows:
            with self.subTest(name=name):
                done = subprocess.run([os.path.join(copy, "guardrail-integrity.sh")], text=True, capture_output=True,
                                      input=stdin, env=env, cwd=self.tmp, timeout=30)
                value = json.loads(done.stdout) if done.stdout.strip() else None
                result = Result(done.returncode, done.stdout, done.stderr, value)
                if denied:
                    self.assertDenied(result, "couldn't run")
                else:
                    self.assertStopped(result, "couldn't run")
                    self.assertNotIn("hookSpecificOutput", value)


class FallbackTests(IntegrityCase):
    """main: when even building the output fails, the precomputed fallback still denies a PreToolUse call."""

    def test_a_failure_to_build_the_output_prints_a_stopping_fallback(self):
        self.put(".claude/hooks/a.py", "print(2)\n")
        self.addCleanup(setattr, sys, "dont_write_bytecode", sys.dont_write_bytecode)
        sys.dont_write_bytecode = True
        environment = unittest.mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.repo})
        environment.start()
        self.addCleanup(environment.stop)

        def failing_dumps(*args, **kwargs):
            raise MemoryError("simulated: building the output failed")

        for payload, denied in ((PRE_TOOL_USE, True), (POST_TOOL_USE, False)):
            with self.subTest(event=payload["hook_event_name"]):
                spec = importlib.util.spec_from_file_location(
                    "guardrail_integrity_under_test", os.path.join(os.path.dirname(hook), "guardrail-integrity.py"))
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)  # FALLBACKS is built here, with the real json.
                # A private json for the module only, whose dumps raises; loads still reads the event.
                own_json = types.ModuleType("json")
                own_json.__dict__.update(json.__dict__)
                own_json.dumps = failing_dumps
                module.json = own_json
                printed = io.StringIO()
                with unittest.mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                        contextlib.redirect_stdout(printed):
                    self.assertEqual(0, module.main())
                # Expected values are literals, never taken from the module under test.
                value = json.loads(printed.getvalue())
                self.assertIs(False, value["continue"])
                self.assertIn("the check couldn't run (an internal error)", value["stopReason"])
                if denied:
                    self.assertIn("hookSpecificOutput", value, "the fallback doesn't deny the call")
                    self.assertEqual("PreToolUse", value["hookSpecificOutput"]["hookEventName"])
                    self.assertEqual("deny", value["hookSpecificOutput"]["permissionDecision"])
                else:
                    self.assertNotIn("hookSpecificOutput", value)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(hook), "__pycache__")))


class PreToolUseTests(IntegrityCase):
    """stop: on PreToolUse every stop also denies the tool call, since continue: false doesn't stop it (S-4)."""

    def test_a_dirty_tree_on_pre_tool_use_denies_the_call(self):
        self.put(".claude/hooks/a.py", "print(2)\n")
        self.assertDenied(self.run_hook(PRE_TOOL_USE), ".claude/hooks/a.py (modified)")

    def test_a_timeout_or_internal_error_on_pre_tool_use_denies_the_call(self):
        self.real_clock()
        rows = [("timeout", {"GUARDRAIL_INTEGRITY_DEADLINE_SECONDS": "0"}, "couldn't finish in time"),
                ("internal error", {"GUARDRAIL_INTEGRITY_FAULT": "KeyError"}, "couldn't run")]
        for name, extra, fragment in rows:
            with self.subTest(name=name):
                self.assertDenied(self.run_hook(PRE_TOOL_USE, env=dict(self.env, **extra)), fragment)

    def test_other_events_get_no_permission_decision(self):
        self.put(".claude/hooks/a.py", "print(2)\n")
        for payload in (POST_TOOL_USE, SESSION_START, {"hook_event_name": "PostToolUseFailure"}):
            with self.subTest(event=payload["hook_event_name"]):
                result = self.run_hook(payload)
                self.assertStopped(result, ".claude/hooks/a.py (modified)")
                self.assertNotIn("hookSpecificOutput", result.value)


MIB = 1024 * 1024


def sparse(path, size):
    """A file of the given size that takes no memory or disk: truncate(1) extends it with a hole."""
    open(path, "w").close()
    subprocess.run(["truncate", "-s", str(size), path], check=True)


class SizeCapTests(IntegrityCase):
    """disk_entry: a file over 10 MiB under a guardrail path stops the session without being read."""

    def test_a_file_over_the_size_cap_stops_the_session(self):
        rows = [("new", ".claude/hooks/big.bin"), ("tracked, replaced", ".claude/hooks/a.py")]
        for name, path in rows:
            with self.subTest(name=name):
                self.build()
                sparse(self.full(path), 10 * MIB + 1)
                self.assertStopped(self.run_hook(), "%s (over size cap)" % path)

    def test_a_file_at_the_size_cap_is_hashed(self):
        sparse(self.full(".claude/hooks/big.bin"), 10 * MIB)
        result = self.run_hook()
        self.assertStopped(result, ".claude/hooks/big.bin (new)")
        self.assertNotIn("size cap", result.value["stopReason"])


class DeadlineTests(IntegrityCase):
    """deadline: the check stops the session, never silently, when it can't finish in time."""

    def test_a_spent_deadline_stops_the_session(self):
        self.real_clock()
        env = dict(self.env, GUARDRAIL_INTEGRITY_DEADLINE_SECONDS="0")
        for payload in (POST_TOOL_USE, SESSION_START):
            with self.subTest(event=payload["hook_event_name"]):
                self.assertStopped(self.run_hook(payload, env=env), "integrity check couldn't finish in time")

    def test_a_git_call_that_hangs_stops_the_session_at_the_deadline(self):
        self.real_clock()
        slow = os.path.join(self.tmp, "slow-bin")
        os.mkdir(slow)
        with open(os.path.join(slow, "git"), "w") as f:
            f.write("#!/bin/sh\nexec sleep 30\n")
        os.chmod(os.path.join(slow, "git"), 0o755)
        env = dict(self.env, PATH=slow + os.pathsep + self.env["PATH"], GUARDRAIL_INTEGRITY_DEADLINE_SECONDS="1")
        started = time.monotonic()
        result = self.run_hook(env=env)
        # Well under the fake's 30 seconds: on a loaded machine the hook's own start can take seconds, and
        # test_git_gets_only_the_time_left holds the deadline exactly.
        self.assertLess(time.monotonic() - started, 20)
        self.assertStopped(result, "integrity check couldn't finish in time")

    def test_a_slow_machine_doesnt_spend_the_default_deadline(self):
        """Every git call takes 2.5 s, as on a machine too busy to schedule the hook, so the hook lives over 5 s in
        all; a clean tree still prints nothing, never "couldn't finish in time (5 s)"."""
        slow = os.path.join(self.tmp, "slow-bin")
        os.mkdir(slow)
        with open(os.path.join(slow, "git"), "w") as f:
            f.write('#!/bin/sh\nsleep 2.5\nexec %s "$@"\n' % shutil.which("git"))
        os.chmod(os.path.join(slow, "git"), 0o755)
        self.assertQuiet(self.run_hook(env=dict(self.env, PATH=slow + os.pathsep + self.env["PATH"])))

    def test_the_production_deadline_is_five_seconds_and_the_environment_cant_lengthen_it(self):
        module = self.load_hook_module()
        self.assertEqual(5.0, module.DEADLINE_SECONDS)
        with unittest.mock.patch.dict(os.environ, {"GUARDRAIL_INTEGRITY_DEADLINE_SECONDS": "50"}):
            self.assertEqual(5.0, module.deadline_seconds())

    def test_remaining_raises_timeout_once_the_deadline_is_reached(self):
        """Mutation-red: deleting the check, or making it < 0, lets a spent deadline go on; the clock is controlled."""
        module = self.load_hook_module()
        module.DEADLINE = 100.0
        for now in (100.0, 101.0):
            with self.subTest(now=now), unittest.mock.patch.object(module.time, "monotonic", return_value=now):
                self.assertRaises(module.Timeout, module.remaining)
        with unittest.mock.patch.object(module.time, "monotonic", return_value=99.0):
            self.assertEqual(1.0, module.remaining())

    def test_git_gets_only_the_time_left(self):
        """Mutation-red: the timeout is read from the call under a controlled clock, so a machine's load can't
        change the result."""
        module = self.load_hook_module()
        module.DEADLINE = 101.0
        process = unittest.mock.Mock(returncode=0)
        process.communicate.return_value = (b"", b"")
        with unittest.mock.patch.object(module.time, "monotonic", return_value=100.0), \
                unittest.mock.patch.object(module.subprocess, "Popen", return_value=process):
            module.git(self.repo, "status")
        process.communicate.assert_called_once_with(timeout=1.0)

    def test_an_unusable_deadline_value_uses_the_default(self):
        for value in ("abc", "-1", "", "nan", "inf"):
            with self.subTest(value=value):
                self.assertQuiet(self.run_hook(env=dict(self.env, GUARDRAIL_INTEGRITY_DEADLINE_SECONDS=value)))


class ProcessGroupTests(IntegrityCase):
    """git: on a timeout, git and every process it started are killed."""

    def test_a_timed_out_git_leaves_no_child_running(self):
        slow = os.path.join(self.tmp, "slow-bin")
        os.mkdir(slow)
        pid_file = os.path.join(self.tmp, "child.pid")
        with open(os.path.join(slow, "git"), "w") as f:
            f.write("#!/bin/sh\nsleep 30 &\necho $! > %s\nwait\n" % pid_file)
        os.chmod(os.path.join(slow, "git"), 0o755)
        # The 3 seconds are the time the fake git has to write pid_file; on a loaded machine 1 isn't enough.
        env = dict(self.env, PATH=slow + os.pathsep + self.env["PATH"], GUARDRAIL_INTEGRITY_DEADLINE_SECONDS="3")
        result = self.run_hook(env=env)
        self.assertStopped(result, "integrity check couldn't finish in time")
        with open(pid_file) as f:
            child = int(f.read())
        self.addCleanup(kill_if_running, child)
        gone = time.monotonic() + 2
        while time.monotonic() < gone and running(child):
            time.sleep(0.05)
        self.assertFalse(running(child), "git's child %d is still running" % child)


def running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def kill_if_running(pid):
    if running(pid):
        os.kill(pid, signal.SIGKILL)


class GuardTests(IntegrityCase):
    """main: any exception, MemoryError and RecursionError included, stops the session with its reason."""

    def test_an_unexpected_exception_stops_the_session(self):
        for fault in ("MemoryError", "RecursionError", "KeyError", "KeyboardInterrupt"):
            with self.subTest(fault=fault):
                result = self.run_hook(env=dict(self.env, GUARDRAIL_INTEGRITY_FAULT=fault))
                self.assertStopped(result, "couldn't run", fault)


class HooksPathProblemTests(IntegrityCase):
    """hooks_path_problem: once .githooks/ is in HEAD, core.hooksPath must be .githooks."""

    def test_an_unset_or_wrong_hooks_path_stops_the_session(self):
        rows = [(None, "core.hooksPath is unset"), (".git/hooks", "core.hooksPath is '.git/hooks'"),
                (".githooks/", "core.hooksPath is '.githooks/'"),
                (os.path.join(self.repo, ".githooks"), "core.hooksPath is '%s'" % os.path.join(self.repo, ".githooks"))]
        for value, fragment in rows:
            with self.subTest(value=value):
                if value is None:
                    self.git("config", "--unset", "core.hooksPath")
                else:
                    self.git("config", "core.hooksPath", value)
                self.assertStopped(self.run_hook(), fragment, "git config core.hooksPath .githooks")

    def test_before_githooks_is_in_head_tool_calls_go_on_without_output(self):
        self.files = {k: v for k, v in FILES.items() if not k.startswith(".githooks/")}
        for value in (None, ".git/hooks", ".githooks"):
            with self.subTest(value=value):
                self.build()
                if value is None:
                    self.git("config", "--unset", "core.hooksPath")
                else:
                    self.git("config", "core.hooksPath", value)
                self.assertQuiet(self.run_hook(POST_TOOL_USE))


class ReadHooksPathTests(IntegrityCase):
    """read_hooks_path: `git config --get core.hooksPath`, with git's own config files only."""

    def test_a_global_hooks_path_of_githooks_counts_as_set(self):
        self.git("config", "--unset", "core.hooksPath")
        with open(os.path.join(self.tmp, ".gitconfig"), "w") as f:
            f.write("[core]\n\thooksPath = .githooks\n")
        self.assertQuiet(self.run_hook())

    def test_git_environment_variables_cant_change_the_answer(self):
        rows = [{"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": ".githooks"},
                {"GIT_CONFIG_PARAMETERS": "'core.hookspath'='.githooks'"}]
        self.git("config", "--unset", "core.hooksPath")
        for extra in rows:
            with self.subTest(extra=sorted(extra)):
                self.assertStopped(self.run_hook(env=dict(self.env, **extra)), "core.hooksPath is unset")


class HooksPathNoteTests(IntegrityCase):
    """hooks_path_note: before .githooks/ is in HEAD, a SessionStart gets a note instead of a stop."""

    files = {k: v for k, v in FILES.items() if not k.startswith(".githooks/")}

    def test_a_session_start_gets_a_note_and_goes_on(self):
        self.git("config", "--unset", "core.hooksPath")
        result = self.run_hook(SESSION_START)
        self.assertEqual(0, result.code, result.err)
        self.assertIsNotNone(result.value, "the hook printed nothing")
        self.assertNotIn("continue", result.value)
        for text in (result.value["systemMessage"], result.value["hookSpecificOutput"]["additionalContext"]):
            self.assertIn("core.hooksPath is unset", text)
            self.assertIn("isn't in HEAD yet", text)
        self.assertEqual("SessionStart", result.value["hookSpecificOutput"]["hookEventName"])

    def test_a_session_start_with_the_right_value_prints_nothing(self):
        self.assertQuiet(self.run_hook(SESSION_START))


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        hook = sys.argv.pop(1)
    hook = IntegrityCase.hook = os.path.abspath(hook)
    print("hook " + hook, file=sys.stderr)
    unittest.main(verbosity=2)
