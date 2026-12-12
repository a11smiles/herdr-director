"""Tests for ../baseline-bugs and ../baseline-bugs.py (#2362). Each test runs the real baseline-bugs wrapper, which runs the
real new-issue.sh as its child, in a copy of the kit (the scripts of .process/scripts and .claude/scripts, the hook
library, the templates, a fixture project.json and a git repository the serializer test built). A fake `gh`
(fake-gh-baseline-bugs/gh, which wraps the shared fake in .claude/scripts/tests/fake-gh) is first on PATH and logs every
call; the detail files are the real output of the real baseline-compare wrapper (run_baseline_compare's kit, its fake
qa-matrix and its fake gh), hand-edited only for the refused shapes. No test reaches GitHub or another host.

Usage: python3 -I -B run_baseline_bugs.py
"""
import copy
import datetime
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
REPO = os.path.normpath(os.path.join(SCRIPTS, "..", ".."))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import run_baseline_compare as serializer  # noqa: E402  (the kit that writes real detail files)
import run_set_status as fake  # noqa: E402  (scenario, item and sub: the fake gh's state)

FAKE_DIR = os.path.join(HERE, "fake-gh-baseline-bugs")
LIMIT = 120
SLUG, OWNER, NAME = "example-org/example-repo", "example-org", "example-repo"
BOARD = 7
DOC = os.path.join(SCRIPTS, "baseline-bugs.py")
WRAPPER = os.path.join(SCRIPTS, "baseline-bugs")
UNIT_ALPHA, UNIT_BETA = "suite.Cases.test_alpha", "suite.Cases.test_beta"
CASE, CASE_MORE = "suite.Cases.test_case", "suite.Cases.test_case_more"
MONEY, OTHER = "web/src/server/money.test.ts > adds", "web/src/other.test.ts > x"
TRX = "Shop.Cart.Total"
MANIFEST = {"streams": ["commerce", "tools"], "emptyStreams": [], "assignments": [
    {"stream": "commerce", "files": ["src/server/money.test.ts"]}]}
AREA_BUG = 50  # an open Bug of stream:tools with the area label tooling, the newest
MAIN = {}  # the serializer's output, built once: {"detail": <real detail.json>, "base": <the kit folder>, "shas": {...}}


def git(repo, *args):
    return serializer.git(repo, *args)


def project_json(**changes):
    """The fixture project.json: the real tracker and owners under another repository, owner and board, the keys of
    baseline-compare, and this task's keys."""
    with open(os.path.join(REPO, ".process", "project.json"), encoding="utf-8") as f:
        real = json.load(f)
    tracker = dict(real["tracker"], owner=OWNER, number=BOARD, title="Example board")
    found = {"name": "example", "owners": real["owners"], "tracker": tracker,
             "repository": {"host": "github", "slug": SLUG, "defaultBranch": "main"},
             "labels": {"type": ["enhancement", "bug", "defect"], "question": "question",
                        "area": ["tooling", "commerce", "docs"], "stream": ["stream:commerce", "stream:tools"],
                        "streamDefault": "stream:tools"},
             "scripts": {"newIssue": ".claude/scripts/new-issue.sh"},
             "streamTests": {"manifest": "tests/stream-manifest.json", "pathBase": "web"},
             "baselineBugs": {"milestone": "MVP", "status": "Todo", "bugKind": "Bug", "taskKind": "Task",
                              "bugTemplate": ".process/templates/bug-issue.md",
                              "taskTemplate": ".process/templates/task-issue.md", "taskLane": "Standard",
                              "taskBudgetMinutes": 60}}
    return found


def merged_project(base, **changes):
    """`base` (the kit's project.json) with the fixture keys and `changes`; a value None removes a key."""
    found = copy.deepcopy(base)
    found.update({key: value for key, value in project_json().items() if key not in ("matrix", "sqlPools",
                                                                                       "baselineCompare")})
    for key, value in changes.items():
        if value is None:
            found.pop(key, None)
        else:
            found[key] = value
    return found


def setUpModule():
    """Run the real baseline-compare on a train and a main run that give every verdict; keep its kit as the base kit."""

    class Real(serializer.KitCase):
        def runTest(self):
            pass

    case = Real()
    case.setUp()
    MAIN["case"] = case
    commit(case, {"a.txt": UNIT_ALPHA}, "alpha")
    commit(case, {"b.txt": UNIT_BETA}, "beta")
    commit(case, {"c.txt": CASE_MORE}, "case more")
    commit(case, {"d.txt": CASE}, "case")
    commit(case, {"e.txt": MONEY + "\n" + OTHER}, "web tests")
    case.main_sha = case.advance()
    vit = lambda *pairs: json.dumps({"testResults": [{"name": "/work/a/clone/" + f, "assertionResults": [
        {"fullName": n, "status": "failed"} for g, n in pairs if g == f]} for f in dict.fromkeys(g for g, _ in pairs)]})
    both = vit(("web/src/server/money.test.ts", "adds"), ("web/src/other.test.ts", "x"))
    case.train({"unit": ("FAIL", serializer.unittest_log(UNIT_ALPHA, UNIT_BETA, CASE, CASE_MORE)),
                "vitest": ("FAIL", both), "trx": ("FAIL", serializer.trx([TRX])),
                "junit": ("FAIL", serializer.junit(["a.B.one", "a.B.two"])),
                "play": ("FAIL", serializer.playwright(["t"])), "nopar": ("FAIL", None),
                "gate": (serializer.EXEMPT, None)})
    case.main({"unit": ("FAIL", serializer.unittest_log(UNIT_ALPHA, UNIT_BETA, CASE, CASE_MORE)),
               "vitest": ("FAIL", both), "trx": ("FAIL", serializer.trx([TRX])),
               "junit": ("FAIL", serializer.junit(["a.B.one"])), "play": ("PASS", None)})
    case.fake_file("BUGS", [serializer.bug_naming([OTHER], 77)])
    code, out, err = case.run_script()
    assert code == 2, (code, out, err)
    MAIN["detail"] = case.detail()
    base = os.path.join(case.tmp, "base-kit")
    shutil.copytree(case.kit, base, symlinks=True)
    install(base, case.project())
    MAIN["base"] = base


def tearDownModule():
    MAIN["case"].doCleanups()


def commit(case, files, message):
    for name, text in files.items():
        with open(os.path.join(case.work, name), "w") as f:
            f.write(text + "\n")
        git(case.work, "add", name)
    git(case.work, "commit", "-q", "-m", message)
    git(case.work, "push", "-q", "origin", "HEAD:refs/heads/main")


def install(base, matrix_project):
    """The scripts, templates, hook library and project.json this task's runs need, beside what baseline-compare's kit has."""
    scripts, claude = os.path.join(base, ".process", "scripts"), os.path.join(base, ".claude", "scripts")
    os.makedirs(claude, exist_ok=True)
    for source, target in ((os.path.join(REPO, ".process", "scripts"), scripts),
                           (os.path.join(REPO, ".claude", "scripts"), claude)):
        for name in os.listdir(source):
            path = os.path.join(source, name)
            if os.path.isfile(path) and not name.endswith((".md", ".json", ".txt")):
                shutil.copy2(path, target)
    shutil.copytree(os.path.join(REPO, ".process", "templates"), os.path.join(base, ".process", "templates"),
                    dirs_exist_ok=True)
    os.makedirs(os.path.join(base, "tests"), exist_ok=True)
    with open(os.path.join(base, "tests", "stream-manifest.json"), "w") as f:
        json.dump(MANIFEST, f)
    with open(os.path.join(base, ".process", "project.json"), "w") as f:
        json.dump(merged_project(matrix_project), f)
    # new-issue.sh checks tracker.iterationTaskCap against the schema beside project.json (a Bug is a capped kind).
    shutil.copy2(os.path.join(REPO, ".process", "project.schema.json"), os.path.join(base, ".process"))


def iteration_field():
    """The Iteration field: MVP1 holds today with a week either side, MVP2 to MVP6 follow, Done0 is completed."""
    def entry(identifier, title, first):
        start = datetime.date.today() + datetime.timedelta(days=first)
        return {"id": identifier, "title": title, "startDate": start.isoformat(), "duration": 14}
    return {"id": "PVTIF_test_iteration", "configuration": {
        "iterations": [entry("it_mvp%d" % n, "MVP%d" % n, -7 + 14 * (n - 1)) for n in range(1, 7)],
        "completedIterations": [entry("it_done", "Done0", -21)]}}


def existing(number, kind, labels, body="", status="Todo", iteration="MVP3", parent=None, milestone="MVP",
             state="open", on_board=True):
    """An existing issue: its REST record and its board item."""
    record = {"number": number, "state": state, "type": {"name": kind}, "labels": [{"name": n} for n in labels],
              "milestone": {"title": milestone}, "parent": parent, "blocked_by": [], "body": body,
              "title": "Issue %d" % number, "id": 10000 + number}
    item = None if not on_board else dict(fake.item(number, status, repository=SLUG), iteration=iteration)
    return record, item


def world(issues=(), created=(101, 102, 103, 104, 105, 106, 107, 108), **flags):
    """The fake's state: the existing `issues` (see `existing`), the newest open Bug of stream:tools (#50), and the
    numbers the creates will make."""
    pairs = [existing(AREA_BUG, "Bug", ["bug", "stream:tools", "tooling"], "an older Bug")] + list(issues)
    flags.setdefault("repo_labels", ["bug", "question", "debt", "tooling", "docs", "commerce", "enhancement",
                                     "stream:tools", "stream:commerce"])
    state = fake.scenario([item for _, item in pairs if item is not None],
                          rest_issues={str(r["number"]): r for r, _ in pairs},
                          new_issues=[{"number": n, "url": "https://github.com/%s/issues/%d" % (SLUG, n)}
                                      for n in created], iteration_field=iteration_field(), **flags)
    state["new_issue"] = {"number": created[0], "url": "https://github.com/%s/issues/%d" % (SLUG, created[0])}
    return state


Result = type("Result", (), {})


class MissingItem(IndexError, AssertionError):
    """A missing item of a Seen: an IndexError, as a sequence's __getitem__ raises, that unittest still reports as a
    failed assertion (the run printed less than the test expects), not an error."""


class Seen(list):
    """A list whose missing item names the index and the items there are (MissingItem)."""

    def __getitem__(self, index):
        try:
            return super().__getitem__(index)
        except IndexError:
            raise MissingItem("no item %r in %r" % (index, list(self)))


