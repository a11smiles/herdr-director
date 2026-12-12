"""Tests for ../launch.sh, the shared hook launcher (#460, TD-18): `launch.sh <hook> block|open` runs
`python3 -I -B <dir>/<hook>.py`, where <dir> is the launcher's own folder. Each test copies the launcher into a fresh
temporary folder beside synthetic cores, with CLAUDE_PROJECT_DIR set to another temporary folder, never the live
repository. Each TestCase class covers one step of launch.sh (or the one-line wrappers, the settings entries, or the
committed file mode),
named in its docstring. Tests labeled "mutation-red" are pass cases, shown to fail against the mutant they name.

Usage: python3 -I run_launch.py [path/to/launch.sh]   (default: ../launch.sh)
"""
import collections
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import unittest

here = os.path.dirname(os.path.abspath(__file__))
hook = os.path.join(here, "..", "launch.sh")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("run_message_times", os.path.join(here, "run_message_times.py"))
run_message_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_message_times)

PENDING = ("registry-retire",)
WRAPPERS = ("message-times", "brief-checked", "no-scripted-replace")
BAD_NAMES = (("empty", ""), ("double quote", 'reply"times'), ("uppercase", "Reply-times"), ("digit first", "1x"),
             ("dash first", "-x"), ("underscore", "reply_times"), ("digit inside", "x1"), ("dot", "reply-times.py"),
             ("slash", "../reply-times"), ("space", "reply times"), ("trailing newline", "reply-times\n"),
             ("leading newline", "\nreply-times"), ("non-ASCII", "réply"))
VALID_NAMES = ("a", "a-", "z", "reply-times", "x--y")
Result = collections.namedtuple("Result", "code out err")


def skipped(name):
    """The open policy's only output on any failure."""
    return '{"systemMessage": "%s hook failed; check skipped"}\n' % name


def bad_arguments(name):
    return "%s hook: bad arguments (launch.sh <hook> block|open); blocking\n" % name


def no_python(name):
    return "%s hook: python3 not found; blocking\n" % name


def no_core(name):
    return "%s hook: %s.py not found; blocking\n" % (name, name)


def check_failed(name, status):
    return "%s hook: check failed (exit %d); blocking\n" % (name, status)


def core_source(out="", err="", status=0):
    """A core that reads all of stdin, writes out and err, and exits with status (a negative status is that signal;
    use SIGKILL, never a crash signal, which opens macOS's crash reporter dialog)."""
    return ("import os, sys\nsys.stdin.buffer.read()\nsys.stdout.write(%r)\nsys.stdout.flush()\nsys.stderr.write(%r)\n"
            "sys.stderr.flush()\n%s\n" % (out, err, "os.kill(os.getpid(), %d)" % -status if status < 0
                                          else "sys.exit(%d)" % status))


class LaunchCase(run_message_times.HookCase):
    hook = hook
    prefix = "launch-tests-"

    def setUp(self):
        super().setUp()
        self.hooks = os.path.join(self.tmp, "hooks")
        os.mkdir(self.hooks)
        self.launcher = os.path.join(self.hooks, "launch.sh")
        shutil.copy2(self.hook, self.launcher)
        self.work = os.path.join(self.tmp, "work")
        os.mkdir(self.work)
        no_python_dir = os.path.join(self.tmp, "no-python")
        os.mkdir(no_python_dir)
        for tool in ("bash", "dirname"):
            os.symlink(shutil.which(tool, path="/usr/bin:/bin"), os.path.join(no_python_dir, tool))
        self.no_python_env = dict(self.env, PATH=no_python_dir)

    def core(self, name, source):
        path = os.path.join(self.hooks, name + ".py")
        with open(path, "w", encoding="utf-8") as f:
            f.write(source)
        return path

    def run_launcher(self, *args, data=b"{}", env=None, timeout=30):
        try:
            done = subprocess.run([self.launcher, *args], input=data, capture_output=True, env=env or self.env,
                                  cwd=self.work, timeout=timeout)
        except subprocess.TimeoutExpired:
            return Result(None, "", "the launcher didn't finish in %s s" % timeout)
        return Result(done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))

    def assert_result(self, expected, result):
        self.assertEqual(Result(*expected), result)


