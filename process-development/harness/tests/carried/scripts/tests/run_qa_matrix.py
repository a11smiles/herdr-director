"""Tests for ../qa-matrix.sh and ../qa-matrix.py. Each test copies qa-matrix.py into .process/scripts/ of a fresh
temporary kit folder and runs it with PATH starting at a folder of fakes: `gh` (pr view prints the GH_VIEW file, pr
checks prints GH_CHECKS and exits with GH_CHECKS_EXIT), `git` (clone copies the synthetic head tree, checkout of BASE
or SHA puts that commit's synthetic tree, base or head, in its place, cat-file blob <sha>:<path> prints the base tree's
<path>, a link's target path as git does, or exits 128 for a folder or a missing path, every other call succeeds) and `row` (records its label, folder and arguments, prints its noise and summary
lines and exits with its code). The synthetic head tree holds .process/project.json, a fake .process/scripts/heavy-lock
that records its arguments and runs them, and, when a test writes one, .process/project/qa-matrix-exemptions.md; the
synthetic base tree holds the base commit's .process/project.json, the same as the head's unless a test makes them
differ (head_project, base_project). Every fake appends
one JSON line per call to the calls file, so a test reads back exactly what ran, where and in what order. No test runs
a real gh, git or matrix command; one copies the kit's real heavy-lock into the head tree, with its settings folder and
lock folder in the test's own temporary folder. TMPDIR is a folder inside the test's own temporary folder.

Usage: python3 -I -B run_qa_matrix.py
"""
import contextlib
import glob
import importlib.util
import io
import itertools
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
SCRIPT = os.path.join(here, "..", "qa-matrix.py")
WRAPPER = os.path.join(here, "..", "qa-matrix.sh")
OPTIONS = "[--pool <name>] [--worker-metadata <path>] [--repository-metadata <path>]"
USAGE = "usage: qa-matrix.sh %s <pr number>" % OPTIONS
REF_USAGE = "usage: qa-matrix.sh %s --ref <sha> --rows <id,...>" % OPTIONS
LIMIT = 120  # seconds any process a test starts may run; slack for a loaded machine, never a wait the tests rely on
SHA = "0123456789abcdef0123456789abcdef01234567"
BASE = "89abcdef0123456789abcdef0123456789abcdef"  # the PR's base commit, whose project.json holds the trusted matrix
REFUSED = "heavy-lock: refused after waiting 1 s: slot-1 held by 4242 (/private/tmp/x row)"  # FAKE_LOCK's own line
MINIMAL = {"name": "synthetic", "owners": {}, "labels": {}}
FORBIDDEN = re.compile(r"/private|/tmp|/var/|/Users|/opt/|/usr/|/home/|homebrew|scratch|\.plans|attestation|\.log\b|"
                       r"\.diff\b|\.txt\b|evidence root|mutlogs|~/", re.IGNORECASE)
HEADER = ["## QA matrix", "", "| Row | Command | Head | Exit | Summary | Result |",
          "| --- | --- | --- | --- | --- | --- |"]

FAKE_GIT = """
import json, os, shutil, sys
fake = os.environ["FAKE_DIR"]
trees = {%r: "base", %r: "head"}  # checkout --detach <sha> puts that commit's synthetic tree in the clone
args = sys.argv[1:]
cwd = os.getcwd()
if args[:1] == ["-C"]:
    cwd, args = args[1], args[2:]
with open(os.path.join(fake, "calls"), "a") as f:
    f.write(json.dumps({"tool": "git", "args": args, "cwd": cwd}) + "\\n")
failing = os.path.join(fake, "GIT_FAIL")
if os.path.exists(failing) and open(failing).read() == args[0]:
    sys.exit(1)
if args[:1] == ["clone"]:
    shutil.copytree(os.path.join(fake, "head"), args[-1], symlinks=True)
elif args[:3] == ["remote", "get-url", "origin"]:
    origin = os.path.join(fake, "ORIGIN")
    sys.stdout.write(open(origin).read() if os.path.exists(origin) else "https://example.invalid/owner/repo.git\\n")
elif args[:1] == ["checkout"] and args[-1] in trees:
    for name in os.listdir(cwd):
        path = os.path.join(cwd, name)
        shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.remove(path)
    shutil.copytree(os.path.join(fake, trees[args[-1]]), cwd, symlinks=True, dirs_exist_ok=True)
elif args[:2] == ["cat-file", "blob"]:
    path = os.path.join(fake, "base", args[2].split(":", 1)[1])
    if os.path.islink(path):
        sys.stdout.write(os.readlink(path))  # as git does: a link's blob is its target path
    elif os.path.isfile(path):
        with open(path) as f:
            sys.stdout.write(f.read())
    else:
        sys.exit(128)  # a folder (a tree) or a missing path
""" % (BASE, SHA)

FAKE_GH = """
import json, os, sys
fake = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(fake, "calls"), "a") as f:
    f.write(json.dumps({"tool": "gh", "args": args, "cwd": os.getcwd()}) + "\\n")
name = "GH_VIEW" if args[:2] == ["pr", "view"] else "GH_CHECKS"
with open(os.path.join(fake, "calls")) as f:
    views = [line for line in f if json.loads(line)["args"][:2] == ["pr", "view"]]
if name == "GH_VIEW" and len(views) > 1 and os.path.exists(os.path.join(fake, "GH_VIEW2")):
    name = "GH_VIEW2"
with open(os.path.join(fake, name)) as f:
    sys.stdout.write(f.read())
code = os.path.join(fake, name + "_EXIT")
sys.exit(int(open(code).read()) if os.path.exists(code) else 0)
"""

# row <label> <exit code> [<summary>]: records itself, prints a noise line naming a local path, then the summary.
# A label starting with "hold" writes its ready file, records a SIGINT it gets, and waits up to LIMIT seconds; one
# that also ends with "spawn" first starts a child that ignores SIGINT, SIGTERM and SIGHUP and lives 3 * LIMIT
# seconds, and writes "<child pid> <row pid> <row's process group>" to its child file before its ready file. A label
# starting with "quiet" prints nothing, and one starting with "killed" ends itself with SIGTERM.
FAKE_ROW = """
import json, os, signal, subprocess, sys, time
fake = os.environ["FAKE_DIR"]
limit = %d
args = sys.argv[1:]
with open(os.path.join(fake, "calls"), "a") as f:
    f.write(json.dumps({"tool": "row", "args": args, "cwd": os.getcwd()}) + "\\n")
with open(os.path.join(fake, "envs"), "a") as f:
    f.write(json.dumps({"tool": "row", "id": args[0], "pool": os.environ.get("TEST_POOL"),
                        "refusal": os.environ.get("HEAVY_LOCK_REFUSAL_FILE")}) + "\\n")
if args[0].startswith("hold"):
    def stopped(number, frame):
        open(os.path.join(fake, "interrupted-" + args[0]), "w").close()
        sys.exit(130)
    signal.signal(signal.SIGINT, stopped)
    if args[0].endswith("spawn"):
        child = subprocess.Popen([sys.executable, "-I", "-c", "import signal, sys, time\\n"
                                  "for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):\\n"
                                  "    signal.signal(number, signal.SIG_IGN)\\n"
                                  "print('ready', flush=True)\\n"
                                  "time.sleep(int(sys.argv[1]))\\n", str(3 * limit)], stdout=subprocess.PIPE)
        child.stdout.readline()
        with open(os.path.join(fake, "child-" + args[0]), "w") as f:
            f.write("%%d %%d %%d" %% (child.pid, os.getpid(), os.getpgid(0)))
    open(os.path.join(fake, "ready-" + args[0]), "w").close()
    end = time.monotonic() + limit
    while time.monotonic() < end:
        time.sleep(0.02)
if args[0].startswith("quiet"):
    sys.exit(int(args[1]))
if args[0].startswith("killed"):
    os.kill(os.getpid(), signal.SIGTERM)
print("building in /Users/someone/work/tree")
if len(args) > 2:
    print(args[2])
sys.exit(int(args[1]))
""" % LIMIT

# The head's heavy-lock: records its arguments and the file it is asked to write its own refusal to, takes that variable
# out of the environment of what it runs (as the real one does), writes the LOCK_MARKER file's text there when there
# is one, then exits with LOCK_EXIT (naming a holder) or runs the arguments.
FAKE_LOCK = """
import json, os, subprocess, sys
fake = os.environ["FAKE_DIR"]
marker = os.environ.pop("HEAVY_LOCK_REFUSAL_FILE", None)
with open(os.path.join(fake, "calls"), "a") as f:
    f.write(json.dumps({"tool": "heavy-lock", "args": sys.argv[1:], "cwd": os.getcwd(), "refusal": marker}) + "\\n")
text = os.path.join(fake, "LOCK_MARKER")
if marker and os.path.exists(text):
    with open(marker, "w") as f:
        f.write(open(text).read())
code = os.path.join(fake, "LOCK_EXIT")
if os.path.exists(code):
    message = os.path.join(fake, "LOCK_OUTPUT")
    if os.path.exists(message):
        with open(message, newline="") as f:
            sys.stderr.write(f.read())
    else:
        sys.stderr.write(%r + "\\n")
    sys.exit(int(open(code).read()))
sys.exit(subprocess.call(sys.argv[1:]))
""" % REFUSED

# python3 -c SWAP <run folder> <target>: moves the run folder to <run folder>-moved and puts a link to <target> in its
# place.
SWAP = ("import os, sys\n"
        "run, victim = sys.argv[1], sys.argv[2]\n"
        "os.rename(run, run + '-moved')\n"
        "os.symlink(victim, run)\n")


def executable(path, body):
    with open(path, "w") as f:
        f.write("#!%s -I\n%s" % (sys.executable, body))
    os.chmod(path, 0o755)


def load_module(path=SCRIPT):
    spec = importlib.util.spec_from_file_location("qa_matrix", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def default_interrupt():
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def alive(pid):
    """Whether the process `pid` (the process group -`pid` when negative) still exists, a zombie included. Follows
    run_heavy_lock.py's alive."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # macOS: a group left only with zombies refuses the signal
    return True


def row(row_id, *args, **fields):
    """A matrix entry whose command is the fake row with `args`."""
    return dict({"id": row_id, "command": ["row", row_id] + list(args)}, **fields)


KIT_SIBLINGS = ("launch-rules.py", "director_settings.py", "ready-check.py", "hot-files.py", "task_cap.py",
                "train_project.py", "gh_process.py")


class KitCase(unittest.TestCase):
    """A temporary kit holding qa-matrix.py, a folder of fakes, a synthetic head tree and a TMPDIR."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(self.remove_tree)
        scripts = os.path.join(self.tmp, "kit", ".process", "scripts")
        os.makedirs(scripts)
        self.script = os.path.join(scripts, "qa-matrix.py")
        shutil.copy(SCRIPT, self.script)
        shutil.copy(os.path.join(here, "..", "heavy-lock.py"), scripts)
        # A full matrix measures free memory through launch-rules.py, which loads its sibling modules.
        for name in KIT_SIBLINGS:
            shutil.copy(os.path.join(here, "..", name), scripts)
        # The measurement is the machine's; the Director settings these cases run under lower its floor to nothing.
        self.director_settings = os.path.join(self.tmp, "director-settings")
        os.makedirs(self.director_settings)
        with open(os.path.join(self.director_settings, "director.json"), "w") as f:
            json.dump({"memoryFloorGiB": 0}, f)
        with open(os.path.join(self.tmp, "kit", ".process", "project.json"), "w") as f:
            json.dump({}, f)
        self.fake = os.path.join(self.tmp, "fake")
        self.bin = os.path.join(self.fake, "bin")
        os.makedirs(self.bin)
        executable(os.path.join(self.bin, "git"), FAKE_GIT)
        executable(os.path.join(self.bin, "gh"), FAKE_GH)
        executable(os.path.join(self.bin, "row"), FAKE_ROW)
        self.head = os.path.join(self.fake, "head")
        os.makedirs(os.path.join(self.head, ".process", "scripts"))
        os.makedirs(os.path.join(self.head, "web"))
        executable(os.path.join(self.head, ".process", "scripts", "heavy-lock"), FAKE_LOCK)
        self.base = os.path.join(self.fake, "base")
        os.makedirs(os.path.join(self.base, ".process"))
        self.tmpdir = os.path.join(self.tmp, "t")
        os.makedirs(self.tmpdir)
        self.fake_file("GH_VIEW", json.dumps({"headRefOid": SHA, "baseRefOid": BASE}))
        self.fake_file("GH_CHECKS", "")
        self.evidence = os.path.join(self.tmpdir, "qa-matrix", "pr-12-" + SHA)

    def remove_tree(self, path=None):
        """Removes `path` whatever it is, folders of mode 000 inside included; with no `path`, the test's whole
        temporary folder, ignoring errors."""
        whole = path is None
        path = self.tmp if whole else path
        if os.path.islink(path) or os.path.isfile(path):
            os.remove(path)
        elif os.path.isdir(path):
            os.chmod(path, 0o700)
            for folder, names, _ in os.walk(path):
                for name in names:
                    if not os.path.islink(os.path.join(folder, name)):
                        os.chmod(os.path.join(folder, name), 0o700)
            shutil.rmtree(path, ignore_errors=whole)

    def fake_file(self, name, text):
        with open(os.path.join(self.fake, name), "w") as f:
            f.write(text)

    def matrix(self, entries, **extra):
        self.write_project(dict(MINIMAL, matrix=entries, **extra))

    def write_project(self, project):
        """Writes `project` (a dict, or the text itself) as the project.json of both the base and the head."""
        self.base_project(project)
        self.head_project(project)

    def head_project(self, project):
        """Writes `project` as the head's project.json only; None removes it."""
        self.tree_project(self.head, project)

    def base_project(self, project):
        """Writes `project` as the base commit's project.json only; None removes it."""
        self.tree_project(self.base, project)

    @staticmethod
    def tree_project(tree, project):
        path = os.path.join(tree, ".process", "project.json")
        if project is None:
            if os.path.lexists(path):
                os.remove(path)
            return
        with open(path, "w") as f:
            f.write(project if isinstance(project, str) else json.dumps(project))

    def exemptions(self, lines):
        folder = os.path.join(self.head, ".process", "project")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "qa-matrix-exemptions.md"), "w") as f:
            f.write("\n".join(["# Exemptions", "", "| Row id | Exemption | Until | Product owner's words |",
                               "| --- | --- | --- | --- |"] + lines) + "\n")

    def env(self, **extra):
        found = {"PATH": os.pathsep.join([self.bin, os.path.dirname(sys.executable), "/usr/bin", "/bin"]),
                 "FAKE_DIR": self.fake, "TMPDIR": self.tmpdir, "HOME": os.path.join(self.tmp, "home"),
                 "DIRECTOR_SETTINGS_DIR": self.director_settings}
        found.update(extra)
        return {key: value for key, value in found.items() if value is not None}

    def start(self, args, env=None, program=None):
        return subprocess.Popen((program or [sys.executable, "-I", "-B", self.script]) + args,
                                cwd=self.tmp, env=env or self.env(), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, errors="replace", preexec_fn=default_interrupt)

    def run_matrix(self, args=("12",), env=None, program=None):
        """(exit code, stdout lines, stderr lines) of qa-matrix on `args`."""
        process = self.start(list(args), env, program)
        out, err = process.communicate(timeout=LIMIT)
        return process.returncode, out.splitlines(), err.splitlines()

    def run_bounded(self, seconds):
        """(exit code, stdout lines, stderr lines) of qa-matrix on PR 12, the exit code None when it was still running
        after `seconds` and was killed."""
        process = self.start(["12"])
        try:
            out, err = process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            out, err = process.communicate()
            return None, out.splitlines(), err.splitlines()
        return process.returncode, out.splitlines(), err.splitlines()

    def fresh_run(self):
        """Removes this run's evidence folders and the calls file, as before a first run."""
        self.remove_tree(os.path.dirname(self.evidence))
        if os.path.exists(os.path.join(self.fake, "calls")):
            os.remove(os.path.join(self.fake, "calls"))

    def calls(self, tool=None):
        path = os.path.join(self.fake, "calls")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            found = [json.loads(line) for line in f]
        return [call for call in found if tool is None or call["tool"] == tool]

    def evidence_result(self, row_id):
        """The Result line of row `row_id` in evidence.md."""
        with open(os.path.join(self.evidence, "evidence.md"), encoding="utf-8") as f:
            text = f.read()
        return text.split("\n## %s\n" % row_id, 1)[1].split("- Result: ", 1)[1].split("\n", 1)[0]

    def envs(self):
        path = os.path.join(self.fake, "envs")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f]

    def clone(self):
        return os.path.join(self.evidence, "clone")

    def private_evidence_folder(self):
        """Makes $TMPDIR/qa-matrix and this run's evidence folder as qa-matrix makes them, mode 0700."""
        for folder in (os.path.dirname(self.evidence), self.evidence):
            if not os.path.isdir(folder):
                os.mkdir(folder, 0o700)

    def assert_refused(self, code, out, err, text):
        """Exit 2, nothing on stdout and one stderr line holding `text`, with no row run."""
        self.assertEqual((2, [], 1), (code, out, len(err)), err)
        self.assertIn(text, err[0])
        self.assertEqual([], self.calls("row") + self.calls("heavy-lock"))


class ArgumentTests(KitCase):
    """The PR argument (F6): a positive decimal of ASCII digits, alone."""

    def test_each_bad_pr_argument_exits_2_with_the_usage_line_and_no_gh_or_git_call(self):
        self.matrix([row("gate", "0")])
        for args in ([], [""], ["#12"], [" 12"], ["12 "], ["\t12"], ["12\n"], ["012"], ["0"], ["-1"], ["+12"],
                     ["１２"], ["١٢"], ["1a"], ["1.0"], ["https://github.com/o/r/pull/12"],
                     ["12", "13"], ["--", "12"]):
            with self.subTest(args=args):
                self.assertEqual((2, [], [USAGE]), self.run_matrix(args))
                self.assertEqual([], self.calls())
        self.assertEqual((2, [], [USAGE]), self.run_matrix(["#12"], env=self.env(TMPDIR=None)))

    def test_a_positive_decimal_pr_number_is_accepted(self):
        self.matrix([row("gate", "0", "1 passed")])
        self.fake_file("GH_VIEW", json.dumps({"headRefOid": SHA, "baseRefOid": BASE}))
        code, out, err = self.run_matrix(["120"])
        self.assertEqual(0, code, err)
        self.assertEqual([["pr", "view", "120", "--json", "headRefOid,baseRefOid"],
                          ["pr", "view", "120", "--json", "headRefOid"]], [call["args"] for call in self.calls("gh")])


