"""Tests for ../lib/library.py's load() and ../lib/hookio.py (#483), and for the library bootstrap in the hook cores
that load them. Each TestCase class covers one function, named in its docstring. Library rows test only the library's
own contract (F-ALL-5): hook behavior stays in the hook runners. Every function gets private os or sys objects, so a
library function that used its own import instead fails. Copies go in a fresh temporary folder, never the live
repository.

Usage: python3 -I -B run_hookio.py
"""
import errno
import importlib.util
import io
import json
import os
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
hooks = os.path.dirname(here)
lib = os.path.join(hooks, "lib")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("library", os.path.join(lib, "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
hookio = library.load("hookio")
spec = importlib.util.spec_from_file_location("run_message_times", os.path.join(here, "run_message_times.py"))
run_message_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_message_times)

CORES = ("brief-checked.py", "message-times.py", "registry-reminder.py", "session-state.py")
PASSING = {"brief-checked.py": {"tool_name": "Read", "tool_input": {}},
           "message-times.py": {"tool_name": "Read", "tool_input": {}},
           "registry-reminder.py": {"tool_name": "Read", "tool_input": {}},
           "session-state.py": {"hook_event_name": "SessionStart"}}
DIRECTIVE = ("Resume your existing assignment from its receipt. Route implementation decisions to the owning "
             "Director, who consults the Governor. Record application questions through the project backlog.")
FALLBACK = "registry-reminder hook: context unavailable."
TIMEOUT = 10
# A swept runner that prints nothing for this long hangs (#1260). The bound is on the gap between lines, not the run:
# load stretches the run (run.py's 3181 hook calls), but each runner prints a line at least every few seconds of work
QUIET = 300
# The backstop for a swept runner that never stops printing: each runner's whole run, at 6 times run.py's 576.6 s at
# load 190 (#1260)
RUNNER_TIMEOUT = 3600
# How often a swept run checks whether the runner itself has exited, since a child can hold its pipe open after it
POLL = 0.05


def own_sys(data):
    return types.SimpleNamespace(stdin=io.TextIOWrapper(io.BytesIO(data)))


class HookCase(run_message_times.HookCase):
    prefix = "kit-hookio-"

    def setUp(self):
        super().setUp()
        self.tmp = os.path.realpath(self.tmp)  # library.load and the cores resolve real paths

    def copy_hooks(self, name="hooks"):
        """A copy of the four cores and lib/ (without bytecode) in the temp folder's name folder; returns it."""
        copy = os.path.join(self.tmp, name)
        shutil.copytree(lib, os.path.join(copy, "lib"), ignore=shutil.ignore_patterns("__pycache__"))
        for core in CORES:
            shutil.copy(os.path.join(hooks, core), os.path.join(copy, core))
        return copy

    def commit_fixture(self, folder, env):
        """folder made a git repository on main, with everything in it committed."""
        for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "fixture"]):
            subprocess.run(["git", "-C", folder] + args, check=True, capture_output=True, env=env)


class LoadTests(HookCase):
    """library.load: only MODULES names, beside the real path of library.py, outside sys.modules and sys.path."""

    def test_loads_a_listed_module_beside_the_real_library_file(self):
        real = os.path.join(self.copy_hooks(), "lib")
        link = os.path.join(self.tmp, "link")
        os.mkdir(link)
        os.symlink(os.path.join(real, "library.py"), os.path.join(link, "library.py"))
        loader = importlib.util.spec_from_file_location("library_under_test", os.path.join(link, "library.py"))
        module = importlib.util.module_from_spec(loader)
        loader.loader.exec_module(module)
        modules, path = set(sys.modules), list(sys.path)
        loaded = module.load("hookio")
        self.assertFalse(any(value is loaded for value in sys.modules.values()))
        self.assertEqual(loaded.__file__, os.path.join(real, "hookio.py"))
        self.assertTrue(callable(loaded.read_payload))
        self.assertEqual(set(sys.modules), modules)
        self.assertEqual(sys.path, path)

    def test_refuses_a_name_outside_modules(self):
        for name in ("os", "library", "lib/hookio", "../lib/hookio", "hookio.py", "HOOKIO", ""):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "^library: %s isn't in MODULES$" % repr(name).replace(
                        ".", "\\.")):
                    library.load(name)

    def test_writes_no_bytecode(self):
        copy = self.copy_hooks()
        code = ("import importlib.util, os, sys\n"
                "sys.dont_write_bytecode = True\n"
                "spec = importlib.util.spec_from_file_location('library', sys.argv[1])\n"
                "library = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(library)\n"
                "sys.dont_write_bytecode = False\n"
                "library.load('hookio')\n"
                "print(sys.dont_write_bytecode)\n")
        result = self.run_raw(b"", target=[sys.executable, "-I", "-c", code, os.path.join(copy, "lib", "library.py")],
                              timeout=TIMEOUT)
        self.assertEqual((result.code, result.out, result.err), (0, "True\n", ""))
        self.assertFalse(os.path.exists(os.path.join(copy, "lib", "__pycache__")))


class ReadPayloadTests(unittest.TestCase):
    """hookio.read_payload: the JSON object on the given sys's stdin, in strict UTF-8, or None."""

    def test_returns_the_root_object(self):
        self.assertEqual(hookio.read_payload(own_sys(b'{"tool_name": "Agent", "tool_input": {"a": [1]}}')),
                         {"tool_name": "Agent", "tool_input": {"a": [1]}})

    def test_unreadable_input_is_none(self):
        for name, data in (("empty", b""), ("not JSON", b"{"), ("not UTF-8", b'{"a": "\xff"}'),
                           ("UTF-16", '{"a": 1}'.encode("utf-16")), ("nested too deeply", b"[" * 100000)):
            with self.subTest(name):
                self.assertIsNone(hookio.read_payload(own_sys(data)))

    def test_a_root_that_isnt_an_object_is_none(self):
        for data in (b"[]", b'"text"', b"1", b"null", b"true"):
            with self.subTest(data=data):
                self.assertIsNone(hookio.read_payload(own_sys(data)))


