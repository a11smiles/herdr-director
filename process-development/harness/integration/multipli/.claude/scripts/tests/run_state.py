"""Tests for ../state.sh. Each test runs the script with CLAUDE_PROJECT_DIR set to a fresh temporary directory, and
with the fake `gh` (fake-gh/) first on PATH, so no test touches the live repository or GitHub. Each TestCase class
covers one function of state.py, named in its docstring.

Usage: python3 -I run_state.py [path/to/state.sh]   (default: ../state.sh)
"""
import collections
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..", "..", ".process", "scripts", "tests")))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as state.sh's -B
import run_set_status as fake  # noqa: E402  (project items, the gh call filters and Statuses)
import run_start_task  # noqa: E402  (rest_issue, the REST issue records of a parent chain)

script = os.path.join(here, "..", "state.sh")
fake_dir = os.path.join(here, "fake-gh")

USAGE = "usage: state.sh show"
TITLES = (("session", "Session start"), ("stack", "Stack heads"), ("running", "Running agents"),
          ("retired", "Retired agents"), ("queue", "Decision queue"), ("next", "Next step"), ("pointers", "Pointers"))
RUNNING_HEADER = ["| ID | Role | Task | Since |", "|---|---|---|---|"]
RETIRED_HEADER = ["| ID | Role | Task | Since | Stopped |", "|---|---|---|---|---|"]
QUEUE_HEADER = ["| ID | Decision | Default | If approved | Who |", "|---|---|---|---|---|"]
STACK_HEADER = ["| Branch | SHA | PR |", "|---|---|---|"]
# The clock tests run in a fixed zone: abbreviation XYZ, three hours ahead of UTC (POSIX TZ offsets count west, so
# the sign is reversed), no daylight saving time.
CLOCK_ZONE, CLOCK_ABBREVIATION, CLOCK_OFFSET = "XYZ-3", "XYZ", 3 * 3600
Result = collections.namedtuple("Result", "code out err text")


def document(heading="# State", titles=TITLES, preamble=(), **bodies):
    """The state file with the given section bodies (lists of lines), in the fixed layout. The heading, the section
    titles and lines before the first section can be changed to build malformed files."""
    lines = ([heading] if heading else []) + list(preamble) + [""]
    for index, (slug, title) in enumerate(titles):
        lines.append("## " + title)
        lines.extend(bodies.get(slug, []))
        if index < len(titles) - 1:
            lines.append("")
    return "\n".join(lines) + "\n"


def without(slug):
    return tuple(t for t in TITLES if t[0] != slug)


def branch(name, head, pr=None, merged=False):
    """A `gh stack view --json` branch; gh leaves out head (head=None) for a branch with no commits of its own."""
    value = {"name": name, "base": "0" * 40, "isCurrent": False, "isMerged": merged, "isQueued": False,
             "needsRebase": False}
    if head is not None:
        value["head"] = head
    if pr is not None:
        value["pr"] = {"number": pr, "url": "https://github.com/DiscipledChurch/multipli/pull/%d" % pr,
                       "state": "MERGED" if merged else "OPEN"}
    return value


def sha(n):
    return ("%07x" % n) + "f" * 33


def close_streams(*descriptors):
    """A preexec function that closes the child's standard streams with these descriptors."""
    return lambda: [os.close(descriptor) for descriptor in descriptors]


def broken_stdout():
    """A preexec function: the child's stdout is a pipe nobody can read, so a write to it fails with EPIPE."""
    read_end, write_end = os.pipe()
    os.close(read_end)
    os.dup2(write_end, 1)
    os.close(write_end)


class StateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="state-tests-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.project = os.path.join(self.tmp, "project")
        os.makedirs(os.path.join(self.project, ".plans"))
        self.path = os.path.join(self.project, ".plans", "STATE.md")
        self.elsewhere = os.path.join(self.tmp, "elsewhere")
        os.mkdir(self.elsewhere)
        bin_dir = os.path.join(self.tmp, "bin")
        os.mkdir(bin_dir)
        os.symlink(sys.executable, os.path.join(bin_dir, "python3"))
        path = os.pathsep.join([fake_dir, bin_dir, "/usr/bin", "/bin"])
        if shutil.which("gh", path=path) != os.path.join(fake_dir, "gh"):
            raise RuntimeError("refusing to run: the first gh on PATH is not the fake")
        self.gh_state = os.path.join(self.tmp, "gh-state.json")
        self.gh_log = os.path.join(self.tmp, "gh-calls.jsonl")
        self.write_gh({})
        open(self.gh_log, "w").close()
        self.env = {"PATH": path, "HOME": self.tmp, "CLAUDE_PROJECT_DIR": self.project, "FAKE_GH_STATE": self.gh_state,
                    "FAKE_GH_LOG": self.gh_log, "GH_HOST": "fake.invalid", "GH_TOKEN": "fake-token",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CEILING_DIRECTORIES": self.tmp}

    def write_gh(self, value):
        with open(self.gh_state, "w") as f:
            json.dump(value, f)

    def write(self, text):
        with open(self.path, "w") as f:
            f.write(text)

    def text(self):
        """The file as text; bytes that aren't UTF-8 come back as surrogates, so a test can compare them."""
        try:
            with open(self.path, encoding="utf-8", errors="surrogateescape") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def run_script(self, *args, stdin=None, env=None, target=None, read=True, preexec=None):
        """Run the script; stdin, stdout and stderr are UTF-8, with surrogates for bytes that aren't. read=False leaves
        the file unread, for a file the test can't open; preexec runs in the child first, to close or replace its
        standard streams."""
        done = subprocess.run([target or script] + list(args), encoding="utf-8", errors="surrogateescape",
                              capture_output=True, input=stdin or "", env=env or self.env, cwd=self.elsewhere,
                              timeout=60, preexec_fn=preexec)
        return Result(done.returncode, done.stdout, done.stderr, self.text() if read else None)

    def run_on_clock(self, *args, env=None):
        """Run the script in CLOCK_ZONE; return the result and the set of "HH:MM:SS XYZ" stamps the clock showed
        during the run."""
        before = time.time()
        result = self.run_script(*args, env=dict(env or self.env, TZ=CLOCK_ZONE))
        after = time.time()
        stamps = {time.strftime("%H:%M:%S ", time.gmtime(second + CLOCK_OFFSET)) + CLOCK_ABBREVIATION
                  for second in range(int(before), int(after) + 1)}
        return result, stamps

    def latin1_env(self):
        """self.env with a Latin-1 locale; the test fails, rather than passing silently, if the locale isn't there."""
        env = dict(self.env, LC_ALL="en_US.ISO8859-1")
        done = subprocess.run([sys.executable, "-I", "-c", "import locale; print(locale.getpreferredencoding(False))"],
                              capture_output=True, text=True, env=env, check=True)
        self.assertEqual("ISO8859-1", done.stdout.strip(), "the en_US.ISO8859-1 locale isn't in effect")
        return env

    def git(self, *args, cwd=None):
        """Run git in the folder `cwd`, or else the project."""
        subprocess.run(["git", "-C", cwd or self.project] + list(args), check=True, capture_output=True, env=self.env)

    def commit(self, message, cwd=None):
        """Commit nothing with the message in the folder `cwd`, or else the project, and return the new HEAD."""
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty",
                 "-m", message, cwd=cwd)
        done = subprocess.run(["git", "-C", cwd or self.project, "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True, env=self.env)
        return done.stdout.strip()

    def init_repository(self):
        self.git("init", "-q", "-b", "issue-279-state")
        return self.commit("c1")

    def assertUnchanged(self, result, code, before):
        self.assertEqual(code, result.code, result.err)
        self.assertEqual(before, result.text)
        self.assertNotIn("Traceback", result.err)

    def assertFailedOnOneLine(self, result):
        """Exit 3 with one stderr line that names STATE.md, and nothing on stdout."""
        self.assertEqual(3, result.code, result.err)
        self.assertNotIn("Traceback", result.err)
        self.assertEqual(1, len(result.err.splitlines()), result.err)
        self.assertIn(self.path, result.err)
        self.assertEqual("", result.out)


class MainTests(StateCase):
    """main: argument checks before the file is read or written."""

    def test_bad_arguments_print_the_usage_and_exit_1(self):
        rows = [[], ["unknown"], ["show", "extra"], ["set-section"], ["set-section", "nowhere", "-"],
                ["set-section", "next"], ["agent-start", "biz-3", "role"], ["agent-start", "a", "b", "c", "d", "e"],
                ["agent-stop"], ["agent-stop", "a", "b", "c"], ["queue-add", "Q1", "d", "x", "y"],
                ["queue-remove"], ["queue-remove", "Q1", "extra"], ["stack-refresh", "extra", "more"], ["received"],
                ["received", "QA T5", "PASS"]]
        for args in rows:
            with self.subTest(args=args):
                result = self.run_script(*args)
                self.assertEqual(1, result.code, result.err)
                self.assertIn(USAGE, result.err)
                self.assertIsNone(result.text)

    def test_stalled_with_an_argument_prints_the_usage_with_the_stalled_line_and_exits_1(self):
        result = self.run_script("stalled", "extra", env=dict(self.env, STATE_TASKS_DIR=self.tmp))
        self.assertEqual((1, ""), (result.code, result.out))
        self.assertIn("state.sh stalled\n", result.err)
        self.assertIsNone(result.text)

    def test_the_usage_shows_stack_refresh_with_an_optional_tree(self):
        result = self.run_script()
        self.assertEqual(1, result.code, result.err)
        self.assertIn("       state.sh stack-refresh [<TREE>]", result.err.splitlines())


class ProjectDirTests(StateCase):
    """state_path: the file is under CLAUDE_PROJECT_DIR, or else under the repository that holds the script."""

    def test_without_claude_project_dir_the_file_goes_under_the_scripts_repository(self):
        copy = os.path.join(self.tmp, "copy")
        os.makedirs(os.path.join(copy, ".claude", "scripts"))
        for name in ("state.sh", "state.py"):
            shutil.copy2(os.path.join(os.path.dirname(os.path.abspath(script)), name),
                         os.path.join(copy, ".claude", "scripts", name))
        # state.py loads ../hooks/lib/ beside its real path (#485).
        shutil.copytree(os.path.join(os.path.dirname(os.path.abspath(script)), "..", "hooks", "lib"),
                        os.path.join(copy, ".claude", "hooks", "lib"), ignore=shutil.ignore_patterns("__pycache__"))
        env = dict(self.env)
        del env["CLAUDE_PROJECT_DIR"]
        result = self.run_script("set-section", "next", "-", stdin="Ship T8.\n", env=env,
                                 target=os.path.join(copy, ".claude", "scripts", "state.sh"))
        self.assertEqual(0, result.code, result.err)
        with open(os.path.join(copy, ".plans", "STATE.md")) as f:
            self.assertEqual(document(next=["Ship T8."]), f.read())
        self.assertIsNone(result.text)


class LoadTests(StateCase):
    """load: a missing file starts from the template; a file without the fixed sections is refused."""

    def test_a_write_without_a_file_creates_it_from_the_template(self):
        shutil.rmtree(os.path.join(self.project, ".plans"))
        result = self.run_script("set-section", "session", "-", stdin="2026-10-31 07:00 PDT\n")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(session=["2026-10-31 07:00 PDT"]), result.text)

    def test_a_file_without_the_fixed_sections_exits_3_and_is_left_unchanged(self):
        rows = {"no title": document(heading=None),
                "missing section": document(titles=without("next")),
                "renamed section": document(titles=without("next")[:5] + (("next", "Next steps"),) + without("next")[5:]),
                "reordered": document(titles=without("next") + (("next", "Next step"),)),
                "text before the first section": document(preamble=["stray"]),
                "extra section": document(titles=TITLES + (("notes", "Notes"),))}
        for name, text in rows.items():
            with self.subTest(name=name):
                self.write(text)
                result = self.run_script("set-section", "next", "-", stdin="x\n")
                self.assertUnchanged(result, 3, text)
                self.assertIn("STATE.md", result.err)

    def test_an_empty_file_isnt_the_template_and_exits_3(self):
        self.write("")
        result = self.run_script("set-section", "next", "-", stdin="x\n")
        self.assertUnchanged(result, 3, "")
        self.assertIn("doesn't have the fixed title", result.err)


class ReadStateTests(StateCase):
    """read_state: when STATE.md can't be read or isn't UTF-8, every command exits 3 with one line naming it, and
    leaves it unchanged."""

    COMMANDS = (["show"], ["set-section", "next", "-"], ["agent-start", "a-1", "r", "T", "09:00:00"],
                ["agent-stop", "a-1", "09:00:00"], ["queue-add", "Q1", "d", "x", "y", "user"], ["queue-remove", "Q1"],
                ["stack-refresh"])
    BEFORE = document(next=["kept"])

    def test_a_state_file_that_isnt_utf8_exits_3_for_every_command_and_is_left_unchanged(self):
        # The bytes QA reported, and a whole file saved as Latin-1, which a lenient read would accept and rewrite.
        rows = {"QA repro": b"# State\n\n## Session start\nsession \xff\xfe abcdefgh\n",
                "Latin-1 file": document(running=RUNNING_HEADER + ["| a-1 | r | T | 08:00:00 |"],
                                         queue=QUEUE_HEADER + ["| Q1 | a | b | c | user |"],
                                         next=["caf\xe9"]).encode("latin-1")}
        # A Latin-1 locale, so a read that fell back to the locale's encoding would decode these bytes.
        env = self.latin1_env()
        self.write_gh({"stack": {"trunk": "main", "currentBranch": "b1", "branches": [branch("b1", sha(0xa1), 241)]}})
        for name, data in rows.items():
            for args in self.COMMANDS:
                with self.subTest(name=name, args=args):
                    with open(self.path, "wb") as f:
                        f.write(data)
                    result = self.run_script(*args, stdin="x\n", env=env)
                    self.assertFailedOnOneLine(result)
                    with open(self.path, "rb") as f:
                        self.assertEqual(data, f.read())

    def make_unreadable(self):
        self.write(self.BEFORE)
        os.chmod(self.path, 0)

    def check_unreadable(self):
        os.chmod(self.path, 0o600)
        text = self.text()
        os.remove(self.path)
        self.assertEqual(self.BEFORE, text)

    def make_folder(self):
        os.mkdir(self.path)

    def check_folder(self):
        self.assertEqual([], os.listdir(self.path))
        os.rmdir(self.path)

    def test_a_state_file_that_cant_be_opened_exits_3_for_every_command_and_is_left_unchanged(self):
        rows = {"no read permission": (self.make_unreadable, self.check_unreadable),
                "a folder": (self.make_folder, self.check_folder)}
        for name, (make, check) in rows.items():
            for args in self.COMMANDS:
                with self.subTest(name=name, args=args):
                    make()
                    try:
                        result = self.run_script(*args, stdin="x\n", read=False)
                        self.assertFailedOnOneLine(result)
                    finally:
                        check()


class ShowTests(StateCase):
    """show: print the file."""

    def test_show_prints_the_file_unchanged(self):
        text = document(next=["Ship T8."], running=RUNNING_HEADER + ["| biz-3 | developer A | T8 | 09:02:44 |"])
        self.write(text)
        result = self.run_script("show")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(text, result.out)

    def test_show_without_a_file_exits_3_and_names_the_path(self):
        result = self.run_script("show")
        self.assertEqual(3, result.code)
        self.assertIn(self.path, result.err)
        self.assertEqual("", result.out)
        self.assertIsNone(result.text)

    def test_show_prints_an_empty_file_as_nothing(self):
        self.write("")
        result = self.run_script("show")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual("", result.err)


class WriteStdoutTests(StateCase):
    """write_stdout: show writes UTF-8 whatever the locale; a stdout it can't write to exits 3."""

    def test_show_writes_utf8_whatever_the_locale(self):
        text = document(session=["2026-11-01 23:00 EST — caf\xe9 ✓"])
        self.write(text)
        result = self.run_script("show", env=self.latin1_env())
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(text, result.out)

    def test_show_with_stdout_closed_exits_3(self):
        self.write(document())
        result = self.run_script("show", preexec=close_streams(1))
        self.assertEqual(3, result.code, result.err)
        self.assertEqual(["state: can't write to stdout: it's closed"], result.err.splitlines())
        # With stderr closed as well, there's nowhere to say why.
        result = self.run_script("show", preexec=close_streams(1, 2))
        self.assertEqual(3, result.code)
        self.assertEqual(("", ""), (result.out, result.err))

    def test_show_to_a_pipe_nobody_reads_exits_3_on_one_line(self):
        self.write(document())
        result = self.run_script("show", preexec=broken_stdout)
        self.assertEqual(3, result.code, result.err)
        self.assertEqual(1, len(result.err.splitlines()), result.err)
        self.assertIn("state: can't write to stdout: [Errno 32] Broken pipe", result.err)


class CheckSessionTests(StateCase):
    """check_session: show warns first when Session start doesn't hold this session's ID prefix."""

    SESSION = "1234abcd-ef56-4789-8abc-def012345678"
    WARNING = "Session start was written by an earlier session; rewrite it with state.sh set-section session -\n"

    def show(self, text, session):
        self.write(text)
        env = dict(self.env) if session is None else dict(self.env, CLAUDE_CODE_SESSION_ID=session)
        return self.run_script("show", env=env)

    def test_show_warns_when_session_start_lacks_the_first_8_characters_of_the_session_id(self):
        rows = {"another session": document(session=["2026-11-01 20:00 EST, session 9999eeee"]),
                "7 characters": document(session=["2026-11-01 23:00 EST, session 1234abc"]),
                "split over two lines": document(session=["session 1234", "abcd"]),
                "prefix in another section": document(session=["2026-11-01 20:00 EST"], next=["1234abcd"]),
                "no Session start section": document(titles=without("session"))}
        for name, text in rows.items():
            with self.subTest(name=name):
                result = self.show(text, self.SESSION)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(self.WARNING + text, result.out)
                self.assertEqual("", result.err)

    def test_show_doesnt_warn_when_session_start_holds_the_prefix(self):
        rows = {"within a line": document(session=["2026-11-01 23:00 EST, session 1234abcd (resumed)"]),
                "prefix alone": document(session=["1234abcdZ"]),
                "after a ## line": document(session=["##x", "session 1234abcd"], next=["kept"])}
        for name, text in rows.items():
            with self.subTest(name=name):
                result = self.show(text, self.SESSION)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(text, result.out)

    def test_show_doesnt_warn_when_the_session_id_is_unset_or_empty(self):
        text = document(session=["2026-11-01 20:00 EST, session 9999eeee"])
        for session in (None, ""):
            with self.subTest(session=session):
                result = self.show(text, session)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(text, result.out)


class SaveTests(StateCase):
    """save: the line cap, the atomic rename and the lock."""

    def test_the_line_cap_allows_60_lines_and_refuses_61(self):
        # The empty template is 15 lines and "kept" adds one, so 44 more body lines make 60 and 45 make 61.
        for lines, code in ((44, 0), (45, 2)):
            with self.subTest(lines=lines):
                before = document(next=["kept"])
                self.write(before)
                body = "".join("line %d\n" % i for i in range(lines))
                result = self.run_script("set-section", "pointers", "-", stdin=body)
                self.assertEqual(code, result.code, result.err)
                if code == 0:
                    self.assertEqual(60, len(result.text.splitlines()))
                else:
                    self.assertUnchanged(result, 2, before)
                    self.assertIn("61 lines", result.err)
                    self.assertIn("cap is 60", result.err)

    def test_a_write_replaces_the_file_by_rename_and_leaves_no_temporary_file(self):
        before = document(next=["old"])
        self.write(before)
        link = os.path.join(self.tmp, "hard-link")
        os.link(self.path, link)
        result = self.run_script("set-section", "next", "-", stdin="new\n")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(next=["new"]), result.text)
        with open(link) as f:
            self.assertEqual(before, f.read())
        self.assertEqual(["STATE.md", "STATE.md.lock"], sorted(os.listdir(os.path.dirname(self.path))))

    def test_a_write_waits_while_another_process_holds_the_lock(self):
        self.write(document())
        with open(self.path + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            child = subprocess.Popen([script, "set-section", "next", "-"], stdin=subprocess.PIPE, text=True,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env, cwd=self.elsewhere)
            child.stdin.write("after the lock\n")
            child.stdin.close()
            time.sleep(1.0)
            waiting = child.poll() is None
            self.assertEqual(document(), self.text())
            fcntl.flock(lock, fcntl.LOCK_UN)
        child.wait(timeout=30)
        child.stdout.close()
        child.stderr.close()
        self.assertTrue(waiting, "the write didn't wait for the lock")
        self.assertEqual(0, child.returncode)
        self.assertEqual(document(next=["after the lock"]), self.text())


class WriteFailureCase(StateCase):
    """Every write command, on a file each of them would change, when the write itself fails."""

    FILLED = document(running=RUNNING_HEADER + ["| a-1 | r | T | 08:00:00 |"],
                      queue=QUEUE_HEADER + ["| Q1 | a | b | c | user |"], next=["kept"])
    WRITES = (["set-section", "next", "-"], ["agent-start", "a-2", "r", "T", "09:00:00"],
              ["agent-stop", "a-1", "09:00:00"], ["queue-add", "Q2", "d", "x", "y", "user"], ["queue-remove", "Q1"],
              ["stack-refresh"])

    def assertEachWriteFails(self, rows, env=None, target=None):
        """rows: {name: (make, check)}. Each write exits 3 on one line saying STATE.md is unchanged, and check()
        confirms it."""
        self.write_gh({"stack": {"trunk": "main", "currentBranch": "b1", "branches": [branch("b1", sha(0xa1), 241)]}})
        for name, (make, check) in rows.items():
            for args in self.WRITES:
                with self.subTest(name=name, args=args):
                    make()
                    try:
                        result = self.run_script(*args, stdin="x\n", env=env, target=target, read=False)
                        self.assertFailedOnOneLine(result)
                        self.assertIn("state: can't write %s: " % self.path, result.err)
                        self.assertIn("; STATE.md is unchanged", result.err)
                    finally:
                        check()

    def plans(self):
        return os.path.dirname(self.path)

    def check_filled(self, *names):
        """STATE.md still holds FILLED and the folder holds only these names; then the folder is emptied again."""
        listing = sorted(os.listdir(self.plans()))
        text = self.text()
        shutil.rmtree(self.plans())
        os.mkdir(self.plans())
        self.assertEqual(sorted(names), listing)
        self.assertEqual(self.FILLED, text)


class LockedTests(WriteFailureCase):
    """locked: a lock file that can't be created or opened exits 3 and leaves STATE.md unchanged."""

    def make_read_only(self):
        self.write(self.FILLED)
        os.chmod(self.plans(), 0o555)

    def check_read_only(self):
        os.chmod(self.plans(), 0o755)
        self.check_filled("STATE.md")

    def make_lock_folder(self):
        self.write(self.FILLED)
        os.mkdir(self.path + ".lock")

    def check_lock_folder(self):
        self.assertEqual([], os.listdir(self.path + ".lock"))
        self.check_filled("STATE.md", "STATE.md.lock")

    def make_plans_file(self):
        os.rmdir(self.plans())
        open(self.plans(), "w").close()

    def check_plans_file(self):
        with open(self.plans()) as f:
            text = f.read()
        os.remove(self.plans())
        os.mkdir(self.plans())
        self.assertEqual("", text)

    def test_a_lock_that_cant_be_opened_exits_3_and_is_left_unchanged(self):
        self.assertEachWriteFails({"read-only folder without a lock": (self.make_read_only, self.check_read_only),
                                   "lock is a folder": (self.make_lock_folder, self.check_lock_folder),
                                   ".plans is a file": (self.make_plans_file, self.check_plans_file)})


class ReplaceFileTests(WriteFailureCase):
    """replace_file: a temporary file that can't be created or written exits 3 and leaves STATE.md unchanged."""

    def make_read_only(self):
        self.write(self.FILLED)
        open(self.path + ".lock", "w").close()
        os.chmod(self.plans(), 0o555)

    def check_read_only(self):
        os.chmod(self.plans(), 0o755)
        self.check_filled("STATE.md", "STATE.md.lock")

    def make_filled(self):
        self.write(self.FILLED)

    def check_no_temporary_file(self):
        self.check_filled("STATE.md", "STATE.md.lock")

    def test_a_temporary_file_that_cant_be_created_exits_3_and_is_left_unchanged(self):
        self.assertEachWriteFails({"read-only folder with a lock": (self.make_read_only, self.check_read_only)})

    def test_a_temporary_file_that_cant_be_written_exits_3_and_leaves_no_temporary_file(self):
        # ulimit -f 0 lets the script create files but not write a byte to them (EFBIG; Python ignores SIGXFSZ).
        wrapper = os.path.join(self.tmp, "no-room.sh")
        with open(wrapper, "w") as f:
            f.write("#!/bin/sh\nulimit -f 0\nexec '%s' \"$@\"\n" % script)
        os.chmod(wrapper, 0o755)
        # The fake gh logs each call; /dev/null isn't a regular file, so the limit doesn't apply to it.
        self.assertEachWriteFails({"no room": (self.make_filled, self.check_no_temporary_file)},
                                  env=dict(self.env, FAKE_GH_LOG=os.devnull), target=wrapper)


class SetSectionTests(StateCase):
    """set_section: replace one section's body from a file or stdin."""

    def test_set_section_replaces_only_that_section_from_a_file_or_stdin(self):
        source = os.path.join(self.tmp, "body.md")
        with open(source, "w") as f:
            f.write("\n- [Plan](.plans/plan.md)\n- Log: registry.md\n\n\n")
        for args, stdin in ((["set-section", "pointers", source], None), (["set-section", "pointers", "-"],
                                                                            "- [Plan](.plans/plan.md)\n- Log: registry.md\n")):
            with self.subTest(args=args):
                self.write(document(next=["Ship T8."], pointers=["old pointer"]))
                result = self.run_script(*args, stdin=stdin)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(document(next=["Ship T8."], pointers=["- [Plan](.plans/plan.md)", "- Log: registry.md"]),
                                 result.text)

    def test_a_body_with_a_heading_line_exits_1_and_is_left_unchanged(self):
        for body in ("## Injected\n", "fine\n# State\n", "#\tx\n## \n"):
            with self.subTest(body=body):
                before = document(next=["kept"])
                self.write(before)
                result = self.run_script("set-section", "next", "-", stdin=body)
                self.assertUnchanged(result, 1, before)
                self.assertIn("heading", result.err)


class ReadSourceTests(StateCase):
    """read_source: set-section's body comes from a file or stdin, read as UTF-8."""

    def test_a_missing_source_file_exits_1_and_is_left_unchanged(self):
        before = document(next=["kept"])
        self.write(before)
        missing = os.path.join(self.tmp, "missing.md")
        result = self.run_script("set-section", "next", missing)
        self.assertUnchanged(result, 1, before)
        self.assertIn(missing, result.err)

    def test_a_source_that_isnt_utf8_exits_1_on_one_line_and_is_left_unchanged(self):
        source = os.path.join(self.tmp, "body.md")
        with open(source, "wb") as f:
            f.write(b"caf\xe9\n")
        # Without a locale, Python reads stdin with surrogates for bytes that aren't UTF-8 rather than failing; under
        # a Latin-1 locale, a read in the locale's encoding would accept the file.
        rows = (("file", source, None, self.env), ("file, Latin-1 locale", source, None, self.latin1_env()),
                ("stdin", "-", "caf\udce9\n", self.env))
        for name, path, stdin, env in rows:
            with self.subTest(name=name):
                before = document(next=["kept"])
                self.write(before)
                result = self.run_script("set-section", "next", path, stdin=stdin, env=env)
                self.assertUnchanged(result, 1, before)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertIn("state: can't read %s: " % path, result.err)

    def test_set_section_with_stdin_closed_exits_1_on_one_line_and_is_left_unchanged(self):
        before = document(next=["kept"])
        self.write(before)
        result = self.run_script("set-section", "next", "-", preexec=close_streams(0))
        self.assertUnchanged(result, 1, before)
        self.assertEqual(["state: can't read -: stdin is closed"], result.err.splitlines())


class CellTests(StateCase):
    """cell: a table value can't hold a pipe or a line break, be empty, or be text that isn't UTF-8."""

    def test_a_value_that_isnt_utf8_exits_1_on_one_line_and_is_left_unchanged(self):
        # An argument byte that isn't UTF-8 reaches Python as a lone surrogate, which can't be written as UTF-8.
        before = document(running=RUNNING_HEADER + ["| a-1 | r | T | 08:00:00 |"],
                          queue=QUEUE_HEADER + ["| Q1 | a | b | c | user |"])
        rows = [["agent-start", "a\udcff", "r", "T", "09:00:00"], ["agent-start", "a-2", "r", "T", "09:00\udcff"],
                ["agent-stop", "a-1", "09:00\udcff"], ["queue-add", "Q2", "d", "x\udcff", "y", "user"],
                ["queue-remove", "Q\udcff"]]
        for args in rows:
            with self.subTest(args=args):
                self.write(before)
                result = self.run_script(*args)
                self.assertUnchanged(result, 1, before)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertIn("state: a table value must be UTF-8 text: ", result.err)

    def test_a_value_with_a_pipe_a_line_break_or_nothing_exits_1(self):
        before = document()
        rows = [["agent-start", "a|b", "role", "task", "09:00:00"], ["agent-start", "a", "ro\nle", "task"],
                ["agent-start", "a", "role", "ta\rsk"], ["agent-start", "", "role", "task"],
                ["agent-stop", "a|b"], ["queue-add", "Q1", "d", "x|y", "z", "user"],
                ["queue-add", "Q1", "d", "x", "y", ""], ["queue-remove", "Q|1"]]
        # Every separator str.splitlines() splits on, which load() would read back as a line break.
        rows += [["agent-start", "u", "role", "a%sb" % separator, "09:00:00"]
                 for separator in (" ", " ", "\x0b", "\x0c", "\x85", "\x1c", "\x1d", "\x1e")]
        for args in rows:
            with self.subTest(args=args):
                self.write(before)
                result = self.run_script(*args)
                self.assertUnchanged(result, 1, before)
                self.assertIn("value", result.err)


class TableTests(StateCase):
    """table: a row operation needs the section to be a table this script wrote."""

    def test_a_row_operation_on_a_section_that_isnt_a_table_exits_3(self):
        rows = [("running", ["free text"], ["agent-start", "a", "b", "c"]),
                ("running", ["| ID | Role |", "|---|---|"], ["agent-start", "a", "b", "c"]),
                ("running", RUNNING_HEADER + ["not a row"], ["agent-stop", "a"]),
                ("queue", QUEUE_HEADER + ["| Q1 | short |"], ["queue-remove", "Q1"])]
        for slug, body, args in rows:
            with self.subTest(slug=slug, body=body):
                before = document(**{slug: body})
                self.write(before)
                result = self.run_script(*args)
                self.assertUnchanged(result, 3, before)
                self.assertIn("table", result.err)


class AgentStartTests(StateCase):
    """agent_start: add a running agent."""

    def test_agent_start_adds_a_row_after_the_others(self):
        # A passed time is ignored: Since is the clock time, and stderr says so.
        self.write(document(running=RUNNING_HEADER + ["| qa-1 | qa-analyst | T5 | 08:00:00 |"]))
        result, stamps = self.run_on_clock("agent-start", "biz-3", "qa-analyst", "T8 (#279)", "99:99:99")
        self.assertEqual(0, result.code, result.err)
        self.assertIn(result.text, {document(running=RUNNING_HEADER + [
            "| qa-1 | qa-analyst | T5 | 08:00:00 |", "| biz-3 | qa-analyst | T8 (#279) | %s |" % stamp])
            for stamp in stamps}, result.text)
        self.assertEqual(["state: time argument ignored"], result.err.splitlines())

    def test_agent_start_without_a_time_uses_the_current_time(self):
        self.write(document())
        result, stamps = self.run_on_clock("agent-start", "biz-3", "developer", "T8")
        self.assertEqual(0, result.code, result.err)
        self.assertIn(result.text, {document(running=RUNNING_HEADER + ["| biz-3 | developer | T8 | %s |" % stamp])
                                    for stamp in stamps}, result.text)
        self.assertEqual("", result.err)

    def test_agent_start_refuses_an_id_that_is_already_running(self):
        before = document(running=RUNNING_HEADER + ["| biz-3 | developer | T8 | 09:00:00 |"])
        self.write(before)
        result = self.run_script("agent-start", "biz-3", "developer", "T9", "09:30:00")
        self.assertUnchanged(result, 2, before)
        self.assertIn("biz-3", result.err)


class AgentStartTaskCase(StateCase):
    """Synthetic task #3 under parent #2, on the fake gh's project. state.sh is run from a copy of the scripts (state.sh,
    state.py, start_task.py and the modules it imports beside the set-status files) whose plan-review is a stub gate: it exits 0, so these
    tests test what they tested, until `set_gate` makes it refuse (#2321: agent-start --task runs the gate too)."""

    def setUp(self):
        super().setUp()
        stage = os.path.join(self.tmp, "stage")
        fake.copy_script(stage)
        scripts = os.path.join(stage, ".claude", "scripts")
        os.makedirs(scripts)
        for name in ("state.sh", *run_start_task.MODULES):
            shutil.copy2(os.path.join(here, "..", name), scripts)
        self.staged = os.path.join(scripts, "state.sh")
        self.gate = os.path.join(stage, ".process", "scripts", "plan-review")
        self.set_gate(0)
        broker = os.path.join(self.tmp, ".process", "bin", "process")
        os.makedirs(os.path.dirname(broker))
        with open(broker, "w") as f:
            f.write("""#!/bin/sh
case "$1:$2:$3:$4:$5" in
    task-ready:--issue:3:--for-start:--project|task-ready:--issue:1234:--for-start:--project)
        [ "$#" = 6 ] && [ -f "$6/.process/project.json" ] || exit 1
        printf '{"issue":%s,"ready":true}\\n' "$3" ;;
    *) exit 1 ;;
esac
""")
        os.chmod(broker, 0o755)

    def set_gate(self, code, line=""):
        """The stub plan-review exits `code` after printing `line` (no quote in it) on stderr, when there is one."""
        with open(self.gate, "w") as f:
            f.write("#!/bin/sh\n%sexit %d\n" % ("echo '%s' >&2\n" % line if line else "", code))
        os.chmod(self.gate, 0o755)

    def run_script(self, *args, **options):
        options.setdefault("target", self.staged)
        return super().run_script(*args, **options)

    def chain(self, task="Planned", parent="Planned", task_state="open", **flags):
        rest = {"3": run_start_task.rest_issue(3, 2, task_state), "2": run_start_task.rest_issue(2)}
        rest["3"]["type"] = {"name": "Task"}
        rest["2"]["type"] = {"name": "Requirement"}
        self.write_gh(fake.scenario([fake.item(3, task), fake.item(2, parent)], rest_issues=rest, **flags))

    def gh_calls(self):
        with open(self.gh_log) as f:
            return [json.loads(line) for line in f if line.strip()]

    def gh_status(self, number):
        with open(self.gh_state) as f:
            return fake.status_of(json.load(f), number)

    def assertNothingWritten(self, result, code, before):
        """The exit code, STATE.md byte-identical (or still missing) and no gh write."""
        self.assertUnchanged(result, code, before)
        self.assertEqual([], fake.writes(self.gh_calls()))


class TaskOptionTests(AgentStartTaskCase):
    """task_option: agent-start's `--task <N>` after <TASK>; a bad one prints the usage before any gh call."""

    def test_a_bad_task_option_prints_the_usage_and_exits_1_without_gh_calls(self):
        rows = [["--task"], ["--task", "0"], ["--task", "03"], ["--task", "-3"], ["--task", "3x"], ["--task", "#3"],
                ["--task", ""], ["--task", "3", "09:00:00", "extra"]]
        for extra in rows:
            with self.subTest(args=extra):
                self.chain()
                open(self.gh_log, "w").close()
                result = self.run_script("agent-start", "dev-1", "typescript-developer", "T1", *extra)
                self.assertEqual(1, result.code, result.err)
                self.assertIn(USAGE, result.err)
                self.assertIsNone(result.text)
                self.assertEqual([], self.gh_calls())

    def test_task_option_in_place_of_a_positional_value_prints_the_usage(self):
        # Without this check, "--task" would be written as the Task label (or the ID or role) and no Status set.
        rows = [["dev-1", "typescript-developer", "--task", "3"], ["dev-1", "--task", "3", "T1"],
                ["--task", "3", "typescript-developer", "T1"]]
        for args in rows:
            with self.subTest(args=args):
                self.chain()
                open(self.gh_log, "w").close()
                result = self.run_script("agent-start", *args)
                self.assertEqual(1, result.code, result.err)
                self.assertIn(USAGE, result.err)
                self.assertIsNone(result.text)
                self.assertEqual([], self.gh_calls())

    def test_a_task_number_of_several_digits_is_set(self):
        self.write(document())
        task = dict(run_start_task.rest_issue(1234), type={"name":"Task"})
        self.write_gh(fake.scenario([fake.item(1234, "Planned")], rest_issues={"1234": task}))
        result = self.run_script("agent-start", "dev-1", "typescript-developer", "T1", "--task", "1234")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("In Progress", self.gh_status(1234))

    def test_another_commands_task_value_is_a_plain_value(self):
        self.write(document())
        result = self.run_script("queue-add", "Q1", "--task", "3", "y", "z")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(queue=QUEUE_HEADER + ["| Q1 | --task | 3 | y | z |"]), result.text)
        self.assertEqual([], self.gh_calls())

    def test_a_time_after_the_task_option_is_ignored_as_before(self):
        self.write(document())
        self.chain()
        result, stamps = self.run_on_clock("agent-start", "dev-1", "typescript-developer", "T1", "--task", "3",
                                           "99:99:99")
        self.assertEqual(0, result.code, result.err)
        self.assertIn(result.text, {document(running=RUNNING_HEADER + [
            "| dev-1 | typescript-developer | T1 | %s |" % stamp]) for stamp in stamps}, result.text)
        self.assertEqual(["state: time argument ignored"], result.err.splitlines())


