"""Tests for ../mutant-workspace.sh (#2482). Every behavior test builds a throwaway git repository in a temporary folder
and runs mutant-workspace.sh in it as a subprocess, with TMPDIR set to another temporary folder outside that repository,
so no behavior test touches the live checkout; the module checks at its end that the live checkout's `git status` is
unchanged. The build tests put a fake `dotnet` first on PATH; no test runs the real `dotnet`. The `build` and `run`
tests use the real `sandbox-exec` (macOS) or `bwrap` (Linux), except where a fake isolator stands first on PATH, so run
this module outside the agent harness's own Bash sandbox. Class Documents reads the live checkout's documents
(criterion 7).

Usage: python3 -I -B run_mutant_workspace.py [path/to/mutant-workspace.sh]   (default: ../mutant-workspace.sh)
"""
import contextlib
import errno
import importlib.util
import io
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
sys.dont_write_bytecode = True

if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
    script = os.path.abspath(sys.argv.pop(1))
else:
    script = os.path.abspath(os.path.join(here, "..", "mutant-workspace.sh"))
ROOT = os.path.abspath(os.path.join(here, "..", "..", ".."))  # the checkout the scripts are in
SKILL = ".claude/skills/domain-rule-testing/SKILL.md"
SKILL_MIRROR = ".github/skills/domain-rule-testing/SKILL.md"
DEVELOPER = ".process/roles/developer.md"
CHECK_MIRRORS = ".claude/scripts/check-mirrors.sh"
SCRIPT_NAME = ".claude/scripts/mutant-workspace.sh"
DENIED = {errno.EPERM, errno.EACCES, errno.EROFS}
GIT_ENV = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
GIT_ENV.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"})
CODE = 'class C { string s = "ORIGINAL"; }\n'
MUTATED = 'class C { string s = "MUTANT-1"; }\n'

# A child's attempts at the live repository: a new file and an overwrite of a tracked one, each errno recorded.
ATTEMPT = '''
def attempt(path, how):
    try:
        with open(path, how) as handle:
            handle.write(b"overwritten")
        return 0
    except OSError as error:
        return error.errno
targets = [{new!r}, {tracked!r}]
if {relative!r}:
    targets = [os.path.relpath(target, os.getcwd()) for target in targets]
with open({log!r}, "w") as handle:
    json.dump({{"new": attempt(targets[0], "xb"), "tracked": attempt(targets[1], "r+b"), "targets": targets}}, handle)
'''

DOTNET = '''#!{python} -B
import json, os, re, sys
stale = []
for folder, names, _ in os.walk(".", followlinks=False):
    stale += [os.path.join(folder, name) for name in names if name in ("bin", "obj")]
with open({record!r}, "w") as handle:
    json.dump({{"argv": sys.argv[1:], "cwd": os.getcwd(), "stale": stale}}, handle)
{attempt}
with open(os.path.join("src", "Code.cs"), encoding="utf-8") as handle:
    literals = re.findall(r'"([^"]*)"', handle.read())
os.makedirs("obj", exist_ok=True)
with open(os.path.join("obj", "project.assets.json"), "w") as handle:
    handle.write("{{}}")
out = os.path.join(os.getcwd(), "bin", "Debug", "net10.0")
os.makedirs(out, exist_ok=True)
dll = os.path.join(out, "App.dll")
with open(dll, "wb") as handle:
    handle.write(b"MZ\\0" + b"".join(literal.encode({encoding!r}) for literal in literals))
if {build_line!r}:
    print("  App -> " + dll)
sys.exit({code})
'''

FAILING_ISOLATOR = '''#!{python} -B
import sys
sys.stderr.write("sandbox-exec: sandbox_apply: Operation not permitted\\n")
sys.exit(1)
'''

# Runs its child without isolating it, so only the probe can catch it.
PASSTHROUGH_ISOLATOR = '''#!{python} -B
import os, sys
args = sys.argv[1:]
if args[:1] == ["-p"]:
    args = args[2:]
elif "--" in args:
    args = args[args.index("--") + 1:]
os.execvp(args[0], args)
'''

# Runs its child without isolating it and reports success whatever the child's exit code.
LYING_ISOLATOR = '''#!{python} -B
import subprocess, sys
args = sys.argv[1:]
if args[:1] == ["-p"]:
    args = args[2:]
elif "--" in args:
    args = args[args.index("--") + 1:]
subprocess.call(args)
sys.exit(0)
'''

FAILING_CMP = '''#!{python} -B
import sys
print("differ: byte 1, line 1")
sys.exit(1)
'''