class DeadlineSecondsTests(unittest.TestCase):
    """hookio.deadline_seconds: the named variable in the given os's environment, from 0 to maximum, else maximum."""

    def test_a_value_from_zero_to_maximum_is_used(self):
        for value, maximum, expected in (("0", 2.0, 0.0), ("0.5", 2.0, 0.5), ("2", 2.0, 2.0), ("3", 5.0, 3.0),
                                         (" 1.5 ", 2.0, 1.5)):
            with self.subTest(value=value, maximum=maximum):
                self.assertEqual(hookio.deadline_seconds("T30_SECONDS", maximum,
                                                         own_os(environ={"T30_SECONDS": value})[0]),
                                 expected)

    def test_anything_else_is_the_maximum(self):
        for value in ("-0.001", "2.001", "nan", "inf", "-inf", "two", "", "1e400"):
            with self.subTest(value=value):
                self.assertEqual(hookio.deadline_seconds("T30_SECONDS", 2.0, own_os(environ={"T30_SECONDS": value})[0]),
                                 2.0)

    def test_only_the_named_variable_is_read(self):
        self.assertEqual(hookio.deadline_seconds("T30_SECONDS", 2.0, own_os(environ={"OTHER_SECONDS": "0.5"})[0]), 2.0)
        self.assertEqual(hookio.deadline_seconds("T30_SECONDS", 2.0, own_os(environ={})[0]), 2.0)


class RaiseFaultTests(unittest.TestCase):
    """hookio.raise_fault: the exception the named variable names, "simulated by <variable>"; otherwise nothing."""

    def test_raises_each_named_fault(self):
        for name, error in (("MemoryError", MemoryError), ("RecursionError", RecursionError),
                            ("KeyError", KeyError), ("KeyboardInterrupt", KeyboardInterrupt)):
            with self.subTest(name):
                with self.assertRaises(BaseException) as raised:
                    hookio.raise_fault("T30_FAULT", own_os(environ={"T30_FAULT": name})[0])
                self.assertIs(type(raised.exception), error)
                self.assertEqual(raised.exception.args, ("simulated by T30_FAULT",))

    def test_any_other_value_raises_nothing(self):
        for environ in ({}, {"T30_FAULT": ""}, {"T30_FAULT": "ValueError"}, {"T30_FAULT": "memoryerror"},
                        {"T30_FAULT": "SystemExit"}, {"OTHER_FAULT": "KeyError"}):
            with self.subTest(environ=environ):
                self.assertIsNone(hookio.raise_fault("T30_FAULT", own_os(environ=environ)[0]))


class ProjectDirTests(unittest.TestCase):
    """hookio.project_dir: CLAUDE_PROJECT_DIR from the given os, or the folder depth (default three) above the core
    file; a core in <repository>/.process/adapters/claude/hooks asks for five."""

    def test_the_variable_wins(self):
        self.assertEqual(hookio.project_dir("/a/b/.claude/hooks/x.py",
                                            own_os(environ={"CLAUDE_PROJECT_DIR": "/t30/project"})[0]),
                         "/t30/project")

    def test_without_the_variable_it_is_three_folders_above_the_core(self):
        for environ in ({}, {"CLAUDE_PROJECT_DIR": ""}):
            with self.subTest(environ=environ):
                self.assertEqual(hookio.project_dir("/a/b/.claude/hooks/../hooks/x.py", own_os(environ=environ)[0]),
                                 "/a/b")

    def test_a_core_in_the_adapter_folder_asks_for_five_folders(self):
        for environ in ({}, {"CLAUDE_PROJECT_DIR": ""}):
            with self.subTest(environ=environ):
                self.assertEqual(hookio.project_dir("/a/b/.process/adapters/claude/hooks/../hooks/x.py",
                                                    own_os(environ=environ)[0], 5), "/a/b")


def own_os(**functions):
    """A private copy of os with functions replaced, and the list of descriptors its os.open returned."""
    copy = types.ModuleType("os")
    copy.__dict__.update(os.__dict__)
    opened = []

    def tracked(path, *args, **kwargs):
        descriptor = os.open(path, *args, **kwargs)
        opened.append(descriptor)
        return descriptor

    copy.open = tracked
    copy.__dict__.update(functions)
    return copy, opened


def is_open(descriptor):
    try:
        os.fstat(descriptor)
    except OSError:
        return False
    return True


def fake_time(*values):
    """A time module whose monotonic() returns values in turn, then the last one."""
    pending = list(values)
    return types.SimpleNamespace(monotonic=lambda: pending.pop(0) if len(pending) > 1 else pending[0])