class DeveloperRoleTests(AgentStartTaskCase):
    """main: agent-start for a role ending in -developer needs --task (ruling Q5); other roles don't."""

    def test_a_developer_role_without_task_exits_2_without_gh_calls_and_leaves_state_md_byte_identical(self):
        before = document(running=RUNNING_HEADER + ["| qa-1 | qa-analyst | T5 | 08:00:00 |"])
        for role in ("typescript-developer", "csharp-business-developer"):
            with self.subTest(role=role):
                self.write(before)
                self.chain()
                open(self.gh_log, "w").close()
                result = self.run_script("agent-start", "dev-1", role, "T1")
                self.assertUnchanged(result, 2, before)
                self.assertEqual([], self.gh_calls())
                self.assertEqual(["Refused: %s is a -developer role; start it with --task <N>" % role],
                                 result.err.splitlines())

    def test_a_role_that_doesnt_end_in_developer_is_added_without_task(self):
        for role in ("csharp-developer-coach", "developer"):
            with self.subTest(role=role):
                self.write(document())
                open(self.gh_log, "w").close()
                result, stamps = self.run_on_clock("agent-start", "a-1", role, "T1")
                self.assertEqual(0, result.code, result.err)
                self.assertIn(result.text, {document(running=RUNNING_HEADER + ["| a-1 | %s | T1 | %s |" % (role, stamp)])
                                            for stamp in stamps}, result.text)
                self.assertEqual([], self.gh_calls())