class Kit(unittest.TestCase):
    """A copy of the base kit, a TMPDIR of its own and the fake gh; `go` runs baseline-bugs."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="baseline-bugs-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.kit = os.path.join(self.tmp, "kit")
        shutil.copytree(MAIN["base"], self.kit, symlinks=True)
        self.gh = os.path.join(self.tmp, "gh")
        os.makedirs(self.gh)
        self.tmpdir = os.path.join(self.tmp, "t")
        os.makedirs(self.tmpdir)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.wrapper = os.path.join(self.kit, ".process", "scripts", "baseline-bugs")
        self.processes = []
        self.addCleanup(self.stop_all)

    def stop_all(self):
        for process in self.processes:
            if process.poll() is None:
                os.kill(process.pid, signal.SIGKILL)
                process.communicate()

    def project(self, **changes):
        """Rewrite the kit's project.json with `changes` (a value None removes the key)."""
        path = os.path.join(self.kit, ".process", "project.json")
        with open(path) as f:
            found = json.load(f)
        for key, value in changes.items():
            if value is None:
                found.pop(key, None)
            else:
                found[key] = value
        with open(path, "w") as f:
            json.dump(found, f)
        return found

    def detail(self, rows=None, **changes):
        """A detail file: the serializer's real output with only the rows `rows` (ids), and `changes` on top; its path."""
        found = copy.deepcopy(MAIN["detail"])
        if rows is not None:
            found["rows"] = [row for row in found["rows"] if row["id"] in rows]
        found.update(changes)
        path = os.path.join(self.tmp, "detail-%d.json" % len(os.listdir(self.tmp)))
        with open(path, "w") as f:
            json.dump(found, f)
        return path

    def start(self, args, state, env=None, bin_extra=None):
        state = dict(state)
        state.pop("bb_counts", None)  # a rule's nth counts the calls of this run
        with open(os.path.join(self.gh, "state.json"), "w") as f:
            json.dump(state, f)
        shutil.copy(os.path.join(self.kit, ".process", "project.json"), os.path.join(self.gh, "project.json"))
        open(os.path.join(self.gh, "calls.jsonl"), "w").close()  # the calls of this run only
        open(os.path.join(self.gh, "pids.jsonl"), "w").close()  # and the fake gh's PID of each
        path = [FAKE_DIR, self.bin] + ([bin_extra] if bin_extra else []) + ["/usr/bin", "/bin"]
        environment = {"PATH": os.pathsep.join(([bin_extra] if bin_extra else []) + path), "HOME": self.tmp,
                       "TMPDIR": self.tmpdir, "FAKE_GH_STATE": os.path.join(self.gh, "state.json"),
                       "FAKE_GH_LOG": os.path.join(self.gh, "calls.jsonl"), "GH_HOST": "fake.invalid",
                       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        environment.update(env or {})
        process = subprocess.Popen([self.wrapper] + args, cwd=self.tmp, env=environment, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, errors="replace",
                                   preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        self.processes.append(process)
        return process

    def finish(self, process):
        out, err = process.communicate(timeout=LIMIT)
        result = Result()
        result.code, result.out, result.err = process.returncode, out, err
        result.lines, result.errors = Seen(out.splitlines()), Seen(err.splitlines())
        with open(os.path.join(self.gh, "calls.jsonl")) as f:
            result.calls = [json.loads(line) for line in f if line.strip()]
        with open(os.path.join(self.gh, "state.json")) as f:
            result.final = json.load(f)
        result.folder = os.path.join(self.tmpdir, "process", "baseline-bugs", MAIN["detail"]["main_sha"])
        COLLECTED.extend(result.lines + result.errors)
        return result

    def go(self, state=None, rows=("unit",), detail=None, extra=(), env=None, bin_extra=None):
        """Run baseline-bugs on the detail of `rows` (or the file `detail`) against the fake state."""
        path = detail or self.detail(list(rows))
        return self.finish(self.start(["--detail", path] + list(extra), state if state is not None else world(), env,
                                      bin_extra))

    def again(self, result, state=None, **options):
        """A second run on the same TMPDIR (a rerun), against the state the first run left (or `state`)."""
        return self.go(state if state is not None else result.final, **options)

    def creates(self, result):
        return Seen(call for call in result.calls if call[:2] == ["issue", "create"])

    def graphql(self, result, text):
        return [call for call in result.calls if call[:2] == ["api", "graphql"] and text in call[3]]

    def body(self, result, number):
        found = result.final["rest_issues"].get(str(number), {}).get("body")
        self.assertIsNotNone(found, "issue #%d was not created" % number)
        return found

    def option(self, call, name):
        return [call[i + 1] for i, value in enumerate(call) if value == name]

    def assertDone(self, result, code=0):
        self.assertEqual(code, result.code, (result.out, result.err))


COLLECTED = []  # every output line of every run, checked against the docstring's forms at the end


def load_script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("baseline_bugs_under_test", DOC)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, SCRIPTS)
    spec.loader.exec_module(module)
    return module


SCRIPT = load_script()  # the markers and the escapes, so a test writes the lines the script reads


def marked(kind, row, tests):
    return "\n".join(SCRIPT.marker(kind, row, test) for test in tests) + "\n"


class Base(Kit):
    """Kit with the helpers most cases use: trimmed detail files, issues as an earlier run left them, the run folder."""

    def trimmed(self, row="unit", tests=None, rename=None, evidence=None, rows=None):
        """A detail file with the real row `row` (and the rows `rows`), its eligible tests cut to `tests`, names renamed
        by `rename`, and main_evidence replaced by `evidence`."""
        found = copy.deepcopy(MAIN["detail"])
        found["rows"] = [r for r in found["rows"] if r["id"] in ([row] + list(rows or []))]
        for each in found["rows"]:
            if each["id"] == row and tests is not None:
                each["tests"] = list(tests)
                each["bugs"] = {test: None for test in tests}
            for old, new in (rename or {}).items():
                each["tests"] = [new if t == old else t for t in each["tests"]]
                each["bugs"] = {(new if t == old else t): v for t, v in (each["bugs"] or {}).items()}
        if evidence:
            found["main_evidence"] = evidence
        path = os.path.join(self.tmp, "detail-%d.json" % len(os.listdir(self.tmp)))
        with open(path, "w") as f:
            json.dump(found, f)
        return path

    def evidence_copy(self, name, text):
        """A copy of the main evidence folder whose report `name` holds `text`; its path."""
        target = os.path.join(self.tmp, "evidence-%d" % len(os.listdir(self.tmp)))
        shutil.copytree(MAIN["detail"]["main_evidence"], target)
        with open(os.path.join(target, name), "w") as f:
            f.write(text)
        return target

    def folder(self):
        return os.path.join(self.tmpdir, "process", "baseline-bugs", MAIN["detail"]["main_sha"])

    def tearDown_folder(self):
        """A new TMPDIR, so the next run in this case is a first run."""
        shutil.rmtree(self.tmpdir)
        os.makedirs(self.tmpdir)

    def previous_run(self, entries, created, exit_code=None, k=1):
        """The records an earlier run left in the run folder: journal-<k>.json for `entries`, the out file with a Created
        line for each number of `created`, and the end record (none when exit_code is None)."""
        folder = self.folder()
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "journal-%d.json" % k), "w") as f:
            json.dump({"entries": entries}, f)
        with open(os.path.join(folder, "new-issue-%d.out" % k), "w") as f:
            f.write("".join("Created #%d: https://github.com/%s/issues/%d\n" % (n, SLUG, n) for n in created))
        if exit_code is not None:
            with open(os.path.join(folder, "journal-%d.end" % k), "w") as f:
                json.dump({"exit": exit_code, "created": len(created)}, f)

    def entry(self, kind, tests, row="unit", parent=None, labels=("stream:tools", "tooling")):
        return {"title": "%s of %s" % (kind, tests[0]), "kind": kind, "row": row, "tests": list(tests),
                "markers": [SCRIPT.marker(kind, row, test) for test in tests], "parent": parent,
                "kind_name": kind, "labels": list(labels) + (["bug"] if kind == "Bug" else []), "milestone": "MVP",
                "sha256": "0" * 64}

    def issue(self, number, kind, tests, row="unit", **fields):
        """An existing open issue whose body holds the markers of `tests`, as `existing` takes the other fields."""
        labels = fields.pop("labels", ["stream:tools", "tooling"] + (["bug"] if kind == "Bug" else []))
        return existing(number, kind, labels, body=fields.pop("body", "text\n\n" + marked(kind, row, tests)), **fields)


def with_issues(*issues, **flags):
    return world(issues, **flags)




TWO = [UNIT_ALPHA, UNIT_BETA]
ALL4 = [UNIT_ALPHA, UNIT_BETA, CASE, CASE_MORE]
# The keys the capability needs, in the order the first missing one is named (criterion 10).
NEW_KEYS = ("baselineBugs", "baselineBugs.milestone", "baselineBugs.status", "baselineBugs.bugKind",
            "baselineBugs.taskKind", "baselineBugs.bugTemplate", "baselineBugs.taskTemplate", "baselineBugs.taskLane",
            "baselineBugs.taskBudgetMinutes", "labels.streamDefault", "scripts.newIssue", "streamTests.manifest",
            "streamTests.pathBase", "tracker.iterationField", "baselineCompare")


def edit_detail(path, change):
    with open(path) as f:
        found = json.load(f)
    change(found)
    with open(path, "w") as f:
        json.dump(found, f)
    return path


class InputTests(Base):
    """Criterion 1: baseline-compare's --json, only the tests marked `no open Bug`."""

    def test_the_serializer_wrote_every_verdict_the_cases_use(self):
        self.assertEqual({"BASELINE", "NEW", "TRAIN-ONLY", "UNSETTLED", "EXEMPT"},
                         {row["verdict"] for row in MAIN["detail"]["rows"]})

    def test_real_output_with_no_work_prints_one_line_and_makes_no_call(self):
        for case, path in {"exempt and unsettled rows": self.detail(["gate", "nopar"]),
                           "main not rerun": self.detail(["gate"], main_sha=None, main_evidence=None)}.items():
            with self.subTest(case=case):
                result = self.go(detail=path)
                self.assertEqual((0, ["baseline-bugs: no row has a test with no open Bug"], [], []),
                                 (result.code, result.lines, result.errors, result.calls))

    def test_only_the_tests_with_no_open_bug_are_worked(self):
        path = self.trimmed(tests=[UNIT_ALPHA], rows=["vitest"])
        result = self.go(detail=path)
        self.assertDone(result, 2)  # the money test's stream has no area label: reported
        self.assertEqual(["unit", "vitest"], [line.split(":")[0] for line in result.lines[:2]])
        text = " ".join(self.body(result, n) for n in (101, 103))
        self.assertIn(marked("Bug", "unit", [UNIT_ALPHA]), text)
        self.assertIn(marked("Bug", "vitest", [MONEY]), text)
        self.assertNotIn(SCRIPT.marker("Bug", "vitest", OTHER), text)  # covered by #77 in the detail
        self.assertEqual(4, len(self.creates(result)))

    def test_a_row_whose_every_test_has_a_bug_is_not_worked(self):
        path = edit_detail(self.trimmed(rows=[]), lambda d: d["rows"][0].update(bugs={t: 5 for t in d["rows"][0]["tests"]}))
        result = self.go(detail=path)
        self.assertEqual((0, ["baseline-bugs: no row has a test with no open Bug"], []), (result.code, result.lines, []))
        self.assertEqual([], result.calls)

    def test_a_hand_edited_detail_that_the_serializer_cannot_write_is_refused_before_any_call(self):
        def row(change):
            return lambda d: change(next(r for r in d["rows"] if r["id"] == "unit"))
        edits = {"an eligible test with main_sha null": lambda d: d.update(main_sha=None),
                 "a bad SHA": lambda d: d.update(main_sha="abc"),
                 "an unknown verdict": row(lambda r: r.update(verdict="MAYBE")),
                 "a bugs value that is not a number or null": row(lambda r: r["bugs"].update({UNIT_ALPHA: "x"})),
                 "a bugs map missing a test": row(lambda r: r["bugs"].pop(UNIT_ALPHA)),
                 "a row not in the matrix": row(lambda r: r.update(id="other-row")),
                 "rows that are not a list": lambda d: d.update(rows={})}
        for name, change in edits.items():
            with self.subTest(edit=name):
                result = self.go(detail=edit_detail(self.trimmed(), change))
                self.assertEqual(1, result.code, (result.out, result.err))
                self.assertEqual([], result.calls)
                self.assertRegex(result.err, r"^baseline-bugs: (detail |--detail )")

    def test_a_detail_that_is_not_json_or_not_an_object_is_exit_1(self):
        for text in ("not json", "[]"):
            path = os.path.join(self.tmp, "bad.json")
            with open(path, "w") as f:
                f.write(text)
            result = self.go(detail=path)
            self.assertEqual((1, []), (result.code, result.calls), text)
            self.assertIn("baseline-bugs: --detail", result.err)

    def test_bad_arguments_print_the_usage_and_exit_1(self):
        for args in ([], ["--detail"], ["--json", "x"], ["--detail", "a", "--detail", "b"], ["--other", "x"]):
            with self.subTest(args=args):
                result = self.finish(self.start(args, world()))
                self.assertEqual((1, [], [SCRIPT.USAGE]), (result.code, result.calls, result.errors))