class OpenRegularTests(HookCase):
    """hookio.open_regular: (file, status) for a regular file through the given os; None, or the error, otherwise,
    with nothing left open."""

    def test_a_regular_file_opens_with_its_status(self):
        path = os.path.join(self.tmp, "file")
        with open(path, "wb") as file:
            file.write(b"abc")
        lstats = []
        copy, opened = own_os(lstat=lambda name: lstats.append(name) or os.lstat(name))
        file, status = hookio.open_regular(path, copy)
        with file:
            self.assertEqual((file.read(), status.st_size, file.mode), (b"abc", 3, "rb"))
        self.assertEqual((lstats, len(opened)), ([path], 1))

    def test_anything_else_is_none_with_nothing_left_open(self):
        regular = os.path.join(self.tmp, "regular")
        open(regular, "wb").close()
        os.mkfifo(os.path.join(self.tmp, "fifo"))
        os.symlink(regular, os.path.join(self.tmp, "link"))
        os.mkdir(os.path.join(self.tmp, "folder"))
        for name in ("fifo", "link", "folder"):
            with self.subTest(name):
                copy, opened = own_os()
                self.assertIsNone(hookio.open_regular(os.path.join(self.tmp, name), copy))
                self.assertEqual(opened, [])
        fifo = os.lstat(os.path.join(self.tmp, "fifo"))
        copy, opened = own_os(fstat=lambda descriptor: fifo)
        with self.subTest("fstat not regular"):
            self.assertIsNone(hookio.open_regular(regular, copy))
            self.assertEqual((len(opened), [is_open(d) for d in opened]), (1, [False]))

    def test_errors_pass_through_with_nothing_left_open(self):
        regular = os.path.join(self.tmp, "regular")
        open(regular, "wb").close()

        def fails(*args):
            raise OSError(5, "simulated")
        for name, path, functions, error in (("missing", os.path.join(self.tmp, "missing"), {}, FileNotFoundError),
                                             ("NUL in the path", regular + "\0", {}, ValueError),
                                             ("fdopen raises", regular, {"fdopen": fails}, OSError),
                                             ("fstat raises", regular, {"fstat": fails}, OSError)):
            with self.subTest(name):
                copy, opened = own_os(**functions)
                with self.assertRaises(error):
                    hookio.open_regular(path, copy)
                self.assertEqual([is_open(d) for d in opened], [False] * len(opened))
                self.assertEqual(len(opened), 0 if name in ("missing", "NUL in the path") else 1)


class TailLinesTests(HookCase):
    """hookio.tail_lines: the lines of the last TAIL bytes through the given os, or None on a read error."""

    def test_a_file_within_tail_is_read_whole(self):
        with open(self.write_transcript(b'{"a": 1}\n\nlast'), "rb") as file:
            self.assertEqual(hookio.tail_lines(file, own_os()[0]), (True, [b'{"a": 1}', b"", b"last"]))

    def test_a_longer_file_drops_its_first_partial_line(self):
        self.assertEqual(hookio.TAIL, 4 * 1024 * 1024)
        data = b"first\n" + b"y" * (4 * 1024 * 1024 - 1) + b"\nlast"
        with open(self.write_transcript(data), "rb") as file:
            self.assertEqual(hookio.tail_lines(file, own_os()[0]), (False, [b"last"]))

    def test_a_read_error_is_none(self):
        def fails(*args):
            raise OSError(5, "simulated")
        with open(self.write_transcript(b"line\n"), "rb") as file:
            self.assertIsNone(hookio.tail_lines(file, own_os(fstat=fails)[0]))


class ParseLinesTests(unittest.TestCase):
    """hookio.parse_lines: the JSON objects among lines, or None once the given time's monotonic() is past deadline."""

    def test_keeps_only_json_objects(self):
        lines = [b'{"a": 1}', b"", b"  ", b"not JSON", b"[1]", b'"text"', b"\xff", b"[" * 100000, b'{"b": [2]}']
        self.assertEqual(hookio.parse_lines(lines, 10.0, fake_time(0.0)), [{"a": 1}, {"b": [2]}])

    def test_the_deadline_itself_still_parses(self):
        self.assertEqual(hookio.parse_lines([b'{"a": 1}'], 10.0, fake_time(10.0)), [{"a": 1}])
        self.assertEqual(hookio.parse_lines([], 10.0, fake_time(11.0)), [])

    def test_past_the_deadline_on_any_line_is_none(self):
        self.assertIsNone(hookio.parse_lines([b'{"a": 1}'], 10.0, fake_time(10.001)))
        self.assertIsNone(hookio.parse_lines([b'{"a": 1}', b"", b'{"b": 2}'], 10.0, fake_time(0.0, 5.0, 10.5)))


class HasCheckedLineTests(unittest.TestCase):
    """hookio.has_checked_line: a line, split on "\\n" only, starting with exactly `Checked:`."""

    def test_a_line_starting_with_checked_is_true(self):
        for text in ("Checked:", "Checked: no file claims", "brief\nChecked: x", "a\n\nChecked:\nb"):
            with self.subTest(text=text):
                self.assertIs(hookio.has_checked_line(text), True)

    def test_anything_else_is_false(self):
        for text in ("", "checked: x", " Checked: x", "x Checked: x", "Checked x", "a\rChecked: x",
                     "a Checked: x", "CHECKED:"):
            with self.subTest(text=text):
                self.assertIs(hookio.has_checked_line(text), False)


class TaskNumberTests(unittest.TestCase):
    """hookio.task_number: the number on the one line, split on "\\n", that fully matches `Task: #NNN` (#501)."""

    def test_one_task_line_gives_its_number(self):
        for text, number in (("Task: #501", 501), ("Task: #7", 7), ("Task: #10", 10), ("Do it.\nTask: #501", 501),
                             ("Task: #501\nDo it.\nChecked: x", 501), ("a\n\nTask: #501\n\nb", 501),
                             ("```\nTask: #501\n```", 501), ("Task: #501\n", 501),
                             ("Task: 501\nTask: #502", 502)):
            with self.subTest(text=text):
                self.assertEqual(hookio.task_number(text), number)

    def test_no_such_line_or_more_than_one_is_none(self):
        for text in ("", "Do it.", "**Task:** #501", "Task: #501 (T23)", "Task: #501 ", " Task: #501",
                     "x Task: #501", "task: #501", "TASK: #501", "Task: 501", "Task:#501", "Task:  #501",
                     "Task: # 501", "Task: #", "Task: #0", "Task: #0501", "Task #501", "Task: #501x",
                     "Task: #501\nTask: #502", "Task: #501\nTask: #501", "Task: #501\n```\nTask: #502\n```"):
            with self.subTest(text=text):
                self.assertIsNone(hookio.task_number(text))