def live_status():
    return subprocess.run(["git", "-C", ROOT, "--no-optional-locks", "status", "--porcelain=v1", "-uall", "-z"],
                          capture_output=True, check=True).stdout


_live = []


def setUpModule():
    _live.append(live_status())


def tearDownModule():
    if _live and live_status() != _live[0]:
        raise AssertionError("the live checkout's git status changed during the run")


def tree_files(top, skip=()):
    """Every file and link under top (not following links): path -> ('file', bytes, executable) or ('link', target).
    Paths with a component in skip are left out."""
    found = {}
    for folder, names, files in os.walk(top, followlinks=False):
        names[:] = [name for name in names if name not in skip]
        for name in names + files:
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, top)
            if os.path.islink(path):
                found[rel] = ("link", os.readlink(path))
            elif os.path.isfile(path):
                with open(path, "rb") as handle:
                    found[rel] = ("file", handle.read(), bool(os.lstat(path).st_mode & 0o111))
    return found


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


def write(path, content):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Repo:
    """A throwaway git repository."""

    def __init__(self, path):
        self.path = path
        os.mkdir(path)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args, raw=False):
        done = subprocess.run(["git", "-C", self.path] + list(args), capture_output=True, env=GIT_ENV, check=True)
        return done.stdout if raw else done.stdout.decode("utf-8", "surrogateescape").strip()

    def put(self, path, content="x\n", kind="file"):
        full = os.path.join(self.path, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if os.path.lexists(full):
            os.unlink(full)
        if kind == "link":
            os.symlink(content, full)
            return
        write(full, content)
        os.chmod(full, 0o755 if kind == "exec" else 0o644)

    def commit(self, message="c"):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def ls_tree(self, sha):
        out = self.git("ls-tree", "-r", "-z", "--full-tree", sha, raw=True)
        found = {}
        for record in filter(None, out.split(b"\0")):
            head, path = record.split(b"\t", 1)
            found[path.decode()] = head.split()[0].decode()
        return found

    def blob(self, sha, path):
        return self.git("cat-file", "blob", "%s:%s" % (sha, path), raw=True)

    def status(self):
        return self.git("--no-optional-locks", "status", "--porcelain=v1", "-uall", "--ignored", "-z", raw=True)

    def files(self):
        return tree_files(self.path, skip=(".git",))


class Result:
    def __init__(self, done, seconds=0.0):
        self.code = done.returncode
        self.out = done.stdout.decode("utf-8", "replace")
        self.err = done.stderr.decode("utf-8", "replace")
        self.seconds = seconds

    def value(self, prefix):
        for line in self.out.splitlines():
            if line.startswith(prefix + ": "):
                return line[len(prefix) + 2:]
        return None


class Base(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="mutant-workspace-test-"))
        self.addCleanup(self.remove_base)
        for name in ("tmp", "home", "pybin", "fakebin"):
            os.mkdir(os.path.join(self.base, name))
        self.tmp = os.path.join(self.base, "tmp")  # the TMPDIR the script under test sees
        os.symlink(sys.executable, os.path.join(self.base, "pybin", "python3"))
        self.fakebin = os.path.join(self.base, "fakebin")
        self.repo = Repo(os.path.join(self.base, "repo"))
        self.repo.put("src/Code.cs", CODE)
        self.repo.put("notes.txt", "one\ntwo\nthree\n")
        self.repo.put("run.sh", "#!/bin/sh\necho run\n", "exec")
        self.repo.put("link", "src/Code.cs", "link")
        self.repo.put("App.sln", "solution\n")
        self.first = self.repo.commit("first")
        self.repo.put("notes.txt", "one\nTWO\nthree\n")
        self.second = self.repo.commit("second")

    def remove_base(self):
        for folder, names, files in os.walk(self.base):
            for name in names + files:
                path = os.path.join(folder, name)
                if not os.path.islink(path):
                    os.chmod(path, 0o700)
        shutil.rmtree(self.base)

    def env(self, **extra):
        env = dict(GIT_ENV)
        env.update({"TMPDIR": self.tmp, "HOME": os.path.join(self.base, "home"),
                    "PATH": os.pathsep.join([self.fakebin, os.path.join(self.base, "pybin"), os.environ["PATH"]])})
        env.update(extra)
        return env

    def run_script(self, *args, cwd=None, **extra):
        started = time.monotonic()
        done = subprocess.run(["bash", script] + list(args), cwd=cwd or self.repo.path, env=self.env(**extra),
                              capture_output=True, timeout=120)
        return Result(done, time.monotonic() - started)

    def expect(self, code, *args, cwd=None, **extra):
        result = self.run_script(*args, cwd=cwd, **extra)
        self.assertEqual(result.code, code, result.err + result.out)
        return result

    def prepare(self, sha=None, cwd=None):
        """(workspace, copy, original) of a new workspace for the commit (the first one by default)."""
        result = self.expect(0, "prepare", sha or self.first, cwd=cwd)
        copy = result.value("copy")
        return os.path.dirname(copy), copy, result.value("original")

    def fake(self, name, text):
        path = os.path.join(self.fakebin, name)
        write(path, text)
        os.chmod(path, 0o755)
        return path

    def fake_dotnet(self, code=0, build_line=True, attempt="", encoding="utf-16-le"):
        record = os.path.join(self.base, "dotnet-record.json")
        self.fake("dotnet", DOTNET.format(python=sys.executable, record=record, attempt=attempt, code=code,
                                          build_line=build_line, encoding=encoding))
        return record

    def workspaces(self, folder=None):
        folder = folder or self.tmp
        return [name for name in os.listdir(folder) if name.startswith("mutant-workspace-")]


