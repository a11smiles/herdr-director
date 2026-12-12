"""Tests for ../lib/rows.py (#485), the STATE.md row format that ../../scripts/state.py loads, and for state.py's
library bootstrap. Each TestCase class covers one function, named in its docstring. Library rows test only the
library's own contract (F-ALL-5): state.sh's command behavior stays in ../../scripts/tests/run_state.py. Copies go in
a fresh temporary folder, never the live repository.

Usage: python3 -I -B run_rows.py
"""
import contextlib
import fcntl
import importlib.util
import os
import shutil
import sys
import types
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
hooks = os.path.dirname(here)
scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(hooks)))), ".claude", "scripts")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("library", os.path.join(hooks, "lib", "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
rows = library.load("rows")
spec = importlib.util.spec_from_file_location("run_hookio", os.path.join(here, "run_hookio.py"))
run_hookio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_hookio)

SLUGS = ("session", "stack", "running", "retired", "queue", "next", "pointers")
EMPTY = ("# State\n\n## Session start\n\n## Stack heads\n\n## Running agents\n\n## Retired agents\n\n## Decision queue\n"
         "\n## Next step\n\n## Pointers\n")
QUEUE_HEADER = ["| ID | Decision | Default | If approved | Who |", "|---|---|---|---|---|"]
# Every name state.py takes from rows.py (F-T32-1); open_pr.py, preflight.py and status_report.py use some of them.
MOVED = ("TITLE", "SECTIONS", "COLUMNS", "MAX_LINES", "HEADING", "read_state", "load", "strip_blank", "render",
         "capped", "cell", "header", "table", "put_table", "replace_file", "unwritable", "Failure", "UsageError",
         "Refused", "locked", "Timeout")
TIMEOUT = 10


def empty():
    return {slug: [] for slug in SLUGS}


def load_state():
    """../../scripts/state.py as a new module object; it runs nothing at import."""
    spec = importlib.util.spec_from_file_location("state", os.path.join(scripts, "state.py"))
    state = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(state)
    return state


class HookCase(run_hookio.HookCase):
    prefix = "kit-rows-"

    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.project, "STATE.md")  # the base class leaves project/ empty

    def write(self, data):
        with open(self.path, "wb") as f:
            f.write(data)

    def read(self):
        with open(self.path, "rb") as f:
            return f.read()


class ModuleTests(unittest.TestCase):
    """lib/rows.py itself: the fixed format, and it isn't registered in sys.modules."""

    def test_holds_the_fixed_title_sections_columns_and_cap(self):
        self.assertEqual((rows.TITLE, rows.MAX_LINES), ("# State", 60))
        self.assertEqual(rows.SECTIONS, (("session", "Session start"), ("stack", "Stack heads"),
                                         ("running", "Running agents"), ("retired", "Retired agents"),
                                         ("queue", "Decision queue"), ("next", "Next step"), ("pointers", "Pointers")))
        self.assertEqual(rows.COLUMNS, {"stack": ("Branch", "SHA", "PR"), "running": ("ID", "Role", "Task", "Since"),
                                        "retired": ("ID", "Role", "Task", "Since", "Stopped"),
                                        "queue": ("ID", "Decision", "Default", "If approved", "Who")})
        self.assertFalse(any(value is rows for value in sys.modules.values()))

    def test_heading_matches_only_one_or_two_hashes_then_a_space_or_the_end(self):
        for line, matched in (("# a", True), ("## a", True), ("#", True), ("##\tb", True), ("### a", False),
                              ("#a", False), (" # a", False), ("a", False)):
            with self.subTest(line=line):
                self.assertEqual(bool(rows.HEADING.match(line)), matched)


class ReadStateTests(HookCase):
    """rows.read_state: the file's UTF-8 text, None when it's missing, or Failure."""

    def test_a_missing_file_is_none_and_a_file_is_its_text(self):
        self.assertIsNone(rows.read_state(self.path))
        self.write("café\n".encode("utf-8"))
        self.assertEqual(rows.read_state(self.path), "café\n")

    def test_a_file_that_cant_be_read_or_isnt_utf8_is_a_failure(self):
        folder = os.path.join(self.tmp, "folder")
        os.mkdir(folder)
        self.write(b"\xff\n")
        for path in (self.path, folder):
            with self.subTest(path=path):
                with self.assertRaisesRegex(rows.Failure, "^can't read %s: .+; fix it by hand$" % path):
                    rows.read_state(path)