class DuplicateTests(Base):
    """Criterion 2: a marker found cites the issue; the search is exact and complete."""

    def cited(self, **flags):
        bug = self.issue(60, "Bug", TWO)
        return with_issues(bug, **flags)

    def test_a_marker_found_is_cited_and_only_the_missing_tasks_are_filed(self):
        state = with_issues(self.issue(60, "Bug", TWO), self.issue(61, "Task", [UNIT_ALPHA], parent=60))
        result = self.go(state, detail=self.trimmed(tests=TWO))
        self.assertDone(result)
        creates = self.creates(result)
        self.assertEqual(1, len(creates))
        self.assertEqual(["60"], self.option(creates[0], "--parent"))
        self.assertIn("--type Task", " ".join(creates[0]))
        self.assertTrue(result.lines[0].startswith("unit: #60 cited; Tasks #61, #101;"), result.out)

    def test_a_cited_bug_with_all_its_tasks_files_nothing(self):
        state = with_issues(self.issue(60, "Bug", TWO), self.issue(61, "Task", [UNIT_ALPHA], parent=60),
                            self.issue(62, "Task", [UNIT_BETA], parent=60))
        result = self.go(state, detail=self.trimmed(tests=TWO))
        self.assertDone(result)
        self.assertEqual([], self.creates(result))
        self.assertEqual([], [c for c in result.calls if c[0] in ("project", "issue")])
        self.assertTrue(result.lines[0].startswith("unit: #60 cited; Tasks #61, #62;"), result.out)

    def test_a_longer_name_or_another_rows_marker_or_a_non_line_match_is_not_a_match(self):
        other = "prefix " + SCRIPT.marker("Bug", "unit", UNIT_ALPHA) + " suffix\n"
        state = with_issues(self.issue(60, "Bug", [CASE_MORE]), self.issue(61, "Bug", [UNIT_BETA], row="other"),
                            self.issue(62, "Bug", [], body=other))
        result = self.go(state, detail=self.trimmed(tests=[CASE, UNIT_ALPHA, UNIT_BETA]))
        self.assertDone(result)
        self.assertTrue(result.lines[0].startswith("unit: #101 filed"), result.out)
        self.assertEqual(4, len(self.creates(result)))

    def test_a_closed_issue_is_not_a_match(self):
        result = self.go(with_issues(self.issue(60, "Bug", [UNIT_ALPHA], state="closed")),
                         detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertTrue(result.lines[0].startswith("unit: #101 filed"), result.out)

    def test_a_found_task_whose_parent_is_not_this_runs_bug_is_refused_and_nothing_is_filed_for_its_test(self):
        for name, parent in (("a closed Bug", 40), ("no parent", None)):
            with self.subTest(case=name):
                self.tearDown_folder()
                closed = self.issue(40, "Bug", [UNIT_ALPHA], state="closed")
                result = self.go(with_issues(closed, self.issue(61, "Task", [UNIT_ALPHA], parent=parent)),
                                 detail=self.trimmed(tests=TWO))
                self.assertEqual(3, result.code, (result.out, result.err))
                self.assertIn("baseline-bugs: #61 Parent is %s, not the Bug this run files for %s; nothing filed for "
                              "that test" % ("none" if parent is None else "#%d" % parent, UNIT_ALPHA), result.errors)
                creates = self.creates(result)
                self.assertEqual([["Baseline: unit fails on main (1 tests)"], ["%s passes on main" % UNIT_BETA]],
                                 [self.option(c, "--title") for c in creates])
                self.assertNotIn(SCRIPT.marker("Bug", "unit", UNIT_ALPHA), self.body(result, 101))

    def test_the_lowest_numbered_match_is_the_bug(self):
        state = with_issues(self.issue(70, "Bug", [UNIT_ALPHA]), self.issue(60, "Bug", [UNIT_ALPHA]))
        result = self.go(state, detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertTrue(result.lines[0].startswith("unit: #60 cited;"), result.out)

    def test_a_search_with_120_results_is_read_to_a_second_page(self):
        decoys = [self.issue(200 + n, "Bug", [], body="text %s more\n" % SCRIPT.marker("Bug", "unit", UNIT_ALPHA))
                  for n in range(119)]
        target = self.issue(400, "Bug", [UNIT_ALPHA])
        result = self.go(with_issues(*decoys, target), detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertTrue(result.lines[0].startswith("unit: #400 cited;"), result.out)
        self.assertEqual(1, len(self.graphql(result, "bb_more:")))

    def test_a_search_that_cannot_be_read_completely_files_nothing(self):
        for name, count in {"more than 1,000 results": 1001, "pages that end before issueCount": 150}.items():
            with self.subTest(case=name):
                state = with_issues(self.issue(60, "Bug", [UNIT_ALPHA]), bb_search_count={"baseline-bug": count})
                result = self.go(state, detail=self.trimmed(tests=[UNIT_ALPHA]))
                self.assertEqual((3, []), (result.code, self.creates(result)))
                self.assertRegex(result.err, r"the search for .* (has 1001 results, more than can be read \(1,000\)|"
                                 r"ended before its 150 results were read); nothing filed")

    def test_a_name_with_dashes_and_a_newline_makes_one_escaped_marker_line(self):
        name = "suite.a-->b\nc--d"
        result = self.go(detail=self.trimmed(tests=[name]))
        self.assertDone(result, 2)  # no commit holds this name: `Test added in` is reported as not found
        self.assertEqual(1, len(result.lines[:-1]), result.out)
        marker = SCRIPT.marker("Bug", "unit", name)
        self.assertNotIn("-->b", marker.rpartition("test=")[2][:-4])
        self.assertIn(marker, self.body(result, 101).splitlines())


class RecoveryTests(Base):
    """Criterion 2: durable creation tracking, recovery and resumption."""

    def two_run(self, rules=None, **flags):
        state = with_issues(**flags)
        state["bb_rules"] = rules or []
        return state

    def wait_for(self, process, text, created=None, seconds=60):
        """Wait until the fake gh logged a call holding `text` (and, with `created`, until that issue is in its state)."""
        deadline = time.monotonic() + seconds
        log, state = os.path.join(self.gh, "calls.jsonl"), os.path.join(self.gh, "state.json")
        while time.monotonic() < deadline:
            with open(log) as f:
                seen = text in f.read()
            if seen and created is not None:
                with open(state) as f:
                    seen = created in json.load(f).get("rest_issues", {})
            if seen:
                return
            time.sleep(0.1)
        self.fail("%s never appeared in the calls" % text)

    def interrupted(self, rule, wait_for, created=None):
        """A run interrupted while the fake sleeps in `rule`'s call; its result."""
        process = self.start(["--detail", self.trimmed(tests=TWO)], self.two_run([rule]))
        self.wait_for(process, wait_for, created)
        process.send_signal(signal.SIGINT)
        return self.finish(process)

    def test_sigint_after_a_create_is_130_and_a_rerun_files_the_untouched_tasks_and_finishes_the_issue(self):
        first = self.interrupted({"call": "edit", "nth": 1, "sleep": 60}, "item-edit")
        self.assertEqual((130, ["baseline-bugs: interrupted"], []), (first.code, first.errors, first.lines))
        self.assertNotIn("Traceback", first.err)
        names = os.listdir(first.folder)
        self.assertEqual([], [n for n in names if n.startswith("body-") or n.endswith(".tmp")], names)
        self.assertTrue({"journal-1.json", "journal-1.end", "new-issue-1.out", "many-1.json"} <= set(names), names)
        final = first.final
        final["bb_rules"] = []
        second = self.again(first, final, detail=self.trimmed(tests=TWO))
        self.assert_untouched_tasks_filed(first, second)

    def test_a_rate_limit_in_the_first_bugs_status_edit_is_75_and_the_rerun_files_the_untouched_tasks(self):
        first = self.go(self.two_run([{"call": "edit", "nth": 1, "exit": 75, "stderr": ""}]),
                        detail=self.trimmed(tests=TWO))
        self.assertEqual(75, first.code, (first.out, first.err))
        second = self.again(first, dict(first.final, bb_rules=[]), detail=self.trimmed(tests=TWO))
        self.assert_untouched_tasks_filed(first, second)

    def assert_untouched_tasks_filed(self, first, second):
        """The two Tasks never reached their create (no Iteration line before it in the out file): the rerun files each
        once, under the Bug the first run created, and finishes that Bug."""
        self.assertEqual(0, second.code, second.err)
        self.assertNotIn("may have been created", second.err)
        self.assertEqual(1, len(self.creates(first)))  # the Bug, once across both runs
        self.assertEqual(2, len(self.creates(second)))  # each Task once across both runs
        self.assertEqual([["101"], ["101"]], [self.option(c, "--parent") for c in self.creates(second)])
        item = next(i for i in second.final["items"] if i["content"].get("number") == 101)
        self.assertEqual(("Todo", "MVP3"), (item.get("status"), item.get("iteration")))
        self.assertTrue(second.lines[0].startswith("unit: #101 filed;"), second.out)

    def test_an_unwritable_state_file_is_exit_3_naming_the_issues_and_a_rerun_recovers_from_the_records(self):
        os.makedirs(os.path.join(self.folder(), "state.json"))
        first = self.go(detail=self.trimmed(tests=TWO))
        self.assertEqual(3, first.code, first.err)
        self.assertRegex(first.err, r"state\.json can't be written: .*; created: #101, #102, #103")
        self.assertEqual([], [n for n in os.listdir(first.folder) if n.startswith("body-")])
        os.rmdir(os.path.join(self.folder(), "state.json"))
        second = self.again(first, detail=self.trimmed(tests=TWO))
        self.assertDone(second)
        self.assertEqual([], self.creates(second))

    def test_a_journal_with_no_out_file_never_started_its_child_and_the_rerun_files_every_entry_once(self):
        # What an interrupt after the journal and before the out file left: no child ran, so nothing was created.
        entries = [self.entry("Bug", TWO), self.entry("Task", [UNIT_ALPHA], parent={"entry": 0}),
                   self.entry("Task", [UNIT_BETA], parent={"entry": 0})]
        self.previous_run(entries, [])
        os.remove(os.path.join(self.folder(), "new-issue-1.out"))
        result = self.go(detail=self.trimmed(tests=TWO))
        self.assertDone(result)
        self.assertEqual(3, len(self.creates(result)))  # the Bug and each Task, once
        self.assertTrue(result.lines[0].startswith("unit: #101 filed; Tasks #102, #103;"), result.out)

    def test_an_out_file_that_cant_be_opened_publishes_no_journal_and_the_rerun_files_every_entry_once(self):
        blocker = os.path.join(self.folder(), "new-issue-1.out")
        os.makedirs(blocker)  # the out file can't be opened: the run stops between the two steps
        first = self.go(detail=self.trimmed(tests=TWO))
        self.assertEqual((3, []), (first.code, self.creates(first)), first.err)
        self.assertIn("baseline-bugs: %s can't be written: Is a directory" % blocker, first.errors)
        self.assertFalse(os.path.exists(os.path.join(first.folder, "journal-1.json")))
        os.rmdir(blocker)
        second = self.again(first, detail=self.trimmed(tests=TWO))
        self.assertDone(second)
        self.assertEqual(3, len(self.creates(second)))

    def test_a_journal_write_failure_is_exit_3_before_anything_is_created(self):
        os.makedirs(os.path.join(self.folder(), "journal-1.json.tmp"))
        result = self.go(detail=self.trimmed(tests=TWO))
        self.assertEqual((3, []), (result.code, self.creates(result)))
        self.assertIn("can't be written", result.err)

    def test_a_recovered_issue_the_fake_reads_back_without_its_iteration_is_exit_3_naming_it(self):
        entry = self.entry("Bug", TWO)
        self.previous_run([entry], [101], exit_code=3)
        bug = self.issue(101, "Bug", TWO, status="Todo", iteration=None)
        state = with_issues(bug, bb_rules=[{"call": "mutation", "nth": 1, "after": "noop"}])
        result = self.go(state, detail=self.trimmed(tests=TWO))
        self.assertEqual(3, result.code, result.err)
        self.assertIn("baseline-bugs: #101 Iteration is none (backlog), expected MVP3", result.errors)

    def test_a_recovered_task_the_fake_reads_back_without_its_parent_is_exit_3_naming_it(self):
        entries = [self.entry("Bug", TWO), self.entry("Task", [UNIT_ALPHA], parent={"entry": 0})]
        self.previous_run(entries, [101, 102], exit_code=3)
        state = with_issues(self.issue(101, "Bug", TWO), self.issue(102, "Task", [UNIT_ALPHA], parent=None))
        for item in state["items"]:
            pass
        state["rest_issues"]["102"]["parent"] = None
        result = self.go(state, detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertDone(result)  # addSubIssue sets the parent and the read-back sees it
        self.assertEqual(101, result.final["rest_issues"]["102"]["parent"])
        again = with_issues(self.issue(101, "Bug", TWO), self.issue(102, "Task", [UNIT_ALPHA], parent=None),
                            bb_rules=[{"call": "sub", "nth": 1, "after": "noop"}])
        shutil.rmtree(self.tmpdir)
        os.makedirs(self.tmpdir)
        self.previous_run(entries, [101, 102], exit_code=3)
        noop = self.go(again, detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertEqual(3, noop.code, noop.err)
        self.assertIn("baseline-bugs: #102 Parent is none, expected #101", noop.errors)

    def test_a_wrong_type_or_milestone_of_a_recovered_issue_is_not_edited_and_is_exit_3(self):
        self.previous_run([self.entry("Bug", TWO)], [101], exit_code=0)
        bug = existing(101, "Task", ["stream:tools", "tooling", "bug"], body=marked("Bug", "unit", TWO),
                       milestone="Other")
        result = self.go(with_issues(bug), detail=self.trimmed(tests=TWO))
        self.assertEqual(3, result.code, result.err)
        self.assertIn("baseline-bugs: #101 Type is Task, expected Bug", result.errors)
        self.assertIn("baseline-bugs: #101 Milestone is Other, expected MVP", result.errors)
        self.assertEqual([], [c for c in result.calls if c[0] in ("issue", "project")])

    def test_a_created_issue_whose_body_lacks_its_marker_is_exit_3(self):
        self.previous_run([self.entry("Bug", TWO)], [101], exit_code=0)
        result = self.go(with_issues(self.issue(101, "Bug", [], body="nothing")), detail=self.trimmed(tests=TWO))
        self.assertEqual(3, result.code, result.err)
        self.assertRegex(result.err, r"#101 doesn't hold the marker of")

    def test_an_unresolved_entry_is_never_filed_and_is_adopted_only_when_its_marker_is_found(self):
        first = self.interrupted({"call": "create", "nth": 1, "after": "sleep:60"}, '["issue", "create"', "101")
        self.assertEqual(130, first.code, first.err)
        final = first.final
        final["bb_rules"] = []  # the reruns' creates don't sleep
        os.remove(os.path.join(first.folder, "state.json")) if os.path.exists(os.path.join(first.folder, "state.json")) \
            else None
        gone = copy.deepcopy(final)
        gone["rest_issues"].pop("101")
        gone["items"] = [i for i in gone["items"] if i["content"].get("number") != 101]
        os.makedirs(os.path.join(first.folder, "state.json"), exist_ok=True)  # an unwritable state file changes nothing
        refused = self.again(first, gone, detail=self.trimmed(tests=TWO))
        self.assertEqual(3, refused.code, refused.err)
        self.assertRegex(refused.err, r'"Baseline: unit fails on main \(2 tests\)" may have been created; search the '
                         r"repository for <!-- baseline-bug row=unit test=suite.Cases.test_alpha -->, then delete .*journal-1.json to file it again")
        self.assertEqual(1, len(self.creates(first)) + len(self.creates(refused)))
        # Only the Bug, whose create was cut off after its Iteration line, is unresolved; the Tasks never reached theirs.
        self.assertEqual(1, refused.err.count("may have been created"), refused.err)
        os.rmdir(os.path.join(first.folder, "state.json"))
        adopted = self.again(first, final, detail=self.trimmed(tests=TWO))
        # The Bug is adopted (its marker is found) and finished; the two Tasks were never attempted and are filed under it.
        self.assertDone(adopted)
        self.assertEqual(1, len([c for c in self.creates(first) + self.creates(adopted)
                                 if self.option(c, "--type") == ["Bug"]]))
        self.assertEqual([["101"], ["101"]], [self.option(c, "--parent") for c in self.creates(adopted)])
        item = next(i for i in adopted.final["items"] if i["content"].get("number") == 101)
        self.assertEqual(("Todo", "MVP3"), (item.get("status"), item.get("iteration")))
        self.assertTrue(adopted.lines[0].startswith("unit: #101 filed;"), adopted.out)

    def test_a_create_that_prints_no_url_leaves_the_entry_unresolved(self):
        state = self.two_run([{"call": "create", "nth": 1, "after": "no_url"}])
        first = self.go(state, detail=self.trimmed(tests=TWO))
        self.assertEqual(3, first.code, first.err)
        self.assertRegex(first.err, r"new-issue exited 3 on entry 1")
        gone = copy.deepcopy(first.final)
        gone["rest_issues"].pop("101")
        gone["bb_rules"] = []
        second = self.again(first, gone, detail=self.trimmed(tests=TWO))
        self.assertEqual(3, second.code)
        self.assertIn("may have been created", second.err)
        self.assertEqual(1, len(self.creates(first)) + len(self.creates(second)))

    def test_a_child_exit_2_on_its_first_entry_leaves_every_entry_fileable_on_the_rerun(self):
        state = with_issues()
        state["repo_labels"] = ["bug", "tooling"]  # stream:tools is missing: new-issue refuses the first entry (exit 2)
        first = self.go(state, detail=self.trimmed(tests=TWO))
        self.assertEqual(3, first.code, first.err)
        self.assertRegex(first.err, r'new-issue exited 2 on entry 1 \("Baseline: unit fails on main \(2 tests\)"\): '
                         r"new-issue: label stream:tools does not exist")
        self.assertEqual([], self.creates(first))
        fixed = copy.deepcopy(first.final)
        fixed.pop("repo_labels")
        second = self.again(first, fixed, detail=self.trimmed(tests=TWO))
        self.assertDone(second)
        self.assertEqual(3, len(self.creates(second)))

    def test_a_rate_limit_on_a_status_edit_after_a_created_line_is_75_and_the_rerun_finishes_that_issue(self):
        for text in ("", "gh: API rate limit exceeded for user"):
            with self.subTest(text=text):
                self.tearDown_folder()
                rule = {"call": "edit", "nth": 3, "exit": 75 if not text else 1, "stderr": text}
                first = self.go(self.two_run([rule]), detail=self.trimmed(tests=TWO))
                self.assertEqual(75, first.code, (first.out, first.err))
                self.assertRegex(first.err, r"baseline-bugs: rate limited; state saved in .*state\.json; rerun to resume")
                with open(os.path.join(first.folder, "state.json")) as f:
                    self.assertTrue(json.load(f)["resumable"])
                final = first.final
                final["bb_rules"] = []
                second = self.again(first, final, detail=self.trimmed(tests=TWO))
                self.assertDone(second)
                self.assertEqual([], self.creates(second))
                item = next(i for i in second.final["items"] if i["content"].get("number") == 103)
                self.assertEqual(("Todo", "MVP3"), (item.get("status"), item.get("iteration")))

    def test_a_rate_limit_in_a_recovery_finishing_call_is_75_and_the_rerun_finishes_it(self):
        self.previous_run([self.entry("Bug", TWO)], [101], exit_code=3)
        state = with_issues(self.issue(101, "Bug", TWO, status=None, iteration=None, on_board=False),
                            created=(201, 202, 203), bb_rules=[{"call": "edit", "nth": 1, "exit": 75, "stderr": ""}])
        first = self.go(state, detail=self.trimmed(tests=TWO))
        self.assertEqual(75, first.code, first.err)
        final = first.final
        final["bb_rules"] = []
        second = self.again(first, final, detail=self.trimmed(tests=TWO))
        self.assertDone(second)
        item = next(i for i in second.final["items"] if i["content"].get("number") == 101)
        self.assertEqual(("Todo", "MVP3"), (item.get("status"), item.get("iteration")))

    def test_a_rate_limit_on_a_create_is_75_the_entry_is_unresolved_and_refused_or_adopted_on_the_rerun(self):
        rule = {"call": "create", "nth": 3, "exit": 75, "stderr": ""}  # the second Task's create
        first = self.go(self.two_run([rule]), detail=self.trimmed(tests=TWO))
        self.assertEqual(75, first.code, (first.out, first.err))
        refused = self.again(first, dict(first.final, bb_rules=[]), detail=self.trimmed(tests=TWO))
        self.assertEqual(3, refused.code, refused.err)
        self.assertIn("may have been created", refused.err)
        self.assertEqual([], self.creates(refused))
        exists = copy.deepcopy(first.final)
        exists["bb_rules"] = []
        record, item = existing(103, "Task", ["stream:tools", "tooling"], body=marked("Task", "unit", [UNIT_BETA]),
                                parent=101, status="Todo")
        exists["rest_issues"]["103"], exists["items"] = record, exists["items"] + [item]
        adopted = self.again(first, exists, detail=self.trimmed(tests=TWO))
        self.assertDone(adopted)
        self.assertEqual([], self.creates(adopted))

    def test_a_rate_limited_create_that_printed_its_url_is_75_and_the_rerun_finishes_that_issue(self):
        for code, text in ((75, ""), (1, "gh: API rate limit exceeded for user")):
            with self.subTest(code=code):
                self.tearDown_folder()
                rule = {"call": "create", "nth": 1, "after": "limit:%d" % code, "stderr": text}
                first = self.go(self.two_run([rule]), detail=self.trimmed(tests=TWO))
                self.assertEqual(75, first.code, (first.out, first.err))
                self.assertEqual(["issue", "create"], first.calls[-1][:2])  # the child made no call after it
                with open(os.path.join(first.folder, "state.json")) as f:
                    self.assertTrue(json.load(f)["resumable"])
                second = self.again(first, dict(first.final, bb_rules=[]), detail=self.trimmed(tests=TWO))
                self.assertDone(second)
                self.assertEqual(1, len(self.creates(first)))  # the Bug, once across both runs
                self.assertEqual([["101"], ["101"]], [self.option(c, "--parent") for c in self.creates(second)])
                item = next(i for i in second.final["items"] if i["content"].get("number") == 101)
                self.assertEqual(("Todo", "MVP3"), (item.get("status"), item.get("iteration")))


class BugTests(Base):
    """Criterion 3: the Bug's entry and body, and `Test added in`."""

    def test_the_bug_is_created_through_new_issue_with_the_template_fields(self):
        evidence = self.evidence_copy("unit.log", "\n".join("line %d fails %s" % (n, UNIT_ALPHA) for n in range(100)))
        result = self.go(detail=self.trimmed(tests=[UNIT_ALPHA], evidence=evidence))
        self.assertDone(result)
        bug, sha = self.creates(result)[0], MAIN["detail"]["main_sha"]
        self.assertEqual((["Bug"], ["MVP"], ["stream:tools", "tooling", "bug"]), (
            self.option(bug, "--type"), self.option(bug, "--milestone"), self.option(bug, "--label")))
        self.assertEqual(["Baseline: unit fails on main (1 tests)"], self.option(bug, "--title"))
        self.assertNotIn("--parent", bug)
        text = self.body(result, 101)
        for line in ("Row unit fails on main at %s." % sha, "1. At %s, run: `x`" % sha, "Row unit passes.",
                     "- " + UNIT_ALPHA, "main " + sha, marked("Bug", "unit", [UNIT_ALPHA]).strip()):
            self.assertIn(line, text)
        fenced = text.split("```\n")[1].splitlines()
        self.assertEqual(60, len(fenced))
        added = git(self.kit, "log", "-S" + UNIT_ALPHA, "--reverse", "--format=%H", sha).split()[0]
        self.assertIn("Test added in: %s (the commit that added this test, not the commit that broke it)" % added, text)
        self.assertNotIn("introduced", text)

    def test_each_test_gets_its_own_commit_and_a_substring_name_reports_the_other_tests_commit(self):
        result = self.go(detail=self.trimmed(tests=ALL4))
        self.assertDone(result)
        text, sha = self.body(result, 101), MAIN["detail"]["main_sha"]
        found = {test: git(self.kit, "log", "-S" + test, "--reverse", "--format=%H", sha).split()[0] for test in ALL4}
        self.assertEqual(4, len(set(found.values())) + 1)  # alpha, beta and the shared one of case and case_more
        self.assertEqual(found[CASE], found[CASE_MORE])  # -S matches a substring: the documented behavior
        for test, commit in found.items():
            self.assertIn("- %s: Test added in: %s (" % (test, commit), text)

    def test_a_name_no_commit_adds_is_not_found_and_exit_2(self):
        result = self.go(detail=self.detail(["trx"]))
        self.assertDone(result, 2)
        self.assertIn("Test added in: not found", self.body(result, 101))
        self.assertIn("; Test added in not found for " + TRX, result.lines[0])

    def test_a_missing_report_is_reported_not_guessed_and_exit_2(self):
        folder = self.evidence_copy("other.log", "x")
        os.remove(os.path.join(folder, "unit.log"))
        result = self.go(detail=self.trimmed(tests=[UNIT_ALPHA], evidence=folder))
        self.assertDone(result, 2)
        why = "excerpt unavailable: it is missing, not a file or too large"
        self.assertIn(why, self.body(result, 101))
        self.assertIn("; " + why, result.lines[0])

    def test_a_failing_git_log_is_exit_3_and_nothing_is_created(self):
        shim = os.path.join(self.tmp, "gitbin")
        os.makedirs(shim)
        with open(os.path.join(shim, "git"), "w") as f:
            f.write('#!/bin/sh\ncase "$*" in *" log "*) echo broken >&2; exit 128;; esac\nexec /usr/bin/git "$@"\n')
        os.chmod(os.path.join(shim, "git"), 0o755)
        result = self.go(detail=self.trimmed(tests=TWO), bin_extra=shim)
        self.assertEqual((3, []), (result.code, self.creates(result)))
        self.assertIn("baseline-bugs: git log failed (exit 128)", result.errors)


class TaskTests(Base):
    """Criterion 4: one Task per test, as a sub-issue, from the Task template."""

    def test_two_tests_make_two_tasks_under_the_bug_with_the_template_lines(self):
        result = self.go(detail=self.trimmed(tests=TWO))
        self.assertDone(result)
        tasks, sha = self.creates(result)[1:], MAIN["detail"]["main_sha"]
        self.assertEqual([["101"], ["101"]], [self.option(task, "--parent") for task in tasks])
        self.assertEqual([["Task"], ["Task"]], [self.option(task, "--type") for task in tasks])
        text = self.body(result, 102)
        for line in ("suite.Cases.test_alpha passes on main",
                     "- [ ] 1. Given main at %s, when suite.Cases.test_alpha runs before the fix, then it fails as recorded "
                     "(red first)." % sha,
                     "- [ ] 2. Given the fix, when its diff is read, then no assertion is weakened, skipped or deleted.",
                     "- [ ] 3. Given the fix on its branch, when row unit runs, then the row passes.",
                     "- Lane: Standard", "- Budget: 60 minutes", "- Branch: one branch from main",
                     "- Source: baseline-bugs, main " + sha, marked("Task", "unit", [UNIT_ALPHA]).strip()):
            self.assertIn(line, text)
        self.assertIn("The developer implements these criteria and does not tick them.", text)
        self.assertIn("QA ticks a box only after independently validating that criterion", text)

    def test_a_task_under_a_cited_bug_names_that_bug(self):
        result = self.go(with_issues(self.issue(60, "Bug", [UNIT_ALPHA])), detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertDone(result)
        self.assertEqual([["60"]], [self.option(c, "--parent") for c in self.creates(result)])

    def test_a_template_without_its_block_is_exit_1_before_any_call(self):
        path = os.path.join(self.kit, ".process", "templates", "task-issue.md")
        with open(path, "w") as f:
            f.write("# Task template\n\nNo block here.\n")
        result = self.go(detail=self.trimmed(tests=TWO))
        self.assertEqual((1, []), (result.code, result.calls))
        self.assertRegex(result.err, r"baseline-bugs: \.process/templates/task-issue\.md can't be used: it has no fenced")


class LabelTests(Base):
    """Criterion 5: the stream from the manifest, the area labels from the newest open Bug of that stream."""

    def labels_of(self, test, flags=None, issues=(), **options):
        state = with_issues(*issues, **(flags or {}))
        result = self.go(state, detail=self.trimmed(row="vitest", tests=[test], rows=[]), **options)
        return result, self.option(self.creates(result)[0], "--label")

    def test_a_mapped_file_takes_its_stream_and_reports_a_missing_area_label(self):
        result, labels = self.labels_of(MONEY)
        self.assertEqual(["stream:commerce", "bug"], labels)
        self.assertEqual(2, result.code, result.err)
        self.assertIn("; no area label (no open Bug in stream:commerce)", result.lines[0])

    def test_the_manifest_files_are_made_relative_to_the_base_and_normalized(self):
        for name, test in {"a messy path": "./web//src/server/money.test.ts > adds", "a plain one": MONEY,
                           "a file outside the base": "other/src/server/money.test.ts > adds",
                           "an unmapped file": "web/src/unmapped.test.ts > adds", "a .NET name": "Shop.Cart.Total"}.items():
            with self.subTest(case=name):
                self.tearDown_folder()
                result, labels = self.labels_of(test, flags={})
                self.assertEqual(("stream:commerce" if "money" in test and "other/" not in test else "stream:tools"),
                                 labels[0], (name, result.out))

    def test_the_base_comes_from_project_json(self):
        self.project(streamTests={"manifest": "tests/stream-manifest.json", "pathBase": "elsewhere"})
        result, labels = self.labels_of(MONEY)
        self.assertEqual("stream:tools", labels[0])  # the file is no longer under the base, so the default

    def test_the_area_labels_are_the_newest_open_bugs_of_the_same_stream(self):
        newer = existing(55, "Bug", ["bug", "stream:tools", "docs", "ignored-label"], body="newer")
        result, labels = self.labels_of(UNIT_ALPHA, issues=[newer])
        self.assertEqual(["stream:tools", "docs", "bug"], labels)

    def test_a_newest_open_bug_with_no_area_label_is_reported_by_number_and_exit_2(self):
        # The other suffix, no open Bug in the stream, is test_a_mapped_file_takes_its_stream_and_reports_a_missing_area_label's.
        newer = existing(55, "Bug", ["bug", "stream:tools", "ignored-label"], body="newer")
        result, labels = self.labels_of(UNIT_ALPHA, issues=[newer])
        self.assertEqual(2, result.code, (result.out, result.err))
        self.assertEqual(["stream:tools", "bug"], labels)
        self.assertIn("; no area label (#55, the newest open Bug in stream:tools, has none)", result.lines[0])

    def test_a_row_with_two_streams_gets_two_bugs(self):
        path = self.trimmed(row="vitest", tests=[MONEY, OTHER], rows=[])
        result = self.go(with_issues(existing(60, "Bug", ["bug", "stream:commerce", "commerce"], body="newest")),
                         detail=path)
        self.assertDone(result)
        bugs = [c for c in self.creates(result) if self.option(c, "--type") == ["Bug"]]
        self.assertEqual([["stream:commerce", "commerce", "bug"], ["stream:tools", "tooling", "bug"]],
                         [self.option(c, "--label") for c in bugs])
        self.assertEqual(1, len(result.lines) - 1)


def field_with(open_iterations, completed=()):
    """An Iteration field from (title, start offset in days, duration) entries, listed as given."""
    def entry(item):
        title, first, days = item
        start = datetime.date.today() + datetime.timedelta(days=first)
        return {"id": "it_" + title, "title": title, "startDate": start.isoformat(), "duration": days}
    return {"id": "PVTIF_test_iteration", "configuration": {"iterations": [entry(i) for i in open_iterations],
                                                            "completedIterations": [entry(i) for i in completed]}}


class PlacementTests(Base):
    """Criterion 6: status Todo, the iteration current + 2 computed at run time, every field read back."""

    def expected_iteration(self, field, **options):
        state = with_issues(**options)
        state["iteration_field"] = field
        result = self.go(state, detail=self.trimmed(tests=[UNIT_ALPHA]))
        return result

    def test_the_current_iteration_plus_two_comes_from_the_field_at_run_time(self):
        week = lambda *names: [(name, 14 * n, 14) for n, name in enumerate(names)]
        cases = {"today on a start day": (week("A", "B", "C", "D"), (), "C"),
                 "today on an end day": ([("A", -14, 14), ("B", 0, 14), ("C", 14, 14), ("D", 28, 14)], (), "D"),
                 "an unsorted configuration": ([("D", 42, 14), ("B", 14, 14), ("A", 0, 14), ("C", 28, 14)], (), "C"),
                 "a completed iteration counted": ([("M1", -7, 14), ("M3", 21, 14), ("M4", 35, 14)],
                                                   [("M2", 7, 14)], "M3")}
        for name, (open_ones, completed, title) in cases.items():
            with self.subTest(case=name):
                self.tearDown_folder()
                result = self.expected_iteration(field_with(open_ones, completed))
                self.assertDone(result)
                self.assertIn("iteration %s;" % title, result.lines[-1])
                item = next(i for i in result.final["items"] if i["content"].get("number") == 101)
                self.assertEqual(("Todo", title), (item.get("status"), item.get("iteration")))

    def test_too_few_iterations_or_none_current_is_exit_1_before_any_create(self):
        for name, (field, text) in {"one iteration after the current one": (field_with([("A", -7, 14), ("B", 7, 14)]),
                                                                             "fewer than two iterations after"),
                                    "no current iteration": (field_with([("A", -60, 14), ("B", -40, 14)]),
                                                             "is in no iteration")}.items():
            with self.subTest(case=name):
                self.tearDown_folder()
                result = self.expected_iteration(field)
                self.assertEqual((1, []), (result.code, self.creates(result)))
                self.assertEqual(1, len(result.calls))  # only query 1
                self.assertIn(text, result.err)

    def test_a_cited_bug_in_another_iteration_or_status_is_exit_3_and_gets_no_task(self):
        for name, (fields, line) in {"another iteration": ({"iteration": "MVP2"}, "#60 Iteration is MVP2, expected MVP3"),
                                     "another status": ({"status": "In Progress"},
                                                        "#60 Status is In Progress, expected Todo")}.items():
            with self.subTest(case=name):
                self.tearDown_folder()
                result = self.go(with_issues(self.issue(60, "Bug", [UNIT_ALPHA], **fields)),
                                 detail=self.trimmed(tests=[UNIT_ALPHA]))
                self.assertEqual(3, result.code, result.err)
                self.assertIn("baseline-bugs: " + line, result.errors)
                self.assertEqual([], self.creates(result))

    def test_a_found_task_in_another_iteration_is_exit_3_naming_it(self):
        state = with_issues(self.issue(60, "Bug", [UNIT_ALPHA]), self.issue(61, "Task", [UNIT_ALPHA], parent=60,
                                                                               iteration="MVP2"))
        result = self.go(state, detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertEqual(3, result.code, result.err)
        self.assertIn("baseline-bugs: #61 Iteration is MVP2, expected MVP3", result.errors)
        self.assertIn("; placement: #61 Iteration is MVP2", result.lines[0])

    def test_a_cited_bug_or_found_task_missing_its_stream_or_area_label_is_exit_3_naming_its_labels(self):
        cases = {"a cited Bug with only the bug label": (
                     [self.issue(60, "Bug", [UNIT_ALPHA], labels=["bug"]),
                      self.issue(61, "Task", [UNIT_ALPHA], parent=60)],
                     "#60 Labels is bug, expected bug, stream:tools, tooling"),
                 "a found Task with no labels": (
                     [self.issue(60, "Bug", [UNIT_ALPHA]), self.issue(61, "Task", [UNIT_ALPHA], parent=60, labels=[])],
                     "#61 Labels is none, expected stream:tools, tooling")}
        for name, (issues, line) in cases.items():
            with self.subTest(case=name):
                self.tearDown_folder()
                result = self.go(with_issues(*issues), detail=self.trimmed(tests=[UNIT_ALPHA]))
                self.assertEqual(3, result.code, (result.out, result.err))
                self.assertIn("baseline-bugs: " + line, result.errors)
                self.assertIn("; placement: " + line.split(", expected")[0], result.lines[0])

    def test_a_filed_issue_whose_read_back_iteration_differs_is_exit_3_naming_it(self):
        result = self.go(with_issues(iteration_noop=True), detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertEqual(3, result.code, result.err)
        self.assertIn("#101", result.err)
        self.assertIn("Iteration is none (backlog), expected MVP3", result.err)


class OutputTests(Base):
    """Criterion 7: one line per row naming every Bug and Task, and the baseline line."""

    def test_a_filed_a_cited_and_a_mixed_row_each_print_one_line(self):
        sha = MAIN["detail"]["main_sha"]
        filed = self.go(detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertEqual("unit: #101 filed; Tasks #102; baseline (fails on main %s): %s — #101" % (sha, UNIT_ALPHA),
                         filed.lines[0])
        self.tearDown_folder()
        cited = self.go(with_issues(self.issue(60, "Bug", [UNIT_ALPHA]), self.issue(61, "Task", [UNIT_ALPHA],
                                                                                    parent=60)),
                        detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertEqual("unit: #60 cited; Tasks #61; baseline (fails on main %s): %s — #60" % (sha, UNIT_ALPHA),
                         cited.lines[0])
        self.tearDown_folder()
        state = with_issues(existing(60, "Bug", ["bug", "stream:commerce", "commerce"],
                                     body=marked("Bug", "vitest", [MONEY])))
        mixed = self.go(state, detail=self.trimmed(row="vitest", tests=[MONEY, OTHER], rows=[]))
        self.assertDone(mixed)
        self.assertEqual(2, len(mixed.lines), mixed.out)
        self.assertRegex(mixed.lines[0], r"^vitest: #60 cited, #\d+ filed; Tasks #\d+, #\d+; baseline \(fails on main %s\): "
                         r"%s, %s — #60, #\d+$" % (sha, re.escape(MONEY), re.escape(OTHER)))

    def test_a_name_with_a_newline_prints_as_one_escaped_line(self):
        name = "suite.Cases.x\nINJECTED"
        result = self.go(detail=self.trimmed(tests=[name]))
        self.assertEqual(2, len(result.lines), result.out)
        self.assertIn("suite.Cases.x\\nINJECTED", result.lines[0])


class ShortOutputTests(Base):
    """Criterion 12: at most 40 stdout lines, stderr capped, detail in files."""

    def many_rows(self, count, iteration="MVP3"):
        rows = ["r%d" % n for n in range(count)]
        self.project(matrix=[{"id": row, "command": ["x"], "failures": {"parser": "unittest", "path": row + ".log"}}
                             for row in rows])
        issues = []
        for n, row in enumerate(rows):
            issues.append(self.issue(1000 + n, "Bug", ["t%d" % n], row=row, iteration=iteration))
            issues.append(self.issue(2000 + n, "Task", ["t%d" % n], row=row, parent=1000 + n))
        detail = copy.deepcopy(MAIN["detail"])
        detail["rows"] = [{"id": row, "verdict": "BASELINE", "tests": ["t%d" % n], "reason": None, "recorded": "FAIL",
                           "bugs": {"t%d" % n: None}} for n, row in enumerate(rows)]
        path = os.path.join(self.tmp, "many.json")
        with open(path, "w") as f:
            json.dump(detail, f)
        return with_issues(*issues), path

    def test_45_rows_print_40_lines_with_the_overflow_line(self):
        state, path = self.many_rows(45)
        result = self.go(state, detail=path)
        self.assertEqual(40, len(result.lines), result.out)
        self.assertRegex(result.lines[38], r"^baseline-bugs: 7 more lines, see .*detail\.json$")
        self.assertTrue(result.lines[0].startswith("r0: #1000 cited; Tasks #2000;"), result.lines[0])
        self.assertTrue(os.path.exists(os.path.join(result.folder, "detail.json")))

    def test_45_placement_mismatches_print_40_stderr_lines_and_the_rest_goes_to_a_log(self):
        state, path = self.many_rows(45, iteration="MVP2")
        result = self.go(state, detail=path)
        self.assertEqual(3, result.code)
        self.assertEqual(40, len(result.errors), result.err)
        self.assertRegex(result.errors[-1], r"^baseline-bugs: 6 more lines, see .*errors\.log$")
        with open(os.path.join(result.folder, "errors.log")) as f:
            self.assertEqual(45, len(f.read().splitlines()))

    def test_the_childs_output_never_reaches_stdout(self):
        result = self.go(detail=self.trimmed(tests=[UNIT_ALPHA]))
        self.assertNotIn("Created #", result.out + result.err)
        out = os.path.join(result.folder, "new-issue-1.out")
        self.assertTrue(os.path.exists(out), os.listdir(result.folder) if os.path.isdir(result.folder) else "no folder")
        with open(out) as f:
            self.assertIn("Created #101", f.read())


class OptInTests(Base):
    """Criterion 10: without this task's keys the capability is off, one line, exit 0, no gh or git call."""

    def write_project(self, found):
        with open(os.path.join(self.kit, ".process", "project.json"), "w") as f:
            json.dump(found, f)

    def full(self):
        with open(os.path.join(self.kit, ".process", "project.json")) as f:
            return json.load(f)

    def test_a_minimal_project_names_the_first_missing_key(self):
        full = self.full()
        self.write_project({"name": "minimal", "owners": full["owners"], "labels": {"type": ["bug"]},
                            "matrix": [{"id": "unit", "command": ["x"]}]})
        result = self.go()
        self.assertEqual((0, ["baseline-bugs: baselineBugs is missing from project.json; the capability is off"], [], []),
                         (result.code, result.lines, result.errors, result.calls))

    def test_each_missing_key_is_named_and_nothing_is_called(self):
        for key in NEW_KEYS:
            with self.subTest(key=key):
                self.write_project(self.original)
                found, path = self.full(), key.split(".")
                holder = found
                for part in path[:-1]:
                    holder = holder[part]
                del holder[path[-1]]
                self.write_project(found)
                result = self.go()
                self.assertEqual((0, ["baseline-bugs: %s is missing from project.json; the capability is off" % key], []),
                                 (result.code, result.lines, result.calls))

    def test_a_present_key_of_the_wrong_type_is_exit_1_not_an_opt_out(self):
        edits = {"baselineBugs.taskBudgetMinutes": ("60", "a positive whole number"),
                 "labels.streamDefault": ("stream:nowhere", "one of labels.stream"),
                 "baselineBugs.status": ("Nowhere", "one of tracker.statuses"),
                 "scripts.newIssue": ("/abs/new-issue.sh", "a relative path with no .. part"),
                 "baselineBugs.milestone": (5, "a non-empty string")}
        for key, (value, what) in edits.items():
            with self.subTest(key=key):
                self.write_project(self.original)
                found = self.full()
                holder = found
                parts = key.split(".")
                for part in parts[:-1]:
                    holder = holder[part]
                holder[parts[-1]] = value
                self.write_project(found)
                result = self.go()
                self.assertEqual((1, [], []), (result.code, result.lines, result.calls))
                self.assertEqual(["baseline-bugs: project.json's %s must be %s" % (key, what)], result.errors)

    def setUp(self):
        super().setUp()
        self.original = self.full()


class ProjectValueTests(Base):
    """Criterion 9: every value from project.json, looked up once, and the schema describes each new key."""

    OTHER = "other-org/other-repo"

    def other_project(self):
        tracker = dict(self.full_project()["tracker"], owner="other-org", number=9, statusField="Stage",
                       iterationField="Sprint")
        return self.project(repository={"host": "github", "slug": self.OTHER, "defaultBranch": "main"}, tracker=tracker)

    def full_project(self):
        with open(os.path.join(self.kit, ".process", "project.json")) as f:
            return json.load(f)

    def other_world(self, issues=(), **flags):
        """world() with this repository's name for every issue, item and URL, and the Status field called Stage."""
        state = world(issues, **flags)
        state["fields"] = [dict(f, name="Stage") if f["name"] == "Status" else f for f in state["fields"]]
        return json.loads(json.dumps(state).replace(SLUG, self.OTHER).replace(NAME, "other-repo"))

    def test_every_call_carries_the_projects_own_names_and_a_recovered_issue_is_finished_with_them(self):
        self.other_project()
        entry = self.entry("Bug", [UNIT_ALPHA, UNIT_BETA])
        self.previous_run([entry], [101], exit_code=3)
        bug = self.issue(101, "Bug", [UNIT_ALPHA, UNIT_BETA], status=None, iteration=None, on_board=False)
        state = self.other_world([bug], created=(201, 202, 203, 204))
        result = self.go(state, detail=self.trimmed(tests=[UNIT_ALPHA, UNIT_BETA, CASE]))
        self.assertDone(result)
        text = json.dumps(result.calls)
        for literal in ("example-org", "example-repo", '"Status"', '"Iteration"', "statusField=Status",
                        "iterationField=Iteration"):
            self.assertNotIn(literal, text, literal)
        graphql = [c for c in result.calls if c[:2] == ["api", "graphql"]]
        self.assertTrue(graphql)
        for call in graphql:
            pairs = dict(item.split("=", 1) for item in call[4:] if "=" in item and item not in ("-f", "-F"))
            for key, value in {"statusField": "Stage", "iterationField": "Sprint", "owner": "other-org"}.items():
                if key in pairs and key != "owner":
                    self.assertEqual(value, pairs[key], call[:3])
        adds = [c for c in result.calls if c[:2] == ["project", "item-add"]]
        self.assertTrue(adds and all(c[2:5] == ["9", "--owner", "other-org"] for c in adds), adds)
        self.assertTrue(all(self.OTHER in c for c in self.creates(result)))
        # The parent looks up both fields, and the child verifies the Iteration field.
        self.assertEqual(1, len(self.graphql(result, "ProjectV2SingleSelectField")))
        self.assertEqual(2, len(self.graphql(result, "ProjectV2IterationField")))
        self.assertEqual([], [c for c in result.calls if c[:2] in (["project", "item-list"], ["project", "view"],
                                                                     ["project", "field-list"])])
        item = next(i for i in result.final["items"] if i["content"].get("number") == 101)
        self.assertEqual(("Todo", "MVP3"), (item.get("status"), item.get("iteration")))

    def test_each_new_key_is_optional_and_described_in_the_schema(self):
        with open(os.path.join(REPO, ".process", "project.schema.json")) as f:
            schema = json.load(f)
        with open(os.path.join(REPO, ".process", "project.json")) as f:
            project = json.load(f)
        found = {"baselineBugs." + key: schema["properties"]["baselineBugs"]["properties"][key]
                 for key in ("milestone", "status", "bugKind", "taskKind", "bugTemplate", "taskTemplate", "taskLane",
                             "taskBudgetMinutes")}
        found.update({"labels.streamDefault": schema["properties"]["labels"]["properties"]["streamDefault"],
                      "scripts.newIssue": schema["properties"]["scripts"]["properties"]["newIssue"],
                      "streamTests.manifest": schema["properties"]["streamTests"]["properties"]["manifest"],
                      "streamTests.pathBase": schema["properties"]["streamTests"]["properties"]["pathBase"]})
        for key, entry in found.items():
            with self.subTest(key=key):
                self.assertTrue(entry.get("description"), key)
                self.assertIn(entry["type"], ("string", "integer"))
                holder = project
                for part in key.split("."):
                    holder = holder[part]
                self.assertIsInstance(holder, str if entry["type"] == "string" else int)
        for top in ("baselineBugs", "streamTests", "scripts"):
            self.assertNotIn(top, schema["required"])  # each new key is optional
        self.assertEqual({"labels", "matrix", "name", "owners"}, set(schema["required"]))
        self.assertLessEqual(set(NEW_KEYS) - {"baselineBugs", "tracker.iterationField", "baselineCompare"}, set(found))
        self.assertIn(project["labels"]["streamDefault"], project["labels"]["stream"])
        self.assertIn(project["baselineBugs"]["status"], [s["name"] for s in project["tracker"]["statuses"]])


def bound(S, M, R, C, B, T, K=1, P=0, I=1):
    """The docstring's most gh calls of one run."""
    return (math.ceil((2 + S + 2 * M + R) / 20) + P + math.ceil(C / 20) + 8 * R + math.ceil(R / 20)
            + 10 * B + 11 * T + (B + T) * (math.ceil(K / 100) - 1) + (math.ceil(I / 100) if B else 0)
            + int(B + T > 0))


class GhUseTests(Base):
    """Criterion 11: the gh call path, the bound, and the rate limit."""

    def test_the_representative_run_makes_the_documented_number_of_calls(self):
        result = self.go(detail=self.trimmed(tests=TWO))
        self.assertDone(result)
        self.assertEqual(bound(S=1, M=2, R=0, C=0, B=1, T=2), len(result.calls))
        self.assertEqual(35, len(result.calls))
        for call in result.calls:
            self.assertNotIn(call[:2], (["project", "item-list"], ["project", "view"], ["project", "field-list"]))

    def test_the_worst_case_fixture_makes_exactly_the_formulas_calls(self):
        names = ["suite.Many.test_%02d" % n for n in range(21)]
        bug = self.issue(60, "Bug", names)
        found = [self.issue(70 + n, "Task", [names[n]], parent=60) for n in range(18)]
        recovered_entry = self.entry("Task", [names[18]], parent={"number": 60})
        self.previous_run([recovered_entry], [95], exit_code=3)
        task = self.issue(95, "Task", [names[18]], parent=None, status=None, iteration=None, on_board=False)
        decoys = [self.issue(300 + n, "Bug", [], body="a %s b\n" % SCRIPT.marker("Bug", "unit", names[0]))
                  for n in range(119)]
        state = with_issues(bug, task, *found, *decoys, created=(201, 202, 203),
                            milestones=[{"title": "M%d" % n, "state": "open"} for n in range(149)] + [
                                {"title": "MVP", "state": "open"}])
        result = self.go(state, detail=self.trimmed(tests=names))
        self.assertDone(result)
        self.assertEqual(2, len(self.creates(result)))
        self.assertEqual(bound(S=1, M=21, R=1, C=19, B=0, T=2, K=150, P=1), len(result.calls), [c[:3] for c in result.calls])
        self.assertEqual(1, len(self.graphql(result, "ProjectV2SingleSelectField")))
        self.assertEqual(2, len(self.graphql(result, "ProjectV2IterationField")))

    def test_a_failed_or_refused_entry_costs_no_more_than_the_bound(self):
        limit = bound(S=1, M=2, R=0, C=0, B=1, T=2)
        cases = {"the child's validation refused (milestone not found)": (dict(milestones=[]), 3),
                 "the Bug's create failing with no URL": (dict(bb_rules=[{"call": "create", "nth": 1, "exit": 1,
                                                                          "stderr": "boom"}]), 5),
                 "a partial create": (dict(fail_issue_create_after_url=True), 6),
                 "a rate limit on the second Task's Status edit": (dict(bb_rules=[
                     {"call": "edit", "nth": 3, "exit": 75, "stderr": ""}]), 31)}
        for name, (flags, count) in cases.items():
            with self.subTest(case=name):
                self.tearDown_folder()
                result = self.go(with_issues(**flags), detail=self.trimmed(tests=TWO))
                self.assertEqual(count, len(result.calls), [c[:3] for c in result.calls])
                self.assertLessEqual(len(result.calls), limit)
                self.assertNotEqual(0, result.code)

    def test_a_rate_limit_in_the_first_query_ends_the_run_with_no_further_call(self):
        for text, code in (("", 75), ("API rate limit already exceeded for user", 1)):
            with self.subTest(text=text):
                self.tearDown_folder()
                state = with_issues(bb_rules=[{"call": "one", "nth": 1, "exit": code, "stderr": text}])
                result = self.go(state, detail=self.trimmed(tests=TWO))
                self.assertEqual(75, result.code, result.err)
                self.assertEqual(1, len(result.calls))
                self.assertRegex(result.err, r"^baseline-bugs: rate limited; state saved in .*state\.json; rerun to resume")


class ExitCodeTests(Base):
    """Criterion 13: exit codes; a call that fails or answers in the wrong shape is exit 3."""

    def test_malformed_gh_answers_are_exit_3_and_nothing_is_created(self):
        for name, flags in {"a GraphQL answer with no data": dict(bb_raw={"one": "{}"}),
                            "a search node with no body": dict(bb_drop=["body"]),
                            "gh failing": dict(bb_rules=[{"call": "one", "nth": 1, "exit": 1, "stderr": "HTTP 502"}])
                            }.items():
            with self.subTest(case=name):
                self.tearDown_folder()
                result = self.go(with_issues(self.issue(60, "Bug", [UNIT_ALPHA]), **flags),
                                 detail=self.trimmed(tests=[UNIT_ALPHA]))
                self.assertEqual((3, []), (result.code, self.creates(result)), result.err)
                self.assertRegex(result.err, r"^baseline-bugs: (unexpected gh output: |gh api graphql failed \(exit 1\): )")

    def test_a_child_that_prints_too_few_or_too_many_created_lines_is_exit_3(self):
        for name, script_text in {"none": "exit 0",
                                  "too many": 'for n in 1 2 3 4 5 6 7; do echo "Created #$n: u"; done'}.items():
            with self.subTest(case=name):
                self.tearDown_folder()
                stub = os.path.join(self.kit, ".claude", "scripts", "stub-new-issue.sh")
                with open(stub, "w") as f:
                    f.write("#!/bin/sh\n%s\n" % script_text)
                os.chmod(stub, 0o755)
                self.project(scripts={"newIssue": ".claude/scripts/stub-new-issue.sh"})
                result = self.go(detail=self.trimmed(tests=TWO))
                self.assertEqual(3, result.code, result.err)
                self.assertRegex(result.err, r"new-issue printed \d+ Created lines for 3 entries")

    def test_a_child_that_exits_75_is_a_rate_limit(self):
        stub = os.path.join(self.kit, ".claude", "scripts", "stub-new-issue.sh")
        with open(stub, "w") as f:
            f.write("#!/bin/sh\nexit 75\n")
        os.chmod(stub, 0o755)
        self.project(scripts={"newIssue": ".claude/scripts/stub-new-issue.sh"})
        result = self.go(detail=self.trimmed(tests=TWO))
        self.assertEqual(75, result.code, result.err)

    def test_a_report_that_cant_be_written_is_exit_3_and_a_rate_limit_stays_75(self):
        report = os.path.join(self.tmp, "report.json")
        cases = {"detail.json": ([], [], 3), "the --json report": (["--json", report], [], 3),
                 "detail.json in a rate-limited run": ([], [{"call": "create", "nth": 1, "exit": 75, "stderr": ""}], 75)}
        for name, (extra, rules, code) in cases.items():
            with self.subTest(case=name):
                self.tearDown_folder()
                target = report if extra else os.path.join(self.folder(), "detail.json")
                os.makedirs(target + ".tmp")  # the atomic write's temporary file can't be made
                try:
                    result = self.go(with_issues(bb_rules=rules), detail=self.trimmed(tests=[UNIT_ALPHA]), extra=extra)
                finally:
                    os.rmdir(target + ".tmp")
                self.assertEqual(code, result.code, (result.out, result.err))
                self.assertTrue([line for line in result.errors
                                 if line.startswith("baseline-bugs: %s can't be written: " % target)], result.err)

    def test_sigterm_and_sighup_end_the_run_like_sigint_with_no_gh_left_running_and_the_rerun_recovers(self):
        cases = {"a create": ({"call": "create", "nth": 1, "sleep": 60}, ["issue", "create"]),
                 "a Status edit": ({"call": "edit", "nth": 1, "sleep": 60}, ["project", "item-edit"])}
        for number in (signal.SIGTERM, signal.SIGHUP):
            for name, (rule, call) in cases.items():
                with self.subTest(signal=number, call=name):
                    self.tearDown_folder()
                    process = self.start(["--detail", self.trimmed(tests=TWO)], with_issues(bb_rules=[rule]))
                    RecoveryTests.wait_for(self, process, json.dumps(call)[:-1])
                    pid = self.gh_pid(call)
                    self.addCleanup(self.kill_if_running, pid)
                    process.send_signal(number)
                    result = self.finish(process)
                    self.assertEqual((130, ["baseline-bugs: interrupted"]), (result.code, result.errors))
                    self.assertFalse(running(pid), "the fake gh %d of %s still runs after the child exited" % (pid, name))
                    second = self.again(result, dict(result.final, bb_rules=[]), detail=self.trimmed(tests=TWO))
                    if call == ["issue", "create"]:  # stopped before it made the Bug: unresolved, refused
                        self.assertEqual(3, second.code, second.err)
                        self.assertIn("may have been created", second.err)
                        self.assertEqual([], self.creates(second))
                    else:  # the Bug exists: finished, and the untouched Tasks are filed under it
                        self.assertDone(second)
                        self.assertEqual([["101"], ["101"]], [self.option(c, "--parent") for c in self.creates(second)])

    def gh_pid(self, call):
        """The PID the fake gh recorded for its last call that starts with `call`."""
        with open(os.path.join(self.gh, "pids.jsonl")) as f:
            return [entry["pid"] for entry in map(json.loads, f) if entry["argv"][:len(call)] == call][-1]

    def kill_if_running(self, pid):
        if running(pid):
            os.kill(pid, signal.SIGKILL)

    def test_one_case_each_for_the_exit_codes_0_1_2_and_75(self):
        self.assertEqual(0, self.go(detail=self.trimmed(tests=[UNIT_ALPHA])).code)
        self.assertEqual(1, self.finish(self.start(["--detail"], world())).code)
        self.tearDown_folder()
        self.assertEqual(2, self.go(detail=self.detail(["trx"])).code)


def running(pid):
    """Whether the process `pid` still exists (a test's own fake gh: a signal 0 checks, it sends nothing)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class ZDocumentationTests(unittest.TestCase):
    """Criterion 8 and 16: the module docstring is the only definition; the wrapper is the exec line; no project term."""

    FORMS = {
        "row": ("<row id>: #<b> filed|cited[, #<b> filed|cited]...; Tasks #<t>[, #<t>]...|none; baseline (fails on main "
                "<sha>): <tests> — #<b>[, #<b>]...", r"^[\w-]+: .*; Tasks .*; baseline \(fails on main [0-9a-f]{40}\): .* — .*$"),
        "area": ("; no area label (no open Bug in <stream>)", None),
        "noarea": ("; no area label (#<n>, the newest open Bug in <stream>, has none)", None),
        "orphan": ("#<t> Parent is <parent>, not the Bug this run files for <test>; nothing filed for that test",
                   r"^baseline-bugs: #\d+ Parent is .*, not the Bug this run files for .*; nothing filed for that test$"),
        "added": ("; Test added in not found for <tests>", None),
        "excerpt": ("; excerpt unavailable: <why>", None),
        "placement": ("; placement: #<n> <Field> is <actual>", None),
        "more": ("baseline-bugs: <n> more lines, see <detail file>", r"^baseline-bugs: \d+ more lines, see .+$"),
        "summary": ("baseline-bugs: <r> rows: <b> Bugs filed, <c> cited, <t> Tasks filed; iteration <title>; run folder "
                    "<path>; detail <path>", r"^baseline-bugs: \d+ rows: \d+ Bugs filed, \d+ cited, \d+ Tasks filed; iteration .+; "
                    r"run folder .+; detail .+$"),
        "nowork": ("baseline-bugs: no row has a test with no open Bug", r"^baseline-bugs: no row has a test with no open Bug$"),
        "off": ("baseline-bugs: <key> is missing from project.json; the capability is off",
                r"^baseline-bugs: \S+ is missing from project\.json; the capability is off$"),
        "usage": ("usage: baseline-bugs --detail <baseline-compare --json file> [--json <file>]",
                  r"^usage: baseline-bugs --detail "),
        "rate": ("baseline-bugs: rate limited; state saved in <state file>; rerun to resume",
                 r"^baseline-bugs: rate limited; state saved in .+; rerun to resume$"),
        "interrupted": ("baseline-bugs: interrupted", r"^baseline-bugs: interrupted$"),
        "unreadable": ("--detail <file> can't be read: <why>", r"^baseline-bugs: --detail .* (can't be read: .*|is not a JSON object)$"),
        "detail": ("detail <key> <reason>", r"^baseline-bugs: detail .+$"),
        "project": ("project.json's <key> must be <what>", r"^baseline-bugs: project\.json's \S+ must be .+$"),
        "template": ("<template> can't be used: <why>", r"^baseline-bugs: \S+ can't be used: .+$"),
        "iteration": ("<date> is in no iteration of the project's Iteration field",
                      r"^baseline-bugs: \d{4}-\d\d-\d\d is in no iteration of the project's Iteration field$"),
        "few": ("the Iteration field has fewer than two iterations after the current one (<title>); nothing filed",
                r"^baseline-bugs: the Iteration field has fewer than two iterations after the current one \(.+\); nothing "
                r"filed$"),
        "ghfail": ("gh <command> failed (exit <n>): <gh's stderr>", r"^baseline-bugs: gh .+ failed \(exit \d+\): .*"),
        "unexpected": ("unexpected gh output: <what>", r"^baseline-bugs: unexpected gh output: .+"),
        "gitlog": ("git log failed (exit <n>)", r"^baseline-bugs: git log failed \(exit \d+\)$"),
        "search": ("the search for <marker> has <n> results, more than can be read (1,000); nothing filed",
                   r"^baseline-bugs: the search for .* has \d+ results, more than can be read \(1,000\); nothing filed$"),
        "short": ("the search for <marker> ended before its <n> results were read; nothing filed",
                  r"^baseline-bugs: the search for .* ended before its \d+ results were read; nothing filed$"),
        "unresolved": ('"<title>" may have been created; search the repository for <marker>, then delete <journal file> to '
                       "file it again", r'^baseline-bugs: ".*" may have been created; search the repository for .*, then '
                       r"delete .* to file it again$"),
        "mismatch": ("#<n> <Field> is <actual>, expected <expected>", r"^baseline-bugs: #\d+ \w+ is .*, expected .*$"),
        "marker": ('#<n> doesn\'t hold the marker of "<title>"', r"^baseline-bugs: #\d+ doesn't hold the marker of \".*\"$"),
        "finishing": ("finishing #<n> failed: <why>", r"^baseline-bugs: finishing #\d+ failed: .*$"),
        "exited": ('new-issue exited <code> on entry <i> ("<title>"): <first stderr line>',
                   r'^baseline-bugs: new-issue exited -?\d+ on entry \d+ \(".*"\): .*$'),
        "created": ("new-issue printed <n> Created lines for <m> entries",
                    r"^baseline-bugs: new-issue printed \d+ Created lines for \d+ entries$"),
        "written": ("<file> can't be written: <why>; created: #<n>[, #<n>]...", r"^baseline-bugs: .* can't be written: .*"),
    }

    def collapsed(self, text):
        return " ".join(text.split())

    def undocumented(self, doc):
        text = self.collapsed(doc)
        return [form for form, _ in self.FORMS.values() if self.collapsed(form) not in text]

    def test_every_printed_line_form_is_in_the_docstring_and_every_printed_line_has_a_form(self):
        self.assertEqual([], self.undocumented(SCRIPT.__doc__))
        patterns = [re.compile(pattern) for _, pattern in self.FORMS.values() if pattern]
        self.assertGreater(len(COLLECTED), 20)
        unknown = [line for line in COLLECTED if not any(p.search(line) for p in patterns)]
        self.assertEqual([], unknown)

    def test_a_docstring_with_one_form_removed_fails_the_check(self):
        for key, (form, _) in self.FORMS.items():
            with self.subTest(form=key):
                without = self.collapsed(SCRIPT.__doc__).replace(self.collapsed(form), "")
                self.assertEqual([form], self.undocumented(without))

    def test_the_wrapper_is_the_exec_line_and_is_executable(self):
        with open(WRAPPER) as f:
            lines = f.read().splitlines()
        self.assertEqual("#!/usr/bin/env bash", lines[0])
        self.assertEqual('exec python3 -I -B "$(dirname "$0")/baseline-bugs.py" "$@"', lines[-1])
        self.assertTrue(all(line.startswith("#") for line in lines[1:-1]), lines)
        self.assertTrue(os.access(WRAPPER, os.X_OK))
        with open(os.path.join(SCRIPTS, "ready-check")) as f:
            self.assertEqual(f.read().splitlines()[-1].replace("ready-check", "baseline-bugs"), lines[-1])

    def test_the_docstring_states_the_call_bound_and_every_exit_code(self):
        text = self.collapsed(SCRIPT.__doc__)
        for part in ("ceil((2 + S + 2M + R) / 20) + P", "10 per Bug entry and 11 per Task entry",
                     "0 done", "1 bad arguments or config", "2 done", "3 a gh, git or command call failed", "75 rate limited",
                     "130 interrupted"):
            self.assertIn(part, text)

    def test_no_portability_term_is_in_the_new_process_files(self):
        with open(os.path.join(REPO, ".process", "project.json")) as f:
            terms = json.load(f)["portability"]["terms"]
        for path in (DOC, WRAPPER, os.path.join(HERE, "run_baseline_bugs.py"), os.path.join(FAKE_DIR, "gh")):
            with open(path) as f:
                text = f.read()
            for term in terms:
                self.assertNotIn(term, text, "%s holds the project term %r" % (os.path.basename(path), term))


if __name__ == "__main__":
    unittest.main()