class SetInProgressTests(AgentStartTaskCase):
    """set_in_progress: with --task, the task and its open ancestors are set as start-task.sh sets them, while the
    lock is held, after the row is checked and before STATE.md is written."""

    def test_the_task_and_its_planned_parent_are_set_in_progress_and_read_back_and_the_row_is_added(self):
        self.write(document())
        self.chain()
        result, stamps = self.run_on_clock("agent-start", "dev-1", "typescript-developer", "T1", "--task", "3")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("In Progress", self.gh_status(3))
        self.assertEqual("In Progress", self.gh_status(2))
        self.assertEqual(["#3 Status: In Progress", "#2 Status: In Progress", "Read back #3: In Progress",
                          "Read back #2: In Progress"], result.out.splitlines())
        self.assertIn(result.text, {document(running=RUNNING_HEADER + [
            "| dev-1 | typescript-developer | T1 | %s |" % stamp]) for stamp in stamps}, result.text)
        self.assertEqual("", result.err)

    def test_a_failed_status_set_or_read_back_exits_3_and_leaves_state_md_byte_identical(self):
        before = document(running=RUNNING_HEADER + ["| qa-1 | qa-analyst | T5 | 08:00:00 |"])
        rows = {"set-status.sh fails": {"raw_error": {"item-edit": "HTTP 502"}},
                "the read-back differs": {"edit_noop": True},
                "the chain read fails": {"raw_error": {"api": "HTTP 502"}}}
        for name, flags in rows.items():
            with self.subTest(row=name):
                self.write(before)
                self.chain(**flags)
                result = self.run_script("agent-start", "dev-1", "typescript-developer", "T1", "--task", "3")
                self.assertEqual(3, result.code, result.err)
                self.assertEqual(before, result.text)
                self.assertNotIn("Traceback", result.err)
                self.assertIn("state: start-task failed for #3 (exit 3); no Running agents row was added",
                              result.err.splitlines())

    def test_a_task_the_plan_gate_refuses_exits_2_sets_no_status_and_adds_no_row(self):
        # #2321: agent-start --task runs start_task, which runs plan-review's gate, so no developer is dispatched for a
        # task with no Codex-approved plan.
        line = "plan-review: no approved plan for issue 3: missing step: craft a plan and submit it (no record)"
        before = document(running=RUNNING_HEADER + ["| qa-1 | qa-analyst | T5 | 08:00:00 |"])
        self.write(before)
        self.chain()
        self.set_gate(2, line)
        open(self.gh_log, "w").close()
        result = self.run_script("agent-start", "dev-1", "typescript-developer", "T1", "--task", "3")
        self.assertNothingWritten(result, 2, before)
        self.assertEqual(["Planned", "Planned"], [self.gh_status(3), self.gh_status(2)])
        self.assertEqual(["Refused: %s; nothing was changed." % line,
                          "Refused: #3 wasn't started; no Running agents row was added"], result.err.splitlines())

    def test_a_closed_or_done_task_exits_2_and_leaves_state_md_byte_identical(self):
        for name, chain in (("closed", {"task": "Complete", "task_state": "closed"}), ("Done", {"task": "Done"})):
            with self.subTest(task=name):
                self.write(document())
                self.chain(**chain)
                open(self.gh_log, "w").close()
                result = self.run_script("agent-start", "dev-1", "typescript-developer", "T1", "--task", "3")
                self.assertNothingWritten(result, 2, document())
                self.assertIn("Refused: #3 wasn't started; no Running agents row was added", result.err.splitlines())

    def test_a_row_that_is_refused_or_cant_be_written_sets_no_status(self):
        # The row is checked before the Status set, so a refused row leaves the task's Status as it was.
        long_next = ["line %d" % i for i in range(60 - len(document().splitlines()))]
        rows = {"the ID is already running": (document(running=RUNNING_HEADER + [
                    "| dev-1 | typescript-developer | T0 | 08:00:00 |"]), 2),
                "over the line cap": (document(next=long_next), 2),
                "running isn't a table this script wrote": (document(running=["free text"]), 3)}
        for name, (before, code) in rows.items():
            with self.subTest(row=name):
                self.write(before)
                self.chain()
                open(self.gh_log, "w").close()
                result = self.run_script("agent-start", "dev-1", "typescript-developer", "T1", "--task", "3")
                self.assertNothingWritten(result, code, before)
                self.assertEqual("Planned", self.gh_status(3))


