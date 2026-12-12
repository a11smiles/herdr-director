"""Tests for ../baseline-compare and ../baseline-compare.py (#2361). Each test builds a temporary kit: the wrapper, the
script and set_status.py in .process/scripts/, the hook library set_status.py loads, a .process/project.json, and a
git repository whose origin is a local bare repository the test builds. A folder of fakes is first on PATH: `gh`
(answers the aliased GraphQL search from the test's own issue list, or fails as the test says), `git` (records each
call, then runs the real git unless the test says otherwise). The project's qa-matrix command is a stub that writes
the evidence folder of a main run the test describes. No test reaches GitHub or another host.

Usage: python3 -I -B run_baseline_compare.py
"""
import ast
import contextlib
import glob
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
REPOSITORY = os.path.normpath(os.path.join(SCRIPTS, "..", ".."))
WRAPPER = os.path.join(SCRIPTS, "baseline-compare")
SCRIPT = os.path.join(SCRIPTS, "baseline-compare.py")
sys.dont_write_bytecode = True
LIMIT = 120  # seconds any process a test starts may run; high so a loaded machine can't time a correct run out
SLUG = "example-org/example-repo"
TRAIN_HEAD = "a" * 40
OTHER_HEAD = "b" * 40
USAGE = "usage: baseline-compare --evidence <qa-matrix evidence folder> [--json <file>]"
RATE = ("rate limit", "secondary rate limit")
EXEMPT = "FAIL; EXEMPT: the ruling (until 2026-12-01)"

# gh api graphql -f query=<q>: the answer is built from BUGS (the open Bug issues), each alias's phrase being looked for in
# an issue's title and body, plus DECOYS (issues a search can return that don't name the test). GH_PLAN is a JSON list
# of behaviors, one used per call: {"remaining": n}, {"fail": "stderr text"} or {"raw": "stdout text"}.
FAKE_GH = r"""
import json, os, re, sys
fake = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(fake, "calls"), "a") as f:
    f.write(json.dumps({"tool": "gh", "args": args}) + "\n")

def load(name, default):
    path = os.path.join(fake, name)
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)

behavior = {}
plan = load("GH_PLAN", [])
if plan:
    behavior = plan.pop(0)
    with open(os.path.join(fake, "GH_PLAN"), "w") as f:
        json.dump(plan, f)
if "fail" in behavior:
    sys.stderr.write(behavior["fail"] + "\n")
    sys.exit(1)
if "raw" in behavior:
    sys.stdout.write(behavior["raw"])
    sys.exit(0)
if args[:2] != ["api", "graphql"] or not args[2:3] == ["-f"] or not args[3].startswith("query="):
    sys.stderr.write("fake gh: unexpected arguments\n")
    sys.exit(1)
query = args[3][len("query="):]
data = {"rateLimit": {"remaining": behavior.get("remaining", 4000), "resetAt": "2026-11-21T10:00:00Z"}}
bugs, decoys = load("BUGS", []), load("DECOYS", [])
for alias, literal in re.findall(r'(\w+): search\(type: ISSUE, query: ("(?:[^"\\]|\\.)*")', query):
    found = re.fullmatch(r'repo:(\S+) is:issue is:open label:"([^"]*)" "(.*)"', json.loads(literal))
    if not found:
        sys.stderr.write("fake gh: bad search " + literal + "\n")
        sys.exit(1)
    phrase = found.group(3)
    data[alias] = {"nodes": [issue for issue in bugs
                             if phrase in (issue["title"] + "\n" + issue["body"]).replace('"', " ")] + decoys}
print(json.dumps({"data": data}))
"""

# git <args>: records the call, then fails (GIT_FAIL names the subcommand), prints GIT_REVPARSE for rev-parse, or runs
# the real git (REAL_GIT).
FAKE_GIT = r"""
import json, os, sys
fake = os.environ["FAKE_DIR"]
args = sys.argv[1:]
rest = args[2:] if args[:1] == ["-C"] else args
with open(os.path.join(fake, "calls"), "a") as f:
    f.write(json.dumps({"tool": "git", "args": rest}) + "\n")
failing = os.path.join(fake, "GIT_FAIL")
def read(path):
    with open(path) as f:
        return f.read()

if os.path.exists(failing) and read(failing) == rest[0]:
    sys.stderr.write("fatal: fake git failure\n")
    sys.exit(128)
junk = os.path.join(fake, "GIT_REVPARSE")
if rest[0] == "rev-parse" and os.path.exists(junk):
    sys.stdout.write(read(junk))
    sys.exit(0)
os.execv(os.environ["REAL_GIT"], [os.environ["REAL_GIT"]] + args)
"""

# qa-matrix --ref <sha> --rows <ids>: the project's qa-matrix command, a stub. MAIN.json: {"rows": {id: {"result":
# ..., "files": {name: text}}}, "omit": [ids], "exit": n, "last": text, "hold": true, "append": [lines added before the timing section]}. A row it doesn't describe passes.
FAKE_QA = r"""
import json, os, sys, time
fake = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(fake, "calls"), "a") as f:
    f.write(json.dumps({"tool": "qa-matrix", "args": args, "cwd": os.getcwd(), "pool": os.environ.get("POOL_VAR"),
                        "marker": os.environ.get("MARKER_VAR")}) + "\n")
scenario = {}
if os.path.exists(os.path.join(fake, "MAIN.json")):
    with open(os.path.join(fake, "MAIN.json")) as f:
        scenario = json.load(f)
if scenario.get("hold"):
    with open(os.path.join(fake, "ready"), "w"):
        pass
    time.sleep(%d)
if len(args) != 4 or args[0] != "--ref" or args[2] != "--rows":
    sys.stderr.write("usage\n")
    sys.exit(2)
sha, ids = args[1], args[3].split(",")
folder = os.path.join(fake, "main-evidence", "ref-%%s-%%d" %% (sha, os.getpid()))
os.makedirs(folder)
lines = ["# QA matrix evidence", "", "Commit %%s." %% sha]
failed = False
for row in ids:
    if row in scenario.get("omit", []):
        continue
    described = scenario.get("rows", {}).get(row, {"result": "PASS"})
    failed = failed or described["result"] == "FAIL"
    lines += ["", "## " + row, "", "- Command: `x`", "- Head: " + sha, "- Exit: 1", "- Summary: s",
              "- Result: " + described["result"], "- Output: " + row + ".log"]
    for name, text in described.get("files", {}).items():
        with open(os.path.join(folder, name), "w") as f:
            f.write(text)
lines += scenario.get("append", [])
lines += ["", "## Row timing", "", "none", "", "## External waits", "", "Record manual waits separately.", "Unknown times remain unknown."]
with open(os.path.join(folder, "evidence.md"), "w") as f:
    f.write("\n".join(lines) + "\n")
print("## QA matrix")
print("SENTINEL-MAIN-OUTPUT a block line the script must not print")
print(scenario.get("last", os.path.join(folder, "evidence.md")))
sys.exit(scenario.get("exit", 1 if failed else 0))
""" % LIMIT

PARSER_ROWS = {"unit": "unittest", "trx": "trx", "junit": "junit", "vitest": "vitest-json",
               "play": "playwright-json"}


def executable(path, body):
    with open(path, "w") as f:
        f.write("#!%s -I\n%s" % (sys.executable, body))
    os.chmod(path, 0o755)