class ArgumentTests(LaunchCase):
    """Argument check (first): a valid name fully matches [a-z][a-z-]*, with exactly two arguments; under `open` a bad
    call prints only the systemMessage, otherwise it exits 2; a bad name is shown as launch.sh."""

    def test_open_with_bad_arguments_prints_only_the_system_message(self):
        # Mutation-red for launch.sh.py: without the name check, a bad name runs the core named after "launch.sh".
        self.core("reply-times", core_source(out="core out\n", err="core err\n"))
        self.core("launch.sh", core_source(out="core out\n", err="core err\n"))
        rows = [("name " + label, (name, "open"), "launch.sh") for label, name in BAD_NAMES]
        rows += [("three arguments", ("reply-times", "open", "x"), "reply-times"),
                 ("three arguments, bad name", ("Reply", "open", "x"), "launch.sh"),
                 ("empty third argument", ("reply-times", "open", ""), "reply-times")]
        for label, args, shown in rows:
            for env in self.locales():
                with self.subTest(row=label, locale=env.get("LC_ALL")):
                    self.assert_result((0, skipped(shown), ""), self.run_launcher(*args, env=env))

    def test_other_bad_arguments_exit_2(self):
        self.core("reply-times", core_source(out="core out\n", err="core err\n"))
        self.core("launch.sh", core_source(out="core out\n", err="core err\n"))
        rows = [("name " + label, (name, "block"), "launch.sh") for label, name in BAD_NAMES]
        rows += [("no arguments", (), "launch.sh"), ("no policy", ("reply-times",), "reply-times"),
                 ("no policy, bad name", ('a"b',), "launch.sh"),
                 ("three arguments", ("reply-times", "block", "x"), "reply-times"),
                 ("empty policy", ("reply-times", ""), "reply-times"),
                 ("unknown policy", ("reply-times", "continue"), "reply-times"),
                 ("policy case", ("reply-times", "Open"), "reply-times"),
                 ("policy prefix", ("reply-times", "opens"), "reply-times"),
                 ("policy with newline", ("reply-times", "open\n"), "reply-times"),
                 ("block prefix", ("reply-times", "blocks"), "reply-times"),
                 ("unknown policy, bad name", ("", "continue"), "launch.sh"),
                 ("open first", ("open", "reply-times"), "open")]
        for label, args, shown in rows:
            for env in self.locales():
                with self.subTest(row=label, locale=env.get("LC_ALL")):
                    self.assert_result((2, "", bad_arguments(shown)), self.run_launcher(*args, env=env))

    def locales(self):
        """The test environment (no locale set), and a UTF-8 locale, where bash ranges such as [a-z] take in "B"."""
        return (self.env, dict(self.env, LC_ALL="en_US.UTF-8"))

    def test_a_valid_name_reaches_its_core(self):
        # Mutation-red: a name pattern without "-" in its second set refuses "a-" and "reply-times".
        for name in VALID_NAMES:
            self.core(name, core_source(out="core %s\n" % name))
            for policy in ("block", "open"):
                with self.subTest(name=name, policy=policy):
                    self.assert_result((0, "core %s\n" % name, ""), self.run_launcher(name, policy))