class LoadTests(HookCase):
    """rows.load: {slug: body lines} for the file, the empty template when it's missing, or Failure."""

    def test_a_missing_file_is_the_empty_template(self):
        self.assertEqual(rows.load(self.path), empty())

    def test_each_section_is_its_body_without_blank_edges(self):
        self.write(b"# State\n\n## Session start\n\ns1\n\ns2\n\n## Stack heads\n## Running agents\n\n## Retired agents"
                   b"\n## Decision queue\n## Next step\nn\n## Pointers\n\np\n")
        self.assertEqual(rows.load(self.path), dict(empty(), session=["s1", "", "s2"], next=["n"], pointers=["p"]))

    def test_a_file_without_the_fixed_layout_is_a_failure(self):
        layout = ("doesn't have the fixed title and sections (Session start, Stack heads, Running agents, Retired "
                  "agents, Decision queue, Next step, Pointers)")
        for data, message in ((EMPTY.replace("# State", "# Other").encode(), layout),
                              (EMPTY.replace("## Pointers\n", "").encode(), layout), (b"", layout),
                              (EMPTY.replace("# State\n", "# State\nx\n").encode(), "has text between the title and "
                               "the first section")):
            with self.subTest(data=data):
                self.write(data)
                with self.assertRaises(rows.Failure) as raised:
                    rows.load(self.path)
                self.assertEqual(str(raised.exception), "%s %s; fix it by hand" % (self.path, message))


class StripBlankTests(unittest.TestCase):
    """rows.strip_blank: the lines without blank lines at either end."""

    def test_drops_blank_lines_only_at_the_ends(self):
        for lines, expected in ((["", " ", "a", "", "b", "\t", ""], ["a", "", "b"]), (["", " "], []), ([], [])):
            with self.subTest(lines=lines):
                self.assertEqual(rows.strip_blank(lines), expected)


class RenderTests(unittest.TestCase):
    """rows.render: the title, then each section's heading and body, in order, one blank line apart."""

    def test_writes_the_title_and_each_section_in_order(self):
        self.assertEqual(rows.render(empty()), EMPTY)
        self.assertEqual(rows.render(dict(empty(), stack=["s"], pointers=["p", "q"])),
                         EMPTY.replace("## Stack heads\n", "## Stack heads\ns\n") + "p\nq\n")


class CappedTests(unittest.TestCase):
    """rows.capped: the rendered text, or Refused when it's longer than MAX_LINES lines."""

    def test_the_cap_itself_passes(self):
        # The empty template is 15 lines, so a 45-line body makes 60.
        sections = dict(empty(), next=["n"] * 45)
        self.assertEqual(rows.capped(sections), EMPTY.replace("## Next step\n", "## Next step\n" + "n\n" * 45))

    def test_over_the_cap_is_refused_naming_the_longest_section(self):
        with self.assertRaises(rows.Refused) as raised:
            rows.capped(dict(empty(), stack=["s"], next=["n"] * 45))
        self.assertEqual(str(raised.exception), "STATE.md would be 61 lines; the cap is 60. Shorten a section with "
                                                "set-section first (the longest is Next step, 45 lines).")


class CellTests(unittest.TestCase):
    """rows.cell: a one-line UTF-8 table value, or UsageError."""

    def test_returns_a_one_line_value(self):
        self.assertEqual(rows.cell(" A b Café "), " A b Café ")

    def test_refuses_an_empty_value_a_pipe_or_a_line_break(self):
        for value in ("", "a|b", "a\nb", "a\rb", "a\x85b", "a b", "a\n"):
            with self.subTest(value=value):
                with self.assertRaises(rows.UsageError) as raised:
                    rows.cell(value)
                self.assertEqual(str(raised.exception), "a table value can't be empty or hold a pipe or a line "
                                                        "break: %r" % value)

    def test_refuses_text_that_isnt_utf8(self):
        with self.assertRaises(rows.UsageError) as raised:
            rows.cell("a\udcff")
        self.assertEqual(str(raised.exception), "a table value must be UTF-8 text: 'a\\udcff'")


class HeaderTests(unittest.TestCase):
    """rows.header: the two header lines of a table section."""

    def test_names_each_tables_columns(self):
        self.assertEqual(rows.header("stack"), ["| Branch | SHA | PR |", "|---|---|---|"])
        self.assertEqual(rows.header("queue"), QUEUE_HEADER)


class TableTests(unittest.TestCase):
    """rows.table: a table section's rows as lists of cells, or Failure for a body this format didn't write."""

    def test_an_empty_body_has_no_rows(self):
        self.assertEqual(rows.table(empty(), "queue"), [])

    def test_reads_each_row_as_its_cells(self):
        sections = dict(empty(), queue=QUEUE_HEADER + ["| q1 | d | x | y | me |", "| q2 | e | - | - | you |"])
        self.assertEqual(rows.table(sections, "queue"), [["q1", "d", "x", "y", "me"], ["q2", "e", "-", "-", "you"]])

    def test_a_body_this_format_didnt_write_is_a_failure(self):
        for body, message in ((["text"], "^the queue section isn't a table this script wrote; fix it with "
                                         "set-section$"),
                              (QUEUE_HEADER + ["| q1 | d | x | y |"], "^the queue section has a row that isn't a "
                               "table row this script wrote: '\\| q1 \\| d \\| x \\| y \\|'; fix it with set-section$"),
                              (QUEUE_HEADER + ["q1 | d | x | y | me |"], "has a row that isn't"),
                              (QUEUE_HEADER + ["| q1 | d | x | y | me"], "has a row that isn't")):
            with self.subTest(body=body):
                with self.assertRaisesRegex(rows.Failure, message):
                    rows.table(dict(empty(), queue=body), "queue")


