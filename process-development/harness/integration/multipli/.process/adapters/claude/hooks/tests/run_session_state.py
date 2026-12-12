"""Tests for ../session-state.sh, the SessionStart hook that loads .plans/STATE.md. Each test runs the hook with
CLAUDE_PROJECT_DIR set to a fresh temporary directory and TZ=UTC, never the live repository. Each TestCase class
covers one function of session-state.py (or the wrapper), named in its docstring.

Usage: python3 -I run_session_state.py [path/to/session-state.sh]   (default: ../session-state.sh)
"""
import collections
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import types
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
hook = os.path.join(here, "..", "session-state.sh")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("run_message_times", os.path.join(here, "run_message_times.py"))
run_message_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_message_times)

STATE = "# State\n\n## Next step\nShip T8.\n"
MISSING_NOTE = "No .plans/STATE.md yet; write it with .claude/scripts/state.sh."
COACHING = "# Coaching: application-architect\n\n1. Keep STATE.md current.\n"
COACHING_HEADER = "Coaching, .coaching/application-architect.md:\n\n"
MISSING_COACHING = "No .coaching/application-architect.md."
DIRECTIVE = ("Resume your existing assignment from its receipt. Route implementation decisions to the owning "
             "Director, who consults the Governor. Record application questions through the project backlog.")
CLOCK = r"[0-2][0-9]:[0-5][0-9]:[0-5][0-9]"
Result = collections.namedtuple("Result", "code out err context")


class HookCase(run_message_times.HookCase):
    hook = hook
    prefix = "session-state-tests-"

    def setUp(self):
        super().setUp()
        os.mkdir(os.path.join(self.project, ".plans"))
        self.state = os.path.join(self.project, ".plans", "STATE.md")
        self.env["TZ"] = "UTC"
        os.makedirs(os.path.join(self.project, ".process"), exist_ok=True)
        with open(os.path.join(self.project, ".process", "project.json"), "w", encoding="utf-8") as file:
            json.dump({"state": {"file": ".plans/STATE.md"},
                       "scripts": {"state": ".claude/scripts/state.sh"}}, file)

    def write_coaching(self, text):
        os.makedirs(os.path.join(self.project, ".coaching"), exist_ok=True)
        with open(os.path.join(self.project, ".coaching", "application-architect.md"), "w") as f:
            f.write(text)

    def write_state(self, text, age_seconds=0):
        with open(self.state, "w") as f:
            f.write(text)
        stamp = time.time() - age_seconds
        os.utime(self.state, (stamp, stamp))
        return stamp

    def run_hook(self, env=None, target=None, source="compact", timeout=30):
        payload = json.dumps({"hook_event_name": "SessionStart", "source": source, "session_id": "test"})
        try:
            done = subprocess.run([target or self.hook], text=True, capture_output=True, input=payload,
                                  env=env or self.env, cwd=self.tmp, timeout=timeout)
        except subprocess.TimeoutExpired:
            return Result(None, "", "the hook didn't finish in %s s" % timeout, "")
        context = ""
        if done.stdout.startswith("{"):
            value = json.loads(done.stdout)
            self.assertEqual("SessionStart", value["hookSpecificOutput"]["hookEventName"])
            context = value["hookSpecificOutput"]["additionalContext"]
        return Result(done.returncode, done.stdout, done.stderr, context)


class MainTests(HookCase):
    """main: print STATE.md with its last-write time and age, or a one-line note."""

    def test_the_state_file_is_printed_as_context_with_its_time_and_age(self):
        stamp = self.write_state(STATE, age_seconds=2 * 3600 + 5 * 60 + 30)
        for source in ("startup", "resume", "compact"):
            with self.subTest(source=source):
                result = self.run_hook(source=source)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(".plans/STATE.md, last written %s (2 h 5 min ago):\n\n%s\n%s\n\n%s"
                                 % (time.strftime("%H:%M:%S", time.gmtime(stamp)), STATE, MISSING_COACHING, DIRECTIVE),
                                 result.context)

    def test_a_missing_state_file_prints_a_one_line_note(self):
        result = self.run_hook()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(MISSING_NOTE + "\n\n" + MISSING_COACHING + "\n\n" + DIRECTIVE, result.context)

    def test_an_unreadable_state_file_prints_a_one_line_note_and_exits_0(self):
        self.write_state(STATE)
        os.chmod(self.state, 0)
        result = self.run_hook()
        self.assertEqual(0, result.code, result.err)
        self.assertRegex(result.context, r"^Couldn't read \.plans/STATE\.md: [^\n]+\n\nNo \.coaching/application-architect\.md\.\n\n"
                         + re.escape(DIRECTIVE) + "\\Z")
        self.assertNotIn("Traceback", result.err)