class PythonTests(LaunchCase):
    """python3 check (second, as brief-checked.sh:6 at 899cf6a): without python3 on PATH, block refuses with a fixed
    line and open prints only the systemMessage; the argument check runs before it and the missing-core check after
    it."""

    def test_without_python3_block_refuses(self):
        self.core("reply-times", core_source())
        self.assert_result((2, "", no_python("reply-times")),
                           self.run_launcher("reply-times", "block", env=self.no_python_env))

    def test_without_python3_open_prints_only_the_system_message(self):
        self.core("reply-times", core_source())
        self.assert_result((0, skipped("reply-times"), ""),
                           self.run_launcher("reply-times", "open", env=self.no_python_env))

    def test_the_checks_run_in_order(self):
        rows = (("bad name before python3, block", ('a"b', "block"), (2, "", bad_arguments("launch.sh"))),
                ("unknown policy before python3", ("reply-times", "x"), (2, "", bad_arguments("reply-times"))),
                ("bad name before python3, open", ("", "open"), (0, skipped("launch.sh"), "")),
                ("python3 before a missing pending core, block", ("registry-retire", "block"),
                 (2, "", no_python("registry-retire"))),
                ("python3 before a missing pending core, open", ("registry-retire", "open"),
                 (0, skipped("registry-retire"), "")),
                ("python3 before a missing core not on pending, block", ("session-state", "block"),
                 (2, "", no_python("session-state"))))
        for label, args, expected in rows:
            with self.subTest(row=label):
                self.assert_result(expected, self.run_launcher(*args, env=self.no_python_env))


class MissingCoreTests(LaunchCase):
    """Missing-core check (third): a core with no directory entry passes silently only for a name on PENDING; any
    other directory entry, even a broken one, is run."""

    def test_a_missing_pending_core_passes_silently(self):
        for name in PENDING:
            for policy in ("block", "open"):
                with self.subTest(name=name, policy=policy):
                    self.assert_result((0, "", ""), self.run_launcher(name, policy))

    def test_a_missing_core_not_on_pending_fails(self):
        for name in ("session-state", "brief-checked", "dispatch-status", "command-guard", "reply-times", "reply-time",
                     "reply-timess", "command", "registry"):
            with self.subTest(name=name, policy="block"):
                self.assert_result((2, "", no_core(name)), self.run_launcher(name, "block"))
            with self.subTest(name=name, policy="open"):
                self.assert_result((0, skipped(name), ""), self.run_launcher(name, "open"))

    def test_a_core_with_a_directory_entry_is_run(self):
        folder = os.path.join(self.tmp, "folder")
        os.mkdir(folder)
        rows = (("broken symlink", "reply-times", lambda path: os.symlink(os.path.join(self.tmp, "nothing"), path), 2),
                ("folder", "session-state", os.mkdir, 1),
                ("symlink to a folder", "dispatch-status", lambda path: os.symlink(folder, path), 1),
                ("mode 000", "registry-retire", self.unreadable_core, 2))
        for label, name, make, status in rows:
            path = os.path.join(self.hooks, name + ".py")
            make(path)
            # As the launcher runs it: "python3" found on the test PATH (bin/python3), with the same environment,
            # folder and stdin. Some interpreters (Apple's 3.9) name the invoked path in these errors.
            direct = subprocess.run(["python3", "-I", "-B", path], input=b"{}", capture_output=True, env=self.env,
                                    cwd=self.work)
            python_err = direct.stderr.decode("utf-8", "replace")
            with self.subTest(row=label, check="python3 itself"):
                self.assertEqual(status, direct.returncode)
                self.assertNotEqual("", python_err)
            with self.subTest(row=label, policy="block"):
                line = "" if status == 2 else check_failed(name, status)
                self.assert_result((2, "", python_err + line), self.run_launcher(name, "block"))
            with self.subTest(row=label, policy="open"):
                self.assert_result((0, skipped(name), ""), self.run_launcher(name, "open"))

    def unreadable_core(self, path):
        with open(path, "w", encoding="utf-8") as f:
            f.write("import sys\nsys.exit(0)\n")
        os.chmod(path, 0)