class KeepTests(AgentStartTaskCase):
    """set_in_progress: with --task, a task whose Status isn't Todo, Planned or none keeps it, as start-task.sh keeps
    it, and the row is still added."""

    def assertTaskNotWritten(self):
        self.assertEqual([], [c for c in fake.writes(self.gh_calls()) if "PVTI_multipli_3" in c])

    def test_a_not_ready_complete_or_ready_task_keeps_its_status_and_the_row_is_added(self):
        for status in ("Not Ready", "Complete", "Ready"):
            with self.subTest(task=status):
                self.write(document())
                self.chain(task=status)
                with open(self.gh_log, "w"):
                    pass
                result, stamps = self.run_on_clock("agent-start", "dev-1", "typescript-developer", "T1", "--task", "3")
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(status, self.gh_status(3))
                self.assertEqual("In Progress", self.gh_status(2))
                self.assertEqual(["Kept #3: %s." % status, "#2 Status: In Progress", "Read back #2: In Progress"],
                                 result.out.splitlines())
                self.assertIn(result.text, {document(running=RUNNING_HEADER + [
                    "| dev-1 | typescript-developer | T1 | %s |" % stamp]) for stamp in stamps}, result.text)
                self.assertEqual("", result.err)
                self.assertTaskNotWritten()

    def test_a_task_started_while_another_writer_holds_the_lock_keeps_not_ready(self):
        # The architect's manual fallback when a hook times out on the lock (QA-SGUARD-7).
        self.write(document())
        self.chain(task="Not Ready")
        with open(self.path + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            child = subprocess.Popen([self.staged, "agent-start", "dev-1", "typescript-developer", "T1", "--task", "3"],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, env=self.env, cwd=self.elsewhere)
            time.sleep(1.0)
            waiting = child.poll() is None
            calls_while_held = self.gh_calls()
            self.assertEqual(document(), self.text())
            fcntl.flock(lock, fcntl.LOCK_UN)
        out, err = child.communicate(timeout=30)
        self.assertTrue(waiting, "agent-start didn't wait for the lock")
        self.assertEqual([], calls_while_held)
        self.assertEqual(0, child.returncode, err)
        rows = [line for line in self.text().splitlines() if line.startswith("| dev-1 | typescript-developer | T1 | ")]
        self.assertEqual(1, len(rows), self.text())
        self.assertEqual(document(running=RUNNING_HEADER + rows), self.text())
        self.assertEqual("Not Ready", self.gh_status(3))
        self.assertIn("Kept #3: Not Ready.", out.splitlines())
        self.assertTaskNotWritten()


class AgentStopTests(StateCase):
    """agent_stop: move a running agent to the retired agents."""

    def test_agent_stop_moves_the_row_to_retired_with_the_stop_time(self):
        self.write(document(running=RUNNING_HEADER + ["| a-1 | r1 | T1 | 08:00:00 |", "| b-2 | r2 | T2 | 08:30:00 |"],
                            retired=RETIRED_HEADER + ["| z-0 | r0 | T0 | 07:00:00 | 07:50:00 |"]))
        # A passed time is ignored: Stopped is the clock time, and stderr says so.
        result, stamps = self.run_on_clock("agent-stop", "a-1", "99:99:99")
        self.assertEqual(0, result.code, result.err)
        self.assertIn(result.text, {document(running=RUNNING_HEADER + ["| b-2 | r2 | T2 | 08:30:00 |"],
                                             retired=RETIRED_HEADER + ["| z-0 | r0 | T0 | 07:00:00 | 07:50:00 |",
                                                                       "| a-1 | r1 | T1 | 08:00:00 | %s |" % stamp])
                                    for stamp in stamps}, result.text)
        self.assertEqual(["state: time argument ignored"], result.err.splitlines())

    def test_agent_stop_without_a_time_uses_the_current_time(self):
        self.write(document(running=RUNNING_HEADER + ["| a-1 | r1 | T1 | 08:00:00 |"]))
        result, stamps = self.run_on_clock("agent-stop", "a-1")
        self.assertEqual(0, result.code, result.err)
        self.assertIn(result.text, {document(retired=RETIRED_HEADER + ["| a-1 | r1 | T1 | 08:00:00 | %s |" % stamp])
                                    for stamp in stamps}, result.text)
        self.assertEqual("", result.err)

    def test_agent_stop_refuses_an_id_that_isnt_running(self):
        before = document(running=RUNNING_HEADER + ["| a-1 | r1 | T1 | 08:00:00 |"],
                          retired=RETIRED_HEADER + ["| b-2 | r2 | T2 | 07:00:00 | 07:50:00 |"])
        self.write(before)
        for missing in ("b-2", "a-"):
            with self.subTest(missing=missing):
                result = self.run_script("agent-stop", missing, "09:00:00")
                self.assertUnchanged(result, 2, before)
                self.assertIn(missing, result.err)


class RetireTests(StateCase):
    """retire: Retired agents keeps the 5 most recent rows; older rows are appended to the event log first."""

    DROPPED = "%s state.sh: retired agent row moved from STATE.md: %s"

    def retired(self, count):
        return ["| z%d | r%d | T%d | 07:0%d:00 | 07:5%d:00 |" % (n, n, n, n, n) for n in range(1, count + 1)]

    def stopped(self, rows, stamps):
        """The documents in which the retired rows are followed by a-1, stopped at one of the stamps."""
        return {document(retired=RETIRED_HEADER + rows + ["| a-1 | r | T | 08:00:00 | %s |" % stamp])
                for stamp in stamps}

    def test_a_sixth_retired_agent_moves_the_oldest_row_to_the_event_log(self):
        log = os.path.join(self.tmp, "events.log")
        with open(log, "w") as f:
            f.write("earlier event\n")
        self.write(document(running=RUNNING_HEADER + ["| a-1 | r | T | 08:00:00 |"],
                            retired=RETIRED_HEADER + self.retired(5)))
        result, stamps = self.run_on_clock("agent-stop", "a-1", env=dict(self.env, STATE_EVENT_LOG=log))
        self.assertEqual(0, result.code, result.err)
        self.assertIn(result.text, self.stopped(self.retired(5)[1:], stamps), result.text)
        with open(log) as f:
            lines = f.read().splitlines()
        self.assertEqual("earlier event", lines[0])
        self.assertEqual(2, len(lines), lines)
        self.assertIn(lines[1], {self.DROPPED % (stamp, self.retired(1)[0]) for stamp in stamps})

    def test_without_state_event_log_older_rows_go_to_the_default_log_in_order(self):
        self.write(document(running=RUNNING_HEADER + ["| a-1 | r | T | 08:00:00 |"],
                            retired=RETIRED_HEADER + self.retired(7)))
        result, stamps = self.run_on_clock("agent-stop", "a-1")
        self.assertEqual(0, result.code, result.err)
        self.assertIn(result.text, self.stopped(self.retired(7)[3:], stamps), result.text)
        with open(os.path.join(self.project, ".plans", "state-events.log")) as f:
            lines = f.read().splitlines()
        self.assertEqual(3, len(lines), lines)
        for line, row in zip(lines, self.retired(3)):
            self.assertIn(line, {self.DROPPED % (stamp, row) for stamp in stamps})

    def test_a_log_that_cant_be_written_exits_3_and_leaves_the_state_unchanged(self):
        before = document(running=RUNNING_HEADER + ["| a-1 | r | T | 08:00:00 |"], retired=RETIRED_HEADER + self.retired(5))
        self.write(before)
        result = self.run_script("agent-stop", "a-1", "09:10:00", env=dict(self.env, STATE_EVENT_LOG=self.elsewhere))
        self.assertUnchanged(result, 3, before)
        self.assertIn("log", result.err)


class ReceivedTests(StateCase):
    """received: append "<stamp> <event> (received by <stamp>)" to the event log and print the stamp."""

    def test_received_appends_one_line_stamped_with_the_clock_time_and_prints_only_the_stamp(self):
        custom = os.path.join(self.tmp, "events.log")
        rows = {"STATE_EVENT_LOG": (dict(self.env, STATE_EVENT_LOG=custom), custom, "earlier event\n"),
                "default log": (self.env, os.path.join(self.project, ".plans", "state-events.log"), "earlier event\n"),
                "new log": (dict(self.env, STATE_EVENT_LOG=os.path.join(self.tmp, "new.log")),
                            os.path.join(self.tmp, "new.log"), None)}
        for name, (env, log, earlier) in rows.items():
            with self.subTest(name=name):
                if earlier is not None:
                    with open(log, "w") as f:
                        f.write(earlier)
                before = document(next=["kept"])
                self.write(before)
                result, stamps = self.run_on_clock("received", "QA T5 PASS", env=env)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual("", result.err)
                stamp = result.out[:-1]
                self.assertIn(stamp, stamps)
                self.assertEqual(stamp + "\n", result.out)
                with open(log) as f:
                    self.assertEqual((earlier or "") + "%s QA T5 PASS (received by %s)\n" % (stamp, stamp), f.read())
                self.assertEqual(before, result.text)

    def test_an_event_that_isnt_one_line_of_utf8_text_exits_1_on_one_line_and_leaves_the_log_unchanged(self):
        log = os.path.join(self.project, ".plans", "state-events.log")
        for event in ("", "QA T5\nPASS", "QA T5\rPASS", "QA T5\x85PASS", "QA T5 \udcff"):
            with self.subTest(event=event):
                with open(log, "w") as f:
                    f.write("earlier event\n")
                result = self.run_script("received", event)
                self.assertEqual(1, result.code, result.err)
                self.assertNotIn("Traceback", result.err)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertEqual("", result.out)
                with open(log) as f:
                    self.assertEqual("earlier event\n", f.read())

    def make_unwritable_log(self):
        log = os.path.join(self.tmp, "locked.log")
        with open(log, "w") as f:
            f.write("earlier event\n")
        os.chmod(log, 0o444)
        return log

    def test_a_log_that_cant_be_written_exits_3_on_one_line_and_prints_nothing(self):
        rows = {"a folder": lambda: self.elsewhere, "read-only file": self.make_unwritable_log}
        for name, make in rows.items():
            with self.subTest(name=name):
                log = make()
                result = self.run_script("received", "QA T5 PASS", env=dict(self.env, STATE_EVENT_LOG=log))
                self.assertEqual(3, result.code, result.err)
                self.assertNotIn("Traceback", result.err)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertIn("can't append to the event log %s" % log, result.err)
                self.assertEqual("", result.out)
        with open(os.path.join(self.tmp, "locked.log")) as f:
            self.assertEqual("earlier event\n", f.read())


class LogTests(StateCase):
    """log: append "<stamp> <text>" to the event log and print nothing."""

    def event_log(self):
        return os.path.join(self.project, ".plans", "state-events.log")

    def test_log_appends_one_line_stamped_with_the_clock_time_and_leaves_state_md_alone(self):
        custom = os.path.join(self.tmp, "events.log")
        for name, env, path, earlier in (("default log", self.env, self.event_log(), "earlier event\n"),
                                         ("STATE_EVENT_LOG", dict(self.env, STATE_EVENT_LOG=custom), custom, ""),):
            with self.subTest(name=name):
                with open(path, "w") as f:
                    f.write(earlier)
                before = document(next=["kept"])
                self.write(before)
                result, stamps = self.run_on_clock("log", "QA T5 PASS", env=env)
                self.assertEqual((0, "", ""), (result.code, result.err, result.out))
                with open(path) as f:
                    line = f.read()[len(earlier):]
                self.assertEqual("QA T5 PASS\n", line[len(line) - len("QA T5 PASS\n"):])
                self.assertIn(line[:-len(" QA T5 PASS\n")], stamps)
                self.assertEqual(before, result.text)

    def test_bad_log_arguments_print_the_usage_with_the_log_line(self):
        for args in (["log"], ["log", "QA T5", "PASS"]):
            with self.subTest(args=args):
                result = self.run_script(*args)
                self.assertEqual(1, result.code, result.err)
                self.assertIn("state.sh log <TEXT>", result.err)

    def test_text_that_isnt_one_line_of_utf8_exits_1_on_one_line_and_leaves_the_log_unchanged(self):
        before = document(next=["kept"])
        self.write(before)
        for text in ("", "QA T5\nPASS", "QA T5 PASS\n", "QA T5\rPASS", "QA T5\x85PASS", "QA T5 | PASS", "QA T5 \udcff"):
            with self.subTest(text=text):
                with open(self.event_log(), "w") as f:
                    f.write("earlier event\n")
                result = self.run_script("log", text)
                self.assertEqual(1, result.code, result.err)
                self.assertNotIn("Traceback", result.err)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertEqual("", result.out)
                self.assertEqual(before, result.text)
                with open(self.event_log()) as f:
                    self.assertEqual("earlier event\n", f.read())

    def test_a_log_that_cant_be_written_exits_3_on_one_line(self):
        before = document(next=["kept"])
        self.write(before)
        result = self.run_script("log", "QA T5 PASS", env=dict(self.env, STATE_EVENT_LOG=self.elsewhere))
        self.assertEqual(3, result.code, result.err)
        self.assertNotIn("Traceback", result.err)
        self.assertEqual(1, len(result.err.splitlines()), result.err)
        self.assertIn("can't append to the event log %s" % self.elsewhere, result.err)
        self.assertEqual("", result.out)
        self.assertEqual(before, result.text)

    def test_log_neither_reads_nor_stamps_state_md_and_takes_no_lock(self):
        before = "not a state file\n"
        self.write(before)
        os.utime(self.path, (1, 1))
        result = self.run_script("log", "QA T5 PASS")
        self.assertEqual((0, "", ""), (result.code, result.err, result.out))
        self.assertEqual(before, result.text)
        self.assertEqual(1, int(os.stat(self.path).st_mtime))
        self.assertEqual(["STATE.md", "state-events.log"], sorted(os.listdir(os.path.dirname(self.path))))


class StalledCase(StateCase):
    """STATE_TASKS_DIR is a session's tasks folder outside the project; each row's output file is written there."""

    def setUp(self):
        super().setUp()
        self.tasks = os.path.join(self.tmp, "session", "tasks")
        os.makedirs(self.tasks)
        self.env = dict(self.env, STATE_TASKS_DIR=self.tasks)

    def output(self, agent, minutes):
        """Write tasks/<agent>.output, last modified `minutes` ago and last read now, and return its path."""
        path = os.path.join(self.tasks, agent + ".output")
        with open(path, "w") as f:
            f.write("{}\n")
        now = time.time()
        os.utime(path, (now, now - minutes * 60))
        return path

    def running(self, *rows):
        """STATE.md with these (ID, Role, Task) Running agents rows, written to the file and returned."""
        text = document(running=RUNNING_HEADER + ["| %s | %s | %s | 10:00:00 EST |" % row for row in rows]
                        if rows else [])
        self.write(text)
        return text

    def write(self, text):
        """Write STATE.md dated 1 s after the epoch, so a rewrite shows in its modification time."""
        super().write(text)
        os.utime(self.path, (1, 1))

    def assertUntouched(self, result, code, before):
        """assertUnchanged, and STATE.md wasn't rewritten (its date is kept) and no lock or other file was created."""
        self.assertUnchanged(result, code, before)
        self.assertEqual(1, int(os.stat(self.path).st_mtime))
        self.assertEqual(["STATE.md"], os.listdir(os.path.dirname(self.path)))

    def stalled(self, *rows, env=None):
        """stdout of `stalled` on these rows, after checking that it exits 0, says nothing on stderr and leaves
        STATE.md untouched."""
        before = self.running(*rows)
        result = self.run_script("stalled", env=env)
        self.assertUntouched(result, 0, before)
        self.assertEqual("", result.err)
        return result.out


class StalledTests(StalledCase):
    """stalled: list each Running agents row whose output file is 10 or more whole minutes old, reading only."""

    def test_rows_whose_output_file_is_10_or_more_minutes_old_are_listed_in_table_order_with_the_age(self):
        for minutes in (12, 10):
            with self.subTest(minutes=minutes):
                self.output("a1b2c3d4", minutes)
                self.output("e5f6a7b8", 1)
                self.output("c9d0e1f2", 30)
                out = self.stalled(("a1b2c3d4", "csharp-api-developer", "#422 caf\xe9"), ("e5f6a7b8", "qa-analyst", "#1"),
                                   ("c9d0e1f2", "sql-developer", "#2"))
                self.assertEqual("a1b2c3d4 csharp-api-developer #422 caf\xe9 %dm\nc9d0e1f2 sql-developer #2 30m\n"
                                 % minutes, out)

    def test_a_row_9_minutes_old_or_an_empty_table_lists_nothing_and_exits_0(self):
        for name, rows in (("9 minutes", [("a1b2c3d4", "csharp-api-developer", "#422")]), ("empty", [])):
            with self.subTest(name=name):
                self.output("a1b2c3d4", 9)
                self.assertEqual("", self.stalled(*rows))


class OutputAgeTests(StalledCase):
    """output_age: the whole minutes since the output file's target was last modified, or None when there's none."""

    def test_a_symlinked_output_file_is_aged_by_its_target_not_the_newer_link(self):
        target = os.path.join(self.tmp, "session", "real.output")
        os.rename(self.output("a1b2c3d4", 12), target)
        link = os.path.join(self.tasks, "a1b2c3d4.output")
        os.symlink(target, link)
        now = time.time()
        os.utime(link, (now, now), follow_symlinks=False)
        self.assertEqual("a1b2c3d4 csharp-api-developer #422 12m\n",
                         self.stalled(("a1b2c3d4", "csharp-api-developer", "#422")))

    def test_a_row_without_an_output_file_or_with_a_dangling_link_is_listed_as_no_output_file(self):
        for name in ("missing", "dangling link"):
            with self.subTest(name=name):
                link = os.path.join(self.tasks, "a1b2c3d4.output")
                if name == "dangling link":
                    os.symlink(os.path.join(self.tmp, "gone.output"), link)
                self.assertEqual("a1b2c3d4 csharp-api-developer #422 no output file\n",
                                 self.stalled(("a1b2c3d4", "csharp-api-developer", "#422")))

    def test_an_output_file_that_cant_be_read_exits_3_on_one_line_and_lists_nothing(self):
        # A tasks folder that is a file: stat fails with "Not a directory", not "No such file".
        folder = os.path.join(self.tmp, "session", "file")
        with open(folder, "w") as f:
            f.write("")
        before = self.running(("a1b2c3d4", "csharp-api-developer", "#422"))
        result = self.run_script("stalled", env=dict(self.env, STATE_TASKS_DIR=folder))
        self.assertUntouched(result, 3, before)
        self.assertEqual(1, len(result.err.splitlines()), result.err)
        self.assertIn("can't read the output file %s: " % os.path.join(folder, "a1b2c3d4.output"), result.err)
        self.assertEqual("", result.out)


class TasksDirTests(StalledCase):
    """tasks_dir: $STATE_TASKS_DIR, relative to the project folder; unset or empty is refused."""

    def test_without_state_tasks_dir_it_exits_2_on_one_line_and_lists_nothing(self):
        self.output("a1b2c3d4", 12)
        rows = self.running(("a1b2c3d4", "csharp-api-developer", "#422"))
        unset = dict(self.env)
        del unset["STATE_TASKS_DIR"]
        # The last row's file isn't a state file, which load() refuses with exit 3; the unset folder is checked first.
        for name, env, before in (("unset", unset, rows), ("empty", dict(self.env, STATE_TASKS_DIR=""), rows),
                                  ("unset, not a state file", unset, "not a state file\n")):
            with self.subTest(name=name):
                self.write(before)
                result = self.run_script("stalled", env=env)
                self.assertUntouched(result, 2, before)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertIn("STATE_TASKS_DIR is unset", result.err)
                self.assertEqual("", result.out)

    def test_a_relative_state_tasks_dir_is_read_under_the_project_folder(self):
        tasks = os.path.join(self.project, "session", "tasks")
        os.makedirs(tasks)
        os.rename(self.output("a1b2c3d4", 12), os.path.join(tasks, "a1b2c3d4.output"))
        out = self.stalled(("a1b2c3d4", "csharp-api-developer", "#422"),
                           env=dict(self.env, STATE_TASKS_DIR=os.path.join("session", "tasks")))
        self.assertEqual("a1b2c3d4 csharp-api-developer #422 12m\n", out)


class QueueAddTests(StateCase):
    """queue_add: add an open decision."""

    def test_queue_add_appends_a_row_with_all_five_fields(self):
        self.write(document(queue=QUEUE_HEADER + ["| H-7 | sandbox | ask | allow | user |"]))
        result = self.run_script("queue-add", "H-10", "hooksPath check", "note first", "stop", "architect")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(queue=QUEUE_HEADER + ["| H-7 | sandbox | ask | allow | user |",
                                                        "| H-10 | hooksPath check | note first | stop | architect |"]),
                         result.text)

    def test_queue_add_refuses_an_id_already_queued(self):
        before = document(queue=QUEUE_HEADER + ["| H-7 | sandbox | ask | allow | user |"])
        self.write(before)
        result = self.run_script("queue-add", "H-7", "other", "a", "b", "user")
        self.assertUnchanged(result, 2, before)
        self.assertIn("H-7", result.err)