class CoachingTests(HookCase):
    """coaching: the architect's coaching file follows STATE.md, or a one-line note."""

    def test_the_architect_coaching_follows_the_state_file(self):
        self.write_state(STATE)
        self.write_coaching(COACHING)
        result = self.run_hook()
        self.assertEqual(0, result.code, result.err)
        self.assertRegex(result.context, r"^\.plans/STATE\.md, last written %s \(under a minute ago\):\n\n" % CLOCK)
        self.assertTrue(result.context.endswith(":\n\n" + STATE + "\n" + COACHING_HEADER + COACHING + "\n" + DIRECTIVE),
                        repr(result.context))

    def test_a_missing_coaching_file_is_a_one_line_note_after_the_state_file(self):
        self.write_state(STATE)
        result = self.run_hook()
        self.assertEqual(0, result.code, result.err)
        self.assertTrue(result.context.endswith(":\n\n" + STATE + "\n" + MISSING_COACHING + "\n\n" + DIRECTIVE),
                        repr(result.context))

    def test_an_unreadable_coaching_file_is_a_one_line_note(self):
        self.write_state(STATE)
        self.write_coaching(COACHING)
        os.chmod(os.path.join(self.project, ".coaching", "application-architect.md"), 0)
        result = self.run_hook()
        self.assertEqual(0, result.code, result.err)
        self.assertRegex(result.context, r"\n\nCouldn't read \.coaching/application-architect\.md: [^\n]+\n\n"
                         + re.escape(DIRECTIVE) + "\\Z")
        self.assertNotIn("Traceback", result.err)


class AgeTests(HookCase):
    """age: how long ago, in the largest two whole units."""

    def test_the_age_uses_the_largest_whole_units(self):
        rows = ((20, "under a minute"), (60, "1 min"), (59 * 60 + 30, "59 min"), (3600, "1 h 0 min"),
                (86400, "1 d 0 h"), (86400 + 3600 + 60, "1 d 1 h"))
        for seconds, words in rows:
            with self.subTest(seconds=seconds):
                self.write_state(STATE, age_seconds=seconds)
                result = self.run_hook()
                self.assertRegex(result.context, r"^\.plans/STATE\.md, last written %s \(%s ago\):\n" % (CLOCK, words))


class ProjectTests(HookCase):
    """project_dir: without CLAUDE_PROJECT_DIR, the repository that holds the hook."""

    def test_without_claude_project_dir_it_reads_the_hooks_repository(self):
        copy = os.path.join(self.tmp, "copy")
        copied = os.path.join(copy, ".process", "adapters", "claude", "hooks")
        os.makedirs(copied)
        shutil.copy2(os.path.join(self.project, ".process", "project.json"), os.path.join(copy, ".process"))
        os.makedirs(os.path.join(copy, ".plans"))
        for name in ("session-state.sh", "session-state.py"):
            shutil.copy2(os.path.join(os.path.dirname(os.path.abspath(hook)), name), os.path.join(copied, name))
        shutil.copytree(os.path.join(os.path.dirname(os.path.abspath(hook)), "lib"),
                        os.path.join(copied, "lib"), ignore=shutil.ignore_patterns("__pycache__"))
        with open(os.path.join(copy, ".plans", "STATE.md"), "w") as f:
            f.write("copy state\n")
        os.makedirs(os.path.join(copy, ".coaching"))
        with open(os.path.join(copy, ".coaching", "application-architect.md"), "w") as f:
            f.write("copy coaching\n")
        self.write_state(STATE)
        self.write_coaching(COACHING)
        env = dict(self.env)
        del env["CLAUDE_PROJECT_DIR"]
        result = self.run_hook(env=env, target=os.path.join(copied, "session-state.sh"))
        self.assertEqual(0, result.code, result.err)
        self.assertTrue(result.context.endswith(":\n\ncopy state\n\n" + COACHING_HEADER + "copy coaching\n" + "\n"
                                                + DIRECTIVE), repr(result.context))