class PutTableTests(unittest.TestCase):
    """rows.put_table: the section becomes the header and the rows, or empty when there are none."""

    def test_writes_the_header_and_each_row_or_nothing(self):
        sections = dict(empty(), queue=["old"])
        rows.put_table(sections, "queue", [["q1", "d", "x", "y", "me"]])
        self.assertEqual(sections, dict(empty(), queue=QUEUE_HEADER + ["| q1 | d | x | y | me |"]))
        rows.put_table(sections, "queue", [])
        self.assertEqual(sections, empty())


class UnwritableTests(unittest.TestCase):
    """rows.unwritable: the Failure for a path that can't be written."""

    def test_names_the_path_and_the_error(self):
        failure = rows.unwritable("/p/STATE.md", OSError("no"))
        self.assertIs(type(failure), rows.Failure)
        self.assertEqual(str(failure), "can't write /p/STATE.md: no; STATE.md is unchanged")


class ReplaceFileTests(HookCase):
    """rows.replace_file: the text written to a temporary file beside the path and renamed over it; on any failure
    the temporary file is removed and the path is left as it was."""

    def test_replaces_the_file_and_leaves_no_temporary_file(self):
        self.write(b"old\n")
        rows.replace_file(self.path, "new café\n")
        self.assertEqual((self.read(), os.listdir(self.project)), ("new café\n".encode("utf-8"), ["STATE.md"]))

    def test_a_folder_that_cant_be_written_is_a_failure_and_unchanged(self):
        self.write(b"old\n")
        os.chmod(self.project, 0o500)
        self.addCleanup(os.chmod, self.project, 0o700)
        with self.assertRaisesRegex(rows.Failure, "^can't write %s: .+; STATE.md is unchanged$" % self.path):
            rows.replace_file(self.path, "new\n")
        self.assertEqual((self.read(), os.listdir(self.project)), (b"old\n", ["STATE.md"]))

    def test_an_interrupt_removes_the_temporary_file(self):
        self.write(b"old\n")
        with unittest.mock.patch.object(rows.os, "replace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                rows.replace_file(self.path, "new\n")
        self.assertEqual((self.read(), os.listdir(self.project)), (b"old\n", ["STATE.md"]))


class LockedTests(HookCase):
    """rows.locked: the exclusive flock on <path>.lock. timeout None is one blocking flock; a number tries
    LOCK_EX|LOCK_NB at once, then again every 0.05 s, and once time.monotonic() reaches the start plus the timeout it
    raises Timeout before the body runs, so nothing is written."""

    def lock_with(self, timeout, busy, *clock):
        """locked(self.path, timeout) with a fake fcntl whose first busy tries find the lock held, and a fake time
        whose monotonic() returns clock in turn; the body writes STATE.md. Returns (the (file, operation) flock calls,
        the sleeps, whether the body ran, the error raised or None). The 11th sleep raises RuntimeError, so a loop
        that never gives up fails instead of hanging."""
        calls, sleeps, ran = [], [], []

        def flock(f, operation):
            calls.append((f.name, operation))
            if len(calls) <= busy:
                raise BlockingIOError(35, "Resource temporarily unavailable")

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) > 10:
                raise RuntimeError("still retrying after 10 sleeps")
        fake_time = run_hookio.fake_time(*clock)
        fake_time.sleep = sleep
        fake_fcntl = types.SimpleNamespace(LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB, flock=flock)
        try:
            with rows.locked(self.path, timeout, fcntl=fake_fcntl, time=fake_time):
                ran.append(True)
                rows.replace_file(self.path, "written\n")
        except (rows.Timeout, RuntimeError) as error:
            return calls, sleeps, ran, error
        return calls, sleeps, ran, None

    def test_no_timeout_is_one_blocking_flock_on_the_lock_file(self):
        self.assertEqual(self.lock_with(None, 0, 0.0), ([(self.path + ".lock", fcntl.LOCK_EX)], [], [True], None))
        self.assertEqual(self.read(), b"written\n")

    def test_a_timeout_tries_at_once_then_every_0_05_s_without_blocking(self):
        nonblocking = (self.path + ".lock", fcntl.LOCK_EX | fcntl.LOCK_NB)
        for timeout, busy, clock, calls, sleeps in ((0, 0, (5.0,), 1, []), (0.5, 1, (0.0, 0.25), 2, [0.05]),
                                                    (0.5, 2, (0.0, 0.25, 0.25), 3, [0.05, 0.05])):
            with self.subTest(timeout=timeout, busy=busy):
                self.assertEqual(self.lock_with(timeout, busy, *clock), ([nonblocking] * calls, sleeps, [True], None))

    def test_past_the_timeout_raises_timeout_before_the_body_and_writes_nothing(self):
        nonblocking = (self.path + ".lock", fcntl.LOCK_EX | fcntl.LOCK_NB)
        for timeout, clock, calls, sleeps in ((0.5, (0.0, 0.25, 0.5), 2, [0.05]), (0, (5.0,), 1, []),
                                              (0.5, (0.0, 0.75), 1, [])):
            with self.subTest(timeout=timeout, clock=clock):
                tried, slept, ran, error = self.lock_with(timeout, 99, *clock)
                self.assertEqual((tried, slept, ran, type(error)), ([nonblocking] * calls, sleeps, [], rows.Timeout))
                self.assertEqual(str(error), "%s.lock is held by another writer; gave up after %s s"
                                 % (self.path, timeout))
                self.assertFalse(os.path.exists(self.path))