def load_module(path=SCRIPT):
    spec = importlib.util.spec_from_file_location("baseline_compare", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def default_interrupt():
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com", GIT_COMMITTER_NAME="Test",
               GIT_COMMITTER_EMAIL="test@example.com", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", repo, *args], env=env, capture_output=True, text=True, check=True).stdout.strip()


def unittest_log(*names):
    """The text a failing Python unittest run prints for the tests `names` (module.Class.test)."""
    lines = []
    for name in names:
        test = name.rsplit(".", 1)[1]
        lines.append("%s (%s) ... FAIL" % (test, name))
    lines += ["", "=" * 70]
    for name in names:
        test = name.rsplit(".", 1)[1]
        lines += ["FAIL: %s (%s)" % (test, name), "-" * 70, "Traceback (most recent call last):", "AssertionError", ""]
    return "\n".join(lines + ["Ran %d tests" % len(names), "", "FAILED (failures=%d)" % len(names), ""])


def trx(failed, passed=()):
    results = ['<UnitTestResult testName="%s" outcome="Failed"/>' % name for name in failed]
    results += ['<UnitTestResult testName="%s" outcome="Passed"/>' % name for name in passed]
    return ('<?xml version="1.0" encoding="UTF-8"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/'
            '2010"><Results>%s</Results></TestRun>' % "".join(results))


def trx_raw(names):
    """A trx report whose failed tests' names are written as they are in the XML, character references included."""
    results = ['<UnitTestResult testName="%s" outcome="Failed"/>' % name for name in names]
    return ('<?xml version="1.0" encoding="UTF-8"?><TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/'
            '2010"><Results>%s</Results></TestRun>' % "".join(results))


def junit(failed, errored=(), passed=()):
    cases = ['<testcase classname="%s" name="%s"><failure message="x"/></testcase>' % tuple(name.rsplit(".", 1))
             for name in failed]
    cases += ['<testcase classname="%s" name="%s"><error message="x"/></testcase>' % tuple(name.rsplit(".", 1))
              for name in errored]
    cases += ['<testcase classname="%s" name="%s"/>' % tuple(name.rsplit(".", 1)) for name in passed]
    return '<testsuites><testsuite name="s">%s</testsuite></testsuites>' % "".join(cases)


def vitest(failed, prefix="/work/a/clone", passed=()):
    results = [{"fullName": name, "status": "failed"} for name in failed]
    results += [{"fullName": name, "status": "passed"} for name in passed]
    return json.dumps({"testResults": [{"name": prefix + "/web/a.test.ts", "assertionResults": results}]})


def playwright(failed, flaky=()):
    specs = [{"title": name, "file": "a.spec.ts", "tests": [{"results": [{"status": "failed"}]}]} for name in failed]
    inner = [{"title": name, "file": "a.spec.ts",
              "tests": [{"results": [{"status": "failed"}, {"status": "passed"}]}]} for name in flaky]
    return json.dumps({"suites": [{"title": "a.spec.ts", "file": "a.spec.ts", "specs": specs,
                                   "suites": [{"title": "group", "specs": inner}]}]})


def bug(number, text):
    return {"number": number, "title": "Bug: " + text, "body": ""}


def bug_naming(tests, number=5):
    """One open Bug whose body names every test in `tests`."""
    return {"number": number, "title": "Failing tests", "body": " ".join(tests)}


class KitCase(unittest.TestCase):
    """A temporary kit, its git repositories, the fakes and a train evidence folder."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.kit = os.path.join(self.tmp, "kit")
        self.scripts = os.path.join(self.kit, ".process", "scripts")
        os.makedirs(self.scripts)
        for name in ("baseline-compare", "baseline-compare.py", "set_status.py", "criteria.py", "qa-matrix.py",
                     "train_project.py", "board.py", "gh_process.py"):
            if os.path.exists(os.path.join(SCRIPTS, name)):
                shutil.copy2(os.path.join(SCRIPTS, name), self.scripts)
        shutil.copytree(os.path.join(REPOSITORY, ".claude", "hooks", "lib"),
                        os.path.join(self.kit, ".claude", "hooks", "lib"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.wrapper = os.path.join(self.scripts, "baseline-compare")
        self.script = os.path.join(self.scripts, "baseline-compare.py")
        self.fake = os.path.join(self.tmp, "fake")
        self.bin = os.path.join(self.fake, "bin")
        os.makedirs(self.bin)
        self.real_git = shutil.which("git")
        executable(os.path.join(self.bin, "gh"), FAKE_GH)
        executable(os.path.join(self.bin, "git"), FAKE_GIT)
        executable(os.path.join(self.scripts, "qa-matrix.sh"), FAKE_QA)
        self.tmpdir = os.path.join(self.tmp, "t")
        os.makedirs(self.tmpdir)
        self.origin = os.path.join(self.tmp, "origin.git")
        self.work = os.path.join(self.tmp, "work")
        git(self.tmp, "init", "-q", "--bare", "-b", "main", self.origin)
        git(self.tmp, "init", "-q", "-b", "main", self.work)
        git(self.work, "remote", "add", "origin", self.origin)
        self.main_sha = self.advance()
        git(self.tmp, "init", "-q", "-b", "main", self.kit)
        git(self.kit, "remote", "add", "origin", self.origin)
        self.write_project(self.project())
        self.train_folder = os.path.join(self.tmp, "train", "pr-12-" + TRAIN_HEAD)

    def advance(self, branch="main"):
        """A new commit on the origin's `branch`; its sha."""
        with open(os.path.join(self.work, "file"), "a") as f:
            f.write("x\n")
        git(self.work, "add", "file")
        git(self.work, "commit", "-q", "-m", "next")
        git(self.work, "push", "-q", "origin", "HEAD:refs/heads/" + branch)
        return git(self.work, "rev-parse", "HEAD")

    def project(self, **changes):
        matrix = [{"id": row, "command": ["x"], "failures": {"parser": parser, "path": row + ".log"}}
                  for row, parser in PARSER_ROWS.items()] + [{"id": "nopar", "command": ["x"]},
                                                              {"id": "gate", "command": ["x"]}]
        found = {"repository": {"slug": SLUG, "defaultBranch": "main"},
                 "labels": {"type": ["enhancement", "bug", "defect"]},
                 "sqlPools": {"variable": "POOL_VAR", "namePattern": "^[a-z0-9-]+$"},
                 "baselineCompare": {"qaMatrix": ".process/scripts/qa-matrix.sh", "bugLabel": "bug"},
                 "matrix": matrix}
        found.update(changes)
        return {key: value for key, value in found.items() if value is not None}

    def write_project(self, project):
        with open(os.path.join(self.kit, ".process", "project.json"), "w") as f:
            f.write(json.dumps(project))

    def fake_file(self, name, value):
        with open(os.path.join(self.fake, name), "w") as f:
            f.write(value if isinstance(value, str) else json.dumps(value))

    def train(self, rows, head=TRAIN_HEAD, folder=None):
        """Writes a train evidence folder as qa-matrix writes it. `rows` is {id: (result, report text or None)}."""
        folder = folder or os.path.join(self.tmp, "train", "pr-12-" + head)
        os.makedirs(folder, exist_ok=True)
        lines = ["# QA matrix evidence", "", "PR 12 at head %s." % head]
        for row, (result, report) in rows.items():
            lines += ["", "## " + row, "", "- Command: `x`", "- Head: " + head, "- Exit: 1", "- Summary: s",
                      "- Result: " + result, "- Output: %s.log" % row]
            if report is not None:
                with open(os.path.join(folder, row + ".log"), "w") as f:
                    f.write(report)
        lines += ["", "## Row timing", "", "none", "", "## External waits", "", "Record manual waits separately.", "Unknown times remain unknown."]
        with open(os.path.join(folder, "evidence.md"), "w") as f:
            f.write("\n".join(lines) + "\n")
        self.train_folder = folder
        return folder

    def main(self, rows, **extra):
        """Describes the main run: {id: (result, report text or None)}."""
        described = {}
        for row, (result, report) in rows.items():
            described[row] = {"result": result, "files": {} if report is None else {row + ".log": report}}
        self.fake_file("MAIN.json", dict(extra, rows=described))

    def env(self, **extra):
        found = {"PATH": os.pathsep.join([self.bin, os.path.dirname(sys.executable), "/usr/bin", "/bin"]),
                 "FAKE_DIR": self.fake, "TMPDIR": self.tmpdir, "HOME": os.path.join(self.tmp, "home"),
                 "REAL_GIT": self.real_git, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        # The real qa-matrix measures free memory before a full matrix. The host's free memory is no part of these
        # cases, so the Director's settings folder holds a floor of 0.
        settings = os.path.join(self.tmp, "director-settings")
        os.makedirs(settings, exist_ok=True)
        with open(os.path.join(settings, "director.json"), "w") as f:
            json.dump({"memoryFloorGiB": 0}, f)
        found["DIRECTOR_SETTINGS_DIR"] = settings
        found.update(extra)
        return {key: value for key, value in found.items() if value is not None}

    def start(self, args, env=None):
        return subprocess.Popen([self.wrapper] + args, cwd=self.tmp, env=env or self.env(), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, errors="replace", preexec_fn=default_interrupt)

    def run_script(self, args=None, env=None, cap=True):
        """(exit code, stdout lines, stderr lines) of baseline-compare on `args` (the train evidence by default)."""
        process = self.start(["--evidence", self.train_folder] if args is None else list(args), env)
        out, err = process.communicate(timeout=LIMIT)
        lines = out.splitlines()
        if cap:
            self.assertLessEqual(len(lines), 40, lines)
            self.assertNotIn("SENTINEL", out + err)
        return process.returncode, lines, err.splitlines()

    def calls(self, tool=None):
        path = os.path.join(self.fake, "calls")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            found = [json.loads(line) for line in f]
        return [call for call in found if tool is None or call["tool"] == tool]

    def run_folder(self, head=TRAIN_HEAD):
        return os.path.join(self.tmpdir, "process", "baseline-compare", head)

    def first(self, tool):
        """The first recorded call of `tool`; the test fails, by assertion, when there is none."""
        found = self.calls(tool)
        self.assertTrue(found, "no %s call was made" % tool)
        return found[0]

    def detail(self):
        path = os.path.join(self.run_folder(), "detail.json")
        self.assertTrue(os.path.exists(path), "no detail.json in the run folder")
        with open(path) as f:
            return json.load(f)

    def one_row(self, train, main, bugs=(), result="FAIL", row="unit"):
        """Trains and mains one `unit` row failing with the test lists `train` and `main` (None: main passes)."""
        self.train({row: (result, unittest_log(*train))})
        self.main({row: ("PASS", None) if main is None else ("FAIL", unittest_log(*main))})
        self.fake_file("BUGS", list(bugs))

    def assert_exit(self, code, expected, out, err):
        self.assertEqual(expected, code, (out, err))


class ArgumentTests(KitCase):
    """Criterion 1's input and criterion 12's exit 1."""

    def test_each_bad_argument_exits_1_with_the_usage_line_and_calls_nothing(self):
        self.train({"unit": ("FAIL", unittest_log("m.C.t"))})
        folder = self.train_folder
        for args in ([], ["--evidence"], ["--evidence", folder, "--evidence", folder], ["--bogus"], [folder],
                     ["--evidence", folder, "extra"], ["--evidence", folder, "--json"], ["--evidence", ""],
                     ["--evidence", folder, "--json", "a", "--json", "b"]):
            with self.subTest(args=args):
                code, out, err = self.run_script(args)
                self.assertEqual((1, [], [USAGE]), (code, out, err))
                self.assertEqual([], self.calls())

    def test_an_evidence_folder_that_is_missing_or_holds_no_evidence_file_exits_1(self):
        os.makedirs(os.path.join(self.tmp, "empty"))
        for folder, text in ((os.path.join(self.tmp, "nowhere"), "is not a folder"),
                             (os.path.join(self.tmp, "empty"), "has no evidence.md")):
            with self.subTest(folder=folder):
                code, out, err = self.run_script(["--evidence", folder])
                self.assertEqual((1, []), (code, out))
                self.assertEqual(1, len(err))
                self.assertIn(text, err[0])
                self.assertEqual([], self.calls())

    def test_an_evidence_file_that_isnt_qa_matrix_evidence_exits_1(self):
        folder = os.path.join(self.tmp, "bad")
        os.makedirs(folder)
        for text in ("", "hello\n", "# QA matrix evidence\n\nno head line\n",
                     "# QA matrix evidence\n\nPR 12 at head abc.\n"):
            with self.subTest(text=text):
                with open(os.path.join(folder, "evidence.md"), "w") as f:
                    f.write(text)
                code, out, err = self.run_script(["--evidence", folder])
                self.assertEqual((1, []), (code, out))
                self.assertIn("evidence.md", err[0])
                self.assertEqual([], self.calls())


class ExemptTests(KitCase):
    """Criterion 1: rows recorded EXEMPT pass through with their marking unchanged."""

    def test_an_exempt_row_prints_its_recorded_result_unchanged_is_not_rerun_and_exits_0(self):
        self.train({"gate": (EXEMPT, None), "unit": ("PASS", None)})
        code, out, err = self.run_script()
        self.assertEqual((0, []), (code, err))
        self.assertEqual("gate: " + EXEMPT, out[0])
        self.assertEqual([], self.calls("qa-matrix") + self.calls("gh") + self.calls("git"))

    def test_an_exempt_row_beside_a_new_failure_keeps_its_line_and_the_exit_is_2(self):
        self.train({"gate": ("PASS; EXEMPT: waived (until x)", None), "unit": ("FAIL", unittest_log("m.C.t1"))})
        self.main({"unit": ("FAIL", unittest_log("m.C.t2"))})
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assertIn("gate: PASS; EXEMPT: waived (until x)", out)
        self.assertIn("unit: NEW: m.C.t1", out)
        self.assertEqual(["unit"], [call["args"][3] for call in self.calls("qa-matrix")])

    def test_an_exempt_failing_row_is_never_rerun_even_when_another_row_is(self):
        self.train({"gate": (EXEMPT, None), "unit": ("FAIL", unittest_log("m.C.t1"))})
        self.main({"unit": ("PASS", None)})
        self.run_script()
        self.assertEqual("unit", self.first("qa-matrix")["args"][3])


class RerunTests(KitCase):
    """Criterion 2: the failing rows only, on origin/<defaultBranch> fetched now, the same environment."""

    def test_only_the_failing_rows_with_a_report_are_rerun_at_the_fetched_main_sha(self):
        self.train({"unit": ("FAIL", unittest_log("m.C.t")), "junit": ("PASS", None), "trx": ("FAIL", trx(["A.t"])),
                    "nopar": ("FAIL", None)})
        self.main({"unit": ("FAIL", unittest_log("m.C.t")), "trx": ("FAIL", trx(["A.t"]))})
        self.fake_file("BUGS", [bug(5, "m.C.t"), bug(6, "A.t")])
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))  # nopar is UNSETTLED
        self.assertEqual([["--ref", self.main_sha, "--rows", "unit,trx"]],
                         [call["args"] for call in self.calls("qa-matrix")])
        self.assertEqual(self.kit, self.first("qa-matrix")["cwd"])

    def test_the_fetch_runs_before_rev_parse_and_the_recorded_sha_is_the_fetched_one(self):
        self.one_row(["m.C.t"], ["m.C.t"], [bug(5, "m.C.t")])
        code, out, err = self.run_script()
        self.assertEqual(0, code, (out, err))
        names = [call["args"][0] for call in self.calls("git")]
        self.assertIn("fetch", names)
        self.assertIn("rev-parse", names)
        self.assertLess(names.index("fetch"), names.index("rev-parse"))
        self.assertEqual(1, names.count("fetch"))
        self.assertEqual("baseline (fails on main %s): m.C.t — #5" % self.main_sha, out[0])
        self.assertEqual(self.main_sha, self.detail()["main_sha"])

    def test_a_main_that_moved_since_an_earlier_fetch_is_fetched_again(self):
        self.one_row(["m.C.t"], ["m.C.t"], [bug(5, "m.C.t")])
        self.assertEqual(0, self.run_script()[0])
        moved = self.advance()
        self.fresh_train(OTHER_HEAD, ["m.C.t"])
        code, out, err = self.run_script()
        self.assertEqual(0, code, (out, err))
        self.assertEqual("baseline (fails on main %s): m.C.t — #5" % moved, out[0])
        self.assertNotEqual(self.main_sha, moved)

    def fresh_train(self, head, tests):
        self.train({"unit": ("FAIL", unittest_log(*tests))}, head=head)

    def test_the_stub_gets_the_callers_environment_unchanged_and_the_pool_value_is_recorded(self):
        self.one_row(["m.C.t"], ["m.C.t"], [bug(5, "m.C.t")])
        code, out, err = self.run_script(env=self.env(POOL_VAR="pool-3", MARKER_VAR="kept"))
        self.assertEqual(0, code, (out, err))
        self.assertEqual(("pool-3", "kept"), (self.first("qa-matrix")["pool"], self.first("qa-matrix")["marker"]))
        self.assertIn("POOL_VAR=pool-3", out[-1])
        self.assertEqual({"variable": "POOL_VAR", "value": "pool-3"}, self.detail()["pool"])

    def test_a_train_with_no_failing_row_reruns_nothing_and_exits_0(self):
        self.train({"unit": ("PASS", None), "junit": ("PASS", None)})
        code, out, err = self.run_script()
        self.assertEqual((0, [], 1), (code, err, len(out)))
        self.assertIn("2 passed", out[0])
        self.assertEqual([], self.calls())

    def test_a_row_with_no_parser_or_no_report_is_not_rerun(self):
        self.train({"nopar": ("FAIL", None), "unit": ("FAIL", None)})
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assertEqual([], self.calls("qa-matrix"))