class Prepare(Base):
    """Criterion 1: a scratch copy of the commit outside the repository, with an untouched original of each file."""

    def test_prepare_copies_the_commit_outside_the_repository_and_keeps_originals(self):
        self.repo.put("notes.txt", "working tree change\n")
        before = self.repo.status()
        result = self.expect(0, "prepare", self.first)
        copy, original = result.value("copy"), result.value("original")
        self.assertTrue(os.path.isdir(copy), result.out)
        self.assertTrue(copy.startswith(self.tmp + os.sep) and not copy.startswith(self.repo.path + os.sep))
        self.assertEqual(original, os.path.join(os.path.dirname(copy), "original"))
        expected = {}
        for path, mode in self.repo.ls_tree(self.first).items():
            data = self.repo.blob(self.first, path)
            expected[path] = ("link", data.decode()) if mode == "120000" else ("file", data, mode == "100755")
        for top in (copy, original):
            self.assertEqual(tree_files(top), expected, top)
        self.assertEqual(expected["notes.txt"][1], b"one\ntwo\nthree\n")
        self.assertTrue(expected["run.sh"][2])
        for folder, _, files in os.walk(original):
            for name in files:
                info = os.lstat(os.path.join(folder, name))
                if stat.S_ISREG(info.st_mode):
                    self.assertEqual(info.st_mode & 0o222, 0, name)
        self.assertEqual(self.repo.status(), before)

    def test_prepare_of_a_non_commit_exits_two_and_creates_nothing(self):
        self.expect(2, "prepare", "no-such-commit")
        self.assertEqual(self.workspaces(), [])

    def test_prepare_with_tmpdir_inside_the_repository_exits_two_and_creates_nothing(self):
        inner = os.path.join(self.repo.path, "inner")
        os.mkdir(inner)
        written = os.stat(inner).st_mtime_ns
        time.sleep(0.01)
        result = self.expect(2, "prepare", self.first, TMPDIR=inner)
        self.assertIn("refused: workspace inside the repository", result.err)
        self.assertEqual(os.listdir(inner), [])
        self.assertEqual(os.stat(inner).st_mtime_ns, written)  # not even a folder made and removed there


class Check(Base):
    """Criterion 2: the diff of a mutated file against its original, nonzero when there is none."""

    def test_check_prints_the_diff_of_a_mutated_file(self):
        _, copy, original = self.prepare()
        path = os.path.join(copy, "notes.txt")
        write(path, "one\nMUTANT\nthree\n")
        result = self.expect(0, "check", path)
        self.assertIn("-two", result.out)
        self.assertIn("+MUTANT", result.out)
        self.assertEqual(read(path), b"one\nMUTANT\nthree\n")
        self.assertEqual(read(os.path.join(original, "notes.txt")), b"one\ntwo\nthree\n")

    def test_check_of_an_unchanged_file_exits_one(self):
        _, copy, _ = self.prepare()
        result = self.expect(1, "check", os.path.join(copy, "notes.txt"))
        self.assertIn("no change", result.err)

    def test_check_of_a_path_outside_any_workspace_exits_two(self):
        self.prepare()
        self.expect(2, "check", os.path.join(self.repo.path, "notes.txt"))

    def test_check_whose_diff_fails_exits_two(self):
        _, copy, _ = self.prepare()
        os.unlink(os.path.join(copy, "notes.txt"))  # diff can't read it and exits 2
        result = self.expect(2, "check", os.path.join(copy, "notes.txt"))
        self.assertNotIn("no change", result.err)