class BlockTests(LaunchCase):
    """block run (fourth): the core's exit 0 and 2 and its stdout and stderr pass through unchanged; any other exit
    prints the core's stderr, then a fixed line, and no stdout, and exits 2."""

    def test_exit_0_and_2_pass_through(self):
        for status in (0, 2):
            self.core("session-state", core_source(out="core out\n\n", err="core err\n\n", status=status))
            with self.subTest(status=status):
                self.assert_result((status, "core out\n\n", "core err\n\n"),
                                   self.run_launcher("session-state", "block"))

    def test_another_exit_refuses(self):
        # -9 is SIGKILL (128 + 9 = 137): a crash signal such as SIGSEGV opens macOS's crash reporter dialog.
        for status, shown in ((1, 1), (3, 3), (255, 255), (-9, 137)):
            self.core("session-state", core_source(out='{"decision": "approve"}\n', err="core err\n", status=status))
            with self.subTest(status=status):
                self.assert_result((2, "", "core err\n" + check_failed("session-state", shown)),
                                   self.run_launcher("session-state", "block"))


class OpenTests(LaunchCase):
    """open run (fourth): always exits 0; a core exit 0 passes its stdout through unchanged and drops its stderr; any
    other exit prints only the systemMessage, never additionalContext or decision."""

    def test_exit_0_passes_stdout_through(self):
        for label, out in (("decision block", '{"decision": "block", "reason": "Write the reply time."}\n'),
                           ("trailing newlines", "{}\n\n\n"), ("no newline", "{}"), ("empty", "")):
            self.core("reply-times", core_source(out=out, err="core err\n"))
            with self.subTest(row=label):
                self.assert_result((0, out, ""), self.run_launcher("reply-times", "open"))

    def test_a_core_failure_prints_only_the_system_message(self):
        out = '{"decision": "block", "hookSpecificOutput": {"additionalContext": "x"}}\n'
        for status in (1, 2, 3, 255, -9):
            self.core("registry-retire", core_source(out=out, err="core err\n", status=status))
            with self.subTest(status=status):
                self.assert_result((0, skipped("registry-retire"), ""), self.run_launcher("registry-retire", "open"))


class EnvironmentTests(LaunchCase):
    """Core path and environment: <dir> is the launcher's folder, stdin reaches the core, PYTHONPATH is ignored (-I)
    and no __pycache__ is written (-B)."""

    def test_the_core_is_found_beside_the_launcher_and_reads_stdin(self):
        with self.subTest(row="the temp folder is this runner's, and HOME and CLAUDE_PROJECT_DIR are inside it"):
            # Mutation-red: a LaunchCase without its prefix, HOME or CLAUDE_PROJECT_DIR (the decoys below need it).
            self.assertEqual((True, self.tmp, os.path.join(self.tmp, "project"), hook),
                             (os.path.basename(self.tmp).startswith("launch-tests-"), self.env.get("HOME"),
                              self.env.get("CLAUDE_PROJECT_DIR"), self.hook))
        echo = "import sys\nsys.stdout.buffer.write(b'core: ' + sys.stdin.buffer.read())\n"
        self.core("reply-times", echo)
        decoy = "import sys\nsys.stdout.write('decoy\\n')\n"
        for folder in (self.work, self.project, os.path.join(self.project, ".claude", "hooks")):
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, "reply-times.py"), "w", encoding="utf-8") as f:
                f.write(decoy)
        data = b'{"hook_event_name": "Stop"}\n\n'
        for policy in ("block", "open"):
            with self.subTest(policy=policy):
                self.assert_result((0, "core: " + data.decode("utf-8"), ""),
                                   self.run_launcher("reply-times", policy, data=data))

    def test_pythonpath_is_ignored(self):
        # Mutation-red: without -I, the core imports this json.py and exits 7.
        fake = os.path.join(self.tmp, "fake")
        os.mkdir(fake)
        with open(os.path.join(fake, "json.py"), "w", encoding="utf-8") as f:
            f.write("import sys\nsys.exit(7)\n")
        self.core("reply-times", "import json\nprint(json.dumps({'ok': 1}))\n")
        for policy in ("block", "open"):
            with self.subTest(policy=policy):
                self.assert_result((0, '{"ok": 1}\n', ""),
                                   self.run_launcher("reply-times", policy, env=dict(self.env, PYTHONPATH=fake)))

    def test_the_launcher_writes_no_pycache(self):
        # Mutation-red: without -B, importing the sibling module writes hooks/__pycache__.
        with open(os.path.join(self.hooks, "sibling.py"), "w", encoding="utf-8") as f:
            f.write("VALUE = 'sibling'\n")
        self.core("reply-times", "import os, sys\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
                                 "import sibling\nprint(sibling.VALUE)\n")
        for policy in ("block", "open"):
            with self.subTest(policy=policy):
                before = self.snapshot()
                self.assert_result((0, "sibling\n", ""), self.run_launcher("reply-times", policy))
                self.assertEqual(before, self.snapshot())

    def snapshot(self):
        found = {}
        for root, dirs, files in os.walk(self.tmp):
            for name in dirs + files:
                status = os.lstat(os.path.join(root, name))
                found[os.path.join(root, name)] = (status.st_mode, status.st_size, status.st_mtime_ns)
        return found