class ParserTests(unittest.TestCase):
    """Criterion 3: each parser returns the set of fully qualified failing test names, or refuses an unreadable report."""

    @classmethod
    def setUpClass(cls):
        cls.module = load_module()

    def parse(self, name, text):
        return self.module.PARSERS[name](text)

    def test_the_parsers_are_exactly_the_five_named(self):
        self.assertEqual({"trx", "junit", "unittest", "vitest-json", "playwright-json"}, set(self.module.PARSERS))

    def test_trx_returns_the_failed_results_names(self):
        self.assertEqual({"A.B.t1", "A.B.t2(x: 1)"}, self.parse("trx", trx(["A.B.t1", "A.B.t2(x: 1)"], ["A.B.t3"])))
        self.assertEqual(set(), self.parse("trx", trx([], ["A.B.t3"])))

    def test_trx_refuses_malformed_xml_a_wrong_root_and_a_doctype(self):
        for text in ("", "not xml", "<TestRun><Results></TestRun>", "<Other/>",
                     '<!DOCTYPE x [<!ENTITY a "b">]><TestRun><Results/></TestRun>'):
            with self.subTest(text=text), self.assertRaises(self.module.ReportError):
                self.parse("trx", text)

    def test_junit_returns_a_failure_or_error_cases_classname_and_name(self):
        self.assertEqual({"a.B.t1", "a.B.t2"}, self.parse("junit", junit(["a.B.t1"], ["a.B.t2"], ["a.B.t3"])))
        self.assertEqual({"t1"}, self.parse("junit", '<testsuite><testcase name="t1"><failure/></testcase></testsuite>'))

    def test_junit_refuses_malformed_xml_a_wrong_root_and_a_doctype(self):
        for text in ("", "{", "<testsuite>", "<html/>", '<!DOCTYPE x><testsuite/>'):
            with self.subTest(text=text), self.assertRaises(self.module.ReportError):
                self.parse("junit", text)

    def test_unittest_returns_the_fail_and_error_summary_lines_names_once_each(self):
        text = unittest_log("m.C.t1", "m.C.t2") + "ERROR: test_e (m.D.test_e)\nFAIL: t1 (m.C.t1) (value=1)\n"
        self.assertEqual({"m.C.t1", "m.C.t2", "m.D.test_e"}, self.parse("unittest", text))

    def test_unittest_completes_a_class_only_name_and_ignores_progress_lines(self):
        self.assertEqual({"m.C.test_x"}, self.parse("unittest", "FAIL: test_x (m.C)\n"))
        self.assertEqual(set(), self.parse("unittest", "test_a (m.C.test_a) ... FAIL\nRan 1 test\nOK\n"))

    def test_vitest_json_returns_the_failed_assertions_with_the_path_below_the_clone(self):
        text = vitest(["suite does x", "suite does y"], passed=["ok"])
        self.assertEqual({"web/a.test.ts > suite does x", "web/a.test.ts > suite does y"}, self.parse("vitest-json", text))
        self.assertEqual(self.parse("vitest-json", text), self.parse("vitest-json", vitest(
            ["suite does x", "suite does y"], prefix="/elsewhere/clone")))

    def test_vitest_json_refuses_text_that_isnt_a_vitest_report(self):
        for text in ("", "{", "[]", "{}", '{"testResults": 1}', '{"testResults": [{"name": "a"}]}'):
            with self.subTest(text=text), self.assertRaises(self.module.ReportError):
                self.parse("vitest-json", text)

    def test_playwright_json_returns_tests_whose_last_result_failed_with_their_titles(self):
        self.assertEqual({"a.spec.ts > s1", "a.spec.ts > s2"}, self.parse("playwright-json", playwright(
            ["s1", "s2"], flaky=["retried"])))

    def test_playwright_json_refuses_text_that_isnt_a_playwright_report(self):
        for text in ("", "{", "[]", "{}", '{"suites": 1}', '{"suites": [{"specs": 1}]}'):
            with self.subTest(text=text), self.assertRaises(self.module.ReportError):
                self.parse("playwright-json", text)


class ReportRunTests(KitCase):
    """Criterion 3 through a run: a row with no parser, an unreadable report or a BLOCKED main run is UNSETTLED."""

    def test_each_parser_reads_its_own_rows_report_through_a_run(self):
        reports = {"unit": ("m.C.t", unittest_log), "trx": ("A.t", lambda *n: trx(n)), "junit": ("a.B.t", lambda *n: junit(n)),
                   "vitest": ("s", lambda *n: vitest(n)), "play": ("s", lambda *n: playwright(n))}
        names = {"unit": "m.C.t", "trx": "A.t", "junit": "a.B.t", "vitest": "web/a.test.ts > s", "play": "a.spec.ts > s"}
        rows = {row: ("FAIL", make(name)) for row, (name, make) in reports.items()}
        self.train(rows)
        self.main(rows)
        self.fake_file("BUGS", [bug(i, name) for i, name in enumerate(names.values(), 1)])
        code, out, err = self.run_script()
        self.assertEqual((0, []), (code, err), out)
        for index, name in enumerate(names.values(), 1):
            self.assertIn("baseline (fails on main %s): %s — #%d" % (self.main_sha, name, index), out)

    def test_a_row_with_no_parser_is_unsettled_with_the_reason(self):
        self.train({"nopar": ("FAIL", None)})
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assertEqual("nopar: UNSETTLED: no parser", out[0])

    def test_a_row_the_project_doesnt_list_is_exit_3_naming_it_not_a_quiet_unsettled(self):
        self.train({"unlisted": ("FAIL", "text")})
        code, out, err = self.run_script()
        self.assertEqual((3, []), (code, out))
        self.assertIn("unlisted", err[0])

    def test_each_unreadable_train_report_is_unsettled_never_baseline(self):
        for row, text in (("unit", None), ("trx", "<TestRun>"), ("junit", "{"), ("vitest", "[]"), ("play", "{}")):
            with self.subTest(row=row):
                self.train({row: ("FAIL", text)})
                code, out, err = self.run_script()
                self.assertEqual(2, code, (out, err))
                self.assertTrue(out[0].startswith("%s: UNSETTLED: train report unreadable: " % row), out)
                self.assertFalse([line for line in out if line.startswith("baseline (")])

    def test_a_failing_row_whose_train_report_names_no_failing_test_is_unsettled_not_baseline(self):
        """Ruling R3: the empty set is a subset of anything."""
        self.train({"unit": ("FAIL", "Ran 3 tests\n\nFAILED (errors=1)\n")})
        self.main({"unit": ("FAIL", unittest_log("m.C.t"))})
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assertEqual("unit: UNSETTLED: train report names no failing test", out[0])
        self.assertEqual([], self.calls("qa-matrix"))

    def test_a_train_report_that_links_outside_the_evidence_folder_is_unreadable(self):
        outside = os.path.join(self.tmp, "outside.log")
        with open(outside, "w") as f:
            f.write(unittest_log("m.C.t"))
        self.train({"unit": ("FAIL", None)})
        os.symlink(outside, os.path.join(self.train_folder, "unit.log"))
        code, out, _ = self.run_script()
        self.assertEqual(2, code)
        self.assertTrue(out[0].startswith("unit: UNSETTLED: train report unreadable: "), out)

    def test_a_blocked_main_row_is_unsettled_with_the_reason(self):
        self.one_row(["m.C.t"], ["m.C.t"])
        self.main({"unit": ("BLOCKED: heavy-lock refused", None)}, exit=1)
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assertEqual("unit: UNSETTLED: main run BLOCKED: heavy-lock refused", out[0])

    def test_a_row_missing_from_the_main_evidence_or_pending_there_is_unsettled(self):
        self.one_row(["m.C.t"], ["m.C.t"])
        self.main({}, omit=["unit"])
        code, out, _ = self.run_script()
        self.assertEqual((2, "unit: UNSETTLED: main run has no row unit"), (code, out[0]))
        shutil.rmtree(self.run_folder())
        self.main({"unit": ("PENDING: codeql", None)})
        code, out, _ = self.run_script()
        self.assertEqual((2, "unit: UNSETTLED: main run PENDING: codeql"), (code, out[0]))

    def test_an_unreadable_or_empty_main_report_is_unsettled(self):
        for report, reason in ((None, "main report unreadable: "), ("Ran 1 test\nFAILED\n", "main report names no failing test")):
            with self.subTest(report=report):
                shutil.rmtree(self.run_folder(), ignore_errors=True)
                self.one_row(["m.C.t"], ["m.C.t"])
                self.main({"unit": ("FAIL", report)})
                code, out, err = self.run_script()
                self.assertEqual(2, code, (out, err))
                self.assertTrue(out[0].startswith("unit: UNSETTLED: " + reason), out)

    def test_a_train_row_that_is_blocked_or_pending_is_unsettled_and_not_rerun(self):
        self.train({"unit": ("BLOCKED: no clone", None), "junit": ("PENDING: codeql", None)})
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assertEqual(["unit: UNSETTLED: train row BLOCKED: no clone", "junit: UNSETTLED: train row PENDING: codeql"],
                         out[:2])
        self.assertEqual([], self.calls("qa-matrix"))

    def test_a_bad_failures_entry_in_the_project_exits_1_naming_the_row(self):
        for failures in ({"parser": "nope", "path": "a.log"}, {"parser": "trx", "path": "/abs.log"},
                         {"parser": "trx", "path": "../up.log"}, {"parser": "trx", "path": ""},
                         {"parser": "trx"}, "trx", {"parser": "trx", "path": "a\0b"}):
            with self.subTest(failures=failures):
                project = self.project()
                project["matrix"][0]["failures"] = failures
                self.write_project(project)
                self.train({"unit": ("FAIL", unittest_log("m.C.t"))})
                code, out, err = self.run_script()
                self.assertEqual((1, []), (code, out))
                self.assertIn("matrix row unit", err[0])
                self.assertEqual([], self.calls())