class BootstrapPathTests(HookCase):
    """The library bootstrap in each core: lib/ is found beside the core's real path, not beside a link to it."""

    def test_a_linked_core_loads_the_library_beside_its_real_path(self):
        code = ("import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('core', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(module)\n"
                "print(module.hookio.__file__)\n")
        for core in CORES:
            with self.subTest(core):
                copy = self.copy_hooks(core)
                link = os.path.join(self.tmp, core + "-link")
                os.mkdir(link)
                os.symlink(os.path.join(copy, core), os.path.join(link, core))
                result = self.run_raw(b"", target=[sys.executable, "-I", "-B", "-c", code, os.path.join(link, core)],
                                      timeout=TIMEOUT)
                self.assertEqual((result.code, result.out, result.err),
                                 (0, os.path.join(copy, "lib", "hookio.py") + "\n", ""))

    def test_writes_no_library_bytecode(self):
        code = ("import importlib.util, sys\n"
                "sys.dont_write_bytecode = False\n"
                "spec = importlib.util.spec_from_file_location('__main__', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "try:\n"
                "    spec.loader.exec_module(module)\n"
                "except SystemExit as stop:\n"
                "    sys.exit(stop.code)\n")
        for core in CORES:
            with self.subTest(core):
                copy = self.copy_hooks(core)  # one copy per core, so one core's bytecode can't fail another's row
                result = self.run_raw(json.dumps(PASSING[core]).encode("utf-8"),
                                      target=[sys.executable, "-I", "-c", code, os.path.join(copy, core)],
                                      timeout=TIMEOUT)
                self.assertEqual((result.code, result.err), (0, ""))
                self.assertFalse(os.path.exists(os.path.join(copy, "lib", "__pycache__")))


class BootstrapTests(HookCase):
    """The library bootstrap in session-state and registry-reminder: their fallback output when a library load fails
    (F-T30-2)."""

    def fallbacks(self, broken, note):
        """Both fallback hooks run with lib/hookio.py replaced by broken(path); note(path) is session-state's note
        text."""
        copy = self.copy_hooks()
        broken(os.path.join(copy, "lib", "hookio.py"))
        for core, context in (("session-state.py", "session-state hook couldn't load the context (%s).\n\n%s"
                               % (note(os.path.join(copy, "lib", "hookio.py")), DIRECTIVE)),
                              ("registry-reminder.py", FALLBACK)):
            event = "SessionStart" if core == "session-state.py" else "PostToolUse"
            with self.subTest(core):
                result = self.run_raw(json.dumps(PASSING[core]).encode("utf-8"),
                                      target=[sys.executable, "-I", "-B", os.path.join(copy, core)], timeout=TIMEOUT)
                expected = json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}})
                self.assertEqual((result.code, result.out, result.err), (0, expected + "\n", ""))

    def test_a_missing_hookio_keeps_the_fallback(self):
        self.fallbacks(os.unlink, lambda path: "FileNotFoundError: [Errno 2] No such file or directory: '%s'" % path)

    def test_a_syntax_error_in_hookio_keeps_the_fallback(self):
        def broken(path):
            with open(path, "w") as file:
                file.write("def\n")
        self.fallbacks(broken, lambda path: "SyntaxError: invalid syntax (hookio.py, line 1)")