class WrapperTests(LaunchCase):
    """The one-line wrappers (#487): each of WRAPPERS runs `launch.sh <hook> block` from its own folder, and any
    failure to run the launcher exits 2."""

    def wrapper(self, name):
        path = os.path.join(self.hooks, name + ".sh")
        shutil.copy2(os.path.join(os.path.dirname(os.path.abspath(self.hook)), name + ".sh"), path)
        return path

    def run_wrapper(self, command, cwd, env=None):
        done = subprocess.run(command, input=b"{}", capture_output=True, env=env or self.env, cwd=cwd, timeout=30)
        return Result(done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))

    def test_a_launcher_refusal_reaches_stderr_unchanged(self):
        for name in WRAPPERS:
            path = self.wrapper(name)
            with self.subTest(name=name, row="missing core"):
                self.assert_result((2, "", no_core(name)), self.run_wrapper([path], self.work))
            with self.subTest(name=name, row="/bin/bash, PATH=/nonexistent"):
                # Mutation-red: a wrapper that finds bash on PATH, not "$BASH", exits 127 here, then 2 with another
                # line.
                self.core(name, core_source())
                env = dict(self.env, PATH="/nonexistent")
                self.assert_result((2, "", no_python(name)), self.run_wrapper(["/bin/bash", path], self.work, env))

    def test_a_missing_or_unreadable_launcher_refuses(self):
        for name in WRAPPERS:
            path = self.wrapper(name)
            self.core(name, core_source(out="core out\n", err="core err\n"))
            for label, change in (("mode 000", lambda: os.chmod(self.launcher, 0)), ("missing", lambda: os.remove(
                    self.launcher))):
                change()
                with self.subTest(name=name, row=label):
                    self.assertEqual((2, ""), self.run_wrapper([path], self.work)[:2])
            shutil.copy2(self.hook, self.launcher)

    def test_bash_from_its_own_folder_runs_the_launcher_beside_it(self):
        # Mutation-red: without `[ "$d" = "$0" ] && d=.`, `bash <hook>.sh` looks for <hook>.sh/launch.sh and exits 2.
        for name in WRAPPERS:
            self.wrapper(name)
            for status in (0, 2):
                self.core(name, core_source(out="core out\n", err="core err\n", status=status))
                with self.subTest(name=name, status=status):
                    self.assert_result((status, "core out\n", "core err\n"),
                                       self.run_wrapper(["bash", name + ".sh"], self.hooks))


class WrapperFormTests(unittest.TestCase):
    """The one-line wrappers' text (#487): the shebang plus exactly the launcher line, beside the launcher."""

    def test_each_wrapper_is_the_shebang_plus_the_launcher_line(self):
        # Mutation-red: a /bin/sh shebang behaves the same on macOS, whose sh is bash and sets $BASH.
        for name in WRAPPERS:
            with self.subTest(name=name):
                with open(os.path.join(os.path.dirname(os.path.abspath(hook)), name + ".sh"), "rb") as f:
                    text = f.read()
                self.assertEqual(b'#!/usr/bin/env bash\nd=${0%/*}; [ "$d" = "$0" ] && d=.; "$BASH" "$d/launch.sh" '
                                 + name.encode() + b" block || exit 2\n", text)