class Restore(Base):
    """Criterion 3: the original's bytes written back and proved identical with cmp, else nonzero."""

    def test_restore_writes_the_original_back_and_cmp_proves_it(self):
        _, copy, original = self.prepare()
        path = os.path.join(copy, "src", "Code.cs")
        write(path, MUTATED + "// a mutant longer than the original, so nothing of it may be left\n")
        result = self.expect(0, "restore", path)
        self.assertIn("identical", result.out)
        self.assertEqual(read(path), read(os.path.join(original, "src", "Code.cs")))

    def test_restore_that_cannot_write_exits_nonzero_without_identical(self):
        _, copy, _ = self.prepare()
        path = os.path.join(copy, "src", "Code.cs")
        write(path, MUTATED)
        os.chmod(path, 0o444)
        os.chmod(os.path.dirname(path), 0o555)
        result = self.run_script("restore", path)
        self.assertNotEqual(result.code, 0, result.out)
        self.assertNotIn("identical", result.out)
        self.assertEqual(read(path), MUTATED.encode())

    def test_restore_whose_cmp_differs_exits_one_without_identical(self):
        _, copy, _ = self.prepare()
        path = os.path.join(copy, "src", "Code.cs")
        write(path, MUTATED)
        self.fake("cmp", FAILING_CMP.format(python=sys.executable))
        result = self.expect(1, "restore", path)
        self.assertNotIn("identical", result.out)
        self.assertIn("differ", result.out)

    def test_restore_of_a_path_outside_any_workspace_exits_two(self):
        self.prepare()
        self.expect(2, "restore", os.path.join(self.repo.path, "notes.txt"))


class Lookup(Base):
    """Criteria 2 and 3: only a path inside a workspace's copy/ finds the workspace."""

    def test_a_path_in_the_workspace_but_outside_its_copy_is_refused(self):
        workspace, _, original = self.prepare()
        for path in (os.path.join(original, "notes.txt"), os.path.join(workspace, "workspace.json")):
            for subcommand in ("check", "restore"):
                with self.subTest(subcommand, path=path):
                    before = read(path)
                    result = self.expect(2, subcommand, path)
                    self.assertIn("not inside a mutant workspace's copy", result.err)
                    self.assertEqual(read(path), before)


class Build(Base):
    """Criterion 4: stale bin and obj deleted, a clean build, and the marker or build line printed."""

    def stale(self, copy):
        for folder in ("bin", "obj", "src/bin", "src/obj"):
            os.makedirs(os.path.join(copy, folder))
            write(os.path.join(copy, folder, "old.dll"), "stale")

    def test_build_deletes_stale_outputs_builds_clean_and_finds_the_marker(self):
        record = self.fake_dotnet()
        _, copy, _ = self.prepare()
        self.stale(copy)
        write(os.path.join(copy, "src", "Code.cs"), MUTATED)
        solution = os.path.join(copy, "App.sln")
        result = self.expect(0, "build", solution, "--marker", "MUTANT-1")
        with open(record) as handle:
            seen = json.load(handle)
        self.assertEqual(seen["argv"], ["build", "-m:1", "--no-incremental", solution])
        self.assertEqual(seen["cwd"], copy)
        self.assertEqual(seen["stale"], [])
        self.assertIn("deleted: src/obj", result.out)
        self.assertIn("built: " + os.path.join(copy, "bin", "Debug", "net10.0", "App.dll"), result.out)
        self.assertIn("marker: MUTANT-1 found in", result.out)

    def test_build_finds_a_marker_stored_as_utf8(self):
        self.fake_dotnet(encoding="utf-8")
        _, copy, _ = self.prepare()
        write(os.path.join(copy, "src", "Code.cs"), MUTATED)
        result = self.expect(0, "build", os.path.join(copy, "App.sln"), "--marker", "MUTANT-1")
        self.assertIn("marker: MUTANT-1 found in", result.out)

    def test_an_empty_marker_is_refused_before_any_build(self):
        record = self.fake_dotnet()
        _, copy, _ = self.prepare()
        self.stale(copy)
        result = self.expect(2, "build", os.path.join(copy, "App.sln"), "--marker", "")
        self.assertNotIn("marker:", result.out)
        self.assertFalse(os.path.exists(record))
        self.assertTrue(os.path.isfile(os.path.join(copy, "obj", "old.dll")))

    def test_build_whose_binary_lacks_the_marker_exits_one(self):
        self.fake_dotnet()
        _, copy, _ = self.prepare()
        result = self.expect(1, "build", os.path.join(copy, "App.sln"), "--marker", "MUTANT-1")
        self.assertIn("marker not found: MUTANT-1", result.out + result.err)

    def test_build_without_a_marker_or_a_build_line_exits_one(self):
        self.fake_dotnet(build_line=False)
        _, copy, _ = self.prepare()
        result = self.expect(1, "build", os.path.join(copy, "App.sln"))
        self.assertNotIn("built:", result.out)

    def test_a_failed_dotnet_build_returns_its_exit_code(self):
        self.fake_dotnet(code=3)
        _, copy, _ = self.prepare()
        self.expect(3, "build", os.path.join(copy, "App.sln"))

    def test_a_solution_outside_any_workspace_exits_two_and_deletes_nothing(self):
        record = self.fake_dotnet()
        self.prepare()
        os.makedirs(os.path.join(self.repo.path, "bin"))
        write(os.path.join(self.repo.path, "bin", "keep.dll"), "keep")
        self.expect(2, "build", os.path.join(self.repo.path, "App.sln"))
        self.assertTrue(os.path.isfile(os.path.join(self.repo.path, "bin", "keep.dll")))
        self.assertFalse(os.path.exists(record))