class TmpdirTests(KitCase):
    """TMPDIR, the evidence folder's parent (ruling 4)."""

    def test_an_unset_or_empty_tmpdir_exits_2_before_any_gh_call(self):
        self.matrix([row("gate", "0")])
        for value in (None, ""):
            with self.subTest(value=value):
                code, out, err = self.run_matrix(env=self.env(TMPDIR=value))
                self.assertEqual((2, [], ["qa-matrix: TMPDIR is unset or empty"]), (code, out, err))
                self.assertEqual([], self.calls())

    def test_a_tmpdir_that_isnt_a_usable_folder_exits_2_naming_it(self):
        self.matrix([row("gate", "0")])
        plain = os.path.join(self.tmp, "plain")
        open(plain, "w").close()
        broken = os.path.join(self.tmp, "broken")
        os.symlink(os.path.join(self.tmp, "nowhere"), broken)
        closed = os.path.join(self.tmp, "closed")
        os.makedirs(closed, 0o000)
        for path, reason in ((plain, "is not a folder"), (broken, "is not a folder"),
                             (closed, "can't hold the evidence: Permission denied")):
            with self.subTest(path=path):
                code, out, err = self.run_matrix(env=self.env(TMPDIR=path))
                self.assertEqual((2, [], ["qa-matrix: TMPDIR %s %s" % (path, reason)]), (code, out, err))
                self.assertEqual([], self.calls())

    def test_a_tmpdir_that_is_a_link_to_a_folder_or_a_relative_path_is_used_as_that_folder(self):
        self.matrix([row("gate", "0", "1 passed")])
        link = os.path.join(self.tmp, "link")
        os.symlink(self.tmpdir, link)
        for value, printed in ((link, os.path.join(link, "qa-matrix", "pr-12-" + SHA, "evidence.md")),
                               ("t", os.path.join(self.evidence, "evidence.md"))):
            with self.subTest(value=value):
                code, out, err = self.run_matrix(env=self.env(TMPDIR=value))
                self.assertEqual((0, [printed]), (code, out[-1:]), err)
                self.assertTrue(os.path.isfile(os.path.join(self.evidence, "evidence.md")))


class HeadTests(KitCase):
    """The PR's head from gh, and its clone."""

    def test_each_bad_head_from_gh_exits_2_with_one_line_and_no_clone(self):
        self.matrix([row("gate", "0")])
        for text in ("null", "[]", '""', "0", '"%s"' % SHA, "{}", '{"headRefOid": null}', '{"headRefOid": []}',
                     '{"headRefOid": ""}', '{"headRefOid": "abc"}', '{"headRefOid": "%s"}' % SHA.upper(),
                     '{"headRefOid": "%s\\n"}' % SHA, '{"headRefOid": "%s0"}' % SHA, "not json"):
            with self.subTest(text=text):
                self.fake_file("GH_VIEW", text)
                code, out, err = self.run_matrix()
                self.assertEqual((2, [], ["qa-matrix: gh pr view 12 gave no head commit"]), (code, out, err))
                self.assertEqual([], self.calls("git"))

    def test_a_failing_gh_exits_2_with_one_line_and_no_clone(self):
        self.matrix([row("gate", "0")])
        self.fake_file("GH_VIEW", "")
        self.fake_file("GH_VIEW_EXIT", "1")
        code, out, err = self.run_matrix()
        self.assertEqual((2, [], ["qa-matrix: gh pr view 12 failed with exit 1"]), (code, out, err))
        self.assertEqual([], self.calls("git"))

    def test_a_missing_gh_exits_2_with_one_line_and_no_clone(self):
        self.matrix([row("gate", "0")])
        os.remove(os.path.join(self.bin, "gh"))
        code, out, err = self.run_matrix(env=self.env(PATH=os.pathsep.join([self.bin, os.path.dirname(sys.executable)])))
        self.assertEqual((2, [], ["qa-matrix: gh pr view 12 can't start: No such file or directory"]), (code, out, err))
        self.assertEqual([], self.calls("git"))

    def test_each_failing_git_step_exits_2_naming_it_runs_no_row_and_removes_the_clone(self):
        self.matrix([row("gate", "0")])
        for step, name in (("remote", "git remote get-url origin"), ("clone", "git clone"), ("fetch", "git fetch"),
                           ("checkout", "git checkout")):
            with self.subTest(step=step):
                self.fake_file("GIT_FAIL", step)
                code, out, err = self.run_matrix()
                self.assert_refused(code, out, err, "qa-matrix: %s failed with exit 1" % name)
                self.assertEqual(1, len(err))
                self.assertFalse(os.path.lexists(self.clone()))

    def test_a_head_that_moves_during_the_run_exits_2_naming_both_after_writing_the_evidence(self):
        self.matrix([row("gate", "0", "1 passed")])
        moved = "fedcba9876543210fedcba9876543210fedcba98"
        self.fake_file("GH_VIEW2", json.dumps({"headRefOid": moved}))
        code, out, err = self.run_matrix()
        self.assertEqual((2, [], ["qa-matrix: PR 12's head moved from %s to %s during the run" % (SHA, moved)]),
                         (code, out, err))
        self.assertEqual(["gate"], [call["args"][0] for call in self.calls("row")])
        self.assertTrue(os.path.isfile(os.path.join(self.evidence, "evidence.md")))
        self.assertFalse(os.path.lexists(self.clone()))

    def test_a_failing_second_head_read_exits_2_with_one_line(self):
        self.matrix([row("gate", "0", "1 passed")])
        self.fake_file("GH_VIEW2", "")
        self.fake_file("GH_VIEW2_EXIT", "1")
        code, out, err = self.run_matrix()
        self.assertEqual((2, [], ["qa-matrix: gh pr view 12 failed with exit 1"]), (code, out, err))
        self.assertEqual(["gate"], [call["args"][0] for call in self.calls("row")])

    def test_gh_stderr_never_reaches_the_output(self):
        self.matrix([row("gate", "0")])
        with open(os.path.join(self.bin, "gh"), "w") as f:
            f.write("#!/bin/sh\necho 'HTTP 401: Bad credentials (token ghp_fixture)' >&2\nexit 1\n")
        code, out, err = self.run_matrix()
        self.assertEqual((2, [], ["qa-matrix: gh pr view 12 failed with exit 1"]), (code, out, err))

    def test_the_head_is_cloned_from_the_kit_then_fetched_and_checked_out_exactly(self):
        self.matrix([row("gate", "0", "1 passed")])
        code, out, err = self.run_matrix()
        self.assertEqual(0, code, err)
        kit = os.path.join(self.tmp, "kit")
        self.assertEqual([
            (["remote", "get-url", "origin"], kit),
            (["clone", "--quiet", "--no-checkout", kit, self.clone()], kit),
            (["remote", "set-url", "origin", "https://example.invalid/owner/repo.git"], self.clone()),
            (["fetch", "--quiet", "origin", SHA], self.clone()),
            (["fetch", "--quiet", "origin", BASE], self.clone()),
            (["checkout", "--quiet", "--detach", SHA], self.clone()),
            (["cat-file", "blob", BASE + ":.process/project.json"], self.clone()),
        ], [(call["args"], call["cwd"]) for call in self.calls("git")])
        self.assertEqual(kit, self.calls("gh")[0]["cwd"])

    def test_the_clones_origin_is_get_urls_line_with_a_relative_local_path_joined_onto_the_kit(self):
        self.matrix([row("gate", "0", "1 passed")])
        kit = os.path.join(self.tmp, "kit")
        for printed, expected in (("../up \n", os.path.join(kit, "../up ")), ("/abs/up \n", "/abs/up "),
                                  ("https://example.invalid/r.git\n", "https://example.invalid/r.git"),
                                  ("git@host:o/r.git\n", "git@host:o/r.git")):
            with self.subTest(printed=printed):
                self.fresh_run()
                self.fake_file("ORIGIN", printed)
                code, out, err = self.run_matrix()
                self.assertEqual((0, [expected]), (code, [call["args"][-1] for call in self.calls("git")
                                                          if call["args"][:2] == ["remote", "set-url"]]), err)


class RowTests(KitCase):
    """Running the rows."""

    def test_every_row_runs_once_in_order_from_its_folder_in_the_clone(self):
        self.matrix([row("first", "0"), row("second", "0", cwd="web"), row("third", "0")])
        code, out, err = self.run_matrix()
        self.assertEqual(0, code, err)
        self.assertEqual([("first", self.clone()), ("second", os.path.join(self.clone(), "web")),
                          ("third", self.clone())],
                         [(call["args"][0], call["cwd"]) for call in self.calls("row")])

    def test_a_heavy_row_runs_through_the_heads_heavy_lock_and_a_light_row_runs_directly(self):
        self.matrix([row("light", "0"), row("heavy", "0", heavy=True), row("unheavy", "0", heavy=False),
                     row("heavyweb", "0", heavy=True, cwd="web")])
        code, out, err = self.run_matrix()
        self.assertEqual(0, code, err)
        self.assertEqual([(["row", "heavy", "0"], self.clone()),
                          (["row", "heavyweb", "0"], os.path.join(self.clone(), "web"))],
                         [(call["args"], call["cwd"]) for call in self.calls("heavy-lock")])
        self.assertEqual(["light", "heavy", "unheavy", "heavyweb"], [call["args"][0] for call in self.calls("row")])
        self.assertIn("| heavy | `.process/scripts/heavy-lock row heavy 0` |", "\n".join(out))
        self.assertIn("| heavyweb | in `web`: `.process/scripts/heavy-lock row heavyweb 0` |", "\n".join(out))

    def test_the_pr_number_placeholder_is_replaced_in_every_argument(self):
        self.matrix([{"id": "checks", "command": ["row", "checks", "0", "<pr number>", "--pr=<pr number>",
                                                  "<pr number> <pr number>", "<pr  number>"]}])
        code, out, err = self.run_matrix()
        self.assertEqual(0, code, err)
        self.assertEqual([["checks", "0", "12", "--pr=12", "12 12", "<pr  number>"]],
                         [call["args"] for call in self.calls("row")])

    def test_a_note_is_printed_and_never_stops_its_row(self):
        self.matrix([row("noted", "0", note="skip this row; outside the sandbox"), row("plain", "0")])
        code, out, err = self.run_matrix()
        self.assertEqual(0, code, err)
        self.assertEqual(["qa-matrix: noted: skip this row; outside the sandbox"], err)
        self.assertEqual(["noted", "plain"], [call["args"][0] for call in self.calls("row")])


    def test_a_stream_field_names_the_stream_a_row_belongs_to_and_never_stops_its_row(self):
        self.matrix([row("unit-commerce", "0", stream="commerce"), row("plain", "0")])
        code, out, err = self.run_matrix()
        self.assertEqual((0, []), (code, err))
        self.assertEqual(["unit-commerce", "plain"], [call["args"][0] for call in self.calls("row")])


class ResultTests(KitCase):
    """Each row's result and the exit code."""

    def test_all_passing_rows_print_the_block_then_the_evidence_path_and_exit_0(self):
        self.matrix([row("gate", "0", "3 passed, 0 failed"), row("lint", "0", "clean | done", cwd="web")])
        code, out, err = self.run_matrix()
        self.assertEqual((0, []), (code, err))
        self.assertEqual(HEADER + [
            "| gate | `row gate 0 '3 passed, 0 failed'` | %s | 0 | 3 passed, 0 failed | PASS |" % SHA,
            "| lint | in `web`: `row lint 0 'clean \\| done'` | %s | 0 | clean \\| done | PASS |" % SHA,
            "", "Matrix from base %s." % BASE, "", os.path.join(self.evidence, "evidence.md")],
            out[:out.index("## Row timing") - 1] + out[-2:])

    def test_a_failing_row_is_fail_the_next_row_still_runs_and_the_exit_is_1(self):
        self.matrix([row("bad", "3", "1 passed, 2 failed"), row("good", "0", "1 passed")])
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertEqual(["| bad | `row bad 3 '1 passed, 2 failed'` | %s | 3 | 1 passed, 2 failed | FAIL |" % SHA,
                          "| good | `row good 0 '1 passed'` | %s | 0 | 1 passed | PASS |" % SHA], out[4:6])

    def test_a_row_ended_by_a_signal_is_fail_and_the_exit_is_1(self):
        self.matrix([row("killed", "0")])
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertEqual("| killed | `row killed 0` | %s | -15 | - | FAIL |" % SHA, out[4])

    def test_output_that_isnt_utf_8_is_read_with_replacement_characters(self):
        self.matrix([{"id": "bytes", "command": ["python3", "-c",
                                                 "import sys; sys.stdout.buffer.write(b'caf\\xe9 3 passed\\n')"]}])
        code, out, err = self.run_matrix()
        self.assertEqual((0, []), (code, err))
        self.assertTrue(out[4].endswith("| 0 | caf� 3 passed | PASS |"), out[4])

    def test_a_row_that_cant_start_is_blocked_with_its_reason_and_the_exit_is_1(self):
        self.matrix([{"id": "missing", "command": ["no-such-tool-here", "x"]}, row("good", "0", "1 passed")])
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertEqual("| missing | `no-such-tool-here x` | %s | - | - | BLOCKED: can't start no-such-tool-here: "
                         "No such file or directory |" % SHA, out[4])
        self.assertEqual(["good"], [call["args"][0] for call in self.calls("row")])