class StateMainLockTests(HookCase):
    """state.main: a write holds rows.locked with timeout None, today's blocking wait, so state.sh has no timeout
    exit code (F-T32-3)."""

    def test_a_write_takes_the_lock_with_no_timeout(self):
        state = load_state()
        calls = []
        real = state.locked

        @contextlib.contextmanager
        def recording(*args, **kwargs):
            calls.append((args, kwargs))
            with real(*args, **kwargs):
                yield
        state.locked = recording
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.project}):
            self.assertEqual(state.main(["queue-add", "q1", "d", "x", "y", "me"]), 0)
        self.assertEqual(calls, [((os.path.join(self.project, ".plans", "STATE.md"), None), {})])


class StateBootstrapTests(HookCase):
    """state.py's library bootstrap: it re-binds each moved name from lib/rows.py, takes project_dir from hookio,
    finds lib/ beside its real path, not beside a link to it, and writes no lib/__pycache__."""

    def copy_state(self, name):
        """A copy of lib/ at <name>/.claude/hooks/lib and of state.py at <name>/.claude/scripts; returns state.py's
        path in it."""
        run_hookio.HookCase.copy_hooks(self, os.path.join(name, ".claude", "hooks"))
        os.mkdir(os.path.join(self.tmp, name, ".claude", "scripts"))
        return shutil.copy(os.path.join(scripts, "state.py"), os.path.join(self.tmp, name, ".claude", "scripts"))

    def test_rebinds_each_moved_name_and_takes_project_dir_from_hookio(self):
        state = load_state()
        for name in MOVED:
            with self.subTest(name=name):
                self.assertIs(getattr(state, name), getattr(state.rows_library, name))
        self.assertEqual(state.rows_library.__file__, os.path.join(hooks, "lib", "rows.py"))
        # Not bound as `rows` (a local name in state.py), and nothing it loads is registered in sys.modules.
        self.assertNotIn("rows", vars(state))
        self.assertFalse(any(value is state.rows_library or value is state.hookio or value is state.library
                             for value in sys.modules.values()))
        calls = []
        state.hookio = types.SimpleNamespace(project_dir=lambda *args: calls.append(args) or "/project")
        self.assertEqual((state.project_dir(), calls), ("/project", [(state.__file__, state.os)]))

    def test_a_linked_state_loads_the_library_beside_its_real_path(self):
        code = ("import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('state', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(module)\n"
                "print(module.rows_library.__file__, module.hookio.__file__)\n")
        real = self.copy_state("real")
        link = os.path.join(self.tmp, "link")
        os.mkdir(link)
        os.symlink(real, os.path.join(link, "state.py"))
        result = self.run_raw(b"", target=[sys.executable, "-I", "-B", "-c", code, os.path.join(link, "state.py")],
                              timeout=TIMEOUT)
        lib = os.path.join(self.tmp, "real", ".claude", "hooks", "lib")
        self.assertEqual((result.code, result.out, result.err),
                         (0, "%s %s\n" % (os.path.join(lib, "rows.py"), os.path.join(lib, "hookio.py")), ""))

    def test_writes_no_library_bytecode(self):
        code = ("import importlib.util, sys\n"
                "sys.dont_write_bytecode = False\n"
                "spec = importlib.util.spec_from_file_location('state', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(module)\n")
        path = self.copy_state("copy")
        result = self.run_raw(b"", target=[sys.executable, "-I", "-c", code, path], timeout=TIMEOUT)
        self.assertEqual((result.code, result.out, result.err), (0, "", ""))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "copy", ".claude", "hooks", "lib", "__pycache__")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