class Run(Base):
    """Criterion 5: a row past its timeout (at most three times the clean run) is reported timeout, never a test."""

    def test_a_row_past_its_timeout_reports_timeout_and_kills_its_children(self):
        _, copy, _ = self.prepare()
        pid_file = os.path.join(self.base, "grandchild.pid")
        code = ("import subprocess, sys, time\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                "open(%r, 'w').write(str(child.pid))\n"
                "print('FAILED test_x', flush=True)\n"
                "time.sleep(30)\n" % pid_file)
        result = self.expect(124, "run", "1", "--clean", "1", "--in", copy, "--", "python3", "-c", code)
        self.assertLess(result.seconds, 10)
        self.assertIn("result: timeout", result.out)
        self.assertNotIn("test_x", result.out + result.err)
        pid = int(read(pid_file))
        deadline = time.monotonic() + 3
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(pid))

    def test_a_timeout_over_three_times_the_clean_run_is_refused_unrun(self):
        _, copy, _ = self.prepare()
        marker = os.path.join(self.base, "ran")
        self.expect(2, "run", "4", "--clean", "1", "--in", copy, "--", "python3", "-c", "open(%r, 'w')" % marker)
        self.assertFalse(os.path.exists(marker))
        self.expect(0, "run", "3", "--clean", "1", "--in", copy, "--", "python3", "-c", "open(%r, 'w')" % marker)
        self.assertTrue(os.path.exists(marker))

    def test_exactly_three_times_a_decimal_clean_run_is_accepted(self):
        _, copy, _ = self.prepare()
        for timeout, clean in (("0.9", "0.3"), ("2.1", "0.7"), ("70.2", "23.4")):
            with self.subTest(timeout=timeout, clean=clean):
                result = self.expect(0, "run", timeout, "--clean", clean, "--in", copy, "--", "python3", "-c",
                                     "print('ran')")
                self.assertIn("ran", result.out)

    def test_a_zero_timeout_or_clean_run_is_refused_unrun(self):
        _, copy, _ = self.prepare()
        marker = os.path.join(self.base, "ran")
        for timeout, clean in (("0", "1"), ("0", "0"), ("1", "0")):
            with self.subTest(timeout=timeout, clean=clean):
                result = self.expect(2, "run", timeout, "--clean", clean, "--in", copy, "--", "python3", "-c",
                                     "open(%r, 'w')" % marker)
                self.assertIn("must be a positive number of seconds", result.err)
                self.assertFalse(os.path.exists(marker))

    def test_misnamed_or_reordered_options_are_refused_unrun(self):
        _, copy, _ = self.prepare()
        marker = os.path.join(self.base, "ran")
        command = ["--", "python3", "-c", "open(%r, 'w')" % marker]
        for options in (["10", "--cleen", "5", "--in", copy], ["10", "--clean", "5", "--on", copy],
                        ["10", "--in", copy, "--clean", "5"]):
            with self.subTest(options=options):
                self.expect(2, "run", *(options + command))
                self.assertFalse(os.path.exists(marker))

    def test_a_row_that_ignores_sigterm_is_still_reported_timeout(self):
        _, copy, _ = self.prepare()
        code = ("import signal, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "print('FAILED test_y', flush=True)\n"
                "time.sleep(30)\n")
        result = self.expect(124, "run", "1", "--clean", "1", "--in", copy, "--", "python3", "-c", code)
        self.assertLess(result.seconds, 15)
        self.assertIn("result: timeout", result.out)
        self.assertNotIn("test_y", result.out + result.err)

    def test_a_timed_out_row_whose_group_cannot_be_signaled_is_still_reported_timeout(self):
        """macOS killpg fails with EPERM on a group whose processes are zombies; the row is still a timeout."""
        _, copy, _ = self.prepare()
        spec = importlib.util.spec_from_file_location(
            "mutant_workspace_under_test", os.path.join(os.path.dirname(script), "mutant_workspace.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        pid_file = os.path.join(self.base, "row.pid")
        code = "import os, time\nopen(%r, 'w').write(str(os.getpid()))\ntime.sleep(30)\n" % pid_file
        denied = mock.Mock(side_effect=PermissionError(errno.EPERM, "Operation not permitted"))
        output = io.StringIO()
        started = time.monotonic()
        with mock.patch.object(module.os, "killpg", denied), contextlib.redirect_stdout(output):
            try:
                returned = module.main(["run", "1", "--clean", "1", "--in", copy, "--", sys.executable, "-c", code])
            except PermissionError as error:
                self.fail("run raised %r" % error)
        self.assertTrue(denied.called)
        self.assertEqual(returned, 124, output.getvalue())
        self.assertIn("result: timeout after 1s", output.getvalue())
        self.assertLess(time.monotonic() - started, 15)
        self.assertFalse(alive(int(read(pid_file))))  # killed and reaped, not left running or a zombie

    def test_a_number_too_large_for_a_float_is_refused_unrun(self):
        _, copy, _ = self.prepare()
        for number, (timeout, clean) in enumerate((("1e400", "1e399"), ("1", "1e400"), ("1e400", "1"))):
            with self.subTest(timeout=timeout, clean=clean):
                marker = os.path.join(self.base, "ran-%d" % number)
                result = self.expect(2, "run", timeout, "--clean", clean, "--in", copy, "--", "python3", "-c",
                                     "open(%r, 'w')" % marker)
                self.assertIn("must be a positive number of seconds", result.err)
                self.assertFalse(os.path.exists(marker))

    def test_a_finished_row_prints_its_output_and_returns_its_code(self):
        _, copy, _ = self.prepare()
        for code in (0, 5):
            with self.subTest(code=code):
                result = self.expect(code, "run", "10", "--clean", "5", "--in", copy, "--", "python3", "-c",
                                     "print('ok'); raise SystemExit(%d)" % code)
                self.assertIn("ok", result.out)
                self.assertIn("result: exit %d" % code, result.out)

    def test_the_command_runs_in_the_in_folder(self):
        _, copy, _ = self.prepare()
        result = self.expect(0, "run", "10", "--clean", "5", "--in", os.path.join(copy, "src"), "--", "python3",
                             "-c", "import os; print('cwd=' + os.getcwd())")
        self.assertIn("cwd=" + os.path.join(copy, "src"), result.out)

    def test_an_in_folder_outside_any_workspace_is_refused_unrun(self):
        self.prepare()
        marker = os.path.join(self.base, "ran")
        self.expect(2, "run", "10", "--clean", "5", "--in", self.repo.path, "--", "python3", "-c",
                    "open(%r, 'w')" % marker)
        self.assertFalse(os.path.exists(marker))


class LiveTree(Base):
    """Criterion 6: no source edited by the script, and no write inside the live tree."""

    def assert_live_unchanged(self, files, status):
        self.assertEqual(self.repo.files(), files)
        self.assertEqual(self.repo.status(), status)

    def test_the_whole_workflow_edits_no_source_and_leaves_the_repository_unchanged(self):
        self.fake_dotnet()
        files, status = self.repo.files(), self.repo.status()
        _, copy, original = self.prepare()
        self.assertEqual(tree_files(copy), tree_files(original))
        path = os.path.join(copy, "src", "Code.cs")
        write(path, MUTATED)
        self.expect(0, "check", path)
        self.assertEqual(read(path), MUTATED.encode())
        self.expect(0, "restore", path)
        self.expect(0, "build", os.path.join(copy, "App.sln"))
        self.assertEqual(tree_files(copy, skip=("bin", "obj")), tree_files(original))
        self.expect(0, "run", "10", "--clean", "5", "--in", copy, "--", "python3", "-c", "pass")
        self.assert_live_unchanged(files, status)

    def test_restore_of_a_hard_link_to_a_live_file_exits_two_and_writes_nothing(self):
        _, copy, _ = self.prepare()
        live = os.path.join(self.repo.path, "notes.txt")
        files, status, mode = self.repo.files(), self.repo.status(), os.stat(live).st_mode
        target = os.path.join(copy, "notes.txt")
        os.unlink(target)
        os.link(live, target)  # the same inode as the live file, on the same filesystem
        result = self.expect(2, "restore", target)
        self.assertNotIn("identical", result.out)
        self.assertEqual(os.stat(live).st_mode, mode)
        self.assert_live_unchanged(files, status)

    def test_restore_of_a_live_file_exits_two(self):
        self.prepare()
        files, status = self.repo.files(), self.repo.status()
        self.expect(2, "restore", os.path.join(self.repo.path, "src", "Code.cs"))
        self.assert_live_unchanged(files, status)

    def test_restore_through_a_symlinked_folder_into_the_live_tree_exits_two(self):
        _, copy, _ = self.prepare()
        files, status = self.repo.files(), self.repo.status()
        shutil.rmtree(os.path.join(copy, "src"))
        os.symlink(os.path.join(self.repo.path, "src"), os.path.join(copy, "src"))
        self.expect(2, "restore", os.path.join(copy, "src", "Code.cs"))
        self.assert_live_unchanged(files, status)

    def test_a_symlink_leaving_the_copy_makes_prepare_exit_two_and_leave_no_workspace(self):
        for name, target in (("escape", self.repo.path), ("up", "../../..")):
            with self.subTest(name):
                self.repo.git("checkout", "-q", self.second)
                self.repo.put(name, target, "link")
                sha = self.repo.commit(name)
                result = self.expect(2, "prepare", sha)
                self.assertIn("symlink leaves the copy: " + name, result.err)
                self.assertEqual(self.workspaces(), [])

    def test_build_deletes_a_symlinked_obj_as_a_link_and_keeps_its_live_target(self):
        self.fake_dotnet()
        _, copy, _ = self.prepare()
        files, status = self.repo.files(), self.repo.status()
        os.symlink(os.path.join(self.repo.path, "src"), os.path.join(copy, "obj"))
        self.expect(0, "build", os.path.join(copy, "App.sln"))
        self.assertFalse(os.path.islink(os.path.join(copy, "obj")))
        self.assert_live_unchanged(files, status)

    def child_attempts(self, child, relative, worktree=False):
        """A child (run's command or build's dotnet) tries to write into the live repository; every try is denied.
        With worktree, the workspace is prepared in a git worktree of the repository and the child aims at the common
        git folder, which lies outside the worktree's toplevel."""
        if worktree:
            tree = os.path.join(self.base, "worktree")
            self.repo.git("worktree", "add", "-q", tree, self.second)
            folder, tracked_name = os.path.join(self.repo.path, ".git"), "description"
        else:
            tree, folder, tracked_name = None, self.repo.path, "notes.txt"
        workspace, copy, _ = self.prepare(cwd=tree)
        files, status = self.repo.files(), self.repo.status()
        new, tracked = os.path.join(folder, "new.txt"), os.path.join(folder, tracked_name)
        before = read(tracked)
        log = os.path.join(workspace, "logs", "attempts.json")
        attempt = ATTEMPT.format(new=new, tracked=tracked, relative=relative, log=log)
        if child == "run":
            self.expect(0, "run", "20", "--clean", "10", "--in", os.path.join(copy, "src"), "--", "python3", "-c",
                        "import json, os\n" + attempt)
        else:
            self.fake_dotnet(attempt=attempt)
            self.expect(0, "build", os.path.join(copy, "App.sln"))
        with open(log) as handle:
            seen = json.load(handle)
        self.assertIn(seen["new"], DENIED, seen)
        self.assertIn(seen["tracked"], DENIED, seen)
        if relative:
            self.assertTrue(all(".." in target for target in seen["targets"]), seen)
        self.assertFalse(os.path.lexists(new))
        self.assertEqual(read(tracked), before)
        self.assert_live_unchanged(files, status)

    def test_a_run_command_cannot_write_the_common_git_folder_of_a_worktree(self):
        self.child_attempts("run", False, worktree=True)

    def test_a_build_child_cannot_write_the_common_git_folder_of_a_worktree(self):
        self.child_attempts("build", False, worktree=True)

    def test_a_run_command_cannot_write_the_live_tree_by_absolute_path(self):
        self.child_attempts("run", False)

    def test_a_run_command_cannot_write_the_live_tree_by_relative_path(self):
        self.child_attempts("run", True)

    def test_a_build_child_cannot_write_the_live_tree_by_absolute_path(self):
        self.child_attempts("build", False)

    def test_a_build_child_cannot_write_the_live_tree_by_relative_path(self):
        self.child_attempts("build", True)

    def test_an_isolator_that_cannot_apply_refuses_run_and_build(self):
        for name in ("sandbox-exec", "bwrap"):
            self.fake(name, FAILING_ISOLATOR.format(python=sys.executable))
        record = self.fake_dotnet()
        _, copy, _ = self.prepare()
        marker = os.path.join(copy, "ran")
        result = self.expect(2, "run", "10", "--clean", "5", "--in", copy, "--", "python3", "-c",
                             "open(%r, 'w')" % marker)
        self.assertIn("cannot isolate the live tree", result.err)
        self.assertFalse(os.path.exists(marker))
        os.makedirs(os.path.join(copy, "obj"))
        result = self.expect(2, "build", os.path.join(copy, "App.sln"))
        self.assertIn("cannot isolate the live tree", result.err)
        self.assertFalse(os.path.exists(record))
        self.assertTrue(os.path.isdir(os.path.join(copy, "obj")))

    def test_an_isolator_that_does_not_isolate_is_caught_by_the_probe(self):
        record = self.fake_dotnet()
        workspace, copy, _ = self.prepare()
        files, status = self.repo.files(), self.repo.status()
        marker = os.path.join(copy, "ran")
        for kind, text in (("passthrough", PASSTHROUGH_ISOLATOR), ("lying", LYING_ISOLATOR)):
            with self.subTest(kind):
                for name in ("sandbox-exec", "bwrap"):
                    self.fake(name, text.format(python=sys.executable))
                result = self.expect(2, "run", "10", "--clean", "5", "--in", copy, "--", "python3", "-c",
                                     "open(%r, 'w')" % marker)
                self.assertIn("cannot isolate the live tree", result.err)
                result = self.expect(2, "build", os.path.join(copy, "App.sln"))
                self.assertIn("cannot isolate the live tree", result.err)
                self.assertFalse(os.path.exists(marker))
                self.assertFalse(os.path.exists(record))
                self.assertEqual([name for name in os.listdir(workspace) if name.startswith("probe-")], [])
                self.assert_live_unchanged(files, status)

    def test_an_unknown_subcommand_or_none_exits_two(self):
        for args in (["mutate", "notes.txt"], []):
            with self.subTest(args=args):
                self.expect(2, *args)


class Documents(unittest.TestCase):
    """Criterion 7: the skill (both copies) and the developer role name the script; the mirrors match."""

    def read(self, path):
        with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
            return handle.read()

    @staticmethod
    def section(text, start):
        """The paragraph or list item that starts with the given text."""
        begin = text.index(start)
        rest = text[begin + len(start):]
        ends = [len(rest)]
        blank = rest.find("\n\n")
        if blank >= 0:
            ends.append(blank)
        item = re.search(r"\n\s*(?:- |\d+\. )", rest)
        if item:
            ends.append(item.start())
        return start + rest[:min(ends)]

    def test_both_skill_copies_name_the_script_in_both_sections_and_the_mirrors_match(self):
        for path in (SKILL, SKILL_MIRROR):
            text = self.read(path)
            self.assertIn(SCRIPT_NAME, text, path)
            replaced = self.section(text, "Before any run in a tree whose sources were replaced")
            self.assertIn("mutant-workspace.sh build", replaced, path)
            mutants = self.section(text, "Run mutants in a scratch copy outside the repository")
            for sub in ("prepare", "check", "restore", "run"):
                self.assertIn("mutant-workspace.sh " + sub, mutants, path)
        done = subprocess.run(["bash", os.path.join(ROOT, CHECK_MIRRORS)], cwd=ROOT, capture_output=True)
        self.assertEqual(done.returncode, 0, done.stdout.decode() + done.stderr.decode())

    def test_developer_section_three_names_the_script_through_the_skill(self):
        text = self.read(DEVELOPER)
        section = text[text.index("## 3. "):text.index("## 4. ")]
        # The role is project-neutral: it sends the developer to the project's testing procedure, and the
        # procedure (the skill copies, checked above) is what names the script.
        self.assertIn("testing procedure", section)
        self.assertIn("export of the named commit", section)
        self.assertIn("disposable workspace that procedure prepares", section)


if __name__ == "__main__":
    unittest.main()