class BlockedTests(KitCase):
    """Rows that can't run, and pending checks."""

    def test_a_missing_folder_at_the_head_is_blocked(self):
        self.matrix([row("lint", "0", cwd="docs..old")])
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertEqual("| lint | in `docs..old`: `row lint 0` | %s | - | - | BLOCKED: folder docs..old isn't at the "
                         "head |" % SHA, out[4])
        self.assertEqual([], self.calls("row"))

    def test_heavy_locks_wait_running_out_is_blocked_with_its_line_and_no_local_path(self):
        self.matrix([row("heavy", "0", heavy=True)])
        self.fake_file("LOCK_EXIT", "3")
        self.fake_file("LOCK_MARKER", REFUSED + "\n")
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertEqual("| heavy | `.process/scripts/heavy-lock row heavy 0` | %s | 3 | - | BLOCKED: heavy-lock: "
                         "refused after waiting 1 s: slot-1 held by 4242 ((local path) row) |" % SHA, out[4])

    def test_a_heavy_row_whose_command_cant_start_under_the_real_heavy_lock_is_blocked_with_its_reason(self):
        scripts = os.path.join(self.head, ".process", "scripts")
        for name in ("heavy-lock", "heavy-lock.py", "qa-matrix.py"):
            shutil.copy2(os.path.join(here, "..", name), os.path.join(scripts, name))
        self.matrix([{"id": "missing", "command": ["no-such-matrix-command-1727"], "heavy": True}])
        settings = os.path.join(self.tmp, "settings")
        os.mkdir(settings)
        with open(os.path.join(settings, "director.json"), "w") as f:
            json.dump({"memoryFloorGiB": 0}, f)
        code, out, err = self.run_matrix(env=self.env(DIRECTOR_SETTINGS_DIR=settings))
        self.assertEqual(1, code, err)
        self.assertEqual("| missing | `.process/scripts/heavy-lock no-such-matrix-command-1727` | %s | 127 | - | "
                         "BLOCKED: heavy-lock: no-such-matrix-command-1727 can't be run: No such file or directory |"
                         % SHA, out[4])

    def test_pending_pr_checks_are_pending_naming_each_pending_check_and_the_exit_is_1(self):
        self.matrix([{"id": "codeql", "command": ["gh", "pr", "checks", "<pr number>"]}])
        self.fake_file("GH_CHECKS", "Analyze (csharp)\tpending\t0\thttps://example.invalid/1\t\n"
                                    "CodeQL\tpass\t1m\thttps://example.invalid/2\t\n"
                                    "Lint\tpass\t1m\thttps://example.invalid/4\tnot pending\n"
                                    "Analyze (javascript)\tpending\t0\thttps://example.invalid/3\t\n")
        self.fake_file("GH_CHECKS_EXIT", "8")
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertEqual("| codeql | `gh pr checks 12` | %s | 8 | pending: Analyze (csharp), Analyze (javascript) | "
                         "PENDING: Analyze (csharp), Analyze (javascript) |" % SHA, out[4])
        self.assertEqual(["view", "checks", "view"], [call["args"][1] for call in self.calls("gh")])

    def set_lock(self, lock_exit, marker):
        """The fake heavy-lock refuses with exit `lock_exit` (None: it runs the row) and writes `marker` (None: nothing)
        to the refusal file it is given."""
        for name, value in (("LOCK_EXIT", lock_exit), ("LOCK_MARKER", marker)):
            path = os.path.join(self.fake, name)
            if value is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                self.fake_file(name, value)

    def test_only_a_refusal_in_heavy_locks_refusal_file_blocks_a_heavy_row(self):
        """The file heavy-lock writes decides (#1844), never the exit or the last line: a command's own exit 2, 3 or 127
        with a heavy-lock: last line is a FAIL."""
        usage = "usage: heavy-lock [--wait <seconds>] <argument>..."
        cant = "heavy-lock: tool can't be run: Permission denied"
        shown = "BLOCKED: heavy-lock: refused after waiting 1 s: slot-1 held by 4242 ((local path) row)"
        look_alike = "heavy-lock: refused after waiting 1 s: slot-1 held by 4242"
        for entry, lock_exit, marker, result in (
                (row("heavy", "0", heavy=True), "2", None, "| FAIL |"),
                (row("heavy", "0", heavy=True), "3", None, "| FAIL |"),
                (row("heavy", "0", heavy=True), "2", REFUSED + "\n", "| %s |" % shown),
                (row("heavy", "0", heavy=True), "3", REFUSED + "\n", "| %s |" % shown),
                (row("heavy", "0", heavy=True), "127", cant + "\n", "| BLOCKED: %s |" % cant),
                (row("heavy", "0", heavy=True), "2", usage + "\n", "| BLOCKED: %s |" % usage),
                (row("heavy", "0", heavy=True), "2", REFUSED + "\nand more\n", "| %s |" % shown),
                (row("heavy", "0", heavy=True), "2", "", "| FAIL |"),
                (row("heavy", "0", heavy=True), "2", "\n" + REFUSED + "\n", "| FAIL |"),
                (row("heavy", "0", heavy=True), "1", REFUSED + "\n", "| FAIL |"),
                (row("heavy", "0", heavy=True), "4", REFUSED + "\n", "| FAIL |"),
                (row("heavy", "0", heavy=True), "126", REFUSED + "\n", "| FAIL |"),
                (row("heavy", "0", heavy=True), "128", REFUSED + "\n", "| FAIL |"),
                (row("heavy", "0", heavy=True), None, REFUSED + "\n", "| PASS |"),
                (row("heavy", "2", look_alike, heavy=True), None, None, "| FAIL |"),
                (row("heavy", "3", look_alike, heavy=True), None, None, "| FAIL |"),
                (row("heavy", "2", "heavy-lock: usage: x", heavy=True), None, None, "| FAIL |"),
                (row("heavy", "3", "heavy-lock: project.json x is not JSON", heavy=True), None, None, "| FAIL |"),
                (row("heavy", "2", look_alike, heavy=True), None, REFUSED + "\n", "| %s |" % shown),
                (row("heavy", "0", heavy=True), "4", None, "| FAIL |"),
                (row("heavy", "0", heavy=True), "126", None, "| FAIL |"),
                (row("heavy", "0", heavy=True), "128", None, "| FAIL |"),
                (row("heavy", "127", "127 failed", heavy=True), None, None, "| FAIL |"),
                (row("heavy", "1", "heavy-lock: waited 1.0 s for a slot (waiting time, not working time)",
                     heavy=True), None, None, "| FAIL |"),
                (row("heavy", "127", "heavy-lock: waited 1.0 s for a slot (waiting time, not working time)",
                     heavy=True), None, None, "| FAIL |"),
                (row("heavy", "127", "heavy-lock: slot-1 can't be opened: Permission denied", heavy=True), None, None,
                 "| FAIL |"),
                (row("heavy", "127", "heavy-lock: refused to run: slot-1 held", heavy=True), None, None, "| FAIL |"),
                (row("heavy", "127", cant, heavy=True), None, None, "| FAIL |"),
                (row("heavy", "127", "tool can't be run: No such file or directory", heavy=True), None, None,
                 "| FAIL |"),
                (row("heavy", "1", "heavy-lock: tool can't be run: No such file or directory", heavy=True), None, None,
                 "| FAIL |"),
                (row("heavy", "128", "heavy-lock: tool can't be run: No such file or directory", heavy=True), None,
                 None, "| FAIL |"),
                (row("light", "127", "heavy-lock: tool can't be run: No such file or directory"), None, None,
                 "| FAIL |"),
                (row("heavy", "3", "3 failed", heavy=True), None, None, "| FAIL |"),
                (row("heavy", "3", "heavy-lock-free run: 3 failed", heavy=True), None, None, "| FAIL |"),
                (row("heavy", "3", "error: heavy-lock: refused", heavy=True), None, None, "| FAIL |"),
                (row("quiet", "2", heavy=True), None, None, "| 2 | - | FAIL |"),
                (row("light", "3", "heavy-lock: refused after waiting 1 s"), None, None, "| FAIL |"),
                (row("light", "2", look_alike), None, REFUSED + "\n", "| FAIL |")):
            with self.subTest(entry=entry, lock_exit=lock_exit, marker=marker):
                self.matrix([entry])
                self.set_lock(lock_exit, marker)
                code, out, err = self.run_matrix()
                self.assertEqual(0 if result == "| PASS |" else 1, code, err)
                self.assertTrue(out[4].endswith(result), out[4])

    def test_a_heavy_row_is_given_its_own_refusal_file_in_the_evidence_folder_and_a_light_row_none(self):
        self.matrix([row("heavy", "0", heavy=True), row("light", "0")])
        code, out, err = self.run_matrix()
        self.assertEqual(0, code, err)
        self.assertEqual([os.path.join(self.evidence, "heavy.refusal")],
                         [call["refusal"] for call in self.calls("heavy-lock")])
        self.assertEqual({"heavy": None, "light": None}, {e["id"]: e["refusal"] for e in self.envs()})

    def test_a_refusal_file_left_by_an_earlier_run_is_never_read_for_a_later_one(self):
        """The row's own file is removed before it runs, so a refusal of an earlier invocation of the same row can't
        block this one (a command that exits 2 or 3 with a heavy-lock: last line is a FAIL)."""
        look_alike = "heavy-lock: refused after waiting 1 s: slot-1 held by 4242"
        self.matrix([row("heavy", "0", heavy=True)])
        self.set_lock("3", REFUSED + "\n")
        code, out, err = self.run_matrix()
        self.assertEqual((1, True), (code, os.path.exists(os.path.join(self.evidence, "heavy.refusal"))), err)
        self.assertIn("| BLOCKED: heavy-lock: refused after waiting 1 s", out[4])
        self.set_lock(None, None)
        for exit_code in ("2", "3"):
            with self.subTest(exit_code=exit_code):
                self.matrix([row("heavy", exit_code, look_alike, heavy=True)])
                code, out, err = self.run_matrix()
                self.assertEqual(1, code, err)
                self.assertTrue(out[4].endswith("| FAIL |"), out[4])

    def test_a_refusal_file_that_cant_be_removed_blocks_the_row_without_running_it(self):
        self.private_evidence_folder()
        os.mkdir(os.path.join(self.evidence, "heavy.refusal"), 0o700)
        self.matrix([row("heavy", "0", heavy=True)])
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertIn("| BLOCKED: can't clear heavy.refusal: ", out[4])
        self.assertEqual([], self.calls("row") + self.calls("heavy-lock"))

    def test_a_light_row_is_never_blocked_by_a_refusal_file_beside_it(self):
        self.private_evidence_folder()
        with open(os.path.join(self.evidence, "light.refusal"), "w") as f:
            f.write(REFUSED + "\n")
        self.matrix([row("light", "2", "heavy-lock: refused after waiting 1 s: slot-1 held by 4242")])
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertTrue(out[4].endswith("| FAIL |"), out[4])

    def test_the_real_heavy_lock_is_told_apart_from_a_command_that_exits_3_with_its_line(self):
        scripts = os.path.join(self.head, ".process", "scripts")
        for name in ("heavy-lock", "heavy-lock.py", "qa-matrix.py"):
            shutil.copy2(os.path.join(here, "..", name), os.path.join(scripts, name))
        settings = os.path.join(self.tmp, "settings")
        os.mkdir(settings)
        path = os.path.join(settings, "heavy-lock.json")
        line = "heavy-lock: refused after waiting 1 s: x"
        self.matrix([{"id": "own", "command": [sys.executable, "-I", "-c", "print(%r); raise SystemExit(3)" % line],
                      "heavy": True}])
        environment = self.env(DIRECTOR_SETTINGS_DIR=settings)
        with open(os.path.join(settings, "director.json"), "w") as f:
            json.dump({"memoryFloorGiB": 0}, f)
        with open(path, "w") as f:
            json.dump({"lockDir": os.path.join(self.tmp, "lock")}, f)
        code, out, err = self.run_matrix(env=environment)
        self.assertEqual(1, code, err)
        self.assertTrue(out[4].endswith("| 3 | %s | FAIL |" % line), out[4])
        self.assertEqual("FAIL", self.evidence_result("own"))
        with open(path, "w") as f:
            f.write("{")
        code, out, err = self.run_matrix(env=environment)
        self.assertEqual(1, code, err)
        self.assertTrue(out[4].endswith("| 2 | - | BLOCKED: heavy-lock: settings (local path) is not JSON |"), out[4])
        self.assertEqual("BLOCKED: heavy-lock: settings %s is not JSON" % path, self.evidence_result("own"))

    def test_the_docstring_gives_the_refusal_file_rule_and_not_the_last_line_rule(self):
        doc = load_module().__doc__
        self.assertIn("HEAVY_LOCK_REFUSAL_FILE", doc)
        self.assertNotIn("any last line starting LOCK_LINE", doc)

    def test_a_pending_check_line_is_pending_only_for_pr_checks(self):
        self.fake_file("GH_CHECKS", "CodeQL\tpending\t0\thttps://example.invalid/2\t\n")
        self.fake_file("GH_CHECKS_EXIT", "8")
        for entry, result in (({"id": "codeql", "command": ["gh", "pr", "checks", "12"]}, "| PENDING: CodeQL |"),
                              ({"id": "codeql", "command": ["gh", "api", "checks"]}, "| FAIL |"),
                              ({"id": "codeql", "command": ["gh", "pr", "status"]}, "| FAIL |"),
                              (row("other", "8", "x\tpending\t0\tu\t"), "| FAIL |")):
            with self.subTest(entry=entry):
                self.matrix([entry])
                code, out, err = self.run_matrix()
                self.assertEqual(1, code, err)
                self.assertTrue(out[4].endswith(result), out[4])


BILLING = ("The job was not started because recent account payments have failed or your spending limit needs to be "
           "increased")


class ScanningRowTests(KitCase):
    """The codeql row (`gh pr checks`) is decided by its CodeQL and Analyze checks alone (#1852)."""

    def codeql_row(self, checks, gh_exit):
        """(exit code, printed row, evidence summary, evidence result) of a codeql row whose fake `gh pr checks`
        prints `checks` ((name, state) or (name, state, description)) and exits `gh_exit`."""
        self.fresh_run()
        self.matrix([{"id": "codeql", "command": ["gh", "pr", "checks", "<pr number>"]}])
        self.fake_file("GH_CHECKS", "".join("%s\t%s\t1m\thttps://example.invalid/%d\t%s\n"
                                            % (check[0], check[1], number, (check[2:] or ("",))[0])
                                            for number, check in enumerate(checks)))
        self.fake_file("GH_CHECKS_EXIT", str(gh_exit))
        code, out, err = self.run_matrix()
        with open(os.path.join(self.evidence, "evidence.md"), encoding="utf-8") as f:
            evidence = f.read().split("\n## codeql\n", 1)[1]
        summary = evidence.split("- Summary: ", 1)[1].split("\n", 1)[0]
        return code, out[4], summary, self.evidence_result("codeql")

    def assert_codeql_row(self, checks, gh_exit, summary, result):
        self.assertEqual((0 if result == "PASS" else 1,
                          "| codeql | `gh pr checks 12` | %s | %d | %s | %s |" % (SHA, gh_exit, summary, result),
                          summary, result), self.codeql_row(checks, gh_exit))

    def test_passed_scanning_checks_pass_whatever_another_check_failed(self):
        self.assert_codeql_row([("CodeQL", "pass"), ("Analyze (csharp)", "pass"), ("build", "fail")], 1,
                               "passed: CodeQL, Analyze (csharp)", "PASS")

    def test_a_scanning_check_that_didnt_pass_fails_naming_it(self):
        for checks, gh_exit, summary, result in (
                ([("CodeQL", "pass"), ("Analyze (javascript)", "fail"), ("build", "pass")], 1,
                 "failed: Analyze (javascript)", "FAIL"),
                ([("build", "pass")], 0, "no CodeQL or Analyze check", "FAIL"),
                ([("CodeQL", "pass"), ("CodeQL extra", "fail"), ("Analyze (x) y", "fail")], 1, "passed: CodeQL", "PASS"),
                ([("CodeQL", "pass"), ("Analyze (csharp)", "fail", BILLING)], 1, "failed: Analyze (csharp)", "FAIL")):
            with self.subTest(checks=checks):
                self.assert_codeql_row(checks, gh_exit, summary, result)

    def test_only_a_pending_scanning_check_is_pending_and_named(self):
        for checks, summary, result in (
                ([("CodeQL", "pass"), ("Analyze (csharp)", "pass"), ("build", "pending")],
                 "passed: CodeQL, Analyze (csharp)", "PASS"),
                ([("Analyze (csharp)", "pending"), ("CodeQL", "pass"), ("Lint", "pending")],
                 "pending: Analyze (csharp)", "PENDING: Analyze (csharp)")):
            with self.subTest(checks=checks):
                self.assert_codeql_row(checks, 8, summary, result)


class EvidenceTests(KitCase):
    """The evidence file and what the printed block may hold."""

    def test_the_evidence_file_lists_each_rows_command_head_exit_summary_result_and_log(self):
        self.matrix([row("gate", "0", "3 passed"), row("lint", "2", "1 error", cwd="web", heavy=True, note="n")])
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        with open(os.path.join(self.evidence, "evidence.md")) as f:
            text = f.read()
        self.assertEqual(["# QA matrix evidence", "", "PR 12 at head %s." % SHA, "Matrix from base %s." % BASE, "",
                          "## gate", "", "- Command: `row gate 0 '3 passed'`", "- Head: %s" % SHA, "- Exit: 0",
                          "- Summary: 3 passed", "- Result: PASS", "- Output: gate.log", "",
                          "## lint", "", "- Command: in `web`: `.process/scripts/heavy-lock row lint 2 '1 error'`",
                          "- Note: n", "- Head: %s" % SHA, "- Exit: 2", "- Summary: 1 error", "- Result: FAIL",
                          "- Output: lint.log", ""], text.split("\n## Row timing\n")[0].split("\n"))
        with open(os.path.join(self.evidence, "lint.log")) as f:
            self.assertEqual("building in /Users/someone/work/tree\n1 error\n", f.read())

    def test_the_printed_block_holds_no_local_path_and_passes_the_forbidden_text_check(self):
        self.matrix([row("a", "0", "ok /private/var/folders/x/T/a.dll (net10.0)"),
                     row("b", "1", "see ~/logs/run and /Users/someone/y, https://example.invalid/z ./rel web/x "
                                   "(/opt/tool) /home/a;b /usr/c(1) a / b")])
        code, out, err = self.run_matrix()
        block = out[:-2]
        self.assertEqual(["", os.path.join(self.evidence, "evidence.md")], out[-2:])
        self.assertEqual([], [line for line in block if FORBIDDEN.search(line)])
        self.assertIn("| ok (local path) (net10.0) |", block[4])
        self.assertIn("| see (local path) and (local path), https://example.invalid/z ./rel web/x ((local path)) "
                      "(local path);b (local path)(1) a / b |", block[5])

    def test_a_file_url_in_the_block_is_replaced_and_a_web_url_kept(self):
        self.matrix([row("a", "1", "at file:///Users/someone/work/web/x.mjs:12:3 see https://example.invalid/a")])
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertTrue(out[4].endswith("| at (local path) see https://example.invalid/a | FAIL |"), out[4])
        self.assertEqual([], [line for line in out[:-2] if FORBIDDEN.search(line)])

    def test_a_local_path_ending_a_quoted_argument_keeps_its_quote_and_code_span(self):
        for summary, command in (("at /Users/someone/x", "`row a 1 'at (local path)'`"),
                                 ('at "/Users/someone/x"', "`row a 1 'at \"(local path)\"'`"),
                                 ("at `/Users/someone/x`", "`row a 1 'at `(local path)`'`")):
            with self.subTest(summary=summary):
                self.matrix([row("a", "1", summary)])
                code, out, err = self.run_matrix()
                self.assertEqual(1, code, err)
                self.assertTrue(out[4].startswith("| a | %s | " % command), out[4])

    def test_a_command_argument_or_folder_holding_a_line_break_keeps_each_row_on_one_block_line_escaped(self):
        for value, escaped in (("a\nb", "a\\nb"), ("a\r\nb", "a\\r\\nb"), ("a\rb", "a\\rb")):
            with self.subTest(value=ascii(value)):
                self.fresh_run()
                self.matrix([row("first", "0", value), row("second", "0", cwd="web" + value)])
                code, out, err = self.run_matrix()
                self.assertEqual(["first", "second"],
                                 [line.split(" | ")[0][2:] for line in out[4:out.index("", 4)]], out)
                self.assertEqual((True, True), ("`row first 0 '%s'`" % escaped in out[4],
                                                "in `web%s`: `row second 0`" % escaped in out[5]), out)

    def test_no_secret_in_the_environment_reaches_the_output_or_evidence(self):
        self.matrix([row("gate", "0", "1 passed")])
        secret = "ghp_fixtureSecretValue0123456789"
        code, out, err = self.run_matrix(env=self.env(GH_TOKEN=secret, MY_PASSWORD=secret))
        found = "\n".join(out + err)
        self.assertNotIn(secret, found)
        self.assertEqual(0, code, err)
        for name in os.listdir(self.evidence):
            if os.path.isfile(os.path.join(self.evidence, name)):
                with open(os.path.join(self.evidence, name)) as f:
                    found += f.read()
        self.assertNotIn(secret, found)