class VerdictTests(KitCase):
    """Criteria 4 and 6: BASELINE, NEW, TRAIN-ONLY and UNSETTLED, and the exit code of each."""

    def test_baseline_when_the_train_set_equals_mains(self):
        self.one_row(["m.C.t1", "m.C.t2"], ["m.C.t1", "m.C.t2"], [bug(9, "m.C.t1 and m.C.t2")])
        code, out, err = self.run_script()
        self.assertEqual((0, []), (code, err), out)
        self.assertEqual("baseline (fails on main %s): m.C.t1, m.C.t2 — #9" % self.main_sha, out[0])

    def test_baseline_when_the_train_set_is_a_strict_subset_of_mains(self):
        self.one_row(["m.C.t1"], ["m.C.t1", "m.C.t2", "m.C.t3"], [bug(9, "m.C.t1")])
        code, out, err = self.run_script()
        self.assertEqual((0, "baseline (fails on main %s): m.C.t1 — #9" % self.main_sha), (code, out[0]), err)

    def test_new_lists_only_the_tests_that_fail_only_on_the_train_and_exits_2(self):
        self.one_row(["m.C.t1", "m.C.t2", "m.C.t3"], ["m.C.t1"], [bug(9, "m.C.t1")])
        code, out, err = self.run_script()
        self.assertEqual((2, "unit: NEW: m.C.t2, m.C.t3"), (code, out[0]), err)
        self.assertFalse([line for line in out if line.startswith("baseline (")], out)

    def test_train_only_when_the_row_passes_on_main_and_exits_2(self):
        self.one_row(["m.C.t1"], None)
        code, out, err = self.run_script()
        self.assertEqual((2, "unit: TRAIN-ONLY (passes on main %s)" % self.main_sha), (code, out[0]), err)

    def test_unsettled_exits_2(self):
        self.train({"nopar": ("FAIL", None)})
        self.assertEqual(2, self.run_script()[0])

    def test_one_new_row_among_baseline_rows_makes_the_exit_2_and_each_row_keeps_its_verdict(self):
        self.train({"unit": ("FAIL", unittest_log("m.C.t")), "junit": ("FAIL", junit(["a.B.t"]))})
        self.main({"unit": ("FAIL", unittest_log("m.C.t")), "junit": ("FAIL", junit(["a.B.other"]))})
        self.fake_file("BUGS", [bug(4, "m.C.t")])
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assertEqual(["baseline (fails on main %s): m.C.t — #4" % self.main_sha, "junit: NEW: a.B.t"], out[:2])
        self.assertEqual({"unit": "BASELINE", "junit": "NEW"},
                         {row["id"]: row["verdict"] for row in self.detail()["rows"]})


class BugTests(KitCase):
    """Criterion 5: one aliased search per 20 tests for open Bugs naming the test, and the exact output lines."""

    def test_a_baseline_test_with_no_open_bug_prints_the_no_open_bug_line_and_exits_2(self):
        self.one_row(["m.C.t1"], ["m.C.t1"])
        code, out, err = self.run_script()
        self.assertEqual((2, "baseline (fails on main %s): m.C.t1 — no open Bug" % self.main_sha), (code, out[0]), err)

    def test_the_tests_of_a_row_are_grouped_by_their_bug_one_line_per_group_the_unbugged_last(self):
        tests = ["m.C.t1", "m.C.t2", "m.C.t3", "m.C.t4"]
        self.one_row(tests, tests, [bug(8, "m.C.t1 and m.C.t2"), bug(3, "m.C.t3")])
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assertEqual(["baseline (fails on main %s): m.C.t3 — #3" % self.main_sha,
                          "baseline (fails on main %s): m.C.t1, m.C.t2 — #8" % self.main_sha,
                          "baseline (fails on main %s): m.C.t4 — no open Bug" % self.main_sha], out[:3])

    def test_the_lowest_numbered_open_bug_naming_the_test_is_used_and_a_decoy_is_ignored(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(30, "m.C.t1"), bug(12, "m.C.t1")])
        self.fake_file("DECOYS", [bug(2, "an unrelated failure")])
        code, out, err = self.run_script()
        self.assertEqual((0, "baseline (fails on main %s): m.C.t1 — #12" % self.main_sha), (code, out[0]), err)

    def test_the_name_in_an_issue_body_counts(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [{"number": 7, "title": "Flaky", "body": "fails: m.C.t1\n"}])
        code, out, _ = self.run_script()
        self.assertEqual((0, "baseline (fails on main %s): m.C.t1 — #7" % self.main_sha), (code, out[0] if out else None))

    def test_the_search_names_the_repository_the_bug_label_open_issues_and_the_test(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(9, "m.C.t1")])
        self.run_script()
        query = self.first("gh")["args"][3]
        self.assertIn('search(type: ISSUE, query: "repo:%s is:issue is:open label:\\"bug\\" \\"m.C.t1\\"", first: 10)' % SLUG,
                      query)
        self.assertIn("rateLimit", query)

    def test_a_name_over_200_characters_is_searched_by_its_last_200_and_still_checked_whole(self):
        name = "m.C.t" + "x" * 300
        tail_only = {"number": 3, "title": "Another", "body": "t" + "x" * 250}
        self.one_row([name], [name], [tail_only, bug_naming([name], number=7)])
        code, out, err = self.run_script()
        self.assertEqual(0, code, (out, err))
        self.assertEqual("baseline (fails on main %s): %s — #7" % (self.main_sha, name), out[0])
        query = self.first("gh")["args"][3]
        phrase = re.search(r'label:\\"bug\\" \\"(.*?)\\""', query).group(1)
        self.assertEqual(name[-200:], phrase)

    def test_a_name_of_200_characters_or_less_is_searched_whole(self):
        name = "m.C.t" + "x" * 195
        self.one_row([name], [name], [bug_naming([name])])
        self.assertEqual(0, self.run_script()[0])
        self.assertIn('\\"%s\\"' % name, self.first("gh")["args"][3])

    def test_a_test_name_holding_a_quote_or_backslash_is_sent_as_a_valid_search_string(self):
        name = 'web/a.test.ts > says "hi" \\ there'
        self.train({"vitest": ("FAIL", vitest(['says "hi" \\ there']))})
        self.main({"vitest": ("FAIL", vitest(['says "hi" \\ there']))})
        self.fake_file("BUGS", [bug(5, name)])
        code, out, err = self.run_script()
        self.assertEqual(0, code, (out, err))
        self.assertEqual("baseline (fails on main %s): %s — #5" % (self.main_sha, name.replace("\\", "\\\\")), out[0])

    def test_one_query_per_twenty_distinct_tests(self):
        for count, queries in ((1, 1), (20, 1), (21, 2), (40, 2), (41, 3)):
            with self.subTest(count=count):
                shutil.rmtree(self.fake, ignore_errors=True)
                self.setUp()
                tests = ["m.C.t%03d" % number for number in range(count)]
                self.one_row(tests, tests, [bug_naming(tests)])
                code, out, err = self.run_script()
                self.assertEqual((0, queries), (code, len(self.calls("gh"))), (out, err))
                aliases = [len(re.findall(r"\w+: search\(", call["args"][3])) for call in self.calls("gh")]
                self.assertEqual(count, sum(aliases))
                self.assertTrue(all(number <= 20 for number in aliases), aliases)

    def test_a_test_failing_in_two_rows_is_searched_once(self):
        self.train({"unit": ("FAIL", unittest_log("m.C.t1")), "junit": ("FAIL", junit(["m.C.t1"]))})
        self.main({"unit": ("FAIL", unittest_log("m.C.t1")), "junit": ("FAIL", junit(["m.C.t1"]))})
        self.run_script()
        self.assertEqual(1, len(self.calls("gh")))
        self.assertEqual(1, len(re.findall(r"\w+: search\(", self.first("gh")["args"][3])))

    def test_no_baseline_row_means_no_gh_call(self):
        self.one_row(["m.C.t1"], None)
        code, out, _ = self.run_script()
        self.assertEqual((2, "unit: TRAIN-ONLY (passes on main %s)" % self.main_sha), (code, out[0] if out else None))
        self.assertEqual([], self.calls("gh"))


class ExitCodeTests(KitCase):
    """Criterion 12: exit 3 for a gh, git or command call that failed or returned the wrong shape."""

    def baseline_case(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(9, "m.C.t1")])

    def test_each_failing_git_step_exits_3_naming_it(self):
        for step in ("fetch", "rev-parse"):
            with self.subTest(step=step):
                self.baseline_case()
                self.fake_file("GIT_FAIL", step)
                code, out, err = self.run_script()
                self.assertEqual((3, []), (code, out))
                self.assertIn("git %s" % step, err[0])
                self.assertEqual([], self.calls("qa-matrix"))

    def test_a_rev_parse_that_isnt_forty_hex_digits_exits_3(self):
        self.baseline_case()
        for text in ("", "abc\n", "g" * 40 + "\n", "a" * 41 + "\n", "A" * 40 + "\n"):
            with self.subTest(text=text):
                self.fake_file("GIT_REVPARSE", text)
                code, out, err = self.run_script()
                self.assertEqual((3, []), (code, out))
                self.assertIn("rev-parse", err[0])
                self.assertEqual([], self.calls("qa-matrix"))

    def test_a_qa_matrix_that_exits_other_than_0_or_1_exits_3(self):
        self.baseline_case()
        for code_in in (2, 3, 130):
            with self.subTest(code=code_in):
                self.main({"unit": ("FAIL", unittest_log("m.C.t1"))}, exit=code_in)
                code, out, err = self.run_script()
                self.assertEqual((3, []), (code, out))
                self.assertIn("qa-matrix exited %d" % code_in, err[0])

    def test_a_qa_matrix_whose_last_line_isnt_an_evidence_file_exits_3(self):
        self.baseline_case()
        for last in ("done", "", "/nowhere/evidence.md", os.path.join(self.tmp, "train")):
            with self.subTest(last=last):
                self.main({"unit": ("FAIL", unittest_log("m.C.t1"))}, last=last)
                code, out, err = self.run_script()
                self.assertEqual((3, []), (code, out))
                self.assertIn("evidence", err[0])

    def test_a_missing_qa_matrix_exits_3(self):
        self.baseline_case()
        os.remove(os.path.join(self.scripts, "qa-matrix.sh"))
        code, out, err = self.run_script()
        self.assertEqual((3, []), (code, out))
        self.assertIn("qa-matrix", err[0])

    def test_a_gh_call_that_fails_other_than_by_rate_limit_exits_3(self):
        self.baseline_case()
        self.fake_file("GH_PLAN", [{"fail": "HTTP 502: bad gateway"}])
        code, out, err = self.run_script()
        self.assertEqual((3, []), (code, out))
        self.assertIn("HTTP 502", err[0])

    def test_gh_output_of_the_wrong_shape_exits_3(self):
        self.baseline_case()
        for raw in ("not json", "[]", '{"data": null}', '{"data": {"rateLimit": {"remaining": 5}}}',
                    '{"data": {"rateLimit": {"remaining": 5}, "t0": {"nodes": 1}}}',
                    '{"data": {"t0": {"nodes": []}}}'):
            with self.subTest(raw=raw):
                self.fake_file("GH_PLAN", [{"raw": raw}])
                shutil.rmtree(self.run_folder(), ignore_errors=True)
                code, out, err = self.run_script()
                self.assertEqual((3, []), (code, out), err)
                self.assertTrue(err and "gh" in err[0], err)