class ReadOnlyTests(HookCase):
    """main: the hook writes nothing, with or without a state file."""

    def snapshot(self):
        found = {}
        for root, dirs, files in os.walk(self.tmp):
            for name in dirs + files:
                path = os.path.join(root, name)
                status = os.lstat(path)
                found[path] = (status.st_mode, status.st_size, status.st_mtime_ns)
        return found

    def test_the_hook_writes_nothing(self):
        for present in (False, True):
            with self.subTest(present=present):
                if present:
                    self.write_state(STATE, age_seconds=600)
                    self.write_coaching(COACHING)
                before = self.snapshot()
                result = self.run_hook()
                self.assertEqual(0, result.code, result.err)
                self.assertTrue(result.context, "the hook printed no context")
                self.assertEqual(before, self.snapshot())


KIB = 1024
TIMEOUT_NOTE = "session-state hook ran out of time (0 s), so the rest of the context wasn't loaded."


def sparse(path, size):
    """A file of the given size that takes no memory or disk: truncate(1) extends it with a hole."""
    open(path, "w").close()
    subprocess.run(["truncate", "-s", str(size), path], check=True)


class CapTests(HookCase):
    """read: a file over 64 KiB is a one-line note instead of its contents, and isn't read."""

    def test_a_file_over_the_cap_is_a_one_line_note(self):
        rows = [(".plans/STATE.md", 64 * KIB + 1, "^\\.plans/STATE\\.md is over the 64 KiB cap \\(65537 bytes\\), so it "
                 "wasn't loaded\\.\n\nCoaching, \\.coaching/application-architect\\.md:\n\n"),
                # 1 GiB: read instead of sized first, it would run past the deadline.
                (".plans/STATE.md", 1024 * 1024 * KIB, "^\\.plans/STATE\\.md is over the 64 KiB cap \\(1073741824 "
                 "bytes\\), so it wasn't loaded\\.\n\nCoaching"),
                (".coaching/application-architect.md", 64 * KIB + 1, "\n\n\\.coaching/application-architect\\.md is over "
                 "the 64 KiB cap \\(65537 bytes\\), so it wasn't loaded\\.\n\n" + re.escape(DIRECTIVE) + "\\Z")]
        for relative, size, pattern in rows:
            with self.subTest(file=relative, size=size):
                self.write_state(STATE)
                self.write_coaching(COACHING)
                sparse(os.path.join(self.project, relative), size)
                result = self.run_hook()
                self.assertEqual(0, result.code, result.err)
                self.assertRegex(result.context, pattern)

    def test_a_file_at_the_cap_is_loaded_whole(self):
        text = ("x" * 63 + "\n") * KIB
        self.write_state(text)
        result = self.run_hook()
        self.assertEqual(0, result.code, result.err)
        self.assertIn(":\n\n" + text + "\n" + MISSING_COACHING, result.context)