class ExemptionTests(KitCase):
    """Rows named in qa-matrix-exemptions.md by matrix id (F7)."""
    ruling = "EXEMPT: May be BLOCKED without holding Complete, until #9 lands (\"Exempt it\", received 22:28)"

    def test_an_exempt_row_keeps_its_result_with_exempt_and_the_ruling_and_the_exit_stays_1(self):
        self.matrix([row("worker", "1", "0 passed"), row("good", "0", "1 passed")])
        self.exemptions(["| `worker` | May be BLOCKED without holding Complete | #9 lands | \"Exempt it\", "
                         "received 22:28 |"])
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertEqual("| worker | `row worker 1 '0 passed'` | %s | 1 | 0 passed | FAIL; %s |" % (SHA, self.ruling),
                         out[4])
        self.assertTrue(out[5].endswith("| PASS |"), out[5])

    def test_a_passing_exempt_row_is_pass_with_exempt_and_the_exit_is_0(self):
        self.matrix([row("worker", "0", "1 passed")])
        self.exemptions(["| worker | May be BLOCKED without holding Complete | #9 lands | \"Exempt it\", "
                         "received 22:28 |"])
        code, out, err = self.run_matrix()
        self.assertEqual(0, code, err)
        self.assertEqual(["| worker | `row worker 0 '1 passed'` | %s | 0 | 1 passed | PASS; %s |" % (SHA, self.ruling)],
                         out[4:5])

    def test_a_bad_exemption_line_exits_2_naming_it_before_any_row_runs(self):
        self.matrix([row("worker", "0"), row("other", "0")])
        for lines, text in (
                (["| nope | x | y | z |"], "line 5: nope is not a matrix id"),
                (["| The Payments controlled-worker row | x | y | z |"], "line 5: The Payments controlled-worker row "
                                                                         "is not a matrix id"),
                (["| worker | x | y | z |", "| `worker` | x | y | z |"], "line 6: worker is exempted twice"),
                (["| worker | x | y |"], "line 5: needs 4 non-empty cells"),
                (["| worker | x | y | z | w |"], "line 5: needs 4 non-empty cells"),
                (["| worker | x | y | z | w"], "line 5: needs 4 non-empty cells"),
                (["| worker | x | y | z | |"], "line 5: needs 4 non-empty cells"),
                (["| `` | x | y | z |"], "line 5: `` is not a matrix id"),
                (["| `worker | x | y | z |"], "line 5: `worker is not a matrix id"),
                (["| worker |  | y | z |"], "line 5: needs 4 non-empty cells"),
                (["| worker | x | y | z", "| other | x | y | z |"], "line 5: needs 4 non-empty cells"),
                (["| WORKER | x | y | z |"], "line 5: WORKER is not a matrix id")):
            with self.subTest(lines=lines):
                self.exemptions(lines)
                code, out, err = self.run_matrix()
                self.assert_refused(code, out, err, "qa-matrix-exemptions.md " + text)

    def test_an_exemptions_file_that_cant_be_read_exits_2_naming_it(self):
        self.matrix([row("worker", "0")])
        folder = os.path.join(self.head, ".process", "project")
        os.makedirs(folder)
        path = os.path.join(folder, "qa-matrix-exemptions.md")
        for kind, reason in (("link", "No such file or directory"), ("folder", "Is a directory")):
            with self.subTest(kind=kind):
                if kind == "link":
                    os.symlink(os.path.join(folder, "nowhere.md"), path)
                else:
                    os.remove(path)
                    os.mkdir(path)
                code, out, err = self.run_matrix()
                self.assert_refused(code, out, err, "qa-matrix: qa-matrix-exemptions.md at the head can't be read: "
                                    + reason)

    def test_crlf_exemption_lines_are_read_like_lf_lines(self):
        self.matrix([row("worker", "1")])
        self.exemptions(["| worker | May be BLOCKED without holding Complete | #9 lands | \"Exempt it\", "
                         "received 22:28 |\r"])
        code, out, err = self.run_matrix()
        self.assertEqual(1, code, err)
        self.assertTrue(out[4].endswith("| FAIL; %s |" % self.ruling), out[4])


class MatrixRefusalTests(KitCase):
    """Matrix entries are checked before any row runs (F5)."""

    def test_each_bad_matrix_entry_exits_2_naming_it_and_runs_no_row(self):
        good = row("good", "0")
        for entries, text in (
                ([good, {"command": ["row", "x", "0"]}], "matrix entry 2: id must match [a-z0-9][a-z0-9-]*"),
                ([good, row("", "0")], "matrix entry 2: id must match"),
                ([good, row("Gate", "0")], "matrix entry 2: id must match"),
                ([good, row(" gate", "0")], "matrix entry 2: id must match"),
                ([good, row("gate\n", "0")], "matrix entry 2: id must match"),
                ([good, row("gatе", "0")], "matrix entry 2: id must match"),
                ([good, row("-gate", "0")], "matrix entry 2: id must match"),
                ([good, row("ga_te", "0")], "matrix entry 2: id must match"),
                ([good, {"id": 7, "command": ["row", "x", "0"]}], "matrix entry 2: id must match"),
                ([good, row("good", "0")], "matrix entry 2: id good is a duplicate"),
                ([good, {"id": "x"}], "matrix entry 2: command must be a non-empty list of non-empty strings"),
                ([good, {"id": "x", "command": []}], "matrix entry 2: command must be"),
                ([good, {"id": "x", "command": "row x 0"}], "matrix entry 2: command must be"),
                ([good, {"id": "x", "command": ["row", ""]}], "matrix entry 2: command must be"),
                ([good, {"id": "x", "command": ["row", 1]}], "matrix entry 2: command must be"),
                ([good, {"id": "x", "command": None}], "matrix entry 2: command must be"),
                ([good, {"id": "x", "command": ["row", "nul\u0000x", "0"]}], "matrix entry 2: command must be"),
                ([good, row("x", "0", cwd="web\u0000x")], "matrix entry 2: cwd must be"),
                ([good, row("x", "0", when="a task touches web/")], "matrix entry 2: unknown field when"),
                ([good, row("x", "0", heav=True)], "matrix entry 2: unknown field heav"),
                ([good, {"id": "X", "command": [], "when": 1}], "matrix entry 2: unknown field when"),
                ([good, row("x", "0", cwd="")], "matrix entry 2: cwd must be a relative folder with no .. part"),
                ([good, row("x", "0", cwd="/abs")], "matrix entry 2: cwd must be"),
                ([good, row("x", "0", cwd="../up")], "matrix entry 2: cwd must be"),
                ([good, row("x", "0", cwd="web/../..")], "matrix entry 2: cwd must be"),
                ([good, row("x", "0", cwd=["web"])], "matrix entry 2: cwd must be"),
                ([good, row("x", "0", heavy="true")], "matrix entry 2: heavy must be true or false"),
                ([good, row("x", "0", heavy=1)], "matrix entry 2: heavy must be"),
                ([good, row("x", "0", heavy=None)], "matrix entry 2: heavy must be"),
                ([good, row("x", "0", note="")], "matrix entry 2: note must be a non-empty string"),
                ([good, row("x", "0", note=["n"])], "matrix entry 2: note must be"),
                ([good, row("x", "0", stream="")], "matrix entry 2: stream must be a non-empty string"),
                ([good, row("x", "0", stream=1)], "matrix entry 2: stream must be a non-empty string"),
                ([good, "gate"], "matrix entry 2: must be an object"),
                ([good, None], "matrix entry 2: must be an object")):
            with self.subTest(entries=entries):
                self.matrix(entries)
                code, out, err = self.run_matrix()
                self.assert_refused(code, out, err, "qa-matrix: .process/project.json at the base %s: " % BASE + text)

    def test_a_missing_empty_or_wrong_matrix_exits_2(self):
        for project in (MINIMAL, dict(MINIMAL, matrix=[]), dict(MINIMAL, matrix={}), dict(MINIMAL, matrix=None),
                        dict(MINIMAL, matrix={"id": "a", "command": ["row", "a", "0"]}), dict(MINIMAL, matrix="row"),
                        dict(MINIMAL, matrix=1)):
            with self.subTest(project=project):
                self.write_project(project)
                code, out, err = self.run_matrix()
                self.assert_refused(code, out, err, "at the base %s: matrix must be a non-empty list" % BASE)

    def test_a_project_json_that_cant_be_read_exits_2_naming_it(self):
        path = os.path.join(self.base, ".process", "project.json")
        unreadable = "can't be read: git cat-file failed with exit 128"
        for text, reason in (("{", "is not JSON"), ("[]", "is not a JSON object"),
                             ('{"name": "a", "name": "b", "matrix": []}', "repeats the key name"),
                             ("\r\n".join(["{", '"matrix": [{"id": "a", "command": ["row", "a", "0"]}],', '"name": "a",',
                                           '"name": "b"}']), "repeats the key name"),
                             (None, unreadable), ("link", "is not JSON"), ("folder", unreadable)):
            with self.subTest(text=text):
                self.fresh_run()
                self.matrix([row("gate", "0")])
                os.remove(path)
                if text == "link":
                    os.symlink(os.path.join(self.base, "nowhere.json"), path)
                elif text == "folder":
                    os.mkdir(path)
                elif text is not None:
                    self.base_project(text)
                code, out, err = self.run_matrix()
                if text in ("link", "folder"):
                    os.remove(path) if text == "link" else os.rmdir(path)
                self.assert_refused(code, out, err,
                                    "qa-matrix: .process/project.json at the base %s %s" % (BASE, reason))

    def test_a_lone_surrogate_in_a_command_cwd_or_note_exits_2_naming_its_entry_and_runs_no_row(self):
        good = row("good", "0")
        for value in ("\ud800", "\udc80", "\udfff"):
            for entry, field in (({"id": "x", "command": ["row" + value, "x", "0"]}, "command"),
                                 (row("x", "0", "a" + value), "command"),
                                 (row("x", "0", cwd="web" + value), "cwd"),
                                 (row("x", "0", note="n" + value), "note")):
                with self.subTest(value=ascii(value), entry=ascii(entry)):
                    self.fresh_run()
                    self.matrix([good, entry])
                    code, out, err = self.run_matrix()
                    self.assert_refused(code, out, err, "qa-matrix: .process/project.json at the base %s: matrix entry "
                                        "2: command, cwd and note must be UTF-8 text" % BASE)

    def test_a_configuration_file_that_is_a_link_to_a_fifo_or_dev_zero_exits_2_naming_it_without_waiting(self):
        fifo = os.path.join(self.tmp, "config.fifo")
        os.mkfifo(fifo, 0o600)
        project = os.path.join(self.base, ".process", "project.json")
        exemptions = os.path.join(self.head, ".process", "project", "qa-matrix-exemptions.md")
        os.makedirs(os.path.dirname(exemptions))
        refusals = ((exemptions, "qa-matrix: qa-matrix-exemptions.md at the head can't be read: not a regular file"),
                    (project, "qa-matrix: .process/project.json at the base %s is not JSON" % BASE))
        # In git, a fifo or /dev/zero can only be a link to it, whose blob is the link's target path, never read.
        for path, refusal in refusals:
            for target in (fifo, "/dev/zero"):
                with self.subTest(path=os.path.basename(path), target=os.path.basename(target)):
                    self.fresh_run()
                    for planted in (exemptions, project):
                        if os.path.lexists(planted):
                            os.remove(planted)
                    self.matrix([row("gate", "0")])
                    if os.path.lexists(path):
                        os.remove(path)
                    os.symlink(target, path)
                    # Without waiting: a blocking read of the fifo or /dev/zero never returns, so a bound far above a
                    # loaded machine's run time still proves it, and load can't break the test.
                    code, out, err = self.run_bounded(30)
                    self.assertEqual((2, [], [refusal]), (code, out, err))
                    self.assertEqual([], self.calls("row"))

    def test_a_repeated_field_in_a_matrix_entry_exits_2(self):
        self.write_project('{"name": "s", "owners": {}, "labels": {}, "matrix": [{"id": "a", "id": "b", '
                     '"command": ["row", "a", "0"]}]}')
        code, out, err = self.run_matrix()
        self.assert_refused(code, out, err, "repeats the key id")


class TrustedMatrixTests(KitCase):
    """The PR form runs the matrix of the PR's base commit against its head (#1851): the head's project.json can't
    drop, empty, replace or add a row."""

    def block_rows(self, out):
        """{row id: [its cells]} of the printed block's table, in order."""
        found = {}
        for line in out[4:]:
            if not line.startswith("| "):
                break
            cells = line[2:-2].split(" | ")
            found[cells[0]] = cells
        return found

    def evidence_text(self):
        with open(os.path.join(self.evidence, "evidence.md"), encoding="utf-8") as f:
            return f.read()

    def row_labels(self):
        return [call["args"][0] for call in self.calls("row")]

    def test_dropped_row_still_runs(self):
        gate = row("gate", "0", "gate ok")
        for result, lint, extra in (
                ("PASS", row("lint", "0", "lint ok"), {}),
                ("FAIL", row("lint", "1", "lint bad"), {}),
                ("PENDING", {"id": "lint", "command": ["gh", "pr", "checks", "<pr number>"]},
                 {"GH_CHECKS": "CodeQL\tpending\t0\thttps://example.invalid/1\t\n", "GH_CHECKS_EXIT": "8"}),
                ("BLOCKED", {"id": "lint", "command": ["no-such-row-program"]}, {})):
            with self.subTest(result=result):
                self.fresh_run()
                self.fake_file("GH_CHECKS", "")
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(self.fake, "GH_CHECKS_EXIT"))
                for name, text in extra.items():
                    self.fake_file(name, text)
                self.matrix([gate, lint])
                self.head_project(dict(MINIMAL, matrix=[gate]))
                code, out, err = self.run_matrix()
                block = self.block_rows(out)
                self.assertEqual(["gate", "lint"], list(block), out)
                self.assertEqual((0 if result == "PASS" else 1, "PASS"), (code, block["gate"][-1]), err)
                self.assertTrue(block["lint"][-1].startswith(result), block["lint"])
                self.assertTrue(self.evidence_result("lint").startswith(result), self.evidence_text())
                self.assertIn("gate", self.row_labels())
                checks = [call["args"] for call in self.calls("gh") if call["args"][:2] == ["pr", "checks"]]
                lint_calls = [call for call in self.calls("row") if call["args"][0] == "lint"]
                if result in ("PASS", "FAIL"):
                    self.assertEqual([self.clone()], [call["cwd"] for call in lint_calls])
                elif result == "PENDING":
                    self.assertEqual(([], [["pr", "checks", "12"]]), (lint_calls, checks))
                else:
                    self.assertEqual(([], [], "-"), (lint_calls, checks, block["lint"][3]))
                    self.assertEqual("BLOCKED: can't start no-such-row-program: No such file or directory",
                                     block["lint"][-1])

    def test_empty_or_missing_head_matrix(self):
        for head in (dict(MINIMAL, matrix=[]), MINIMAL, None):
            with self.subTest(head=head):
                self.fresh_run()
                self.matrix([row("gate", "0", "gate ok"), row("lint", "0", "lint ok")])
                self.head_project(head)
                code, out, err = self.run_matrix()
                self.assertEqual((0, []), (code, err))
                self.assertEqual(["gate", "lint"], self.row_labels())
                self.assertEqual(["gate", "lint"], list(self.block_rows(out)))
                self.assertEqual(["PASS", "PASS"], [self.evidence_result(row_id) for row_id in ("gate", "lint")])

    def test_same_id_runs_base_command(self):
        self.matrix([row("gate", "0"), row("lint", "0", "base-ran")])
        self.head_project(dict(MINIMAL, matrix=[row("gate", "0"),
                                                {"id": "lint", "command": ["row", "lint-head", "0", "head-ran"]}]))
        code, out, err = self.run_matrix()
        self.assertEqual((0, []), (code, err))
        self.assertEqual([["gate", "0"], ["lint", "0", "base-ran"]], [call["args"] for call in self.calls("row")])
        self.assertNotIn("lint-head", json.dumps(self.calls()))
        self.assertEqual("`row lint 0 base-ran`", self.block_rows(out)["lint"][1])
        self.assertIn("\n## lint\n\n- Command: `row lint 0 base-ran`\n", self.evidence_text())
        self.assertNotIn("head-ran", "\n".join(out) + self.evidence_text())

    def test_base_and_head_are_exact(self):
        for tree, text in ((self.base, "base-tree"), (self.head, "head-tree")):
            with open(os.path.join(tree, "MARKER"), "w") as f:
                f.write(text + "\n")
        self.matrix([row("gate", "0"), {"id": "marker", "command": ["cat", "MARKER"]}])
        self.head_project(dict(MINIMAL, matrix=[row("gate", "0")]))
        code, out, err = self.run_matrix()
        self.assertEqual((0, []), (code, err))
        git = [call["args"] for call in self.calls("git")]
        self.assertEqual([["fetch", "--quiet", "origin", SHA], ["fetch", "--quiet", "origin", BASE]],
                         [args for args in git if args[:1] == ["fetch"]])
        self.assertEqual([["checkout", "--quiet", "--detach", SHA]], [args for args in git if args[:1] == ["checkout"]])
        self.assertEqual([["cat-file", "blob", BASE + ":.process/project.json"]],
                         [args for args in git if args[:1] == ["cat-file"]])
        self.assertEqual([], [arg for args in git for arg in args
                              if arg in ("main", "origin/main") or arg.endswith(("/main", ":main"))])
        lines = self.evidence_text().split("\n")
        self.assertEqual(["PR 12 at head %s." % SHA, "Matrix from base %s." % BASE], lines[2:4])
        self.assertIn("Matrix from base %s." % BASE, out)
        block = self.block_rows(out)
        self.assertEqual(["gate", "marker"], list(block))
        self.assertEqual("head-tree", block["marker"][4])
        self.assertIn("\n## marker\n", self.evidence_text())
        self.assertIn("- Summary: head-tree\n", self.evidence_text().split("\n## marker\n", 1)[1])

    def test_later_main_change_does_not_alter_run(self):
        later = "fedcba9876543210fedcba9876543210fedcba98"
        changed = os.path.join(self.fake, "changed-project.json")
        with open(changed, "w") as f:
            f.write(json.dumps(dict(MINIMAL, matrix=[row("changed", "0")])))
        self.matrix([{"id": "rewrite", "command": ["cp", changed, os.path.join(self.base, ".process", "project.json")]},
                     row("gate", "0")])
        self.fake_file("GH_VIEW2", json.dumps({"headRefOid": SHA, "baseRefOid": later}))
        code, out, err = self.run_matrix()
        self.assertEqual((0, []), (code, err))
        self.assertEqual(["gate"], self.row_labels())
        self.assertEqual(["rewrite", "gate"], list(self.block_rows(out)))
        self.assertEqual([["cat-file", "blob", BASE + ":.process/project.json"]],
                         [call["args"] for call in self.calls("git") if call["args"][:1] == ["cat-file"]])
        self.assertEqual([["pr", "view", "12", "--json", "headRefOid,baseRefOid"],
                          ["pr", "view", "12", "--json", "headRefOid"]],
                         [call["args"] for call in self.calls("gh") if call["args"][:2] == ["pr", "view"]])
        self.assertIn("Matrix from base %s." % BASE, out)
        self.assertIn("\nMatrix from base %s.\n" % BASE, self.evidence_text())
        self.assertNotIn(later, "\n".join(out) + self.evidence_text())

    def test_head_only_row_neither_runs_nor_appears(self):
        self.matrix([row("gate", "0"), row("lint", "0")])
        self.head_project(dict(MINIMAL, matrix=[row("gate", "0"), row("lint", "0"), row("preview", "0")]))
        code, out, err = self.run_matrix()
        self.assertEqual((0, []), (code, err))
        self.assertEqual(["gate", "lint"], self.row_labels())
        self.assertEqual(["gate", "lint"], list(self.block_rows(out)))
        text = self.evidence_text()
        self.assertEqual((False, True, True),
                         tuple("\n## %s\n" % row_id in text for row_id in ("preview", "gate", "lint")))

    def test_base_refusals(self):
        no_base = "qa-matrix: gh pr view 12 gave no base commit"
        named = "qa-matrix: .process/project.json at the base %s " % BASE
        for view, base, text in (
                ({"headRefOid": SHA}, True, no_base),
                ({"headRefOid": SHA, "baseRefOid": None}, True, no_base),
                ({"headRefOid": SHA, "baseRefOid": ""}, True, no_base),
                ({"headRefOid": SHA, "baseRefOid": "abc"}, True, no_base),
                ({"headRefOid": SHA, "baseRefOid": BASE.upper()}, True, no_base),
                ({"headRefOid": SHA, "baseRefOid": BASE + "0"}, True, no_base),
                ({"headRefOid": SHA, "baseRefOid": [BASE]}, True, no_base),
                (None, None, named + "can't be read"),
                (None, "{", named + "is not JSON"),
                (None, "[]", named + "is not a JSON object"),
                (None, dict(MINIMAL, matrix=[]), "qa-matrix: .process/project.json at the base %s: matrix must be a "
                                                 "non-empty list" % BASE)):
            with self.subTest(view=view, base=base):
                self.fresh_run()
                self.matrix([row("gate", "0")])
                self.fake_file("GH_VIEW", json.dumps(view or {"headRefOid": SHA, "baseRefOid": BASE}))
                if base is not True:
                    self.base_project(base)
                code, out, err = self.run_matrix()
                self.assert_refused(code, out, err, text)
                self.assertTrue(err[0].startswith(text), err)