class QueueRemoveTests(StateCase):
    """queue_remove: remove a decision once it's made."""

    def test_queue_remove_removes_only_that_row(self):
        self.write(document(queue=QUEUE_HEADER + ["| H-7 | a | b | c | user |", "| H-8 | d | e | f | user |"],
                            next=["kept"]))
        result = self.run_script("queue-remove", "H-7")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(queue=QUEUE_HEADER + ["| H-8 | d | e | f | user |"], next=["kept"]), result.text)

    def test_removing_the_last_row_leaves_the_section_empty(self):
        self.write(document(queue=QUEUE_HEADER + ["| H-7 | a | b | c | user |"]))
        result = self.run_script("queue-remove", "H-7")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(), result.text)

    def test_queue_remove_refuses_an_id_that_isnt_queued(self):
        before = document(queue=QUEUE_HEADER + ["| H-7 | a | b | c | user |"])
        self.write(before)
        result = self.run_script("queue-remove", "H-9")
        self.assertUnchanged(result, 2, before)
        self.assertIn("H-9", result.err)


class StackRowsTests(StateCase):
    """stack_rows: open branches from `gh stack view --json`, top of the stack first."""

    def test_stack_refresh_lists_open_branches_top_first_with_a_short_sha_and_the_pr(self):
        self.write(document(stack=STACK_HEADER + ["| stale | 0000000 | #1 |"], next=["kept"]))
        self.write_gh({"expect_cwd": self.project, "stack": {"trunk": "main", "currentBranch": "b3", "branches": [
            branch("b0", sha(0xa0), 240, merged=True), branch("b1", sha(0xa1), 241), branch("b2", sha(0xa2)),
            branch("b3", sha(0xa3), 243)]}})
        result = self.run_script("stack-refresh")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(stack=STACK_HEADER + ["| b3 | 00000a3 | #243 |", "| b2 | 00000a2 | - |",
                                                        "| b1 | 00000a1 | #241 |"], next=["kept"]), result.text)

    def test_unexpected_gh_output_exits_3_and_is_left_unchanged(self):
        before = document(stack=STACK_HEADER + ["| kept | 0000000 | #1 |"])
        for output in ("not json", '{"branches": [{"name": "b1"}]}', '{"trunk": "main"}',
                       '{"branches": [{"name": "a|b", "head": "%s", "isMerged": false}]}' % sha(1),
                       '{"branches": [{"name": 5, "isMerged": false}]}', '{"branches": [{"isMerged": false}]}',
                       '{"branches": [{"name": "b1", "head": null, "isMerged": false}]}',
                       # A JSON escape for a lone surrogate, which can't be written to the UTF-8 file.
                       '{"branches": [{"name": "b\\ud800", "head": "%s", "isMerged": false}]}' % sha(1)):
            with self.subTest(output=output):
                self.write(before)
                self.write_gh({"raw_output": {"view": output}})
                result = self.run_script("stack-refresh")
                self.assertUnchanged(result, 3, before)