class NonRegularTests(HookCase):
    """read: anything that isn't a regular file is a one-line note and is never opened."""

    NOTE = "^%s isn't a regular file, so it wasn't loaded\\.$"

    def test_a_fifo_is_a_note_well_inside_the_deadline(self):
        rows = [(".plans/STATE.md", 0), (".coaching/application-architect.md", -2)]
        coaching = os.path.join(self.project, ".coaching", "application-architect.md")
        for relative, block in rows:
            with self.subTest(file=relative):
                # Clear both first: opening a leftover FIFO to write STATE.md would block this test.
                for leftover in (self.state, coaching):
                    if os.path.lexists(leftover):
                        os.unlink(leftover)
                if relative != ".plans/STATE.md":
                    self.write_state(STATE)
                path = os.path.join(self.project, relative)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                os.mkfifo(path)
                result, opened = self.watched(path, lambda: self.run_hook(timeout=5))
                # Blocking is seen, not timed: under load a healthy hook can take over 1.5 seconds (#1212).
                self.assertEqual([], opened, "the hook opened %s for reading" % relative)
                self.assertEqual(0, result.code, result.err)
                self.assertRegex(result.context.split("\n\n")[block], self.NOTE % re.escape(relative))
                self.assertEqual(DIRECTIVE, result.context.split("\n\n")[-1])

    def test_a_directory_or_symlink_is_a_note(self):
        def symlink():
            target = os.path.join(self.tmp, "elsewhere.md")
            with open(target, "w") as f:
                f.write("planted\n")
            os.symlink(target, self.state)

        for name, make in (("directory", lambda: os.mkdir(self.state)), ("symlink", symlink)):
            with self.subTest(kind=name):
                if os.path.isdir(self.state) and not os.path.islink(self.state):
                    os.rmdir(self.state)
                elif os.path.lexists(self.state):
                    os.unlink(self.state)
                make()
                result = self.run_hook()
                self.assertEqual(0, result.code, result.err)
                self.assertRegex(result.context.split("\n\n")[0], self.NOTE % re.escape(".plans/STATE.md"))
                self.assertNotIn("planted", result.context)


def snapshot(path):
    """What a path is, without opening a FIFO: (inode, mode, size, contents or link target)."""
    status = os.lstat(path)
    if stat.S_ISLNK(status.st_mode):
        content = os.readlink(path)
    elif stat.S_ISREG(status.st_mode):
        with open(path, "rb") as f:
            content = f.read()
    else:
        content = None
    return status.st_ino, status.st_mode, status.st_size, content


class NoWriteTests(HookCase):
    """main: the hook never writes, whatever its environment holds (SEAM-1)."""

    def test_the_old_swap_variable_changes_nothing(self):
        def fifo(path):
            os.mkfifo(path)

        def symlink(path):
            os.symlink("/etc/hosts", path)

        for name, make in (("fifo", fifo), ("symlink", symlink)):
            with self.subTest(source=name):
                # A row that failed may have left a FIFO as STATE.md; writing it would block this test.
                if os.path.lexists(self.state):
                    os.unlink(self.state)
                self.write_state(STATE)
                source = os.path.join(self.tmp, "outside-" + name)
                make(source)
                before = (snapshot(self.state), snapshot(source))
                result = self.run_hook(env=dict(self.env, SESSION_STATE_TEST_SWAP=source), timeout=5)
                self.assertEqual(0, result.code, result.err)
                self.assertTrue(os.path.lexists(source), "the source was moved")
                self.assertEqual(before, (snapshot(self.state), snapshot(source)))


class RaceTests(HookCase):
    """read: STATE.md replaced after the lstat still isn't loaded. The hook's core is loaded in-process, and its own
    os.lstat reports the original regular file while the real path is now something else."""

    def raced_state(self, replace):
        """(state() text, seconds) with STATE.md replaced by replace(path) after the lstat the hook sees."""
        self.write_state(STATE)
        original = os.lstat(self.state)
        os.unlink(self.state)
        replace(self.state)
        self.addCleanup(setattr, sys, "dont_write_bytecode", sys.dont_write_bytecode)
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(
            "session_state_under_test", os.path.join(os.path.dirname(hook), "session-state.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # A private copy of os for the module only, so the patched lstat can't reach this test or a blocked thread.
        own_os = types.ModuleType("os")
        own_os.__dict__.update(os.__dict__)
        calls = []

        def lstat(path, *args, **kwargs):
            if path == self.state:
                calls.append(path)
                return original
            return os.lstat(path, *args, **kwargs)

        own_os.lstat = lstat
        module.os = own_os
        environment = unittest.mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.project})
        environment.start()
        self.addCleanup(environment.stop)
        box = {}
        worker = threading.Thread(target=lambda: box.update(text=module.state()), daemon=True)
        started = time.monotonic()
        worker.start()
        worker.join(2)
        elapsed = time.monotonic() - started
        if worker.is_alive():
            # The read is blocked on the FIFO: open it for writing once so the thread gets EOF and ends.
            os.close(os.open(self.state, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(2)
        # Without this, a hook that stopped calling lstat would pass every race test without being raced.
        self.assertGreaterEqual(len(calls), 1, "the hook never called lstat on STATE.md")
        return box.get("text", "the read blocked"), elapsed

    def test_a_fifo_after_the_lstat_is_a_note(self):
        text, elapsed = self.raced_state(os.mkfifo)
        self.assertLess(elapsed, 1.5)
        self.assertRegex(text, "^\\.plans/STATE\\.md isn't a regular file, so it wasn't loaded\\.$")

    def test_a_symlink_after_the_lstat_loads_nothing(self):
        def planted(path):
            target = os.path.join(self.tmp, "planted.md")
            with open(target, "w") as f:
                f.write("planted\n")
            os.symlink(target, path)

        text, _ = self.raced_state(planted)
        self.assertRegex(text, "^Couldn't read \\.plans/STATE\\.md: [^\n]+$")
        self.assertNotIn("planted", text)

    def test_a_regular_file_after_the_lstat_loads_normally(self):
        def fresh(path):
            with open(path, "w") as f:
                f.write("fresh state\n")

        text, _ = self.raced_state(fresh)
        self.assertRegex(text, "^\\.plans/STATE\\.md, last written %s \\(under a minute ago\\):\n\nfresh state\n$" % CLOCK)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(hook), "__pycache__")))