class RateLimitTests(KitCase):
    """Criterion 10: a rate-limit signal ends the run with exit 75 after writing state, so a rerun resumes."""

    def many(self, count=21):
        self.tests = ["m.C.t%03d" % number for number in range(count)]
        self.one_row(self.tests, self.tests, [bug_naming(self.tests)])

    def state(self):
        self.assertTrue(os.path.exists(os.path.join(self.run_folder(), "state.json")), "no state.json")
        with open(os.path.join(self.run_folder(), "state.json")) as f:
            return json.load(f)

    def test_gh_rate_limit_text_on_stderr_exits_75_and_writes_state(self):
        for text in ("API rate limit exceeded for user ID 1.", "You have exceeded a secondary rate limit."):
            with self.subTest(text=text):
                shutil.rmtree(self.run_folder(), ignore_errors=True)
                self.many()
                self.fake_file("GH_PLAN", [{"fail": "gh: " + text}])
                code, out, err = self.run_script()
                self.assertEqual((75, []), (code, out))
                self.assertIn("rate limit", err[0])
                self.assertEqual(self.main_sha, self.state()["main_sha"])

    def test_a_remaining_of_zero_exits_75_after_saving_that_calls_answers(self):
        self.many()
        self.fake_file("GH_PLAN", [{"remaining": 0}])
        code, out, _ = self.run_script()
        self.assertEqual((75, []), (code, out))
        self.assertEqual(20, len(self.state()["bugs"]))
        self.assertEqual(1, len(self.calls("gh")))

    def test_a_rerun_resumes_without_a_second_fetch_or_matrix_run_and_asks_only_what_is_left(self):
        self.many()
        self.fake_file("GH_PLAN", [{"remaining": 0}])
        self.assertEqual(75, self.run_script()[0])
        moved = self.advance()
        code, out, err = self.run_script()
        self.assertEqual(0, code, (out, err))
        self.assertEqual(2, len(self.calls("gh")))
        self.assertEqual(1, len(self.calls("qa-matrix")))
        self.assertEqual(1, [call["args"][0] for call in self.calls("git")].count("fetch"))
        self.assertTrue(out[0].startswith("baseline-compare: resumed from "), out)
        self.assertIn("main %s" % self.main_sha, out[0])
        self.assertEqual({test: 5 for test in self.tests}, self.detail()["rows"][0]["bugs"])
        self.assertEqual(self.main_sha, self.detail()["main_sha"])
        self.assertNotEqual(moved, self.main_sha)

    def test_two_finished_runs_on_one_evidence_with_main_moved_between_fetch_twice_and_use_the_new_sha(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        code, out, err = self.run_script()
        self.assertEqual((0, "baseline (fails on main %s): m.C.t1 — #5" % self.main_sha), (code, out[0]), err)
        moved = self.advance()
        code, out, err = self.run_script()
        self.assertEqual(0, code, (out, err))
        self.assertEqual("baseline (fails on main %s): m.C.t1 — #5" % moved, out[0])
        self.assertEqual(2, [call["args"][0] for call in self.calls("git")].count("fetch"))
        self.assertEqual(2, len(self.calls("qa-matrix")))
        self.assertEqual(moved, self.detail()["main_sha"])

    def test_a_run_after_a_failed_run_that_wasnt_rate_limited_fetches_main_again(self):
        self.many(3)
        self.fake_file("GH_PLAN", [{"fail": "gh: HTTP 502"}])
        self.assertEqual(3, self.run_script()[0])
        moved = self.advance()
        code, out, err = self.run_script()
        self.assertEqual(0, code, (out, err))
        self.assertEqual(2, len(self.calls("qa-matrix")))
        self.assertEqual(moved, self.detail()["main_sha"])
        self.assertFalse(out[0].startswith("baseline-compare: resumed"), out)

    def test_a_state_file_with_no_resumable_mark_is_not_resumed(self):
        self.many(3)
        self.fake_file("GH_PLAN", [{"fail": "API rate limit exceeded"}])
        self.assertEqual(75, self.run_script()[0])
        state = self.state()
        del state["resumable"]
        with open(os.path.join(self.run_folder(), "state.json"), "w") as f:
            json.dump(state, f)
        code, out, err = self.run_script()
        self.assertEqual((0, 2), (code, len(self.calls("qa-matrix"))), (out, err))

    def test_a_rerun_after_a_rate_limit_that_finishes_is_not_resumed_by_the_run_after_it(self):
        self.many(3)
        self.fake_file("GH_PLAN", [{"fail": "API rate limit exceeded"}])
        self.assertEqual(75, self.run_script()[0])
        self.assertTrue(self.run_script()[1][0].startswith("baseline-compare: resumed"))
        moved = self.advance()
        code, out, err = self.run_script()
        self.assertEqual(0, code, (out, err))
        self.assertEqual(moved, self.detail()["main_sha"])
        self.assertEqual(2, len(self.calls("qa-matrix")))

    def test_a_first_call_that_is_rate_limited_still_saves_the_main_run_for_the_rerun(self):
        self.many(3)
        self.fake_file("GH_PLAN", [{"fail": "API rate limit exceeded"}])
        self.assertEqual(75, self.run_script()[0])
        code, out, err = self.run_script()
        self.assertEqual((0, 1), (code, len(self.calls("qa-matrix"))), (out, err))


class OptInTests(KitCase):
    """Criterion 9: a project.json without this task's keys prints one line naming the key, says it is off, exits 0."""

    def test_each_missing_key_prints_one_line_naming_it_and_exits_0_with_nothing_called(self):
        full = self.project()
        cases = [("baselineCompare", {"baselineCompare": None}),
                 ("baselineCompare.qaMatrix", {"baselineCompare": {"bugLabel": "bug"}}),
                 ("baselineCompare.bugLabel", {"baselineCompare": {"qaMatrix": ".process/scripts/qa-matrix.sh"}}),
                 ("repository.slug", {"repository": {"defaultBranch": "main"}}),
                 ("repository.defaultBranch", {"repository": {"slug": SLUG}})]
        self.train({"unit": ("FAIL", unittest_log("m.C.t"))})
        for key, change in cases:
            with self.subTest(key=key):
                project = dict(full)
                project.update(change)
                self.write_project({k: v for k, v in project.items() if v is not None})
                code, out, err = self.run_script()
                self.assertEqual((0, [], ["baseline-compare: %s is missing from project.json; the capability is off" % key]),
                                 (code, err, out))
                self.assertEqual([], self.calls())

    def test_a_minimal_project_json_is_off_too(self):
        self.train({"unit": ("FAIL", unittest_log("m.C.t"))})
        for project in ({}, {"name": "x"}, {"repository": {"slug": SLUG}}):
            with self.subTest(project=project):
                self.write_project(project)
                code, out, err = self.run_script()
                self.assertEqual((0, []), (code, err))
                self.assertEqual(1, len(out))
                self.assertIn("the capability is off", out[0])

    def test_a_present_section_that_is_wrong_exits_1(self):
        self.train({"unit": ("FAIL", unittest_log("m.C.t"))})
        for change in ({"baselineCompare": []}, {"baselineCompare": {"qaMatrix": 5, "bugLabel": "bug"}},
                       {"baselineCompare": {"qaMatrix": "", "bugLabel": "bug"}},
                       {"baselineCompare": {"qaMatrix": "/abs/qa", "bugLabel": "bug"}},
                       {"baselineCompare": {"qaMatrix": "../qa", "bugLabel": "bug"}},
                       {"baselineCompare": {"qaMatrix": "q", "bugLabel": 5}},
                       {"baselineCompare": {"qaMatrix": "q", "bugLabel": "nonexistent"}},
                       {"baselineCompare": {"qaMatrix": "q", "bugLabel": "bug", "extra": 1}},
                       {"repository": {"slug": 5, "defaultBranch": "main"}},
                       {"repository": {"slug": SLUG, "defaultBranch": "--upload-pack=x"}},
                       {"labels": {}}, {"sqlPools": {"variable": ""}}):
            with self.subTest(change=change):
                self.write_project(self.project(**change))
                code, out, err = self.run_script()
                self.assertEqual((1, []), (code, out), err)
                self.assertEqual(1, len(err))
                self.assertEqual([], self.calls())

    def test_a_project_json_that_isnt_json_exits_1(self):
        self.train({"unit": ("FAIL", unittest_log("m.C.t"))})
        with open(os.path.join(self.kit, ".process", "project.json"), "w") as f:
            f.write("{")
        code, out, err = self.run_script()
        self.assertEqual((1, []), (code, out))
        self.assertIn("project.json", err[0])


class ProjectValueTests(KitCase):
    """Criterion 8: the project's values come only from project.json."""

    def test_the_repository_default_branch_bug_label_and_matrix_command_are_the_projects(self):
        self.advance("trunk")
        trunk = git(self.work, "rev-parse", "HEAD")
        project = self.project(repository={"slug": "other-org/other-repo", "defaultBranch": "trunk"},
                               baselineCompare={"qaMatrix": ".process/scripts/other-qa", "bugLabel": "defect"})
        self.write_project(project)
        os.rename(os.path.join(self.scripts, "qa-matrix.sh"), os.path.join(self.scripts, "other-qa"))
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(9, "m.C.t1")])
        code, out, err = self.run_script()
        self.assertEqual(0, code, (out, err))
        query = self.first("gh")["args"][3]
        self.assertIn('repo:other-org/other-repo is:issue is:open label:\\"defect\\"', query)
        self.assertIn("origin/trunk", " ".join(" ".join(call["args"]) for call in self.calls("git")))
        self.assertEqual("baseline (fails on main %s): m.C.t1 — #9" % trunk, out[0])

    def test_the_script_names_no_tracker_status_or_field_value_and_looks_up_no_id(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(9, "m.C.t1")])
        self.run_script()
        self.assertEqual({("api", "graphql")}, {tuple(call["args"][:2]) for call in self.calls("gh")})
        with open(SCRIPT, encoding="utf-8") as f:
            source = f.read()
        for text in ("itemId", "fieldId", "optionId", "singleSelectOptionId", "ProjectV2", "tracker"):
            with self.subTest(text=text):
                self.assertNotIn(text, source.split('"""', 2)[2], text)

    def test_the_schema_lists_each_new_key_as_optional_with_a_description(self):
        with open(os.path.join(REPOSITORY, ".process", "project.schema.json"), encoding="utf-8") as f:
            schema = json.load(f)
        section = schema["properties"].get("baselineCompare", {})
        self.assertNotIn("baselineCompare", schema["required"])
        self.assertEqual((False, {"qaMatrix", "bugLabel"}),
                         (section.get("additionalProperties"), set(section.get("properties", {}))))
        self.assertTrue(section.get("description"))
        for key, value in section.get("properties", {}).items():
            with self.subTest(key=key):
                self.assertTrue(value["description"])
                self.assertEqual("string", value["type"])
        check = schema["definitions"]["check"]
        failures = check["properties"].get("failures", {})
        self.assertNotIn("failures", check["required"])
        self.assertTrue(failures.get("description"))
        self.assertEqual({"parser", "path"}, set(failures.get("properties", {})))
        self.assertEqual(["trx", "junit", "unittest", "vitest-json", "playwright-json"],
                         failures.get("properties", {}).get("parser", {}).get("enum"))
        self.assertEqual(["parser", "path"], failures.get("required"))
        self.assertEqual(False, failures.get("additionalProperties"))

    def test_this_projects_own_values_are_in_project_json(self):
        with open(os.path.join(REPOSITORY, ".process", "project.json"), encoding="utf-8") as f:
            project = json.load(f)
        self.assertEqual({"qaMatrix": ".process/scripts/qa-matrix.sh", "bugLabel": "bug"},
                         project.get("baselineCompare"))
        self.assertIn("bug", project["labels"]["type"])
        rows = {row["id"]: row for row in project["matrix"]}
        self.assertEqual({"parser": "unittest", "path": "setup-state-harness-tests.log"},
                         rows["setup-state-harness-tests"].get("failures"))
        self.assertEqual(["setup-state-harness-tests"], [row for row, entry in rows.items() if "failures" in entry])