class MinimalProjectTests(KitCase):
    """A project.json with no optional key (no heavyRuns, sqlPools, harnesses, codex or sandbox)."""

    def test_a_minimal_project_json_runs_with_no_added_output(self):
        self.matrix([row("only", "0", "1 passed"), row("heavy", "0", "2 passed", heavy=True)])
        code, out, err = self.run_matrix()
        self.assertEqual((0, []), (code, err))
        self.assertEqual(HEADER + ["| only | `row only 0 '1 passed'` | %s | 0 | 1 passed | PASS |" % SHA,
                                   "| heavy | `.process/scripts/heavy-lock row heavy 0 '2 passed'` | %s | 0 | 2 passed "
                                   "| PASS |" % SHA, "", "Matrix from base %s." % BASE, "",
                                   os.path.join(self.evidence, "evidence.md")],
                         out[:out.index("## Row timing") - 1] + out[-2:])


class FolderTests(KitCase):
    """The evidence folders and files: private, never through a link."""

    def test_the_evidence_folders_and_files_are_private_under_umask_022(self):
        self.matrix([row("gate", "0", "1 passed")])
        old = os.umask(0o022)
        try:
            code, out, err = self.run_matrix()
        finally:
            os.umask(old)
        self.assertEqual(0, code, err)
        self.assertEqual({"qa-matrix": "0o700", "run": "0o700", "evidence.md": "0o600", "gate.log": "0o600"},
                         {"qa-matrix": oct(os.stat(os.path.dirname(self.evidence)).st_mode & 0o777),
                          "run": oct(os.stat(self.evidence).st_mode & 0o777),
                          "evidence.md": oct(os.stat(os.path.join(self.evidence, "evidence.md")).st_mode & 0o777),
                          "gate.log": oct(os.stat(os.path.join(self.evidence, "gate.log")).st_mode & 0o777)})

    def test_an_evidence_folder_that_is_a_link_a_file_unopenable_or_open_to_others_exits_2_naming_it(self):
        self.matrix([row("gate", "0")])
        parent = os.path.dirname(self.evidence)
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere, 0o700)
        for which, make, line in (
                ("parent", lambda p: os.symlink(elsewhere, p), "can't be opened as a folder: "),
                ("parent", lambda p: os.symlink(os.path.join(self.tmp, "nowhere"), p), "can't be opened as a folder: "),
                ("parent", lambda p: open(p, "w").close(), "can't be opened as a folder: "),
                ("parent", lambda p: os.mkdir(p, 0o755), "is open to other users (mode 0755)"),
                ("parent", lambda p: os.mkdir(p, 0o000), "can't be opened as a folder: Permission denied"),
                ("run", lambda p: open(p, "w").close(), "can't be opened as a folder: "),
                ("run", lambda p: os.symlink(elsewhere, p), "can't be opened as a folder: "),
                ("run", lambda p: os.mkdir(p, 0o750), "is open to other users (mode 0750)"),
                ("run", lambda p: os.mkdir(p, 0o000), "can't be opened as a folder: Permission denied")):
            with self.subTest(which=which, line=line):
                self.remove_tree(parent)
                if which == "run":
                    os.mkdir(parent, 0o700)
                path = parent if which == "parent" else self.evidence
                make(path)
                code, out, err = self.run_matrix()
                self.assertEqual((2, [], 1), (code, out, len(err)), err)
                self.assertTrue(err[0].startswith("qa-matrix: %s %s" % (path, line)), err)
                self.assertEqual([], self.calls("git"))
        self.remove_tree(parent)

    def test_a_run_folder_open_to_others_is_refused_before_its_leftover_clone_is_read(self):
        self.matrix([row("gate", "0")])
        os.mkdir(os.path.dirname(self.evidence), 0o700)
        os.mkdir(self.evidence, 0o755)
        os.mkdir(self.clone())
        code, out, err = self.run_matrix()
        self.assertEqual((2, [], ["qa-matrix: %s is open to other users (mode 0755)" % self.evidence]),
                         (code, out, err))

    def test_a_log_left_by_an_earlier_run_is_replaced_whole(self):
        self.matrix([row("gate", "0", "1 passed")])
        self.private_evidence_folder()
        with open(os.path.join(self.evidence, "gate.log"), "w") as f:
            f.write("an earlier run's much longer output\n" * 20 + "9 failed\n")
        code, out, err = self.run_matrix()
        self.assertEqual(0, code, err)
        with open(os.path.join(self.evidence, "gate.log")) as f:
            self.assertEqual("building in /Users/someone/work/tree\n1 passed\n", f.read())
        self.assertTrue(out[4].endswith("| 0 | 1 passed | PASS |"), out[4])

    def test_a_parent_that_cant_hold_the_run_folder_exits_2_naming_it(self):
        self.matrix([row("gate", "0")])
        parent = os.path.dirname(self.evidence)
        os.mkdir(parent, 0o500)
        code, out, err = self.run_matrix()
        self.assertEqual((2, [], ["qa-matrix: %s can't be made: Permission denied" % self.evidence]), (code, out, err))
        self.assertEqual([], self.calls("git"))

    def test_a_folder_of_another_user_is_refused(self):
        module = load_module(self.script)
        folder = os.path.join(self.tmp, "mine")
        os.mkdir(folder, 0o700)
        real = os.getuid()
        with unittest.mock.patch.object(module.os, "getuid", lambda: real + 1):
            with self.assertRaises(module.Failure) as raised:
                module.open_folder(folder)
        self.assertEqual("qa-matrix: %s isn't this user's" % folder, str(raised.exception))

    def test_another_users_folder_open_to_others_is_refused_as_not_this_users(self):
        module = load_module(self.script)
        folder = os.path.join(self.tmp, "theirs")
        os.mkdir(folder)
        os.chmod(folder, 0o755)
        real = os.getuid()
        with unittest.mock.patch.object(module.os, "getuid", lambda: real + 1):
            with self.assertRaises(module.Failure) as raised:
                module.open_folder(folder)
        self.assertEqual("qa-matrix: %s isn't this user's" % folder, str(raised.exception))

    def test_a_run_folder_swapped_for_a_link_during_a_row_gets_nothing_through_the_link(self):
        victim = os.path.join(self.tmp, "victim")
        os.mkdir(victim, 0o700)
        self.matrix([{"id": "swap", "command": ["python3", "-c", SWAP, self.evidence, victim]}])
        code, out, err = self.run_matrix()
        self.assertEqual(2, code, err)
        self.assertEqual([], os.listdir(victim))
        self.assertLessEqual({"evidence.md", "swap.log"}, set(os.listdir(self.evidence + "-moved")))

    def test_a_run_folder_swapped_for_a_link_during_a_row_exits_2_runs_no_later_row_and_removes_only_its_clone(self):
        victim = os.path.join(self.tmp, "victim")
        os.makedirs(os.path.join(victim, "clone"), 0o700)
        keep = os.path.join(victim, "clone", "keep.txt")
        open(keep, "w").close()
        self.matrix([{"id": "swap", "command": ["python3", "-c", SWAP, self.evidence, victim]}, row("after", "0")])
        code, out, err = self.run_matrix()
        self.assertEqual((2, [], ["qa-matrix: %s was moved or replaced during the run" % self.evidence]),
                         (code, out, err))
        self.assertEqual((True, False, []), (os.path.isfile(keep),
                                             os.path.lexists(os.path.join(self.evidence + "-moved", "clone")),
                                             self.calls("row")))

    def test_a_run_folder_deleted_during_a_row_exits_2_with_one_line_and_runs_no_later_row(self):
        delete = "import shutil, sys\nshutil.rmtree(sys.argv[1])\n"
        self.matrix([{"id": "delete", "command": ["python3", "-c", delete, self.evidence]}, row("after", "0")])
        code, out, err = self.run_matrix()
        self.assertEqual((2, [], ["qa-matrix: %s was moved or replaced during the run" % self.evidence], []),
                         (code, out, err, self.calls("row")))

    def test_a_run_folders_parent_made_a_file_or_mode_000_during_a_row_exits_2_with_one_line_and_runs_no_later_row(self):
        replace = ("import os, sys\n"
                   "parent = sys.argv[1]\n"
                   "if sys.argv[2] == 'file':\n"
                   "    os.rename(parent, parent + '-moved')\n"
                   "    open(parent, 'w').close()\n"
                   "else:\n"
                   "    os.chmod(parent, 0)\n")
        parent = os.path.dirname(self.evidence)
        for how in ("file", "mode-000"):
            with self.subTest(how=how):
                self.fresh_run()
                self.matrix([{"id": "replace", "command": ["python3", "-c", replace, parent, how]}, row("after", "0")])
                code, out, err = self.run_matrix()
                self.assertEqual((2, [], ["qa-matrix: %s was moved or replaced during the run" % self.evidence], []),
                                 (code, out, err, self.calls("row")))

    def test_a_fifo_or_folder_planted_for_the_evidence_or_a_log_exits_2_naming_it(self):
        self.matrix([row("gate", "0", "1 passed")])
        for name, reason in (("evidence.md.tmp", "not a regular file"), ("gate.log", "not a regular file"),
                             ("evidence.md", "")):
            with self.subTest(name=name):
                self.fresh_run()
                self.private_evidence_folder()
                if reason:
                    os.mkfifo(os.path.join(self.evidence, name), 0o600)
                else:
                    os.makedirs(os.path.join(self.evidence, name, "kept"))
                code, out, err = self.run_matrix()
                self.assertEqual((2, [], 1), (code, out, len(err)), err)
                line = "qa-matrix: %s can't be written: %s" % (os.path.join(self.evidence, name), reason)
                self.assertTrue(err[0] == line if reason else err[0].startswith(line) and err[0] != line, err)
                self.assertFalse(os.path.lexists(self.clone()))

    def test_planted_links_for_the_evidence_or_a_log_exit_2_and_write_nothing_through_them(self):
        self.matrix([row("gate", "0", "1 passed")])
        victim = os.path.join(self.tmp, "victim")
        for name in ("evidence.md.tmp", "gate.log"):
            with self.subTest(name=name):
                self.remove_tree(os.path.dirname(self.evidence))
                self.private_evidence_folder()
                with open(victim, "w") as f:
                    f.write("ORIGINAL\n")
                target = os.path.join(self.tmp, "target-" + name)
                os.symlink(victim if name.endswith(".tmp") else target, os.path.join(self.evidence, name))
                code, out, err = self.run_matrix()
                self.assertEqual((2, [], 1), (code, out, len(err)), err)
                self.assertTrue(err[0].startswith("qa-matrix: %s can't be written: " % os.path.join(self.evidence,
                                                                                                    name)), err)
                with open(victim) as f:
                    self.assertEqual("ORIGINAL\n", f.read())
                self.assertFalse(os.path.lexists(target))
                self.assertFalse(os.path.lexists(self.clone()))


ACL_OPEN = "is open to other users (ACL)"
ACL_UNVERIFIED = "has an ACL whose access can't be verified as private"
OWNER_UUID = "0000AAAA-0000-AAAA-0000-AAAA00000001"
N1_UUID = "11111111-1111-1111-1111-111111111111"
N2_UUID = "22222222-2222-2222-2222-222222222222"
GROUP_UUID = "33333333-3333-3333-3333-333333333333"
EVERYONE = "group:ABCDEFAB-CDEF-ABCD-EFAB-CDEF0000000C:everyone:12"
OWNER = "user:%s:me:%d" % (OWNER_UUID, os.getuid())
N1 = "user:%s:n1:%d" % (N1_UUID, os.getuid() + 1)  # never the owner's id, whatever account runs this
N2 = "user:%s:n2:%d" % (N2_UUID, os.getuid() + 2)
GROUP = "group:%s:team:700" % GROUP_UUID
UNRESOLVED = "user:44444444-4444-4444-4444-444444444444::"  # a principal with no name and no id