class BranchShaTests(StateCase):
    """branch_sha: a branch gh lists without a head (no commits of its own yet) gets its SHA from git."""

    def test_a_branch_without_a_head_is_listed_with_its_git_sha_and_no_pr(self):
        first = self.init_repository()
        self.git("branch", "fresh")
        self.commit("c2")
        self.write(document(next=["kept"]))
        self.write_gh({"stack": {"trunk": "main", "currentBranch": "fresh", "branches": [
            branch("b1", sha(0xa1), 241), branch("fresh", None)]}})
        result = self.run_script("stack-refresh")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(stack=STACK_HEADER + ["| fresh | %s | - |" % first[:7], "| b1 | 00000a1 | #241 |"],
                                  next=["kept"]), result.text)

    def test_a_branch_without_a_head_that_git_cant_resolve_shows_a_dash(self):
        self.init_repository()
        # A missing branch, and a name git would read as a range rather than as one branch.
        for name in ("gone", "issue-279-state..issue-279-state"):
            with self.subTest(name=name):
                self.write(document())
                self.write_gh({"stack": {"trunk": "main", "currentBranch": "b1", "branches": [
                    branch("b1", sha(0xa1), 241), branch(name, None)]}})
                result = self.run_script("stack-refresh")
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(document(stack=STACK_HEADER + ["| %s | - | - |" % name, "| b1 | 00000a1 | #241 |"]),
                                 result.text)

    def test_the_sha_is_the_branchs_even_when_a_tag_has_the_same_name(self):
        first = self.init_repository()
        self.git("branch", "fresh")
        self.commit("c2")
        self.git("tag", "fresh")
        self.write(document())
        self.write_gh({"stack": {"trunk": "main", "currentBranch": "fresh", "branches": [branch("fresh", None)]}})
        result = self.run_script("stack-refresh")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(stack=STACK_HEADER + ["| fresh | %s | - |" % first[:7]]), result.text)


class TrimTests(StateCase):
    """trim_stack: a long stack keeps its top five branches, a count of the rest and its bottom branch."""

    def test_a_long_stack_shows_the_top_five_a_count_and_the_bottom_branch(self):
        rows = {7: ["| b%d | %s | #%d |" % (n, sha(n)[:7], 200 + n) for n in range(7, 0, -1)],
                8: ["| b%d | %s | #%d |" % (n, sha(n)[:7], 200 + n) for n in range(8, 3, -1)]
                + ["| (2 more) | - | - |", "| b1 | 0000001 | #201 |"]}
        for count, expected in rows.items():
            with self.subTest(count=count):
                self.write(document())
                self.write_gh({"stack": {"trunk": "main", "currentBranch": "b1", "branches": [
                    branch("b%d" % n, sha(n), 200 + n) for n in range(1, count + 1)]}})
                result = self.run_script("stack-refresh")
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(document(stack=STACK_HEADER + expected), result.text)


class GitHeadTests(StateCase):
    """git_head: without a gh stack, the stack heads come from git."""

    def test_without_a_gh_stack_it_lists_the_git_branch_and_head(self):
        head = self.init_repository()
        self.write(document())
        self.write_gh({"fail_stack": True})
        result = self.run_script("stack-refresh")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(stack=STACK_HEADER + ["| issue-279-state | %s | - |" % head[:7]]), result.text)

    def test_a_detached_head_without_a_gh_stack_is_listed_as_detached(self):
        head = self.init_repository()
        self.git("checkout", "-q", "--detach")
        self.write(document())
        self.write_gh({"fail_stack": True})
        result = self.run_script("stack-refresh")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(stack=STACK_HEADER + ["| (detached) | %s | - |" % head[:7]]), result.text)

    def test_without_gh_or_git_it_exits_3_and_is_left_unchanged(self):
        before = document(stack=STACK_HEADER + ["| kept | 0000000 | #1 |"])
        self.write(before)
        self.write_gh({"fail_stack": True})
        result = self.run_script("stack-refresh")
        self.assertUnchanged(result, 3, before)
        self.assertIn("git", result.err)


class StackRefreshTreeTests(StateCase):
    """stack_refresh <TREE>: gh and git run in the worktree, and the project's STATE.md is written, never the tree's."""

    def make_tree(self, branch_name):
        """A git repository at tmp/wt-7 on `branch_name`, with no commits; returns its path."""
        tree = os.path.join(self.tmp, "wt-7")
        os.mkdir(tree)
        self.git("init", "-q", "-b", branch_name, cwd=tree)
        return tree

    def test_gh_and_git_run_in_the_tree_and_the_projects_state_md_lists_its_stack(self):
        tree = self.make_tree("b-1")
        first = self.commit("c1", cwd=tree)
        os.symlink(tree, os.path.join(self.tmp, "wt-link"))
        # b-1 has no head, so its SHA can only come from git in the tree; the project isn't a repository.
        self.write_gh({"expect_cwd": tree, "stack": {"trunk": "main", "currentBranch": "b-2", "branches": [
            branch("b-1", None), branch("b-2", sha(0xb2), 302)]}})
        for argument in (tree, os.path.join("..", "wt-7"), os.path.join(self.tmp, "wt-link")):
            with self.subTest(argument=argument):
                self.write(document(next=["kept"]))
                result = self.run_script("stack-refresh", argument)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(document(stack=STACK_HEADER + ["| b-2 | 00000b2 | #302 |", "| b-1 | %s | - |"
                                                                % first[:7]], next=["kept"]), result.text)
                self.assertFalse(os.path.lexists(os.path.join(tree, ".plans")))

    def test_without_a_gh_stack_it_lists_the_trees_branch_and_head(self):
        self.init_repository()
        tree = self.make_tree("wt-branch")
        head = self.commit("t1", cwd=tree)
        self.write(document())
        self.write_gh({"fail_stack": True})
        result = self.run_script("stack-refresh", tree)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(document(stack=STACK_HEADER + ["| wt-branch | %s | - |" % head[:7]]), result.text)
        self.assertFalse(os.path.lexists(os.path.join(tree, ".plans")))

    def test_a_head_git_cant_read_exits_3_naming_the_folder_it_ran_in(self):
        before = document(stack=STACK_HEADER + ["| kept | 0000000 | #1 |"])
        self.write_gh({"fail_stack": True})
        self.git("init", "-q", "-b", "issue-279-state")
        tree = self.make_tree("unborn")
        with self.subTest(tree=None):
            self.write(before)
            result = self.run_script("stack-refresh")
            self.assertUnchanged(result, 3, before)
            self.assertEqual(["state: gh stack view failed and git can't read HEAD in %s" % self.project],
                             result.err.splitlines())
        # Now the project has a HEAD, so git run there instead of in the tree would succeed.
        self.commit("c1")
        with self.subTest(tree=tree):
            self.write(before)
            result = self.run_script("stack-refresh", tree)
            self.assertUnchanged(result, 3, before)
            self.assertEqual(["state: gh stack view failed and git can't read HEAD in %s" % tree],
                             result.err.splitlines())
        # A git work tree with no commits, whose name holds a line break, is named on one line.
        broken_name = os.path.join(self.tmp, "wt\n7")
        os.mkdir(broken_name)
        self.git("init", "-q", "-b", "unborn", cwd=broken_name)
        with self.subTest(tree=broken_name):
            self.write(before)
            result = self.run_script("stack-refresh", broken_name)
            self.assertUnchanged(result, 3, before)
            self.assertEqual(["state: gh stack view failed and git can't read HEAD in '%s'"
                              % os.path.join(self.tmp, "wt\\n7")], result.err.splitlines())


class CheckTreeTests(StateCase):
    """check_tree: a <TREE> gh and git can't run in exits 2 on one line naming it and the reason, before any gh call,
    and STATE.md is left unchanged."""

    def folder(self, name, mode=None):
        path = os.path.join(self.tmp, name)
        os.mkdir(path)
        if mode is not None:
            os.chmod(path, mode)
            self.addCleanup(os.chmod, path, 0o755)
        return path

    def test_a_tree_that_cant_be_used_exits_2_on_one_line_naming_it_and_leaves_state_md_unchanged(self):
        regular = os.path.join(self.tmp, "file")
        open(regular, "w").close()
        broken = os.path.join(self.tmp, "broken")
        os.symlink(os.path.join(self.tmp, "nowhere"), broken)
        file_link = os.path.join(self.tmp, "file-link")
        os.symlink(regular, file_link)
        repository = self.folder("repository")
        self.git("init", "-q", "-b", "b-1", cwd=repository)
        rows = ((os.path.join(self.tmp, "missing"), "doesn't exist"), ("", "doesn't exist"),
                (regular, "isn't a folder"), (file_link, "isn't a folder"), (broken, "is a broken link"),
                (self.folder("closed", 0o000), "can't be opened"), (self.folder("unenterable", 0o600), "can't be opened"),
                (self.folder("plain"), "isn't a git worktree"),
                (os.path.join(repository, ".git"), "isn't a git worktree"))
        before = document(stack=STACK_HEADER + ["| kept | 0000000 | #1 |"])
        # A stack gh would show from anywhere, so a tree that isn't checked is written over Stack heads.
        self.write_gh({"stack": {"trunk": "main", "currentBranch": "b1", "branches": [branch("b1", sha(0xa1), 241)]}})
        for tree, reason in rows:
            with self.subTest(tree=tree):
                self.write(before)
                result = self.run_script("stack-refresh", tree)
                self.assertUnchanged(result, 2, before)
                self.assertEqual(["Refused: the tree %s %s" % (tree, reason)], result.err.splitlines())
                self.assertEqual("", result.out)
                with open(self.gh_log) as f:
                    self.assertEqual("", f.read())
                # The script runs in self.elsewhere, so the empty tree is that folder.
                self.assertFalse(os.path.lexists(os.path.join(self.elsewhere, tree, ".plans")))

    def test_a_tree_named_with_a_line_break_is_refused_on_one_line(self):
        before = document(stack=STACK_HEADER + ["| kept | 0000000 | #1 |"])
        self.write(before)
        result = self.run_script("stack-refresh", "wt\n7")
        self.assertUnchanged(result, 2, before)
        self.assertEqual(["Refused: the tree 'wt\\n7' doesn't exist"], result.err.splitlines())


class BoundedRunTests(StateCase):
    """bounded_run: a timed run() runs in its cwd, or else the project folder. state.py is loaded in this process from
    beside the script under test."""

    def test_a_timed_command_runs_in_its_cwd_or_else_the_project_folder(self):
        spec = importlib.util.spec_from_file_location("state_under_test", os.path.join(os.path.dirname(script),
                                                                                       "state.py"))
        state = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(state)
        command = [sys.executable, "-I", "-c", "import os; print(os.getcwd())"]
        # The runner's own folder is neither of these, so a command run there fails both rows.
        for cwd, expected in ((self.elsewhere, self.elsewhere), (None, self.project)):
            with self.subTest(cwd=cwd), mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": self.project}):
                code, out = state.run(*command, timeout=30, cwd=cwd)
                self.assertEqual((0, os.path.realpath(expected)), (code, os.path.realpath(out.strip())))