class GhCallPathTests(KitCase):
    """Criterion 10: every gh call goes through set_status.py's gh; no `gh project` read."""

    def test_every_gh_call_goes_through_set_statuss_gh_and_is_a_graphql_api_call(self):
        module = load_module(self.script)
        seen = []

        def fake(*args, **kwargs):
            seen.append(args)
            return {"data": {"rateLimit": {"remaining": 9, "resetAt": "x"},
                             "t0": {"nodes": [bug(5, "m.C.t1")]}}}

        fake_set_status = types.SimpleNamespace(gh=fake, Failure=Exception)
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, self.env(), clear=True), \
                unittest.mock.patch.object(module, "set_status_module", return_value=fake_set_status), \
                contextlib.redirect_stdout(out):
            code = module.main(["--evidence", self.train_folder], os.environ)
        self.assertEqual((0, []), (code, [call for call in self.calls("gh")]), out.getvalue())
        self.assertEqual(1, len(seen))
        self.assertEqual(("api", "graphql", "-f"), seen[0][:3])

    def test_the_source_never_runs_gh_itself_or_reads_a_project_listing(self):
        with open(SCRIPT, encoding="utf-8") as f:
            source = f.read()
        body = source.split('"""', 2)[2]
        for text in ('"gh"', "'gh'", "item-list", "field-list", "project view", "item-edit"):
            with self.subTest(text=text):
                self.assertNotIn(text, body)
        self.assertIn("set_status", body)

    def test_no_run_calls_gh_project(self):
        self.one_row(["m.C.t1", "m.C.t2"], ["m.C.t1", "m.C.t2"], [bug(5, "m.C.t1")])
        self.run_script()
        self.assertEqual(1, len(self.calls("gh")))
        self.assertEqual([], [call for call in self.calls("gh") if call["args"][:1] == ["project"]])