class SweepTests(HookCase):
    """The hook runners and run_state.py, run under sweep_python(), without -B, in a copy of .claude/: no
    __pycache__."""

    # Every run*.py in this folder but run_hookio.py, which would rerun this row.
    RUNNERS = tuple("../.process/adapters/claude/hooks/tests/" + name for name in sorted(os.listdir(here))
                    if name.startswith("run") and name.endswith(".py") and name != "run_hookio.py")
    RUNNERS += ("scripts/tests/run_state.py",)  # run_set_status.py is left out: its __pycache__ is #424's to fix

    def sweep_python(self, env):
        """The first python3 on env's PATH that writes bytecode by default under -I: it prints "None False" for its
        sys.pycache_prefix and sys.dont_write_bytecode, exits 0 and prints nothing else. Apple's /usr/bin/python3
        (Xcode's 3.9) sets sys.dont_write_bytecode under -I, so the sweep would prove nothing with it (#700). None
        when no python3 on PATH does."""
        for folder in env["PATH"].split(os.pathsep):
            python = shutil.which("python3", path=folder)
            if python and self.bytecode_flags(python, env) == (0, "None False\n", ""):
                return python
        return None

    def bytecode_flags(self, python, env):
        """python's exit code, output and error output for its sys.pycache_prefix and sys.dont_write_bytecode
        under -I."""
        check = self.run_raw(b"", env=env, timeout=TIMEOUT, target=[
            python, "-I", "-c", "import sys; print(sys.pycache_prefix, sys.dont_write_bytecode)"])
        return check.code, check.out, check.err

    def run_runner(self, command, env, quiet=QUIET, timeout=RUNNER_TIMEOUT):
        """Run command with no input, its stdout and stderr in one pipe, in its own process group; a self.Result of
        its exit code, output and run time. A runner that prints nothing for quiet seconds hangs: it's stopped, with
        its process group, for code None and err "the runner printed nothing for <quiet> s". A runner that load only
        slows keeps printing, so it runs on, up to the timeout backstop: then it's stopped the same way, with err
        "the runner didn't finish in <timeout> s". The quiet limit counts from the last output and the timeout from
        the start, whether the pipe is open, at end of file or held by a child. The runner's exit, checked on each
        wake, ends the run with its own code: what is left of its group is killed, and what is left in the pipe is
        read."""
        started = time.monotonic()
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   env=env, cwd=self.tmp, start_new_session=True)
        chunks, err, heard, end = [], "", started, started + timeout
        try:
            with process.stdout, selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while process.poll() is None:
                    now = time.monotonic()
                    if now >= end or now >= heard + quiet:
                        err = ("the runner didn't finish in %s s" % timeout if now >= end
                               else "the runner printed nothing for %s s" % quiet)
                        break
                    wake = min(end, heard + quiet, now + POLL) - now
                    if not selector.get_map():
                        time.sleep(wake)  # At end of file: only the runner's exit or a limit is left to wait for
                    elif selector.select(wake):
                        chunk = os.read(process.stdout.fileno(), 65536)
                        if chunk:
                            chunks.append(chunk)
                            heard = time.monotonic()
                        else:
                            selector.unregister(process.stdout)
                self.stop_group(process.pid)
                if selector.get_map() and selector.select(0):
                    # What the runner printed before it ended: at most one pipe buffer, so one read. More is from a
                    # process outside the group still writing, which more reads could follow without end.
                    chunks.append(os.read(process.stdout.fileno(), 65536))
        except BaseException:
            # An interrupt or a failed wait or read: the group is still the run's to stop and reap
            try:
                self.stop_group(process.pid)
                process.wait(TIMEOUT)
            except (Exception, KeyboardInterrupt):
                pass  # A failed stop or reap never replaces the error the run raised, which follows.
            raise
        code = process.wait()
        out = b"".join(chunks).decode("utf-8", "replace")
        return self.Result(None if err else code, out, err, time.monotonic() - started)

    def test_a_runner_that_keeps_printing_runs_past_the_quiet_limit(self):
        # Odd lines on stderr, where the unittest runners print: either stream keeps the runner going. sh, not
        # python3, so interpreter startup under load doesn't eat into the quiet limit
        code = "for n in 0 1 2 3 4 5 6 7 8 9 10 11; do if [ $((n % 2)) = 1 ]; then echo $n >&2; else echo $n; fi; sleep 1; done"
        done = self.run_runner(["/bin/sh", "-c", code], self.env, quiet=10)
        self.assertEqual((done.code, done.out, done.err), (0, "".join("%d\n" % n for n in range(12)), ""))
        self.assertGreater(done.seconds, 10)

    def test_a_runner_that_prints_nothing_for_the_quiet_limit_is_stopped_with_its_children(self):
        # A quiet limit of 20 s, so python3's startup under load fits before its first line
        done = self.run_runner([sys.executable, "-I", "-c", self.sleeper(False)], self.env, quiet=20)
        self.assertEqual((done.code, done.err), (None, "the runner printed nothing for 20 s"))
        self.assertGreaterEqual(done.seconds, 20)
        self.assertLess(done.seconds, 120)
        self.assertTrue(self.gone(int(done.out)), "the runner's child sleep is still running")

    def test_a_runner_stopped_returns_while_a_process_outside_its_group_holds_the_pipe(self):
        done = self.run_runner([sys.executable, "-I", "-c", self.sleeper(True)], self.env, quiet=20)
        self.addCleanup(self.stop, int(done.out))
        self.assertEqual((done.code, done.err), (None, "the runner printed nothing for 20 s"))
        self.assertLess(done.seconds, 120)

    def sleeper(self, own_session):
        """Code for a runner that prints its child sleep's pid, then waits for it; with own_session, the sleep is in
        a session of its own, outside the runner's process group."""
        return ("import subprocess\nchild = subprocess.Popen(['sleep', '600'], start_new_session=%s)\n"
                "print(child.pid, flush=True)\nchild.wait()\n" % own_session)

    def gone(self, pid):
        """True once pid no longer exists, within 10 s; it's stopped at cleanup either way."""
        self.addCleanup(self.stop, pid)
        end = time.monotonic() + 10
        while time.monotonic() < end:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.1)
        return False

    def stop(self, pid):
        """Stops pid, if it still runs."""
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # It already exited between the check and the kill, so there is nothing left to stop.

    def stop_group(self, group):
        """Stops what is left of process group group, if anything."""
        try:
            os.killpg(group, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # The group is gone, or only its exited, unreaped leader is left (macOS EPERM): nothing to stop.

    def test_a_runner_that_closes_its_output_and_runs_on_is_stopped(self):
        # Both streams closed, so the pipe reads end of file while the runner still runs: each limit still holds
        for quiet, timeout, err in ((2, RUNNER_TIMEOUT, "the runner printed nothing for 2 s"),
                                    (QUIET, 2, "the runner didn't finish in 2 s")):
            with self.subTest(quiet=quiet, timeout=timeout):
                group = self.pid_file("group-%d" % quiet)
                command = ["/bin/sh", "-c", 'echo $$ > "$1"; exec 1>&- 2>&-; exec sleep 600', "sh", group]
                box, cpu = {}, time.process_time()
                worker = threading.Thread(daemon=True, target=lambda: box.update(
                    done=self.run_runner(command, self.env, quiet=quiet, timeout=timeout)))
                worker.start()
                self.addCleanup(worker.join, 10)  # After the sleep below is stopped, so the run ends either way
                pid = self.written_pid(group)
                self.addCleanup(self.stop, pid)
                worker.join(60)
                self.assertIn("done", box, "the runner wasn't stopped in 60 s")
                self.assertEqual((box["done"].code, box["done"].err), (None, err))
                self.assertGreaterEqual(box["done"].seconds, 2)
                self.assertLess(time.process_time() - cpu, 1, "the wait after end of file spun")
                self.assertTrue(self.gone(pid), "the runner's sleep is still running")

    def test_a_runner_that_exits_leaves_nothing_of_its_group_running(self):
        # The background child closes its own output, so the pipe reads end of file when the runner exits
        child = self.pid_file("child")
        command = ["/bin/sh", "-c", '(exec 1>&- 2>&-; exec sleep 600) & echo $! > "$1"; exit 0', "sh", child]
        done = self.run_runner(command, self.env, quiet=10, timeout=60)
        pid = self.written_pid(child)
        self.addCleanup(self.stop, pid)
        self.assertEqual((done.code, done.out, done.err), (0, "", ""))
        self.assertTrue(self.gone(pid), "the runner's background sleep is still running")

    def test_a_runner_that_exits_while_its_child_holds_the_pipe_returns_its_own_result(self):
        # The background sleep keeps the pipe open after the runner exits, so only the runner's exit ends the run
        for code in (7, 0):
            with self.subTest(code=code):
                child = self.pid_file("child-%d" % code)
                command = ["/bin/sh", "-c", 'sleep 600 & echo $! > "$1"; printf kept; exit "$2"', "sh", child,
                           str(code)]
                done = self.run_runner(command, self.env, quiet=10, timeout=60)
                pid = self.written_pid(child)
                self.addCleanup(self.stop, pid)
                self.assertEqual((done.code, done.out, done.err), (code, "kept", ""))
                self.assertLess(done.seconds, 5, "the runner's exit wasn't seen until the quiet limit")
                self.assertTrue(self.gone(pid), "the runner's background sleep is still running")

    def test_the_quiet_limit_counts_from_the_last_output(self):
        # The runner closes its output 4 s after its last line: end of file doesn't restart the 5 s quiet limit
        group = self.pid_file("group")
        command = ["/bin/sh", "-c", 'printf marker; echo $$ > "$1"; sleep 4; exec 1>&- 2>&-; exec sleep 600', "sh",
                   group]
        done = self.run_runner(command, self.env, quiet=5, timeout=60)
        pid = self.written_pid(group)
        self.addCleanup(self.stop, pid)
        self.assertEqual((done.code, done.out, done.err), (None, "marker", "the runner printed nothing for 5 s"))
        self.assertGreaterEqual(done.seconds, 5)
        self.assertLess(done.seconds, 8)

    def test_a_runner_that_exits_as_it_is_stopped_still_gives_a_result(self):
        # The kill is held until the runner has exited, unreaped, where macOS's killpg refuses with EPERM
        exited = self.pid_file("exited")
        kill = os.killpg

        def late_kill(group, signal_number):
            self.written_pid(exited)
            time.sleep(0.5)
            kill(group, signal_number)

        command = ["/bin/sh", "-c", 'exec 1>&- 2>&-; sleep 1; echo $$ > "$1"; exit 0', "sh", exited]
        with unittest.mock.patch.object(os, "killpg", late_kill):
            done = self.run_runner(command, self.env, quiet=0.2, timeout=60)
        self.assertEqual((done.code, done.out, done.err), (None, "", "the runner printed nothing for 0.2 s"))

    def test_a_runner_s_last_output_is_kept_when_its_exit_is_seen_first(self):
        popen = subprocess.Popen
        for before_first_poll in (True, False):
            with self.subTest(before_first_poll=before_first_poll):
                child = None
                blocking_waits = []

                def finish_child():
                    child.stdin.close()
                    child.wait(timeout=TIMEOUT)

                def start(command, **options):
                    nonlocal child
                    options["stdin"] = subprocess.PIPE
                    child = popen(command, **options)
                    if before_first_poll:
                        finish_child()
                    return child

                class LateSelector(selectors.DefaultSelector):
                    def select(self, timeout=None):
                        blocking_waits.append(timeout != 0)
                        # Keep the real final pipe drain after run_runner observes exit (run_hookio.py:471-493).
                        if timeout == 0:
                            return super().select(timeout)
                        finish_child()
                        return []

                command = ["/bin/sh", "-c", "read -r release; printf late; exit 3"]
                with unittest.mock.patch.object(subprocess, "Popen", start), \
                        unittest.mock.patch.object(selectors, "DefaultSelector", LateSelector):
                    done = self.run_runner(command, self.env, quiet=10, timeout=60)
                self.assertEqual((done.code, done.out, done.err), (3, "late", ""))
                self.assertEqual(blocking_waits, [False] if before_first_poll else [True, False])

    def test_an_error_while_a_runner_runs_stops_its_group_and_propagates(self):
        for error in (OSError(errno.EMFILE, "Too many open files"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                group = self.pid_file("group-%s" % type(error).__name__)
                raised = self.raise_in_select(error, group)
                pid = self.written_pid(group)
                self.assertIs(raised, error)
                self.assertTrue(self.gone(pid), "the runner's sleep is still running")

    def test_an_error_in_the_cleanup_never_replaces_the_runner_s_error(self):
        # Each step of the stop and reap after the error fails in turn
        for step, target, name, failure in (("kill", os, "killpg", OSError(errno.EINVAL, "Invalid argument")),
                                            ("interrupted kill", os, "killpg", KeyboardInterrupt()),
                                            ("reap", subprocess.Popen, "wait", ChildProcessError(errno.ECHILD, "x"))):
            with self.subTest(step=step):
                error = OSError(errno.EMFILE, "Too many open files")
                with unittest.mock.patch.object(target, name, side_effect=failure):
                    raised = self.raise_in_select(error, self.pid_file("group-%s" % step))
                self.assertIs(raised, error)

    def test_a_stop_that_leaves_the_runner_running_waits_for_it_a_bounded_time(self):
        # A kill that stops nothing: the reap gives up after the hook timeout, and the run's error still follows
        error, box = OSError(errno.EMFILE, "Too many open files"), {}

        def run():
            with unittest.mock.patch.object(os, "killpg"):
                box["raised"] = self.raise_in_select(error, self.pid_file("group"))

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 10)  # After the sleep is stopped at cleanup, so the reap ends either way
        worker.join(60)
        self.assertIn("raised", box, "the reap didn't give up in 60 s")
        self.assertIs(box["raised"], error)

    def raise_in_select(self, error, group):
        """What run_runner raised on a runner that writes its pid to group and sleeps, when its first wait raises
        error once that pid is written; the sleep is stopped at cleanup either way."""
        test = self

        class FailingSelector(selectors.DefaultSelector):
            def select(self, timeout=None):
                test.addCleanup(test.stop, test.written_pid(group))
                raise error

        command = ["/bin/sh", "-c", 'echo $$ > "$1"; exec sleep 600', "sh", group]
        with unittest.mock.patch.object(selectors, "DefaultSelector", FailingSelector):
            try:
                self.run_runner(command, self.env, quiet=10, timeout=60)
            except (Exception, KeyboardInterrupt) as caught:
                return caught
        return None

    def pid_file(self, name):
        """A path named name for a runner's pid file, in a folder of the temp folder whose name holds a space."""
        folder = os.path.join(self.tmp, "with space")
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, name)

    def written_pid(self, path):
        """The pid a runner wrote, with a newline, to path, within 10 s."""
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if os.path.exists(path):
                with open(path) as file:
                    text = file.read()
                if text.endswith("\n"):
                    return int(text)
            time.sleep(0.1)
        raise self.failureException("the runner wrote no pid to %s in 10 s" % path)

    def test_a_runner_that_prints_past_the_timeout_is_stopped(self):
        code = "while :; do echo line; sleep 1; done"
        done = self.run_runner(["/bin/sh", "-c", code], self.env, quiet=10, timeout=5)
        self.assertEqual((done.code, done.err), (None, "the runner didn't finish in 5 s"))
        self.assertGreaterEqual(done.seconds, 5)
        self.assertLess(done.seconds, 60)

    def run_py(self, hook, cases=None):
        """run.py, with run_message_times.py, copied to the temp folder's tests/ beside cases-a.json holding cases
        (none: no case file), run on hook; a self.Result."""
        tests = os.path.join(self.tmp, "tests")
        os.mkdir(tests)
        for name in ("run.py", "run_message_times.py"):
            shutil.copy(os.path.join(here, name), os.path.join(tests, name))
        if cases is not None:
            with open(os.path.join(tests, "cases-a.json"), "w") as file:
                json.dump(cases, file)
        return self.run_raw(b"", target=[sys.executable, "-I", "-B", os.path.join(tests, "run.py"), hook], timeout=600)

    def write_hook(self, body):
        """An executable sh script of body in the temp folder; its path."""
        path = os.path.join(self.tmp, "hook.sh")
        with open(path, "w") as file:
            file.write("#!/bin/sh\n" + body + "\n")
        os.chmod(path, 0o755)
        return path

    def test_run_py_prints_a_line_every_100_cases_of_a_file(self):
        # run.py's matrix file holds 2427 cases: one line for all of them would leave it quiet for minutes under load
        done = self.run_py(self.write_hook("exit 0"), [["pass", "ls", "row %d" % n] for n in range(250)])
        self.assertEqual(done.out.splitlines()[:3], ["cases-a.json: 100 of 250 cases", "cases-a.json: 200 of 250 cases",
                                                     "cases-a.json: 250 cases, 0 mismatches"])

    def deadline_lines(self, done):
        """run.py's deadline row lines in done's output."""
        return [line for line in done.out.splitlines() if "deadline" in line]

    def core_copy(self, line):
        """A copy of the hooks in the temp folder whose no-scripted-replace.py has line in place of its DEADLINE
        line; the copy's no-scripted-replace.sh."""
        copy = os.path.join(self.tmp, "hooks")
        shutil.copytree(hooks, copy, ignore=shutil.ignore_patterns("__pycache__", "tests"))
        core = os.path.join(copy, "no-scripted-replace.py")
        with open(core) as file:
            text = file.read()
        self.assertEqual(text.count("DEADLINE = time.monotonic() + 2.0\n"), 1)
        with open(core, "w") as file:
            file.write(text.replace("DEADLINE = time.monotonic() + 2.0\n", line + "\n"))
        return os.path.join(copy, "no-scripted-replace.sh")

    def test_run_py_s_deadline_row_passes_a_hook_that_waits(self):
        # 4 s asleep after the deadline is set stands in for load: it isn't work, so it mustn't count (#1260)
        done = self.run_py(self.core_copy("DEADLINE = time.monotonic() + 2.0\ntime.sleep(4)"))
        lines = self.deadline_lines(done)
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(lines[0], r"^40M-character command past the deadline: exit 2 in [0-4]\.\d\d s of CPU$")

    def test_run_py_s_deadline_row_fails_a_hook_past_its_deadline(self):
        # The 10 s row sleeps 9 s first, as a loaded machine leaves a hook little CPU: a deadline on elapsed time
        # would leave it about 1 s of work, under the bound (#1260)
        for line in ("DEADLINE = time.monotonic() + 10.0\ntime.sleep(9)", "DEADLINE = time.monotonic() + 30.0"):
            with self.subTest(line=line):
                shutil.rmtree(os.path.join(self.tmp, "hooks"), ignore_errors=True)
                shutil.rmtree(os.path.join(self.tmp, "tests"), ignore_errors=True)
                done = self.run_py(self.core_copy(line))
                lines = self.deadline_lines(done)
                self.assertTrue(lines and lines[0].startswith(
                    "MISMATCH deadline: expected exit 2 in under 5 s of CPU, got "), lines)

    def fake_pythons(self, *bodies):
        """A PATH of one folder per body, each holding a python3 shell script that runs it; its folders' python3
        paths and the PATH."""
        pythons = []
        for body in bodies:
            pythons.append(os.path.join(tempfile.mkdtemp(dir=self.tmp), "python3"))
            with open(pythons[-1], "w") as file:
                file.write("#!/bin/sh\n" + body + "\n")
            os.chmod(pythons[-1], 0o755)
        return pythons, os.pathsep.join(os.path.dirname(python) for python in pythons)

    def test_the_sweep_python_is_the_first_on_path_that_writes_bytecode(self):
        writes = "echo 'None False'"
        rows = (("Apple's -I", "echo 'None True'"), ("a pycache_prefix", "echo '/cache False'"),
                ("a failing exit", writes + "; exit 1"), ("other output", "echo noise >&2; " + writes),
                ("no python3", writes))
        for name, body in rows:
            with self.subTest(name):
                pythons, path = self.fake_pythons(body, writes, writes)
                if name == "no python3":
                    os.unlink(pythons[0])
                self.assertEqual(self.sweep_python({"PATH": path}), pythons[1])

    def test_no_sweep_python_on_path_is_none(self):
        _, path = self.fake_pythons("echo 'None True'", "echo 'None False'; exit 1")
        self.assertIsNone(self.sweep_python({"PATH": path}))

    def test_the_runners_include_todays_runners(self):
        adapter = "../.process/adapters/claude/hooks/tests/"
        today = {adapter + "run.py", adapter + "run_brief_checked.py", adapter + "run_guardrail_integrity.py",
                 adapter + "run_launch.py", adapter + "run_message_times.py", adapter + "run_registry_reminder.py",
                 adapter + "run_session_state.py", adapter + "run_times.py", "scripts/tests/run_state.py"}
        self.assertEqual(today - set(self.RUNNERS), set())

    def test_the_runners_leave_no_bytecode(self):
        # TMPDIR outside the sweep repository, so a runner's "not a repository" folder isn't inside one
        env = {"PATH": os.environ.get("PATH", ""), "HOME": self.tmp, "TMPDIR": self.tmp, "GIT_CONFIG_NOSYSTEM": "1"}
        python = self.sweep_python(env)
        self.assertIsNotNone(python, "no python3 on PATH writes bytecode by default: %s" % env["PATH"])
        self.assertEqual(self.bytecode_flags(python, env), (0, "None False\n", ""), python)
        # Its folder first, so the hooks the runners start run under it too, not Apple's slower stub (#700)
        env["PATH"] = os.path.dirname(python) + os.pathsep + env["PATH"]
        sweep = os.path.join(self.tmp, "sweep")
        copy = os.path.join(sweep, ".claude")
        repository = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(hooks))))
        shutil.copytree(os.path.join(repository, ".claude"), copy, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        # The runners read the kit beside the hooks (set_status.py, commit-check, project.json, its schema and notes),
        # so the sweep repository holds the whole kit, less its large evidence folders and bytecode.
        shutil.copytree(os.path.join(repository, ".process"), os.path.join(sweep, ".process"), symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__", "evidence", "verification", "sql-pair"))
        # run_reply_times.py's InstructionRuleTests read the repository's instructions and run the mirror check over
        # them and the Copilot files (#2315), so the sweep repository holds those too.
        for name in ("CLAUDE.md", "AGENTS.md"):
            shutil.copy2(os.path.join(repository, name), os.path.join(sweep, name))
        shutil.copytree(os.path.join(repository, ".github"), os.path.join(sweep, ".github"), symlinks=True)
        self.commit_fixture(sweep, env)  # run_launch.py reads the committed file modes
        for runner in self.RUNNERS:  # one after another: run.py has timing bounds that load can break
            # -u, so each line reaches the quiet limit's pipe as it's printed (#1260); it doesn't change bytecode
            done = self.run_runner([python, "-I", "-u", os.path.join(copy, runner)], env)
            self.assertEqual(done.code, 0, (runner, done.out[-2000:], done.err))
        found = [os.path.relpath(folder, sweep) for folder, names, _ in os.walk(sweep) if "__pycache__" in names]
        self.assertEqual(found, [])


class GuardrailTests(HookCase):
    """guardrail-integrity, run from a committed copy of the hooks, reports a changed library file (#483)."""

    def test_a_changed_library_file_stops_the_session(self):
        copy = os.path.join(self.project, ".claude", "hooks")
        shutil.copytree(hooks, copy, ignore=shutil.ignore_patterns("__pycache__", "tests"))
        env = dict(self.env, GIT_CONFIG_NOSYSTEM="1")
        self.commit_fixture(self.project, env)
        data = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {}}).encode("utf-8")
        target = [os.path.join(copy, "guardrail-integrity.sh")]
        quiet = self.run_raw(data, env=env, target=target, timeout=TIMEOUT)
        self.assertEqual((quiet.code, quiet.out, quiet.err), (0, "", ""))
        with open(os.path.join(copy, "lib", "hookio.py"), "a") as file:
            file.write("# changed\n")
        result = self.run_raw(data, env=env, target=target, timeout=TIMEOUT)
        self.assertEqual((result.code, result.err), (0, ""))
        self.assertNotEqual(result.out, "", "the hook printed nothing")
        value = json.loads(result.out)
        self.assertIs(value["continue"], False)
        self.assertIn("1 guardrail file differs from HEAD: .claude/hooks/lib/hookio.py (modified)",
                      value["stopReason"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