class AclTests(unittest.TestCase):
    """acl_refusal on a macOS extended ACL: the entries come through the module's ACL reader as acl_to_text gives them,
    with controlled group membership; then real entries made with chmod +a on folders in the test's own folder."""

    def setUp(self):
        self.module = load_module()

    def decide(self, lines, members=lambda group: ((), False), is_member=lambda user, group: False, owner=OWNER_UUID):
        """acl_refusal for an ACL of `lines`, with `members` and `is_member` controlled and the owner's UUID lookup
        giving `owner` (None: it fails)."""
        module = self.module
        text = "".join("%s\n" % line for line in ["!#acl 1"] + list(lines))
        with unittest.mock.patch.object(module.sys, "platform", "darwin"), \
                unittest.mock.patch.object(module, "read_acl", lambda descriptor: module.parse_acl(text)), \
                unittest.mock.patch.object(module, "owner_uuid", lambda uid: owner):
            return module.acl_refusal(-1, os.getuid(), members=members, is_member=is_member)

    def test_a_complete_group_whose_non_owners_are_each_denied_every_right_passes_and_one_deny_less_refuses(self):
        complete = lambda group: ([OWNER_UUID, N1_UUID, N2_UUID], True)  # noqa: E731
        both = [N1 + ":deny:read,write", N2 + ":deny:read,write", GROUP + ":allow:read,write"]
        self.assertIsNone(self.decide(both, members=complete))
        self.assertEqual(ACL_OPEN, self.decide([both[0], both[2]], members=complete))

    def test_an_incomplete_or_empty_membership_with_an_uncovered_group_allow_cant_be_verified(self):
        for members in (([OWNER_UUID], False), ([], False)):
            with self.subTest(members=members):
                self.assertEqual(ACL_UNVERIFIED, self.decide([GROUP + ":allow:read"], members=lambda group: members))

    def test_a_deny_only_acl_or_an_everyone_deny_covering_the_whole_allow_passes(self):
        self.assertIsNone(self.decide([N1 + ":deny:read", EVERYONE + ":deny:delete"]))
        self.assertIsNone(self.decide([EVERYONE + ":deny:read,write", GROUP + ":allow:read,write"]))
        self.assertEqual(ACL_UNVERIFIED, self.decide([EVERYONE + ":deny:read", GROUP + ":allow:read,write"]))

    def test_an_allow_to_another_user_is_open_and_to_the_owner_is_private(self):
        self.assertEqual(ACL_OPEN, self.decide([N1 + ":allow:read"]))
        self.assertIsNone(self.decide([OWNER + ":allow:read"]))

    def test_an_unreadable_acl_or_an_allow_to_an_unresolved_principal_cant_be_verified_but_a_deny_to_one_passes(self):
        module = self.module
        with unittest.mock.patch.object(module.sys, "platform", "darwin"), \
                unittest.mock.patch.object(module, "read_acl", lambda descriptor: None):
            self.assertEqual(ACL_UNVERIFIED, module.acl_refusal(-1, os.getuid()))
        self.assertEqual(ACL_UNVERIFIED, self.decide([UNRESOLVED + ":allow:read"]))
        self.assertIsNone(self.decide([UNRESOLVED + ":deny:read"]))

    def test_an_only_inherit_entry_neither_grants_nor_denies(self):
        self.assertIsNone(self.decide([N1 + ":allow,directory_inherit,only_inherit:read"]))
        self.assertEqual(ACL_OPEN, self.decide([N1 + ":deny,directory_inherit,only_inherit:read", N1 + ":allow:read"]))

    def test_an_uncovered_everyone_allow_is_open_and_one_after_a_group_deny_of_unknown_members_cant_be_verified(self):
        self.assertEqual(ACL_OPEN, self.decide([EVERYONE + ":allow:read"]))
        self.assertEqual(ACL_UNVERIFIED, self.decide([GROUP + ":deny:read", EVERYONE + ":allow:read"],
                                                     members=lambda group: ([], False),
                                                     is_member=lambda user, group: None))

    def test_an_everyone_deny_covers_an_unresolved_allow_only_for_the_rights_it_names(self):
        self.assertIsNone(self.decide([EVERYONE + ":deny:read", UNRESOLVED + ":allow:read"]))
        self.assertEqual(ACL_UNVERIFIED, self.decide([EVERYONE + ":deny:read", UNRESOLVED + ":allow:read,write"]))

    def test_a_group_deny_covers_a_user_allow_only_when_the_user_is_a_member(self):
        nameless = "user:%s::" % N1_UUID  # a valid UUID with no name and no id
        self.assertIsNone(self.decide([GROUP + ":deny:read", nameless + ":allow:read"],
                                      is_member=lambda user, group: True))
        for member, reason in ((True, None), (False, ACL_OPEN), (None, ACL_UNVERIFIED)):
            with self.subTest(member=member):
                self.assertEqual(reason, self.decide([GROUP + ":deny:read", N1 + ":allow:read"],
                                                     is_member=lambda user, group: member))

    def test_a_group_deny_covering_a_user_allow_passes_even_when_the_owner_cant_be_told_apart(self):
        for member, reason in ((True, None), (False, ACL_UNVERIFIED)):
            with self.subTest(member=member):
                self.assertEqual(reason, self.decide([GROUP + ":deny:read", N1 + ":allow:read"],
                                                     is_member=lambda user, group: member, owner=None))

    def folder(self, name, entry=None):
        """A 0700 folder `name` in the test's own folder, with `entry` added by chmod +a."""
        path = os.path.join(self.tmp, name)
        os.mkdir(path, 0o700)
        if entry:
            subprocess.run(["/bin/chmod", "+a", entry, path], check=True)
        return path

    def real(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.addCleanup(subprocess.run, ["/bin/chmod", "-R", "-N", self.tmp], check=True)

    @unittest.skipUnless(sys.platform == "darwin", "macOS extended ACLs")
    def test_open_folder_refuses_a_real_everyone_allow_and_accepts_a_deny_or_no_acl(self):
        self.real()
        refused = self.folder("allowed", "everyone allow read")
        with self.assertRaises(self.module.Failure) as raised:
            self.module.open_folder(refused)
        self.assertEqual("qa-matrix: %s %s" % (refused, ACL_OPEN), str(raised.exception))
        for name, entry in (("denied", "everyone deny delete"), ("plain", None)):
            with self.subTest(entry=entry):
                os.close(self.module.open_folder(self.folder(name, entry)))

    @unittest.skipUnless(sys.platform == "darwin", "macOS extended ACLs")
    def test_a_fixture_folder_with_a_real_everyone_allow_is_refused_as_not_private(self):
        self.real()
        run = self.folder("run")
        fixture = self.folder(os.path.join("run", "fixture"), "everyone allow read")
        with open(os.path.join(fixture, "environment.json"), "w") as f:
            f.write("{}")
        os.chmod(os.path.join(fixture, "environment.json"), 0o600)
        with self.assertRaises(self.module.Failure) as raised:
            with self.module.private_fixture_file(run):
                pass
        self.assertEqual("qa-matrix: fixture/environment.json must be a private environment object",
                         str(raised.exception))


class CloneTests(KitCase):
    """The scratch clone is removed on every way out."""

    def test_the_clone_is_removed_after_a_run_and_after_a_refusal(self):
        self.matrix([row("gate", "0", "1 passed")])
        self.assertEqual(0, self.run_matrix()[0])
        self.assertFalse(os.path.lexists(self.clone()))
        self.matrix([row("gate", "0", "1 passed", when="x")])
        self.assertEqual(2, self.run_matrix()[0])
        self.assertFalse(os.path.lexists(self.clone()))

    def test_a_leftover_clone_exits_2_naming_it_and_is_kept(self):
        self.matrix([row("gate", "0")])
        self.private_evidence_folder()
        os.makedirs(os.path.join(self.clone(), "keep"))
        code, out, err = self.run_matrix()
        self.assertEqual((2, [], ["qa-matrix: %s already exists" % self.clone()]), (code, out, err))
        self.assertTrue(os.path.isdir(os.path.join(self.clone(), "keep")))
        self.assertEqual([], self.calls("git"))

    def test_a_leftover_clone_that_is_a_file_or_a_broken_link_exits_2_and_is_kept(self):
        self.matrix([row("gate", "0")])
        self.private_evidence_folder()
        for kind in ("file", "link"):
            with self.subTest(kind=kind):
                if os.path.lexists(self.clone()):
                    os.remove(self.clone())
                if kind == "file":
                    open(self.clone(), "w").close()
                else:
                    os.symlink(os.path.join(self.tmp, "nowhere"), self.clone())
                code, out, err = self.run_matrix()
                self.assertEqual((2, [], ["qa-matrix: %s already exists" % self.clone()]), (code, out, err))
                self.assertTrue(os.path.lexists(self.clone()))
                self.assertEqual([], self.calls("git"))

    def signal_during_a_row(self, number):
        """Sends `number` to qa-matrix while the row "hold" runs, then checks it stopped that row, removed the
        clone and ran no later row; the exit code."""
        for name in ("calls", "ready-hold", "interrupted-hold"):
            if os.path.exists(os.path.join(self.fake, name)):
                os.remove(os.path.join(self.fake, name))
        self.matrix([row("hold", "0"), row("after", "0")])
        process = self.start(["12"])
        ready = os.path.join(self.fake, "ready-hold")
        end = time.monotonic() + LIMIT
        while not os.path.exists(ready) and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(os.path.exists(ready))
        process.send_signal(number)
        process.communicate(timeout=LIMIT)
        self.assertTrue(os.path.exists(os.path.join(self.fake, "interrupted-hold")))
        self.assertFalse(os.path.lexists(self.clone()))
        self.assertEqual(["hold"], [call["args"][0] for call in self.calls("row")])
        return process.returncode

    def test_an_interrupt_during_a_row_stops_it_removes_the_clone_and_exits_130(self):
        self.assertEqual(130, self.signal_during_a_row(signal.SIGINT))

    def test_sigterm_or_sighup_during_a_row_stops_it_removes_the_clone_and_exits_128_plus_its_number(self):
        for number, code in ((signal.SIGTERM, 143), (signal.SIGHUP, 129)):
            with self.subTest(number=number):
                self.assertEqual(code, self.signal_during_a_row(number))

    def test_sigterm_during_a_row_kills_the_rows_whole_process_group_before_the_clone_is_removed(self):
        self.matrix([row("hold-spawn", "0")])
        process = self.start(["12"])
        ready = os.path.join(self.fake, "ready-hold-spawn")
        end = time.monotonic() + LIMIT
        while not os.path.exists(ready) and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(os.path.exists(ready))
        with open(os.path.join(self.fake, "child-hold-spawn")) as f:
            child, leader, group = (int(part) for part in f.read().split())
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=LIMIT)
        self.assertEqual(143, process.returncode)
        self.assertFalse(os.path.lexists(self.clone()))
        end = time.monotonic() + LIMIT
        while alive(child) and time.monotonic() < end:
            time.sleep(0.02)
        if alive(child):
            os.kill(child, signal.SIGKILL)  # the test's own child, still running, so its PID is still its own
            self.fail("the row's child %d was still running %d s after qa-matrix exited" % (child, LIMIT))
        self.assertEqual(leader, group, "the row doesn't run in its own process group")
        end = time.monotonic() + LIMIT
        while alive(-group) and time.monotonic() < end:
            time.sleep(0.02)
        self.assertFalse(alive(-group), "a process in the row's group %d is still running" % group)

    def test_sigint_sigterm_and_sighup_are_held_while_the_clone_is_removed_then_released(self):
        self.matrix([row("gate", "0", "1 passed")])
        module = load_module(self.script)
        masks, real = [], module.remove_clone

        def record(folder, *args, **kwargs):
            masks.append((os.fstat(folder), signal.pthread_sigmask(signal.SIG_BLOCK, [])))
            real(folder, *args, **kwargs)

        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        with unittest.mock.patch.dict(os.environ, self.env(), clear=True), \
                unittest.mock.patch.object(module, "remove_clone", record), \
                contextlib.redirect_stdout(io.StringIO()):
            code = module.run("12", os.environ)
        after = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        self.assertEqual(0, code)
        self.assertEqual([True], [os.path.samestat(found, os.stat(self.evidence)) for found, _ in masks])
        self.assertEqual({signal.SIGINT, signal.SIGTERM, signal.SIGHUP},
                         {signal.SIGINT, signal.SIGTERM, signal.SIGHUP} & masks[0][1])
        self.assertEqual(before, after)
        self.assertFalse(os.path.lexists(self.clone()))

    def test_a_signal_at_each_line_run_starts_after_its_last_row_still_removes_the_clone_and_exits_128_plus_it(self):
        self.matrix([row("gate", "0", "1 passed")])
        module = load_module(self.script)
        left, sent = [], []
        for number in CAUGHT:
            for nth in range(1, 200):
                self.fresh_run()
                with unittest.mock.patch.dict(os.environ, self.env(), clear=True), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    code, site = signal_at_line(module, number, nth, self.clone())
                if not site:
                    break
                sent.append(number)
                if os.path.lexists(self.clone()) or code != 128 + number:
                    left.append((signal.Signals(number).name, nth, code, os.path.lexists(self.clone())))
        self.assertEqual(set(CAUGHT), set(sent))
        self.assertEqual([], left)

    def test_a_signal_at_any_line_run_executes_or_during_the_clone_removes_the_clone_and_exits_128_plus_it(self):
        self.maxDiff = None  # the failure output names every signal and injection site
        self.matrix([row("first", "0", "1 passed"), row("second", "0", "1 passed")])
        module = load_module(self.script)
        real, failures, windows = module.call, [], set()
        for number in CAUGHT:
            name = signal.Signals(number).name
            for nth in itertools.count(1):
                self.fresh_run()
                with unittest.mock.patch.dict(os.environ, self.env(), clear=True), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    code, site = signal_at_line(module, number, nth, self.clone(), RUN_FRAMES, None)
                if not site:
                    break  # the run ended with no nth line: normal completion, the end of this signal's sweep
                function, line, present = site
                left = os.path.lexists(self.clone())
                if left or code != 128 + number:
                    failures.append((name, nth, function, line, present, code, left))
                if present and function in ("run", "run_matrix"):  # run() only masks signals around run_matrix()
                    windows.add((name, "after check_out"))
                if present and function in ("remove_clone", "empty"):
                    windows.add((name, "during removal"))

            def cloning(args, what, number=number):
                """git clone's double: makes the clone with a partial file in it, then sends `number`."""
                if what != "git clone":
                    return real(args, what)
                os.mkdir(self.clone())
                with open(os.path.join(self.clone(), "partial"), "w") as f:
                    f.write("part")
                os.kill(os.getpid(), number)
                return ""

            self.fresh_run()
            with unittest.mock.patch.dict(os.environ, self.env(), clear=True), \
                    unittest.mock.patch.object(module, "call", cloning), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code, _ = signal_at_line(module, number, 0, self.clone())
            if os.path.lexists(self.clone()) or code != 128 + number:
                failures.append((name, "during git clone", code, os.path.lexists(self.clone())))
        self.assertEqual({(signal.Signals(number).name, window) for number in CAUGHT
                          for window in ("after check_out", "during removal")}, windows)
        self.assertEqual([], failures)


CAUGHT = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
# Every function of qa-matrix.py that run() executes, unblocked's generator included.
RUN_FRAMES = ("run", "run_matrix", "unblocked", "check_out", "run_entries", "run_entry", "run_row", "remove_clone", "empty")


def signal_at_line(module, number, nth, clone, watched=("run",), after="run_row"):
    """(exit code, site) of module.main on PR 12, in process, sending signal `number` to this process at the `nth` line
    event of the functions named `watched`, counted from the first return of the function named `after` (with no
    `after`, from run()'s first line), through a trace function; `nth` 0 sends none, for a double that sends its own.
    The site is (function, line, whether `clone` existed just before the signal was sent), or None when no `nth` line
    event came. The exit code of a SystemExit is taken as the exit code. This process's signal mask and its handlers
    for CAUGHT are restored afterward, any of those signals still pending discarded."""
    codes = {getattr(getattr(module, name), "__wrapped__", getattr(module, name)).__code__: name for name in watched}
    ending = getattr(module, after).__code__ if after else None
    state = {"after": not after, "lines": 0, "site": None}
    handlers = {caught: signal.getsignal(caught) for caught in CAUGHT}
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])

    def local(frame, event, arg):
        if frame.f_code is ending and event == "return":
            state["after"] = True
        elif frame.f_code in codes and event == "line" and state["after"] and not state["site"]:
            state["lines"] += 1
            if state["lines"] == nth:
                state["site"] = (codes[frame.f_code], frame.f_lineno, os.path.lexists(clone))
                os.kill(os.getpid(), number)
        return local

    def tracer(frame, event, arg):
        return local if frame.f_code in codes or frame.f_code is ending else None

    sys.settrace(tracer)
    try:
        code = module.main(["12"], os.environ)
    except SystemExit as stopped:
        code = stopped.code
    finally:
        sys.settrace(None)
        for caught in CAUGHT:
            signal.signal(caught, signal.SIG_IGN)  # discards a pending one
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        for caught, handler in handlers.items():
            signal.signal(caught, handler)
    return code, state["site"]


class FakeProcess:
    """A row process, the leader of its own process group, that ignores SIGINT (wait(timeout) times out, and it ends
    only when its group is killed), or with `ends`, one that ends within the timeout, or with `second`, one whose timed
    wait is cut short by `second` (the exception a second signal raises); it records each timeout it is given, and
    `group` records each (process group, signal) sent through os.killpg once a test patches it with `killpg`, and
    each signal sent to this process alone as ("leader only", signal). Its PID is above any system's PID limit, so a
    signal sent to it by any other call reaches no process."""

    pid = 10 ** 8

    def __init__(self, ends=False, second=None):
        self.group, self.killed, self.ended, self.ends, self.second, self.timeouts = [], False, False, ends, second, []

    def send_signal(self, number):
        self.group.append(("leader only", number))

    def kill(self):
        self.send_signal(signal.SIGKILL)

    def killpg(self, group, number):
        self.group.append((group, number))
        if number == signal.SIGKILL and not self.ended:
            self.killed = True

    def wait(self, timeout=None):
        self.timeouts.append(timeout)
        if timeout is not None and self.second is not None:
            raise self.second
        if timeout is not None and not self.killed and not self.ends:
            raise subprocess.TimeoutExpired("row", timeout)
        self.ended = True
        return -9

    def stopped(self, module):
        """Runs module.stop on this process with os.killpg patched to record into `group`."""
        with unittest.mock.patch.object(module.os, "killpg", self.killpg):
            module.stop(self)


class StopTests(unittest.TestCase):
    """stop(), in process: a row that ignores the interrupt is killed after STOP seconds, its whole group always."""

    whole_group = [(FakeProcess.pid, signal.SIGINT), (FakeProcess.pid, signal.SIGKILL)]

    def test_a_row_that_ignores_the_interrupt_is_killed(self):
        module = load_module()
        process = FakeProcess()
        process.stopped(module)
        self.assertEqual((self.whole_group, True), (process.group, process.killed))

    def test_an_interrupted_row_is_given_30_seconds_to_end_before_it_is_killed(self):
        module = load_module()
        process = FakeProcess(ends=True)
        process.stopped(module)
        self.assertEqual((self.whole_group, [30, None], False), (process.group, process.timeouts, process.killed))

    def test_a_second_signal_while_the_row_ends_kills_it_reaps_it_and_goes_on(self):
        module = load_module()
        for second in (KeyboardInterrupt(), SystemExit(143), SystemExit(129)):
            with self.subTest(second=repr(second)):
                process = FakeProcess(second=second)
                with self.assertRaises(type(second)) as raised:
                    process.stopped(module)
                self.assertIs(second, raised.exception)
                self.assertEqual((self.whole_group, [30, None], True),
                                 (process.group, process.timeouts, process.killed))


class HandlerTests(unittest.TestCase):
    """terminated(), in process: SIGINT's, SIGTERM's and SIGHUP's one handler."""

    def test_the_handler_holds_all_three_signals_before_it_unwinds(self):
        module = load_module()
        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, before)
        found = []
        for number, unwinding in ((signal.SIGINT, KeyboardInterrupt), (signal.SIGTERM, SystemExit),
                                  (signal.SIGHUP, SystemExit)):
            signal.pthread_sigmask(signal.SIG_UNBLOCK, CAUGHT)
            try:
                module.terminated(number, None)
            except (KeyboardInterrupt, SystemExit) as raised:  # the unwinding exception under test
                found.append((type(raised), getattr(raised, "code", None),
                              set(CAUGHT) <= set(signal.pthread_sigmask(signal.SIG_BLOCK, []))))
        self.assertEqual([(KeyboardInterrupt, None, True), (SystemExit, 143, True), (SystemExit, 129, True)], found)


class SignalGroupTests(unittest.TestCase):
    """signal_group(), in process, on a real row that has ended."""

    def test_a_group_that_has_ended_reaped_or_not_is_passed_over(self):
        module = load_module()
        for reaped in (False, True):
            with self.subTest(reaped=reaped):
                process = ended_process()
                if reaped:
                    process.wait()
                module.signal_group(process, signal.SIGINT)
                module.signal_group(process, signal.SIGKILL)
                self.assertEqual(0, process.wait())


def ended_process():
    """A process in its own process group that has ended and isn't reaped (on macOS its group then refuses a
    signal with EPERM). Waits for its SIGCHLD with SIGCHLD blocked, bounded by a LIMIT-second SIGALRM. Both get a
    handler that does nothing while they are caught: macOS drops a SIGCHLD left at its default, and a late alarm, once
    unblocked, must not end the test run."""
    caught = {signal.SIGCHLD, signal.SIGALRM}
    handlers = {number: signal.signal(number, lambda number, frame: None) for number in caught}
    held = signal.pthread_sigmask(signal.SIG_BLOCK, caught)
    try:
        process = subprocess.Popen([sys.executable, "-I", "-c", ""], start_new_session=True)
        signal.setitimer(signal.ITIMER_REAL, LIMIT)
        try:
            got = signal.sigwait(caught)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)
        for number, handler in handlers.items():
            signal.signal(number, handler)
    if got != signal.SIGCHLD:
        process.kill()
        process.wait()
        raise AssertionError("the process didn't end within %d s" % LIMIT)
    return process


class CellTests(unittest.TestCase):
    """cell(), in process: every local file URL form becomes (local path); web URLs stay."""

    def test_file_urls_with_a_host_or_one_slash_are_replaced_and_web_urls_kept(self):
        module = load_module()
        for text, expected in (
                ("at file:///Users/someone/x.mjs:12:3", "at (local path)"),
                ("at file://localhost/Users/someone/x.mjs", "at (local path)"),
                ("java.io.FileNotFoundException: file:/Users/someone/x.jar",
                 "java.io.FileNotFoundException: (local path)"),
                ("jar:file:/Users/someone/lib/a.jar!/b.class", "jar:(local path)"),
                ("profile:/Users/someone/x", "pro(local path)"),
                ("see https://example.invalid/a and http://localhost:3000/Users/x",
                 "see https://example.invalid/a and http://localhost:3000/Users/x"),
                ("file://example.invalid/share/x", "(local path)"),
                ("at FILE:///Users/someone/x", "at (local path)"),
                ("at File:/Users/someone/x", "at (local path)"),
                ("PROfile:/Users/someone/x", "PRO(local path)")):
            with self.subTest(text=text):
                self.assertEqual(expected, module.cell(text))