class RunTests(StateCase):
    """run: gh and git output is read as UTF-8 whatever the locale, output that isn't UTF-8 is a failure, and their
    error messages aren't read."""

    # A stack whose branch name holds the byte 0xff; the fake gh writes the surrogate as that byte.
    RAW_STACK = '{"branches": [{"name": "b\udcff", "head": "%s", "isMerged": false}]}' % sha(0xa1)

    def branch_head(self, name):
        """Make the git branch `name` (bytes) HEAD. It goes in packed-refs, since macOS file systems refuse a file
        name that isn't UTF-8."""
        head = self.init_repository()
        with open(os.path.join(self.project, ".git", "packed-refs"), "ab") as f:
            f.write(b"%s refs/heads/%s\n" % (head.encode(), name))
        self.git("symbolic-ref", "HEAD", b"refs/heads/" + name)
        return head

    def test_gh_or_git_output_that_isnt_utf8_exits_3_on_one_line_and_is_left_unchanged(self):
        # A git branch name may hold any byte but a few ASCII ones.
        self.branch_head(b"b\xff")
        before = document(stack=STACK_HEADER + ["| kept | 0000000 | #1 |"])
        for name, gh in (("gh", {"raw_output": {"view": self.RAW_STACK}}), ("git", {"fail_stack": True})):
            with self.subTest(name=name):
                self.write(before)
                self.write_gh(gh)
                result = self.run_script("stack-refresh")
                self.assertUnchanged(result, 3, before)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertIn("state: %s " % name, result.err)
                self.assertIn("printed output that can't be decoded", result.err)

    def test_a_gh_error_message_that_isnt_utf8_still_falls_back_to_git(self):
        head = self.init_repository()
        self.write(document())
        # The stack is there so that a fake that ignored raw_error would succeed and show b1 instead of git's branch.
        self.write_gh({"raw_error": {"view": self.RAW_STACK},
                       "stack": {"trunk": "main", "currentBranch": "b1", "branches": [branch("b1", sha(0xa1), 241)]}})
        result = self.run_script("stack-refresh")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("", result.err)
        self.assertEqual(document(stack=STACK_HEADER + ["| issue-279-state | %s | - |" % head[:7]]), result.text)

    def test_gh_and_git_output_is_read_as_utf8_under_a_latin1_locale(self):
        head = self.branch_head("caf\xe9".encode("utf-8"))
        env = self.latin1_env()
        # Raw output, since the fake's JSON would escape the é as ASCII.
        raw = '{"branches": [{"name": "caf\xe9", "head": "%s", "isMerged": false, "pr": {"number": 241}}]}' % sha(0xa1)
        rows = (("gh", {"raw_output": {"view": raw}}, "| caf\xe9 | 00000a1 | #241 |"),
                ("git", {"fail_stack": True}, "| caf\xe9 | %s | - |" % head[:7]))
        for name, gh, row in rows:
            with self.subTest(name=name):
                self.write(document())
                self.write_gh(gh)
                result = self.run_script("stack-refresh", env=env)
                self.assertEqual(0, result.code, result.err)
                self.assertEqual(document(stack=STACK_HEADER + [row]), result.text)


class ReportTests(StateCase):
    """report: stdin is saved to a new 0600 file in the reports folder and its path is recorded in Pointers."""

    DATA = "Report \u00e9\r\n  indented   \nno final newline".encode("utf-8")
    RUNNING = RUNNING_HEADER + ["| A1 | qa | #1 | 01:02:03 EST |"]
    RETIRED = RETIRED_HEADER + ["| R1 | qa | #1 | 01:02:03 EST | 02:03:04 EST |"]
    NAME = r"%s-turn%s-\d{8}T\d{6}Z-[0-9a-f]{8}\.md"

    def report(self, *args, data=None, env=None):
        done = subprocess.run([script, "report"] + list(args), input=self.DATA if data is None else data,
                              capture_output=True, env=env or self.env, cwd=self.elsewhere, timeout=60)
        return Result(done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8"), self.text())

    @property
    def reports(self):
        return os.path.join(self.project, ".plans", "reports")

    def saved(self, result, agent, turn, data=None):
        """The path and digest line after checking the two stdout lines, the file's name, folder, mode and bytes."""
        data = self.DATA if data is None else data
        self.assertEqual(0, result.code, result.err)
        path, digest, rest = result.out.split("\n")
        self.assertEqual("", rest)
        self.assertEqual("sha256 " + hashlib.sha256(data).hexdigest(), digest)
        self.assertEqual(self.reports, os.path.dirname(path))
        self.assertRegex(os.path.basename(path), self.NAME % (agent, turn))
        self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
        with open(path, "rb") as f:
            self.assertEqual(data, f.read())
        return path, digest

    def line(self, agent, path, digest):
        return "- Report of %s: %s (%s)" % (agent, path, digest)

    def test_a_running_agents_report_is_saved_and_its_path_is_recorded_in_pointers(self):
        self.write(document(running=self.RUNNING))
        result = self.report("A1", "2")
        path, digest = self.saved(result, "A1", "2")
        self.assertEqual(document(running=self.RUNNING, pointers=[self.line("A1", path, digest)]), result.text)

    def test_a_retired_agents_report_is_saved_and_its_path_is_recorded_in_pointers(self):
        self.write(document(retired=self.RETIRED))
        result = self.report("R1", "1")
        path, digest = self.saved(result, "R1", "1")
        self.assertEqual(document(retired=self.RETIRED, pointers=[self.line("R1", path, digest)]), result.text)

    def test_a_second_report_replaces_the_agents_line_and_leaves_other_pointers(self):
        self.write(document(running=self.RUNNING, pointers=["- Other pointer"]))
        self.report("A1", "1")
        second = b"second"
        result = self.report("A1", "2", data=second)
        path, digest = self.saved(result, "A1", "2", second)
        self.assertEqual(document(running=self.RUNNING, pointers=["- Other pointer", self.line("A1", path, digest)]),
                         result.text)
        self.assertEqual(2, len(os.listdir(self.reports)))

    def test_the_event_log_gets_one_report_line_with_a_stamp(self):
        self.write(document(running=self.RUNNING))
        result = self.report("A1", "2")
        path, digest = self.saved(result, "A1", "2")
        with open(os.path.join(self.project, ".plans", "state-events.log"), encoding="utf-8") as f:
            logged = f.read().splitlines()
        self.assertEqual(1, len(logged), logged)
        self.assertRegex(logged[0], r"^\d\d:\d\d:\d\d \S+ report A1 turn 2 %s %s$" % (re.escape(path), digest))

    def test_an_agent_not_in_the_registry_is_refused_and_nothing_is_written(self):
        self.write(document(running=self.RUNNING, retired=self.RETIRED))
        before = self.text()
        self.assertFalse(os.path.lexists(self.path + ".lock"))
        result = self.report("B9", "1")
        self.assertEqual(2, result.code, result.err)
        self.assertIn("report refused: B9 is not in the registry", result.err)
        self.assertEqual("", result.out)
        self.assertEqual(before, result.text)
        self.assertEqual(["STATE.md"], os.listdir(os.path.join(self.project, ".plans")))

    def test_an_event_log_that_cannot_be_written_removes_the_file_and_leaves_state_unchanged(self):
        self.write(document(running=self.RUNNING))
        before = self.text()
        result = self.report("A1", "1", env=dict(self.env, STATE_EVENT_LOG="no-such-folder/log"))
        self.assertEqual(3, result.code, result.err)
        self.assertIn("event log", result.err)
        self.assertEqual(before, result.text)
        self.assertEqual([], os.listdir(self.reports) if os.path.isdir(self.reports) else [])

    def test_a_state_replacement_that_fails_logs_no_event_and_removes_the_file(self):
        self.write(document(running=self.RUNNING))
        plans = os.path.join(self.project, ".plans")
        log = os.path.join(plans, "state-events.log")
        os.mkdir(self.reports)
        open(self.path + ".lock", "w").close()
        with open(log, "w") as f:
            f.write("earlier entry\n")
        before = self.text()
        os.chmod(plans, 0o555)  # STATE.md's temporary file can't be created; the log and the reports folder can be
        try:
            result = self.report("A1", "1")
        finally:
            os.chmod(plans, 0o755)
        self.assertEqual(3, result.code, result.err)
        self.assertEqual(before, self.text())
        with open(log) as f:
            self.assertEqual("earlier entry\n", f.read())
        self.assertEqual([], os.listdir(self.reports))

    def test_report_lines_of_agents_that_left_both_tables_are_dropped_and_other_pointers_kept(self):
        ids = ["A%d" % n for n in range(1, 7)]
        self.write(document(running=RUNNING_HEADER + ["| %s | qa | #1 | 01:02:03 EST |" % i for i in ids],
                            pointers=["- Other pointer", "- Another pointer"]))
        for agent in ids:
            self.assertEqual(0, self.report(agent, "1").code)
            self.assertEqual(0, self.run_script("agent-stop", agent).code)
        self.assertEqual(0, self.run_script("agent-start", "A7", "qa", "T1").code)
        result = self.report("A7", "1")
        self.assertEqual(0, result.code, result.err)
        pointers = result.text.split("## Pointers\n")[1].splitlines()
        self.assertEqual(["- Other pointer", "- Another pointer"], [p for p in pointers if "Report of" not in p])
        self.assertEqual(["A%d" % n for n in range(2, 8)], [p.split(" ")[3][:-1] for p in pointers if "Report of" in p])

    def test_missing_or_bad_arguments_print_the_usage_with_the_report_line_and_exit_1(self):
        self.write(document(running=self.RUNNING))
        for args in ([], ["A1"], ["A1", "0"], ["A1", "x"], ["A1", "01"], ["A1", "1", "extra"]):
            with self.subTest(args=args):
                result = self.report(*args)
                self.assertEqual(1, result.code, result.err)
                self.assertIn("       state.sh report <ID> <TURN>\n", result.err)
                self.assertEqual("", result.out)
                self.assertFalse(os.path.lexists(self.reports))


class VerdictTests(StateCase):
    """verdict: stdin is saved as an item's verdict comment to a new 0600 file in the reports folder, and its path is
    recorded in Pointers and the event log."""

    DATA = "Not Ready \u00e9\n\n  indented   \n<!-- review-verdict -->\n".encode("utf-8")
    NAME = r"verdict-%s-\d{8}T\d{6}Z-[0-9a-f]{8}\.md"

    def verdict(self, *args, data=None):
        done = subprocess.run([script, "verdict"] + list(args), input=self.DATA if data is None else data,
                              capture_output=True, env=self.env, cwd=self.elsewhere, timeout=60)
        return Result(done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8"), self.text())

    @property
    def reports(self):
        return os.path.join(self.project, ".plans", "reports")

    def saved(self, result, number, data):
        """The pointer line after checking the two stdout lines, the file's name, folder, mode and bytes."""
        self.assertEqual(0, result.code, result.err)
        path, digest, rest = result.out.split("\n")
        self.assertEqual("", rest)
        self.assertEqual("sha256 " + hashlib.sha256(data).hexdigest(), digest)
        self.assertEqual(self.reports, os.path.dirname(path))
        self.assertRegex(os.path.basename(path), self.NAME % number)
        self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
        with open(path, "rb") as f:
            self.assertEqual(data, f.read())
        with open(os.path.join(self.project, ".plans", "state-events.log"), encoding="utf-8") as f:
            logged = f.read().splitlines()
        self.assertRegex(logged[-1], r"^\d\d:\d\d:\d\d \S+ verdict #%s %s %s$" % (number, re.escape(path), digest))
        return "- Verdict comment of #%s: %s (%s)" % (number, path, digest)

    def test_stdin_is_saved_byte_for_byte_and_its_path_recorded_in_pointers_and_the_log(self):
        self.write(document(pointers=["- Other pointer"]))
        result = self.verdict("12")
        line = self.saved(result, "12", self.DATA)
        self.assertEqual(document(pointers=["- Other pointer", line]), result.text)

    def test_a_second_verdict_replaces_the_items_line_and_keeps_other_items_lines(self):
        self.write(document(pointers=["- Other pointer"]))
        first_other = self.saved(self.verdict("7", data=b"seven"), "7", b"seven")
        self.verdict("12")
        result = self.verdict("12", data=b"second")
        line = self.saved(result, "12", b"second")
        self.assertEqual(document(pointers=["- Other pointer", first_other, line]), result.text)
        self.assertEqual(3, len(os.listdir(self.reports)))

    def test_missing_or_bad_arguments_print_the_usage_with_the_verdict_line_and_exit_1(self):
        self.write(document())
        for args in ([], ["0"], ["x"], ["01"], ["12", "extra"]):
            with self.subTest(args=args):
                result = self.verdict(*args)
                self.assertEqual(1, result.code, result.err)
                self.assertIn("       state.sh verdict <N>\n", result.err)
                self.assertEqual("", result.out)
                self.assertFalse(os.path.lexists(self.reports))


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