class OutputTests(KitCase):
    """Criterion 11: at most 40 lines, one per item and a summary; detail to --json; files under the run folder."""

    def many_rows(self, count):
        project = self.project()
        project["matrix"] = [{"id": "r%03d" % n, "command": ["x"]} for n in range(count)]
        self.write_project(project)
        self.train({"r%03d" % n: ("FAIL", None) for n in range(count)})

    def test_the_summary_line_counts_each_verdict_and_prints_the_run_folder_and_the_main_evidence_folder(self):
        self.train({"unit": ("FAIL", unittest_log("m.C.t1")), "junit": ("PASS", None),
                    "trx": ("FAIL", trx(["A.t"])), "nopar": ("FAIL", None)})
        self.main({"unit": ("FAIL", unittest_log("m.C.t1")), "trx": ("PASS", None)})
        self.fake_file("BUGS", [bug(5, "m.C.t1")])
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        summary = out[-1]
        self.assertTrue(summary.startswith("baseline-compare: 3 failing rows: 1 baseline, 0 new, 1 train-only, "
                                           "1 unsettled, 0 exempt; 1 passed; "), summary)
        self.assertIn("run folder " + self.run_folder(), summary)
        main_folders = os.listdir(os.path.join(self.fake, "main-evidence"))
        self.assertEqual(1, len(main_folders))
        self.assertIn("main evidence " + os.path.join(self.fake, "main-evidence", main_folders[0]), summary)
        self.assertIn("detail " + os.path.join(self.run_folder(), "detail.json"), summary)
        self.assertEqual(4, len(out))

    def test_a_json_file_holds_every_row_and_is_named_in_the_summary(self):
        self.one_row(["m.C.t1", "m.C.t2"], ["m.C.t1"], [bug(5, "m.C.t1")])
        target = os.path.join(self.tmp, "out.json")
        code, out, err = self.run_script(["--evidence", self.train_folder, "--json", target])
        self.assertEqual(2, code, (out, err))
        self.assertIn("detail " + target, out[-1])
        with open(target) as f:
            detail = json.load(f)
        row = detail["rows"][0]
        self.assertEqual(("unit", "NEW", ["m.C.t2"]), (row["id"], row["verdict"], row["tests"]))
        self.assertEqual(TRAIN_HEAD, detail["train_head"])
        self.assertEqual(self.main_sha, detail["main_sha"])

    def test_the_json_names_each_tests_bug_and_the_row_id_of_a_baseline_row(self):
        self.one_row(["m.C.t1", "m.C.t2"], ["m.C.t1", "m.C.t2"], [bug(5, "m.C.t1")])
        self.run_script()
        row = self.detail()["rows"][0]
        self.assertEqual(("unit", "BASELINE", {"m.C.t1": 5, "m.C.t2": None}), (row["id"], row["verdict"], row["bugs"]))

    def test_up_to_39_item_lines_print_in_full(self):
        for count in (1, 39):
            with self.subTest(count=count):
                self.many_rows(count)
                shutil.rmtree(self.run_folder(), ignore_errors=True)
                code, out, err = self.run_script()
                self.assertEqual((2, count + 1), (code, len(out)), err)
                self.assertTrue(all(line.endswith("UNSETTLED: no parser") for line in out[:-1]))

    def test_past_39_item_lines_the_rest_are_counted_in_a_line_naming_the_json_file(self):
        for count in (40, 60):
            with self.subTest(count=count):
                self.many_rows(count)
                shutil.rmtree(self.run_folder(), ignore_errors=True)
                code, out, err = self.run_script()
                self.assertEqual((2, 40), (code, len(out)), err)
                self.assertEqual("baseline-compare: %d more lines, see %s" % (count - 38, os.path.join(
                    self.run_folder(), "detail.json")), out[-2])
                self.assertEqual(count, len(self.detail()["rows"]))

    def assert_one_line_each(self, out, lines):
        """`out` is exactly `lines` printed lines, none holding a control character."""
        self.assertEqual(lines, len(out), out)
        for line in out:
            self.assertEqual([], [char for char in line if ord(char) < 32 or 127 <= ord(char) < 160], line)

    def test_a_test_name_of_80_lines_prints_on_one_line_with_its_control_characters_escaped(self):
        name = "Suite.t" + "&#10;more" * 80
        for rerun, verdict in (("same", "baseline"), ("other", "NEW")):
            with self.subTest(verdict=verdict):
                shutil.rmtree(self.run_folder(), ignore_errors=True)
                self.train({"trx": ("FAIL", trx_raw([name]))})
                self.main({"trx": ("FAIL", trx_raw([name] if rerun == "same" else ["Other.t"]))})
                code, out, err = self.run_script()
                self.assertEqual(2, code, (out, err))
                self.assert_one_line_each(out, 2)
                self.assertIn("Suite.t\\nmore\\nmore", out[0])
                self.assertEqual(80, self.detail()["rows"][0]["tests"][0].count("\n"))

    def test_a_carriage_return_tab_and_other_control_characters_in_a_name_are_escaped(self):
        name = "S.a\rb\tc\x1bd\x85e f\x7fg"
        self.train({"vitest": ("FAIL", vitest([name]))})
        self.main({"vitest": ("FAIL", vitest(["Other.t"]))})
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assert_one_line_each(out, 2)
        self.assertIn("web/a.test.ts > S.a\\rb\\tc\\x1bd\\x85e\\u2028f\\x7fg", out[0])

    def test_a_backslash_in_a_name_prints_doubled_so_it_differs_from_an_escaped_newline(self):
        self.train({"vitest": ("FAIL", vitest(["S.a\\nb", "S.c\nd"]))})
        self.main({"vitest": ("FAIL", vitest(["Other.t"]))})
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assert_one_line_each(out, 2)
        self.assertIn("S.a\\\\nb", out[0])
        self.assertIn("S.c\\nd", out[0])

    def test_a_recorded_result_and_a_reason_with_a_tab_print_escaped(self):
        self.train({"unit": ("BLOCKED: a\tb", None), "gate": ("FAIL; EXEMPT: x\ty", None)})
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assert_one_line_each(out, 3)
        self.assertEqual(["unit: UNSETTLED: train row BLOCKED: a\\tb", "gate: FAIL; EXEMPT: x\\ty"], out[:2])

    def test_a_multi_line_pool_value_prints_on_one_summary_line_escaped_and_whole_in_the_json(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        code, out, err = self.run_script(env=self.env(POOL_VAR="a\nb\nc"))
        self.assertEqual(0, code, (out, err))
        self.assert_one_line_each(out, 2)
        self.assertIn("POOL_VAR=a\\nb\\nc;", out[-1])
        self.assertEqual("a\nb\nc", self.detail()["pool"]["value"])

    def test_a_row_of_3000_failing_tests_lists_10_names_then_how_many_more_and_the_json_holds_all(self):
        tests = ["m.C.t%04d" % number for number in range(3000)]
        self.one_row(tests, ["m.C.other"])
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assert_one_line_each(out, 2)
        self.assertEqual("unit: NEW: %s and 2990 more (--json)" % ", ".join(tests[:10]), out[0])
        self.assertEqual(tests, self.detail()["rows"][0]["tests"])

    def test_a_baseline_line_lists_at_most_10_names_per_bug_and_the_unbugged_ones_likewise(self):
        tests = ["m.C.t%02d" % number for number in range(25)]
        self.one_row(tests, tests, [bug_naming(tests[:12])])
        code, out, err = self.run_script()
        self.assertEqual(2, code, (out, err))
        self.assert_one_line_each(out, 3)
        self.assertEqual("baseline (fails on main %s): %s and 2 more (--json) — #5" % (
            self.main_sha, ", ".join(tests[:10])), out[0])
        self.assertEqual("baseline (fails on main %s): %s and 3 more (--json) — no open Bug" % (
            self.main_sha, ", ".join(tests[12:22])), out[1])

    def test_exactly_10_names_print_in_full_with_no_more_line(self):
        tests = ["m.C.t%02d" % number for number in range(10)]
        self.one_row(tests, ["m.C.other"])
        self.assertEqual("unit: NEW: " + ", ".join(tests), self.run_script()[1][0])

    def test_no_log_diff_or_command_output_reaches_stdout_and_logs_go_to_the_run_folder(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        _, out, err = self.run_script()
        text = "\n".join(out + err)
        for forbidden in ("Traceback", "AssertionError", "SENTINEL", "FAILED (failures", "## QA matrix", "----------"):
            self.assertNotIn(forbidden, text)
        self.assertTrue(os.path.isdir(self.run_folder()), "no run folder")
        files = os.listdir(self.run_folder())
        self.assertIn("state.json", files)
        self.assertIn("main-qa-matrix.out", files)
        with open(os.path.join(self.run_folder(), "main-qa-matrix.out")) as f:
            self.assertIn("SENTINEL-MAIN-OUTPUT", f.read())

    def test_the_run_folder_is_private_and_under_tmpdir(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        self.run_script()
        self.assertTrue(os.path.isdir(self.run_folder()), "no run folder")
        self.assertEqual(0o700, os.stat(self.run_folder()).st_mode & 0o777)

    def test_an_unset_tmpdir_exits_1(self):
        self.one_row(["m.C.t1"], ["m.C.t1"])
        code, out, err = self.run_script(env=self.env(TMPDIR=None))
        self.assertEqual((1, []), (code, out))
        self.assertIn("TMPDIR", err[0])


class EvidenceShapeTests(KitCase):
    """Criteria 1 and 6: an evidence.md the script can't read whole is exit 3 naming what is wrong, never a row quietly
    dropped (a dropped FAIL row would read as no failure)."""

    def evidence(self, body, folder=None):
        """Writes the train's evidence.md with the head line and `body` (lines); returns its folder."""
        folder = folder or self.train_folder
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "evidence.md"), "w") as f:
            f.write("\n".join(["# QA matrix evidence", "", "PR 12 at head %s." % TRAIN_HEAD, ""] + body + [""]))
        with open(os.path.join(folder, "unit.log"), "w") as f:
            f.write(unittest_log("m.C.t1"))
        return folder

    def assert_exit_3(self, body, fragment):
        self.evidence(body)
        code, out, err = self.run_script()
        self.assertEqual((3, []), (code, out), err)
        self.assertEqual(1, len(err), err)
        self.assertIn("evidence.md", err[0])
        self.assertIn(fragment, err[0])
        self.assertNotIn("Traceback", err[0])
        self.assertEqual([], self.calls())

    def test_a_result_line_that_isnt_dash_result_space_text_is_exit_3_naming_the_row(self):
        self.assert_exit_3(["## unit", "", "- Result:\tFAIL", "- Output: unit.log"], "unit")

    def test_a_result_line_before_any_row_section_is_exit_3(self):
        self.assert_exit_3(["- Result: FAIL", "", "## unit", "", "- Result: PASS"], "- Result: FAIL")

    def test_a_heading_that_isnt_a_matrix_row_id_exactly_is_exit_3_naming_it(self):
        for heading in ("UT", "ut ", "ünit", "ｕｎｉｔ", "unit ", "-unit", "a_b", "Unit"):
            with self.subTest(heading=heading):
                shutil.rmtree(self.train_folder, ignore_errors=True)
                self.assert_exit_3(["## " + heading, "", "- Result: FAIL", "- Output: unit.log"], "`%s`" % heading)

    def test_a_row_id_the_project_doesnt_list_is_exit_3_naming_it(self):
        self.assert_exit_3(["## zzz", "", "- Result: FAIL"], "zzz")

    def test_a_row_listed_twice_is_exit_3_so_a_later_pass_cant_hide_an_earlier_fail(self):
        self.assert_exit_3(["## unit", "", "- Result: FAIL", "", "## unit", "", "- Result: PASS"], "unit is listed twice")

    def test_a_row_with_two_result_lines_or_none_is_exit_3_naming_it(self):
        self.assert_exit_3(["## unit", "", "- Result: FAIL", "- Result: PASS"], "unit")
        shutil.rmtree(self.train_folder, ignore_errors=True)
        self.assert_exit_3(["## unit", "", "- Output: unit.log"], "unit")

    def test_a_missing_qa_matrix_py_is_exit_1_naming_it_not_a_traceback(self):
        self.evidence(["## unit", "", "- Result: PASS"])
        os.remove(os.path.join(self.scripts, "qa-matrix.py"))
        code, out, err = self.run_script()
        self.assertEqual((1, []), (code, out), err)
        self.assertEqual(1, len(err), err)
        self.assertIn("qa-matrix.py can't be loaded", err[0])

    def test_a_last_row_with_no_result_line_is_exit_3_naming_its_heading_line(self):
        self.assert_exit_3(["## unit", "", "- Output: unit.log"], "evidence.md line 5: the row unit has no `- Result:` line")

    def test_a_row_with_no_result_line_mid_file_is_reported_at_its_own_heading(self):
        for following in (["## trx", "", "- Result: PASS"], ["## Row timing", "", "none"], ["## External waits", "", "x"]):
            with self.subTest(following=following[0]):
                shutil.rmtree(self.train_folder, ignore_errors=True)
                self.assert_exit_3(["## unit", "", "- Output: unit.log", ""] + following,
                                   "evidence.md line 5: the row unit has no `- Result:` line")

    def test_every_heading_qa_matrix_writes_besides_the_rows_is_not_a_row_and_an_unknown_one_still_is_refused(self):
        self.evidence(["## unit", "", "- Result: PASS", "", "## Row timing", "", "none", "", "## External waits", "", "x"])
        code, out, err = self.run_script()
        self.assertEqual((0, []), (code, err), out)
        shutil.rmtree(self.train_folder)
        self.assert_exit_3(["## unit", "", "- Result: PASS", "", "## External waitz", "", "x"], "External waitz")

    def test_the_row_timing_section_and_text_between_rows_are_not_rows(self):
        self.evidence(["## unit", "", "- Result: PASS", "", "- Note: x", "", "## Row timing", "", "none"])
        code, out, err = self.run_script()
        self.assertEqual((0, []), (code, err), out)

    def test_a_main_evidence_with_an_unknown_or_repeated_row_is_exit_3_naming_it(self):
        for lines, fragment in ((["", "## zzz", "", "- Result: FAIL"], "zzz"),
                                (["", "## unit", "", "- Result: PASS"], "unit"),
                                (["", "## UT", "", "- Result: PASS"], "UT")):
            with self.subTest(fragment=fragment, lines=lines):
                shutil.rmtree(self.run_folder(), ignore_errors=True)
                self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
                self.main({"unit": ("FAIL", unittest_log("m.C.t1"))}, append=lines)
                code, out, err = self.run_script()
                self.assertEqual((3, []), (code, out), err)
                self.assertEqual(1, len(err), err)
                self.assertIn(fragment, err[0])
                self.assertEqual([], self.calls("gh"))


class OutputTargetTests(KitCase):
    """Criterion 12: a run folder or --json path that can't be written is exit 1 with one line, before any fetch or rerun,
    and never a traceback."""

    def assert_refused_before_any_work(self, args, env=None, names=()):
        code, out, err = self.run_script(args, env)
        self.assertEqual((1, []), (code, out), err)
        self.assertEqual(1, len(err), err)
        self.assertNotIn("Traceback", err[0])
        self.assertTrue(err[0].startswith("baseline-compare: "), err)
        for name in names:
            self.assertIn(name, err[0])
        self.assertEqual([], self.calls())

    def test_a_tmpdir_that_cant_be_written_exits_1_with_one_line_before_any_call(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        os.chmod(self.tmpdir, 0o500)
        self.addCleanup(os.chmod, self.tmpdir, 0o700)
        self.assert_refused_before_any_work(["--evidence", self.train_folder], names=[self.tmpdir])

    def test_a_json_path_in_a_missing_folder_exits_1_with_one_line_before_any_call(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        target = os.path.join(self.tmp, "nowhere", "x.json")
        self.assert_refused_before_any_work(["--evidence", self.train_folder, "--json", target], names=[target])

    def test_a_json_path_that_is_a_folder_exits_1_with_one_line_before_any_call(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        target = os.path.join(self.tmp, "folder.json")
        os.makedirs(target)
        self.assert_refused_before_any_work(["--evidence", self.train_folder, "--json", target], names=[target])

    def test_a_json_path_in_a_folder_that_cant_be_written_exits_1_with_one_line_before_any_call(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        folder = os.path.join(self.tmp, "readonly")
        os.makedirs(folder, mode=0o500)
        self.addCleanup(os.chmod, folder, 0o700)
        os.chmod(folder, 0o500)
        target = os.path.join(folder, "x.json")
        self.assert_refused_before_any_work(["--evidence", self.train_folder, "--json", target], names=[target])

    def test_a_json_path_in_the_current_folder_with_no_folder_part_is_written_there(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        code, out, err = self.run_script(["--evidence", self.train_folder, "--json", "plain.json"])
        self.assertEqual(0, code, (out, err))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "plain.json")))


class InterruptTests(KitCase):
    """Criterion 12: exit 130 on an interrupt, with no traceback and no temporary file left."""

    def temporary_files(self):
        found = []
        for folder, _, names in os.walk(os.path.join(self.tmpdir, "process")):
            found += [os.path.join(folder, name) for name in names if name.endswith(".tmp") or ".tmp" in name]
        return found

    def test_a_sigint_while_the_main_run_is_in_progress_exits_130_without_a_traceback(self):
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        self.main({"unit": ("FAIL", unittest_log("m.C.t1"))}, hold=True)
        process = self.start(["--evidence", self.train_folder])
        deadline = time.monotonic() + LIMIT
        while not os.path.exists(os.path.join(self.fake, "ready")) and time.monotonic() < deadline:
            time.sleep(0.02)
        process.send_signal(signal.SIGINT)
        out, err = process.communicate(timeout=LIMIT)
        self.assertEqual((130, ""), (process.returncode, out))
        self.assertNotIn("Traceback", err)
        self.assertEqual([], self.temporary_files())

    def run_in_process(self, patched):
        module = load_module(self.script)
        self.one_row(["m.C.t1"], ["m.C.t1"], [bug(5, "m.C.t1")])
        out, err = io.StringIO(), io.StringIO()
        handlers = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        try:
            with unittest.mock.patch.dict(os.environ, self.env(), clear=True), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = patched(module)
        finally:
            for number, handler in handlers.items():
                signal.signal(number, handler)
        return code, out.getvalue(), err.getvalue()

    def test_an_interrupt_during_the_state_write_exits_130_with_no_traceback_and_no_temporary_file(self):
        def patched(module):
            with unittest.mock.patch.object(module.os, "replace", side_effect=KeyboardInterrupt):
                return module.main(["--evidence", self.train_folder], os.environ)

        code, out, err = self.run_in_process(patched)
        self.assertEqual((130, "", ""), (code, out, err.replace("baseline-compare: interrupted\n", "")))
        self.assertEqual([], self.temporary_files())

    def test_an_interrupt_just_after_the_state_write_exits_130_with_no_traceback_and_no_temporary_file(self):
        def patched(module):
            real = module.write_json

            def after(path, data):
                real(path, data)
                raise KeyboardInterrupt

            with unittest.mock.patch.object(module, "write_json", side_effect=after):
                return module.main(["--evidence", self.train_folder], os.environ)

        code, out, err = self.run_in_process(patched)
        self.assertEqual((130, "", ""), (code, out, err.replace("baseline-compare: interrupted\n", "")))
        self.assertEqual([], self.temporary_files())


class RealQaMatrixTests(KitCase):
    """The project's real qa-matrix.sh as `qaMatrix`, running a slow row of a head commit the test pushes to origin."""

    def use_real_qa_matrix(self, command, failures=None):
        """Replaces the stub with the real qa-matrix and pushes a main whose one row `unit` runs `command`."""
        # launch-rules.py (the memory floor the full matrix checks) loads the three modules after it.
        for name in ("qa-matrix.py", "qa-matrix.sh", "heavy-lock.py", "launch-rules.py", "director_settings.py",
                     "ready-check.py", "hot-files.py", "task_cap.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), self.scripts)
        os.makedirs(os.path.join(self.work, ".process"), exist_ok=True)
        with open(os.path.join(self.work, ".process", "project.json"), "w") as f:
            json.dump({"matrix": [dict({"id": "unit", "command": command}, **({"failures": failures} if failures else {}))]}, f)
        git(self.work, "add", ".process")
        git(self.work, "commit", "-q", "--allow-empty", "-m", "matrix")
        git(self.work, "push", "-q", "origin", "HEAD:refs/heads/main")
        self.main_sha = git(self.work, "rev-parse", "HEAD")

    def real_pr_evidence(self):
        """The folder the real `qa-matrix.sh 12` writes for a train head one commit above main (gh is a stub that names it)."""
        train_head = self.advance("train")
        stub = os.path.join(self.tmp, "ghbin")
        os.makedirs(stub)
        executable(os.path.join(stub, "gh"), "import json\nprint(json.dumps({'headRefOid': %r, 'baseRefOid': %r}))\n"
                   % (train_head, self.main_sha))
        env = self.env(TMPDIR=os.path.join(self.tmp, "trainqa"))
        env["PATH"] = os.pathsep.join([stub, env["PATH"]])
        os.makedirs(env["TMPDIR"])
        done = subprocess.run([os.path.join(self.scripts, "qa-matrix.sh"), "12"], cwd=self.kit, env=env, text=True,
                              capture_output=True, timeout=LIMIT)
        self.assertEqual(1, done.returncode, done.stderr)  # the row fails, so qa-matrix exits 1
        folder = os.path.dirname(done.stdout.strip().splitlines()[-1])
        self.train_folder = folder
        return train_head, folder

    def test_the_real_qa_matrixs_own_pr_form_and_ref_evidence_are_read_whole_end_to_end(self):
        self.use_real_qa_matrix(["sh", "-c", 'printf "%s" "$0"; exit 1', unittest_log("m.C.t1")],
                                {"parser": "unittest", "path": "unit.log"})
        _, folder = self.real_pr_evidence()
        with open(os.path.join(folder, "evidence.md"), encoding="utf-8") as f:
            self.assertIn("## External waits", f.read())  # the real tool writes the section the parser must accept
        self.fake_file("BUGS", [bug(5, "m.C.t1")])
        code, out, err = self.run_script(["--evidence", folder])
        self.assertEqual((0, []), (code, err), out)
        main_evidence = glob.glob(os.path.join(self.tmpdir, "qa-matrix", "ref-%s-*" % self.main_sha, "evidence.md"))
        self.assertEqual(1, len(main_evidence), "the real qa-matrix's --ref evidence was not written")
        with open(main_evidence[0], encoding="utf-8") as f:
            self.assertIn("## External waits", f.read())

    def clones(self):
        return glob.glob(os.path.join(self.tmpdir, "qa-matrix", "ref-*", "clone"))

    def interrupt_a_slow_row(self, number):
        started, mark = os.path.join(self.tmp, "STARTED"), os.path.join(self.tmp, "MARK")
        self.use_real_qa_matrix(["sh", "-c", 'touch "$0"; sleep 6; touch "$1"', started, mark])
        self.train({"unit": ("FAIL", unittest_log("m.C.t1"))})
        process = self.start(["--evidence", self.train_folder])
        deadline = time.monotonic() + LIMIT
        while not os.path.exists(started) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(os.path.exists(started), "the row never started")
        process.send_signal(number)
        out, err = process.communicate(timeout=LIMIT)
        self.assertEqual((130, ""), (process.returncode, out))
        self.assertNotIn("Traceback", err)
        self.assertEqual([], self.clones(), "qa-matrix's clone was left in place")
        time.sleep(8)  # longer than the row's own sleep: a row still running would have touched MARK by now
        self.assertFalse(os.path.exists(mark), "the row kept running after the interrupt")

    def test_an_interrupt_stops_qa_matrixs_row_and_lets_it_remove_its_clone_before_exit_130(self):
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number.name):
                shutil.rmtree(os.path.join(self.tmpdir, "qa-matrix"), ignore_errors=True)
                shutil.rmtree(os.path.join(self.tmpdir, "process"), ignore_errors=True)
                for name in ("STARTED", "MARK"):
                    if os.path.exists(os.path.join(self.tmp, name)):
                        os.remove(os.path.join(self.tmp, name))
                self.interrupt_a_slow_row(number)


class DefinitionTests(KitCase):
    """Criterion 7: the docstring is the only definition; the wrapper is the ready-check form."""

    def docstring(self):
        with open(SCRIPT, encoding="utf-8") as f:
            return f.read().split('"""')[1]

    def test_the_wrapper_is_an_executable_extensionless_exec_of_the_script_and_holds_no_other_definition(self):
        self.assertTrue(os.access(WRAPPER, os.X_OK))
        with open(WRAPPER, encoding="utf-8") as f:
            lines = f.read().splitlines()
        code = [line for line in lines if line and not line.startswith("#")]
        self.assertEqual(['exec python3 -I -B "$(dirname "$0")/baseline-compare.py" "$@"'], code)
        self.assertEqual("#!/usr/bin/env bash", lines[0])
        self.assertLessEqual(len(lines), 8)

    def test_the_wrapper_runs_the_script_and_refuses_bad_arguments_with_exit_1(self):
        self.assertEqual((1, [], [USAGE]), self.run_script([]))

    def test_the_docstring_holds_the_usage_the_inputs_every_output_line_every_check_the_exit_codes_and_the_gh_bound(self):
        text = self.docstring()
        for needle in (
                USAGE, "--evidence", "--json", "evidence.md", "EXEMPT", "origin/<defaultBranch>", "--ref", "--rows",
                "trx", "junit", "unittest", "vitest-json", "playwright-json", "failures",
                "baseline (fails on main <sha>): <tests> — #<issue>", "baseline (fails on main <sha>): <tests> — no open Bug",
                "<row id>: NEW: <tests>", "<row id>: TRAIN-ONLY (passes on main <sha>)", "<row id>: UNSETTLED: <reason>",
                "<row id>: <recorded result>", "baseline-compare: resumed from <state file>",
                "is missing from project.json; the capability is off", "baseline-compare: <n> failing rows",
                "more lines, see <detail file>",
                "BASELINE", "NEW", "TRAIN-ONLY", "UNSETTLED", "no parser", "train report names no failing test",
                "baselineCompare.qaMatrix", "baselineCompare.bugLabel", "labels.type", "sqlPools.variable",
                "repository.slug", "repository.defaultBranch", "set_status", "ceil(T / 20)", "40 lines",
                "state.json", "detail.json", "$TMPDIR/process/baseline-compare/<train head>/",
                "reads no tracker, status or field value", "20 aliases"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        for code in ("0 done, nothing wrong", "1 bad arguments or config", "2 done, something found", "3 a gh, git or",
                     "75 rate limited", "130 interrupted"):
            with self.subTest(code=code):
                self.assertIn(code, text)

    def test_the_docstring_lists_every_stderr_line_the_script_can_print(self):
        with open(SCRIPT, encoding="utf-8") as f:
            source = f.read()
        text = " ".join(self.docstring().split())
        wanted = ["baseline-compare: interrupted", "stderr"]
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Stop" and len(node.args) > 1:
                message = node.args[1]
                if isinstance(message, ast.BinOp) and isinstance(message.op, ast.Mod):
                    message = message.left
                if isinstance(message, ast.Constant) and isinstance(message.value, str):
                    parts = [" ".join(part.replace("baseline-compare:", "").split())
                             for part in re.split(r"%[sd]", message.value)]
                    wanted.append(max(parts, key=len))  # the longest fixed text of the message, its own words
        self.assertGreater(len(wanted), 25)
        for part in wanted:
            with self.subTest(part=part):
                self.assertIn(part, text)

    def test_the_docstring_gives_the_search_query_form_the_code_sends_and_the_names_per_line_form(self):
        text = self.docstring()
        self.assertIn('label:"<bugLabel>"', text)
        self.assertNotIn("label:<bugLabel>", text)
        for needle in ("and <K> more (--json)", "at most 10", "control character", "last 200 characters",
                       "ended with exit 75", "SIGINT", "wrong shape"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_the_docstring_says_a_backslash_is_written_doubled(self):
        self.assertIn("a backslash written \\\\\\\\", self.docstring())

    def test_the_docstring_names_its_checks_each_with_the_verdict_it_gives(self):
        text = self.docstring()
        for check in ("subset", "empty", "rate limit", "EXEMPT", "bugLabel", "unreadable", "BLOCKED", "PENDING",
                      "no open Bug"):
            with self.subTest(check=check):
                self.assertIn(check, text)


class PortabilityTests(unittest.TestCase):
    """Criterion 15: no portability term in the new files, and check-mirrors' substitutions hold."""

    def test_the_new_files_name_no_project_specific_term(self):
        with open(os.path.join(REPOSITORY, ".process", "project.json"), encoding="utf-8") as f:
            terms = [term.casefold() for term in json.load(f)["portability"]["terms"]]
        for path in (SCRIPT, WRAPPER, os.path.abspath(__file__)):
            with self.subTest(path=os.path.basename(path)):
                self.assertTrue(os.path.isfile(path), path)
                with open(path, encoding="utf-8") as f:
                    text = f.read().casefold()
                self.assertEqual([], [term for term in terms if term in text])

    def test_the_qa_matrix_changes_name_no_project_specific_term(self):
        with open(os.path.join(REPOSITORY, ".process", "project.json"), encoding="utf-8") as f:
            terms = [term.casefold() for term in json.load(f)["portability"]["terms"]]
        for name in ("qa-matrix.py", "qa-matrix.sh"):
            with self.subTest(name=name), open(os.path.join(SCRIPTS, name), encoding="utf-8") as f:
                text = f.read().casefold()
                self.assertEqual([], [term for term in terms if term in text])


if __name__ == "__main__":
    unittest.main()