class DeadlineTests(HookCase):
    """deadline: running out of time still exits 0, with what was loaded and a note."""

    def test_a_spent_deadline_exits_0_with_a_note(self):
        self.write_state(STATE)
        result = self.run_hook(env=dict(self.env, SESSION_STATE_DEADLINE_SECONDS="0"))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(TIMEOUT_NOTE + "\n\n" + DIRECTIVE, result.context)

    def test_an_unusable_deadline_value_uses_the_default(self):
        self.write_state(STATE)
        for value in ("abc", "-1", "", "nan", "inf"):
            with self.subTest(value=value):
                result = self.run_hook(env=dict(self.env, SESSION_STATE_DEADLINE_SECONDS=value))
                self.assertTrue(result.context.endswith(":\n\n" + STATE + "\n" + MISSING_COACHING + "\n\n" + DIRECTIVE),
                                repr(result.context))


class GuardTests(HookCase):
    """main: any exception, MemoryError and RecursionError included, is a one-line note, then the DIRECTIVE, and exit
    0."""

    def test_an_unexpected_exception_is_a_one_line_note(self):
        self.write_state(STATE)
        for fault in ("MemoryError", "RecursionError", "KeyError", "KeyboardInterrupt"):
            with self.subTest(fault=fault):
                result = self.run_hook(env=dict(self.env, SESSION_STATE_FAULT=fault))
                self.assertEqual(0, result.code, result.err)
                self.assertRegex(result.context, "^session-state hook couldn't load the context \\(%s: [^\n]*\\)\\.\n\n"
                                 % fault + re.escape(DIRECTIVE) + "\\Z")


class WrapperTests(HookCase):
    """session-state.sh: without python3 the session goes on, with a note."""

    def test_without_python3_it_prints_a_note_and_exits_0(self):
        with self.subTest(row="the temp PATH's python3 is this interpreter"):
            # Mutation-red: a HookCase without its python3 symlink finds /usr/bin/python3 first.
            self.assertEqual(os.path.realpath(sys.executable),
                             os.path.realpath(shutil.which("python3", path=self.env["PATH"])))
        with self.subTest(row="the temp folder is this runner's, and HOME and CLAUDE_PROJECT_DIR are inside it"):
            # Mutation-red: a HookCase without its prefix, HOME or CLAUDE_PROJECT_DIR.
            self.assertEqual((True, self.tmp, os.path.join(self.tmp, "project"), hook),
                             (os.path.basename(self.tmp).startswith("session-state-tests-"), self.env.get("HOME"),
                              self.env.get("CLAUDE_PROJECT_DIR"), self.hook))
        env = dict(self.env, PATH="/bin")
        result = self.run_hook(env=env)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("session-state hook: context unavailable.\n", result.out)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        hook = sys.argv.pop(1)
    hook = HookCase.hook = os.path.abspath(hook)
    print("hook " + hook, file=sys.stderr)
    unittest.main(verbosity=2)