class OriginTests(KitCase):
    """The clone's origin, with the real Git in throwaway repositories: the kit is a repository whose origin is a
    second repository holding the head commit; the fake git is removed, so every git call is real."""

    def git(self, *args):
        """Runs a real git setup step; its stdout."""
        return subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid"]
                              + list(args), check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=self.env(GIT_CONFIG_NOSYSTEM="1"), text=True,
                              timeout=LIMIT).stdout

    def origin_with_head(self, path):
        """A repository at `path` whose one commit is the synthetic head tree; that commit's full name."""
        self.git("init", "--quiet", path)
        for name in os.listdir(self.head):
            source = os.path.join(self.head, name)
            if os.path.isdir(source):
                shutil.copytree(source, os.path.join(path, name), symlinks=True)
        self.git("-C", path, "add", "-A")
        self.git("-C", path, "commit", "--quiet", "-m", "head")
        return self.git("-C", path, "rev-parse", "HEAD").strip()

    def test_a_local_origin_with_edge_spaces_or_a_relative_path_is_fetched_as_git_resolves_it(self):
        os.remove(os.path.join(self.bin, "git"))
        self.matrix([row("gate", "0", "1 passed")])
        kit = os.path.join(self.tmp, "kit")
        self.git("init", "--quiet", kit)
        self.git("-C", kit, "add", "-A")
        self.git("-C", kit, "commit", "--quiet", "-m", "kit")
        for folder, url in (("origin trailing ", os.path.join(self.tmp, "origin trailing ")),
                            ("origin-relative", os.path.join("..", "origin-relative")),
                            ("origin relative ", os.path.join("..", "origin relative ")),
                            ("origin interior", os.path.join(self.tmp, "origin interior"))):
            with self.subTest(url=url):
                self.fresh_run()
                head = self.origin_with_head(os.path.join(self.tmp, folder))
                self.fake_file("GH_VIEW", json.dumps({"headRefOid": head, "baseRefOid": head}))
                self.evidence = os.path.join(self.tmpdir, "qa-matrix", "pr-12-" + head)
                if self.git("-C", kit, "remote").split():
                    self.git("-C", kit, "remote", "remove", "origin")
                self.git("-C", kit, "remote", "add", "origin", url)
                code, out, err = self.run_matrix()
                self.assertEqual((0, ["gate"]), (code, [call["args"][0] for call in self.calls("row")]), err)


REPOSITORY = os.path.normpath(os.path.join(here, "..", "..", ".."))
# The `dotnet test` rows of the repository's matrix before #1997 scoped them (#1727's head 6acab566): the union of test
# names they run is what the matrix must still run.
MATRIX_BEFORE = [
    ["dotnet", "test", "-m:1", "shared/Shared.sln"],
    ["dotnet", "test", "-m:1", "api/Api.sln"],
    ["dotnet", "test", "-m:1", "api/test/Api.Groups.Tests/Api.Groups.Tests.csproj"],
    ["dotnet", "test", "-m:1", "api/test/Api.Identity.Tests/Api.Identity.Tests.csproj"],
    ["dotnet", "test", "-m:1", "api/test/Api.Identity.Tests/Api.Identity.Tests.csproj",
     "-p:EnableLocalDevelopmentProviderTests=true"],
    ["dotnet", "test", "-m:1", "api/test/Api.Identity.Tests/Api.Identity.Tests.csproj",
     "-p:EnableLocalSqlIntegrationTests=true"],
    ["dotnet", "test", "-m:1", "api/test/Api.Payments.Tests/Api.Payments.Tests.csproj"],
    ["dotnet", "test", "-m:1", "api/test/Api.Payments.Tests/Api.Payments.Tests.csproj",
     "-p:EnableControlledWorkerTests=true"],
]
CONDITION = re.compile(r"\s*'\$\((\w+)\)'\s*(==|!=)\s*'true'\s*")
TEST_ATTRIBUTE = re.compile(r"\s*\[(?:Fact|Theory)\b")
TEST_METHOD = re.compile(r"\b(?:void|Task)\s+(\w+)\s*\(")
TYPE = re.compile(r"^(\s*)(?:[\w]+\s+)*(?:class|record|struct)\s+(\w+)")
NAMESPACE = re.compile(r"^\s*namespace\s+([\w.]+)")
FILTER_TERM = re.compile(r"FullyQualifiedName~([\w.]+)")