class ModeTests(unittest.TestCase):
    """launch.sh's git index entry: committed with mode 100755."""

    def test_launch_sh_is_committed_executable(self):
        folder = os.path.dirname(os.path.abspath(hook))
        done = subprocess.run(["git", "-C", folder, "ls-files", "-s", "--", "launch.sh"], capture_output=True,
                              text=True)
        self.assertEqual((0, "100755"), (done.returncode, done.stdout.split(" ")[0]))


# The hooks block of settings.json at 9b5641d, pasted as written (`git show 9b5641d:.claude/settings.json`, lines
# 179 to 285).
BASE_SETTINGS = r'''{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume|compact",
        "hooks": [
          {
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/session-state.sh",
            "timeout": 5,
            "onFailure": "continue"
          }
        ]
      },
      {
        "hooks": [
          {
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/guardrail-integrity.sh",
            "timeout": 10,
            "onFailure": "block"
          }
        ]
      }
    ],
    "PreToolUse": [
      {"matcher": "Bash", "hooks": [
          {"type": "command", "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/launch.sh review-limit block",
           "timeout": 10, "onFailure": "block"}
      ]},
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/no-scripted-replace.sh",
            "timeout": 10,
            "onFailure": "block"
          }
        ]
      },
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/guardrail-integrity.sh",
            "timeout": 10,
            "onFailure": "block"
          }
        ]
      },
      {
        "matcher": "Agent|SendMessage",
        "hooks": [
          {
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/message-times.sh",
            "timeout": 10,
            "onFailure": "block"
          }
        ]
      },
      {
        "matcher": "Agent",
        "hooks": [
          {
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/brief-checked.sh",
            "timeout": 10,
            "onFailure": "block"
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "Agent|SendMessage",
        "hooks": [
          {
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/registry-reminder.sh",
            "timeout": 10
          }
        ]
      },
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/guardrail-integrity.sh",
            "timeout": 10,
            "onFailure": "block"
          }
        ]
      }
    ],
    "PostToolUseFailure": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/guardrail-integrity.sh",
            "timeout": 10,
            "onFailure": "block"
          }
        ]
      }
    ]
  }
}'''
# The four new groups (D2, D10a to D10c), each appended to its event's list in this order.
NEW_GROUPS = (
    ("PreToolUse", {"matcher": "Bash",
                    "hooks": [{"type": "command",
                               "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/launch.sh command-guard block",
                               "timeout": 10, "onFailure": "block"}]}),
    ("PreToolUse", {"matcher": "Agent",
                    "hooks": [{"type": "command",
                               "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/launch.sh dispatch-status block",
                               "timeout": 10, "onFailure": "block"}]}),
    ("Stop", {"hooks": [{"type": "command",
                         "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/launch.sh reply-times open",
                         "timeout": 10}]}),
    ("SubagentStop", {"hooks": [{"type": "command",
                                 "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/launch.sh registry-retire open",
                                 "timeout": 10}]}),
)
HOOKS = json.loads(BASE_SETTINGS)["hooks"]
for event, group in NEW_GROUPS:
    HOOKS.setdefault(event, []).append(group)


class SettingsTests(unittest.TestCase):
    """.claude/settings.json: the hooks block is the 9b5641d block with the four new groups appended, and nothing
    else (only hooks are checked, so a later permission allowlist doesn't break it)."""

    def test_the_committed_hooks_are_the_base_block_plus_the_four_new_groups(self):
        path = os.path.join(os.path.dirname(os.path.abspath(hook)), "..", "..", "..", "..", ".claude", "settings.json")
        with open(path, encoding="utf-8") as f:
            hooks = json.load(f)["hooks"]
        for event in sorted(set(HOOKS) | set(hooks)):
            with self.subTest(event=event):
                self.assertEqual(HOOKS.get(event), hooks.get(event))


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        hook = sys.argv.pop(1)
    hook = LaunchCase.hook = os.path.abspath(hook)
    print("hook " + hook, file=sys.stderr)
    unittest.main(verbosity=2)