def project_tests(project, properties):
    """{(project, fully qualified test name)} that `dotnet test` finds in the .csproj `project` (a path from
    REPOSITORY) built with `properties` ({name: value}): its default .cs files, then each Compile Include and Remove in
    order, a Condition read as '$(Name)' == or != 'true'; each [Fact] or [Theory] method named namespace.type.method."""
    import xml.etree.ElementTree as ElementTree

    folder = os.path.dirname(os.path.join(REPOSITORY, project))

    def holds(element):
        condition = element.get("Condition")
        if condition is None:
            return True
        found = CONDITION.fullmatch(condition)
        if not found:
            raise AssertionError("%s: a Condition this model can't read: %s" % (project, condition))
        return (properties.get(found.group(1)) == "true") == (found.group(2) == "==")

    def matching(patterns):
        found = set()
        for pattern in patterns.split(";"):
            expression = re.escape(pattern.strip()).replace(r"\*\*/", "(?:.*/)?").replace(r"\*", "[^/]*")
            found |= {path for path in files if re.fullmatch(expression, path)}
        return found

    files = set()
    for base, folders, names in os.walk(folder):
        folders[:] = [name for name in folders if name not in ("bin", "obj")]
        files |= {os.path.relpath(os.path.join(base, name), folder) for name in names if name.endswith(".cs")}
    for group in ElementTree.parse(os.path.join(REPOSITORY, project)).getroot().iter("ItemGroup"):
        if not holds(group):
            continue
        for item in group.iter("Compile"):
            if not holds(item):
                continue
            if item.get("Remove"):
                files -= matching(item.get("Remove"))
            if item.get("Include"):
                files |= {os.path.normpath(part.strip()) for part in item.get("Include").split(";")}
    tests = set()
    for path in files:
        with open(os.path.join(folder, path), encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
        namespace, types, pending = "", [], False
        for line in lines:
            found = NAMESPACE.match(line)
            namespace = found.group(1) if found else namespace
            found = TYPE.match(line)
            if found:
                types = [kind for kind in types if len(kind[0]) < len(found.group(1))] + [found.groups()]
                continue
            pending = pending or bool(TEST_ATTRIBUTE.match(line))
            found = TEST_METHOD.search(line) if pending else None
            if found:
                indent = len(line) - len(line.lstrip())
                owner = [name for space, name in types if len(space) < indent][-1]
                tests.add((project, "%s.%s.%s" % (namespace, owner, found.group(1))))
                pending = False
    return tests


def row_tests(command):
    """The tests one `dotnet test` row runs: its .sln's test projects or its .csproj, its -p: properties and its
    --filter, read as FullyQualifiedName~<text> terms joined by |."""
    target = next(part for part in command if part.endswith((".sln", ".csproj")))
    properties = dict(part[3:].split("=", 1) for part in command if part.startswith("-p:"))
    if target.endswith(".sln"):
        with open(os.path.join(REPOSITORY, target), encoding="utf-8-sig") as f:
            listed = re.findall(r'"([^"]+\.csproj)"', f.read())
        projects = [os.path.normpath(os.path.join(os.path.dirname(target), path.replace("\\", "/")))
                    for path in listed]
        projects = [path for path in projects if is_test_project(path)]
    else:
        projects = [target]
    tests = set().union(*(project_tests(project, properties) for project in projects))
    if "--filter" not in command:
        return tests
    terms = command[command.index("--filter") + 1].split("|")
    texts = [FILTER_TERM.fullmatch(term) for term in terms]
    if not all(texts):
        raise AssertionError("a --filter this model can't read: %s" % "|".join(terms))
    return {test for test in tests if any(text.group(1) in test[1] for text in texts)}


def is_test_project(project):
    """Whether the .csproj `project` (a path from REPOSITORY) sets IsTestProject."""
    with open(os.path.join(REPOSITORY, project), encoding="utf-8-sig") as f:
        return "<IsTestProject>true</IsTestProject>" in f.read()


def matrix_tests(commands):
    """The union of the tests every `dotnet test` command in `commands` runs."""
    return set().union(*(row_tests(command) for command in commands if command[:2] == ["dotnet", "test"]))


class MatrixScopeTests(unittest.TestCase):
    """The repository's own matrix (#1997): scoping its rows loses no test name."""

    def test_the_matrix_runs_every_test_name_its_rows_ran_before_they_were_scoped(self):
        with open(os.path.join(REPOSITORY, ".process", "project.json"), encoding="utf-8") as f:
            commands = [row["command"] for row in json.load(f)["matrix"]]
        before, after = matrix_tests(MATRIX_BEFORE), matrix_tests(commands)
        self.assertTrue(before)
        self.assertIn(("api/test/Api.Common.Tests/Api.Common.Tests.csproj",
                       "Api.Common.Tests.Extensions.CursorPageRequestTests.TryReadCursorPage_LimitAndCursor_ReturnsBoth"),
                      before)
        with tempfile.TemporaryDirectory() as folder:
            project = os.path.join(folder, "Nested.Tests.csproj")
            with open(project, "w", encoding="utf-8") as f:
                f.write('<Project Sdk="Microsoft.NET.Sdk"></Project>\n')
            with open(os.path.join(folder, "OuterTests.cs"), "w", encoding="utf-8") as f:
                f.write("\n".join(["namespace Nested.Tests;", "public class OuterTests", "{",
                                   "    public class InnerTests", "    {", "        [Fact]",
                                   "        public void Inner_Runs() { }", "    }", "    [Fact]",
                                   "    public void Outer_Runs() { }", "}", ""]))
            self.assertEqual({(project, "Nested.Tests.InnerTests.Inner_Runs"),
                              (project, "Nested.Tests.OuterTests.Outer_Runs")}, project_tests(project, {}))
        self.assertEqual(([], []), (sorted(before - after), sorted(after - before)))

    def test_each_identity_property_adds_its_own_classes_to_the_model_only_when_set(self):
        identity = ["dotnet", "test", "-m:1", "api/test/Api.Identity.Tests/Api.Identity.Tests.csproj"]

        def classes(command):
            return {name.rsplit(".", 2)[-2] for _, name in row_tests(command)}

        plain = classes(identity)
        provider = classes(identity + ["-p:EnableLocalDevelopmentProviderTests=true"])
        sql = classes(identity + ["-p:EnableLocalSqlIntegrationTests=true"])
        self.assertEqual((False, True, False, False, True, False, False, True),
                         ("LocalSampleDataTests" in plain, "LocalSampleDataTests" in provider,
                          "LocalSampleDataTests" in sql, "LocalGroupsSqlTests" in plain,
                          "LocalGroupsSqlTests" in sql, "LocalGroupsSqlTests" in provider,
                          "LocalColdLinkTests" in plain, "LocalColdLinkTests" in provider))
        self.assertTrue(plain < provider and plain < sql)

    def test_the_matrix_has_no_row_that_repeats_a_project_dotnet_test_api_runs(self):
        with open(os.path.join(REPOSITORY, ".process", "project.json"), encoding="utf-8") as f:
            rows = json.load(f)["matrix"]
        dropped = {"dotnet-test-identity", "dotnet-test-api-groups", "dotnet-test-payments"}
        api = row_tests(["dotnet", "test", "api/Api.sln"])

        def repeating(entries):
            return [row["id"] for row in entries if row["id"] in dropped or (
                row["command"][:2] == ["dotnet", "test"] and row["id"] != "dotnet-test-api"
                and row_tests(row["command"]) <= api)]

        identity = ["dotnet", "test", "api/test/Api.Identity.Tests/Api.Identity.Tests.csproj"]
        controls = [{"id": "api-again", "command": ["dotnet", "test", "-m:1", "api/Api.sln"]},
                    {"id": "dotnet-test-identity", "command": identity + ["-p:EnableLocalSqlIntegrationTests=true"]},
                    {"id": "identity-sql", "command": identity + ["-p:EnableLocalSqlIntegrationTests=true"]}]
        self.assertEqual((["api-again", "dotnet-test-identity"], []), (repeating(controls), repeating(rows)))


class PortabilityTests(unittest.TestCase):
    """The kit script names no project specifics (the update's added criterion)."""

    def test_the_script_and_wrapper_name_no_project_specifics(self):
        with open(os.path.join(here, "..", "..", "project.json"), encoding="utf-8") as f:
            portability = [term.casefold() for term in json.load(f)["portability"]["terms"]]
        for path in (SCRIPT, WRAPPER):
            with self.subTest(path=os.path.basename(path)):
                self.assertTrue(os.path.isfile(path), path)
                with open(path, encoding="utf-8") as f:
                    text = f.read().lower()
                self.assertEqual([], [term for term in portability + ["sqlpools", "heavyruns", "getloadavg", "uptime",
                                                                      "sandbox"]
                                      if term in text])

    def test_this_runner_splits_no_literal_to_hide_a_term_from_the_portability_scan(self):
        """The project's own names come from .process/project.json, never from two literals joined (QA r2, N3)."""
        with open(os.path.abspath(__file__), encoding="utf-8") as f:
            joined = [number for number, line in enumerate(f, 1) if re.search(r"[\"']\s*\+\s*[\"']", line)]
        self.assertEqual([], joined)


# An adapter that names its options (--pool, --worker-metadata, --repository-metadata) as matrix_fixture.py does.
FAKE_REF_FIXTURE = """
# options: --pool --worker-metadata --repository-metadata
import json, os, sys
fake = os.environ["FAKE_DIR"]
with open(os.path.join(fake, "calls"), "a") as f:
    f.write(json.dumps({"tool": "fixture", "args": sys.argv[1:], "cwd": os.getcwd()}) + "\\n")
with open(os.path.join(fake, "envs"), "a") as f:
    f.write(json.dumps({"tool": "fixture", "id": sys.argv[1], "pool": os.environ.get("TEST_POOL"),
                        "worker": os.environ.get("TEST_WORKER_META"),
                        "repository": os.environ.get("TEST_REPO_META")}) + "\\n")
if sys.argv[1] == "provision":
    output = sys.argv[sys.argv.index("--output") + 1]
    os.mkdir(output, 0o700)
    with open(os.path.join(output, "environment.json"), "w") as f:
        f.write("{}")
    os.chmod(os.path.join(output, "environment.json"), 0o600)
"""

# An adapter from before #2301: it takes only `provision|drop --repo <path> --output <path>` and exits 2 on any other word,
# as its argparse parser does, and reads the pool and the two metadata paths from the environment.
FAKE_OLD_FIXTURE = FAKE_REF_FIXTURE.replace("# options: --pool --worker-metadata --repository-metadata\n", "").replace(
    'with open(os.path.join(fake, "calls"), "a") as f:',
    'if len(sys.argv) != 6 or sys.argv[2] != "--repo" or sys.argv[4] != "--output":\n'
    '    print("usage: fixture.py {provision,drop} --repo REPO --output OUTPUT", file=sys.stderr)\n'
    '    sys.exit(2)\n'
    'with open(os.path.join(fake, "calls"), "a") as f:', 1)

PINNED_BLOCK = ["## QA matrix", "", "| Row | Command | Head | Exit | Summary | Result |",
                "| --- | --- | --- | --- | --- | --- |",
                "| gate | `row gate 0 '3 passed'` | %s | 0 | 3 passed | PASS |" % SHA,
                "| lint | `row lint 1 '1 error'` | %s | 1 | 1 error | FAIL |" % SHA, ""]
PINNED_EVIDENCE = ["# QA matrix evidence", "", "PR 12 at head %s." % SHA, "Matrix from base %s." % BASE, "",
                   "## gate", "", "- Command: `row gate 0 '3 passed'`", "- Head: %s" % SHA, "- Exit: 0", "- Summary: 3 passed",
                   "- Result: PASS", "- Output: gate.log", "", "## lint", "", "- Command: `row lint 1 '1 error'`",
                   "- Head: %s" % SHA, "- Exit: 1", "- Summary: 1 error", "- Result: FAIL", "- Output: lint.log", ""]


class RefFormTests(KitCase):
    """`--ref <sha> --rows <id,...>` (#2361 criterion 2): chosen rows at a given commit, no gh call, no PR."""

    def ref(self, rows, sha=SHA):
        return self.run_matrix(["--ref", sha, "--rows", rows])

    def ref_folders(self):
        return sorted(glob.glob(os.path.join(self.tmpdir, "qa-matrix", "ref-%s-*" % SHA)))

    def test_a_chosen_subset_runs_only_those_rows_in_matrix_order_at_the_given_commit_with_no_gh_call(self):
        self.matrix([row("a", "0", "a ok"), row("b", "0", "b ok"), row("c", "0", "c ok")])
        code, out, err = self.ref("c,a")
        self.assertEqual((0, []), (code, err))
        self.assertEqual(["a", "c"], [call["args"][0] for call in self.calls("row")])
        self.assertEqual([], self.calls("gh"))
        git = [call["args"] for call in self.calls("git")]
        self.assertIn(["fetch", "--quiet", "origin", SHA], git)
        self.assertIn(["checkout", "--quiet", "--detach", SHA], git)
        self.assertEqual(["a", "c"], [line.split(" | ")[0][2:] for line in out[4:6]])

    def test_the_evidence_head_line_names_the_commit_and_the_last_stdout_line_is_the_evidence_file(self):
        self.matrix([row("a", "1", "a failed")])
        code, out, err = self.ref("a")
        folders = self.ref_folders()
        self.assertEqual((1, 1, []), (code, len(folders), err))
        self.assertEqual(os.path.join(folders[0], "evidence.md"), out[-1])
        with open(os.path.join(folders[0], "evidence.md")) as f:
            lines = f.read().split("\n")
        self.assertEqual(["# QA matrix evidence", "", "Commit %s." % SHA, "", "## a"], lines[:5])
        self.assertIn("- Result: FAIL", lines)
        self.assertTrue(all(" | %s | " % SHA in line for line in out[4:5]), out)

    def test_each_bad_form_exits_2_with_the_ref_usage_line_and_no_git_or_gh_call(self):
        self.matrix([row("a", "0")])
        bad = [["--ref"], ["--rows", "a"], ["--ref", SHA], ["--ref", SHA, "--rows"], ["--rows", "a", "--ref", SHA],
               ["--ref", SHA[:7], "--rows", "a"], ["--ref", SHA.upper(), "--rows", "a"],
               ["--ref", SHA + "0", "--rows", "a"], ["--ref", "12", "--rows", "a"], ["--ref", "", "--rows", "a"],
               ["--ref", SHA, "--rows", "a,"], ["--ref", SHA, "--rows", ",a"], ["--ref", SHA, "--rows", "a,,b"],
               ["--ref", SHA, "--rows", ""], ["--ref", SHA, "--rows", "A"], ["--ref", SHA, "--rows", "a b"],
               ["--ref", SHA, "--rows", "a", "--extra"], ["--ref", SHA, "--rows", "a", "12"],
               ["--ref", SHA, "--rows", "a", "--ref", SHA]]
        for args in bad:
            with self.subTest(args=args):
                self.assertEqual((2, [], [REF_USAGE]), self.run_matrix(args))
                self.assertEqual([], self.calls())

    def test_a_duplicate_id_is_refused_naming_it_before_any_git_call(self):
        self.matrix([row("a", "0")])
        self.assertEqual((2, [], ["qa-matrix: --rows repeats a"]), self.ref("a,a"))
        self.assertEqual([], self.calls())

    def test_an_unknown_id_is_refused_naming_it_and_the_commit_with_no_row_run_and_no_clone_left(self):
        self.matrix([row("a", "0"), row("b", "0")])
        code, out, err = self.ref("a,zzz")
        self.assert_refused(code, out, err, "qa-matrix: --rows names zzz, which is not a matrix id at %s" % SHA)
        self.assertEqual([], glob.glob(os.path.join(self.tmpdir, "qa-matrix", "ref-*", "clone")))

    def test_a_ref_run_refused_before_any_row_runs_leaves_no_evidence_folder(self):
        self.matrix([row("a", "0"), row("b", "0")])
        for rows in ("a,zzz", "zzz"):
            with self.subTest(rows=rows):
                self.assertEqual(2, self.ref(rows)[0])
                self.assertEqual([], self.ref_folders())
        self.matrix([row("a", "0", failures="unittest")])
        with self.subTest(refusal="a project.json the commit can't use"):
            self.assertEqual(2, self.ref("a")[0])
            self.assertEqual([], self.ref_folders())

    def test_a_ref_run_that_ran_a_row_keeps_its_evidence_folder(self):
        self.matrix([row("a", "0")])
        self.assertEqual(0, self.ref("a")[0])
        self.assertEqual(1, len(self.ref_folders()))

    def test_a_row_holding_the_pr_number_placeholder_is_blocked_and_not_run(self):
        self.matrix([row("a", "0", "<pr number>"), row("b", "0", "b ok")])
        code, out, err = self.ref("a,b")
        self.assertEqual((1, ["b"]), (code, [call["args"][0] for call in self.calls("row")]))
        self.assertIn("| a | `row a 0 '<pr number>'` | %s | - | - | BLOCKED: needs a PR number |" % SHA, out)

    def test_a_heavy_row_runs_through_heavy_lock_in_the_ref_form(self):
        self.matrix([row("a", "0", "a ok", heavy=True)])
        code, out, err = self.ref("a")
        self.assertEqual((0, 1), (code, len(self.calls("heavy-lock"))), err)
        self.assertEqual(["row", "a", "0", "a ok"], self.calls("heavy-lock")[0]["args"])

    def test_the_fixture_lifecycle_covers_only_the_chosen_consumers(self):
        project = os.path.join(self.head, ".process", "project")
        os.makedirs(project)
        executable(os.path.join(project, "fixture.py"), FAKE_REF_FIXTURE)
        self.matrix([row("sql-a", "0"), row("other", "0"), row("sql-b", "0")],
                    matrixFixture={"rows": ["sql-a", "sql-b"], "projectScript": "project/fixture.py"})
        for chosen, actions, rows in (("sql-a,other", ["provision", "drop"], ["sql-a", "other"]),
                                      ("other", [], ["other"])):
            with self.subTest(chosen=chosen):
                self.fresh_run()
                code, out, err = self.ref(chosen)
                self.assertEqual((0, actions, rows), (code, [c["args"][0] for c in self.calls("fixture")],
                                                      [c["args"][0] for c in self.calls("row")]), err)
                self.remove_tree(os.path.join(self.tmpdir, "qa-matrix"))

    def test_two_runs_at_one_commit_both_succeed_in_separate_evidence_folders(self):
        self.matrix([row("a", "0", "a ok")])
        first, second = self.ref("a"), self.ref("a")
        self.assertEqual((0, 0, 2), (first[0], second[0], len(self.ref_folders())), (first, second))
        self.assertNotEqual(first[1][-1], second[1][-1])
        self.assertEqual([], glob.glob(os.path.join(self.tmpdir, "qa-matrix", "ref-*", "clone")))

    def test_an_evidence_folder_that_already_exists_is_refused_and_kept(self):
        self.matrix([row("a", "0")])
        folder = os.path.join(self.tmpdir, "qa-matrix", "ref-%s-4242" % SHA)
        os.mkdir(os.path.dirname(folder), 0o700)
        os.makedirs(os.path.join(folder, "keep"), mode=0o700)
        module = load_module(self.script)
        errors = io.StringIO()
        with unittest.mock.patch.dict(os.environ, self.env(), clear=True), \
                unittest.mock.patch.object(module.os, "getpid", return_value=4242), \
                contextlib.redirect_stderr(errors):
            code = module.main(["--ref", SHA, "--rows", "a"], os.environ)
        self.assertEqual((2, ["qa-matrix: %s already exists" % folder]), (code, errors.getvalue().splitlines()))
        self.assertTrue(os.path.isdir(os.path.join(folder, "keep")))
        self.assertEqual([], self.calls("row"))

    def test_a_matrix_row_may_declare_failures_and_qa_matrix_runs_it_unread(self):
        self.matrix([row("a", "0", "a ok", failures={"parser": "unittest", "path": "a.log"})])
        code, out, err = self.run_matrix()
        self.assertEqual((0, []), (code, err))

    def test_each_bad_failures_value_is_refused_naming_the_entry(self):
        for value in ("unittest", None, [], {}, {"parser": "unittest"}, {"path": "a.log"},
                      {"parser": "", "path": "a.log"}, {"parser": "trx", "path": 1},
                      {"parser": "trx", "path": "a.log", "extra": "x"}):
            with self.subTest(value=value):
                self.matrix([row("a", "0", failures=value)])
                code, out, err = self.run_matrix()
                self.assert_refused(code, out, err, "matrix entry 1: failures must be an object holding only a "
                                                    "parser and a path, each a non-empty string")

    def test_the_pr_form_prints_and_writes_the_same_block_and_evidence_as_before_the_ref_form(self):
        """Mutation-red: it passes on the base by design; it pins the PR form byte for byte."""
        self.matrix([row("gate", "0", "3 passed"), row("lint", "1", "1 error")])
        code, out, err = self.run_matrix()
        self.assertEqual((1, []), (code, err))
        self.assertEqual(PINNED_BLOCK, out[:6 + 1])
        self.assertEqual(os.path.join(self.evidence, "evidence.md"), out[-1])
        with open(os.path.join(self.evidence, "evidence.md")) as f:
            self.assertEqual(PINNED_EVIDENCE, f.read().split("\n## Row timing\n")[0].split("\n"))


class WrapperTests(KitCase):
    """../qa-matrix.sh."""

    def test_the_wrapper_is_executable_and_runs_qa_matrix(self):
        self.assertTrue(os.access(WRAPPER, os.X_OK))
        wrapper = os.path.join(os.path.dirname(self.script), "qa-matrix.sh")
        shutil.copy2(WRAPPER, wrapper)
        self.assertEqual((2, [], [USAGE]), self.run_matrix([], program=[wrapper]))
        mode = os.stat(wrapper).st_mode
        self.assertTrue(mode & stat.S_IXUSR)


class FixtureArgumentTests(KitCase):
    """--pool, --worker-metadata and --repository-metadata (#2301): qa-matrix.sh takes them in both usages, refuses a bad
    value before any git, gh or adapter call, and fixture_stage forwards them to the project adapter, provision's three
    and drop's pool, so an agent types no variable. They beat the variables, which stay the fallbacks."""
    ALL = {"--pool": "pool-1", "--worker-metadata": "/private/w.json", "--repository-metadata": "/private/r.json"}

    def setUp(self):
        super().setUp()
        project = os.path.join(self.head, ".process", "project")
        os.makedirs(project)
        executable(os.path.join(project, "fixture.py"), FAKE_REF_FIXTURE)
        self.matrix([row("sql-a", "0")], matrixFixture={"rows": ["sql-a"], "projectScript": "project/fixture.py"})
        with open(os.path.join(self.tmp, "kit", ".process", "project.json"), "w") as f:  # the kit names each option's variable
            json.dump({"matrixFixture": {"optionVariables": {
                "--pool": "TEST_POOL", "--worker-metadata": "TEST_WORKER_META",
                "--repository-metadata": "TEST_REPO_META"}}}, f)

    def words(self, options):
        return [word for pair in options.items() for word in pair]
# G5: L2000 -> L2002-L2002 ../qa-matrix.py:L719-L740
    def arguments(self, action):
        """Read the fake adapter's recorded arguments. Its option assertions check (run_qa_matrix.py:2002–2025) that
        options never travel in it (Copilot r2, 4684016517)."""
        return next(call["args"] for call in self.calls("fixture") if call["args"][0] == action)

    def forwarded(self, action):
        """The options the adapter received for `action`, by name, from the variables of its environment."""
        found = [e for e in self.envs() if e["tool"] == "fixture" and e["id"] == action][-1]  # a repeated run adds records
        values = {"--pool": found["pool"], "--worker-metadata": found["worker"], "--repository-metadata": found["repository"]}
        return {name: value for name, value in values.items() if value is not None}

    def test_every_option_reaches_the_adapter_in_the_pr_form_and_drop_gets_only_the_pool(self):
        code, out, err = self.run_matrix(self.words(self.ALL) + ["12"])
        self.assertEqual(0, code, (out, err))
        self.assertEqual(self.ALL, self.forwarded("provision"))
        self.assertEqual({"--pool": "pool-1"}, self.forwarded("drop"))
        for action in ("provision", "drop"):
            self.assertEqual(["--repo", "--output"], [word for word in self.arguments(action) if word.startswith("--")], action)

    def test_every_option_reaches_the_adapter_in_the_ref_form(self):
        code, out, err = self.run_matrix(self.words(self.ALL) + ["--ref", SHA, "--rows", "sql-a"])
        self.assertEqual(0, code, (out, err))
        self.assertEqual(self.ALL, self.forwarded("provision"))
        self.assertEqual({"--pool": "pool-1"}, self.forwarded("drop"))
        for action in ("provision", "drop"):
            self.assertEqual(["--repo", "--output"], [word for word in self.arguments(action) if word.startswith("--")], action)

    def test_the_pool_reaches_every_row_and_the_adapter_in_their_environment(self):
        """Copilot r1 (4683447320): --pool is also the pool variable of each child, a row that isn't a consumer included,
        with the variable unset in the caller."""
        self.matrix([row("sql-a", "0"), row("plain", "0")],
                    matrixFixture={"rows": ["sql-a"], "projectScript": "project/fixture.py"})
        code, out, err = self.run_matrix(["--pool", "pool-1", "12"])
        self.assertEqual(0, code, (out, err))
        self.assertEqual({("row", "sql-a", "pool-1"), ("row", "plain", "pool-1"), ("fixture", "provision", "pool-1"),
                          ("fixture", "drop", "pool-1")}, {(e["tool"], e["id"], e["pool"]) for e in self.envs()})

    def test_no_pool_sets_no_variable_in_any_child(self):
        self.assertEqual(0, self.run_matrix(["12"])[0])
        self.assertEqual({None}, {e["pool"] for e in self.envs()})

    def test_an_adapter_from_before_the_options_gets_them_in_its_environment_only(self):
        """Copilot r1 (4683447646): with --ref <older sha>, an adapter whose parser doesn't take the options is started
        with its own arguments and finds the values in the environment."""
        executable(os.path.join(self.head, ".process", "project", "fixture.py"), FAKE_OLD_FIXTURE)
        for args in (["12"], ["--ref", SHA, "--rows", "sql-a"]):
            with self.subTest(args=args):
                self.fresh_run()
                self.remove_tree(os.path.join(self.fake, "envs"))
                code, out, err = self.run_matrix(self.words(self.ALL) + args)
                self.assertEqual(0, code, (out, err))
                self.assertEqual(5, len(self.arguments("provision")))
                self.assertEqual(5, len(self.arguments("drop")))
                provision = next(e for e in self.envs() if e["tool"] == "fixture" and e["id"] == "provision")
                self.assertEqual(("pool-1", "/private/w.json", "/private/r.json"),
                                 (provision["pool"], provision["worker"], provision["repository"]))

    def test_the_options_come_in_any_order_each_alone_and_after_the_pr_number_is_usage(self):
        for name in self.ALL:
            with self.subTest(name=name):
                self.fresh_run()
                self.assertEqual(0, self.run_matrix([name, self.ALL[name], "12"])[0])
                self.assertEqual({name: self.ALL[name]}, self.forwarded("provision"))
        self.fresh_run()
        self.assertEqual(0, self.run_matrix(["--repository-metadata", "/private/r.json", "--pool", "pool-1", "12"])[0])
        self.assertEqual({"--pool": "pool-1", "--repository-metadata": "/private/r.json"}, self.forwarded("provision"))

    def test_an_option_beats_the_variable_and_no_option_forwards_nothing(self):
        with open(os.path.join(REPOSITORY, ".process", "project.json"), encoding="utf-8") as f:
            variable = json.load(f)["sqlPools"]["variable"]
        self.assertEqual(0, self.run_matrix(["--pool", "pool-1", "12"], env=self.env(**{variable: "pool-2"}))[0])
        self.assertEqual({"--pool": "pool-1"}, self.forwarded("provision"))
        self.fresh_run()
        self.assertEqual(0, self.run_matrix(["12"])[0])
        self.assertEqual({}, self.forwarded("provision"))

    def test_a_bad_value_is_refused_with_one_line_before_any_git_gh_or_adapter_call(self):
        pool = "qa-matrix: --pool must be codex or a session pool name"
        path = "qa-matrix: --%s-metadata must be an absolute path"
        rows = [(["--pool", "Bad_Name", "12"], pool), (["--pool", "", "12"], pool), (["--pool", "a" * 33, "12"], pool),
                (["--worker-metadata", "w.json", "12"], path % "worker"), (["--worker-metadata", "", "12"], path % "worker"),
                (["--repository-metadata", "r.json", "12"], path % "repository"),
                (["--pool", "Bad_Name", "--ref", SHA, "--rows", "sql-a"], pool)]
        for args, line in rows:
            with self.subTest(args=args):
                self.assertEqual((2, [], [line]), self.run_matrix(args))
                self.assertEqual([], self.calls())

    def test_a_repeated_option_or_a_missing_value_is_the_usage_of_its_form(self):
        for args, usage in ((["--pool", "a", "--pool", "b", "12"], USAGE), (["12", "--pool"], USAGE), (["--pool"], USAGE),
                            (["--pool", "a", "--pool", "b", "--ref", SHA, "--rows", "sql-a"], REF_USAGE),
                            (["--ref", SHA, "--rows", "sql-a", "--pool"], REF_USAGE)):
            with self.subTest(args=args):
                self.assertEqual((2, [], [usage]), self.run_matrix(args))
                self.assertEqual([], self.calls())


class FixtureSpanTests(unittest.TestCase):
    def test_a_round_with_no_matching_row_has_no_last_consumer(self):
        module = load_module()
        self.assertEqual(({"sql"}, -1), module.fixture_span({"rows": ["sql"]}, [{"id": "plain"}]))

# G5: L2104-L2105 -> L2106-L2112 ../qa-matrix.py:L699-L714,L688-L693,L768-L770
class PooledEnvironmentTests(unittest.TestCase):
    def test_a_pool_given_to_a_kit_that_names_no_pool_variable_sets_no_variable(self):
        """Mutation-red (#2640): pooled_environment gives None, never a variable named None, when --pool is given but
        the kit's project.json names no variable for it."""
        module = load_module()
        environ = {module.OPTIONS_VARIABLE: json.dumps([["--pool", "pool-1"]])}
        with unittest.mock.patch.object(module, "option_variables", return_value={}):
            self.assertIsNone(module.pooled_environment(environ))
        with unittest.mock.patch.object(module, "option_variables", return_value={"--pool": "TEST_POOL"}):
            self.assertEqual(dict(environ, TEST_POOL="pool-1"), module.pooled_environment(environ))
            self.assertIsNone(module.pooled_environment({}))

class ScanningResultTests(unittest.TestCase):
    def test_only_gh_pr_checks_is_decided_by_its_scanning_checks_whatever_its_exit(self):
        module = load_module()
        self.assertEqual("FAIL", module.row_result(["synthetic"], 8, "CodeQL\tpending\t0\tu\n", None)[2])
        for code in (0, 1, 8, 127):
            with self.subTest(code=code):
                self.assertEqual((code, "pending: CodeQL", "PENDING: CodeQL"),
                                 module.row_result(module.PR_CHECKS + ["12"], code, "CodeQL\tpending\t0\tu\n",
                                                   None)[:3])

    def test_the_scanning_rule_is_qa_gate_checks(self):
        self.assertEqual(load_module(os.path.join(here, "..", "qa-gate-check.py")).SCANNING.pattern,
                         load_module().SCANNING.pattern)


if __name__ == "__main__":
    unittest.main()
