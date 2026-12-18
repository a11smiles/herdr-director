import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import re
import runpy
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
MAIN = None  # the main sha of the fixture repository, set per test
TODAY = datetime.date(2026, 1, 10)
ITERATIONS = {"iterations": [
    {"id": "it1", "title": "Iter 1", "startDate": "2026-01-05", "duration": 14},
    {"id": "it2", "title": "Iter 2", "startDate": "2026-01-19", "duration": 14},
    {"id": "it3", "title": "Iter 3", "startDate": "2026-02-02", "duration": 14}], "completedIterations": []}
CHILD = '''#!/usr/bin/env python3
import json, os, sys
many = json.load(open(sys.argv[2]))
mode = os.environ.get("FAKE_MODE", "ok")
number = int(os.environ.get("FAKE_NEXT", "100"))
for index, entry in enumerate(many["entries"]):
    print("Iteration: Iter 3 (rule: current + 2)", flush=True)
    if mode == "fail" and index == 1:
        print("boom\\nsecond", file=sys.stderr)
        sys.exit(4)
    if mode == "limit" and index == 1:
        sys.exit(75)
    if mode == "short" and index == 1:
        continue
    print("Created #%d: https://example.test/%d" % (number, number), flush=True)
    print("#%d Status: %s" % (number, "Wrong" if mode == "status" else "Todo"), flush=True)
    print("#%d Iteration: Iter 3" % number, flush=True)
    print("#%d Body: matches the body file" % number, flush=True)
    number += 1
'''


def node(number, kind="Bug", labels=("stream:unit", "area:a", "bug"), status="Todo", iteration="Iter 3", parent=None,
         body="", state="OPEN", milestone="M1", on_project=True):
    items = [{"project": {"number": 1, "owner": {"login": "org"}}, "status": {"name": status} if status else None,
              "iteration": {"title": iteration} if iteration else None}] if on_project else []
    return {"id": "ID%d" % number, "number": number, "state": state, "issueType": {"name": kind},
            "labels": {"nodes": [{"name": name} for name in labels]}, "milestone": {"title": milestone},
            "body": body, "parent": {"number": parent, "repository": {"nameWithOwner": "o/r"}} if parent else None,
            "blockedBy": {"nodes": []}, "projectItems": {"nodes": items}}


def search(*nodes, count=None, more=False, cursor=None):
    return {"issueCount": len(nodes) if count is None else count,
            "pageInfo": {"hasNextPage": more, "endCursor": cursor}, "nodes": list(nodes)}


class Gh:
    """Answers the aliased reads of baseline-bugs by alias name; every call is kept."""

    def __init__(self):
        self.answers, self.calls, self.mutations = {}, [], []
        self.issues, self.areas = {}, {}

    def __call__(self, query, variables):
        self.calls.append((query, dict(variables)))
        if "addSubIssue" in query:
            self.mutations.append(dict(variables))
            return {}
        data = {}
        for alias in re.findall(r"(bb_\w+):", query):
            data[alias] = self.answer(alias, variables)
        return data

    def answer(self, alias, variables):
        if alias in self.answers:
            value = self.answers[alias]
            return value.pop(0) if isinstance(value, list) else value
        if alias == "bb_project":
            return {"projectV2": {"id": "PID", "field": {"id": "SF", "options": [{"id": "o1", "name": "Todo"}]}}}
        if alias == "bb_iteration":
            return {"projectV2": {"field": {"id": "IF", "configuration": ITERATIONS}}}
        if alias.startswith("bb_area"):
            return search(*self.areas.get(int(alias[7:]), []), count=len(self.areas.get(int(alias[7:]), [])))
        if alias.startswith("bb_iss") or alias.startswith("bb_rec"):
            suffix = alias[6:]
            if "rn" + suffix in variables:
                return {"issue": self.issues[variables["rn" + suffix]]}
        return search()


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        (self.root / ".process").mkdir(parents=True)
        (self.root / "tools").mkdir()
        self.git("init", "-q", "-b", "main")
        self.write("src/notes.txt", "mod.A.t1 tests/ui/x.spec.ts > suite one " + " ".join("mod.A.t%d" % n for n in range(12)) + "\n")
        self.git("add", ".")
        self.git("-c", "user.name=T", "-c", "user.email=t@e.test", "commit", "-qm", "add the tests")
        self.main = self.git("rev-parse", "HEAD").strip()
        self.write("tools/new-issue", CHILD)
        os.chmod(self.root / "tools/new-issue", 0o755)
        self.write("manifest.json", json.dumps({"assignments": [{"stream": "ui", "files": ["./ui/x.spec.ts", "ui//y.ts"]},
                                                                  {"stream": "stream:unit", "files": ["unit/z.py"]}]}))
        self.project = {
            "repository": {"slug": "o/r", "defaultBranch": "main"},
            "labels": {"type": ["bug"], "stream": ["stream:unit", "stream:ui"], "streamDefault": "stream:unit",
                       "area": ["area:a", "area:b"]},
            "baselineCompare": {"qaMatrix": "qa.sh", "bugLabel": "bug"},
            "baselineBugs": {"milestone": "M1", "status": "Todo", "bugKind": "Bug", "taskKind": "Task",
                             "bugTemplate": "@process", "taskTemplate": "@process", "taskLane": "fast",
                             "taskBudgetMinutes": 30},
            "scripts": {"newIssue": "tools/new-issue"},
            "streamTests": {"manifest": "manifest.json", "pathBase": "tests"},
            "tracker": {"iterationField": "Iteration", "statuses": [{"name": "Todo"}]},
            "matrix": [{"id": "unit", "command": ["run", "the tests"],
                        "failures": {"parser": "unittest", "path": "unit.txt"}}, {"id": "ui"}]}
        self.write_project()
        self.evidence = self.base / "main-evidence"
        self.evidence.mkdir()
        (self.evidence / "unit.txt").write_text("FAIL: t1 (mod.A.t1)\nline two\n")
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(sys, "path", sys.path.copy()))
        self.stack.enter_context(patch.dict(sys.modules))
        self.stack.enter_context(patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.root)}))
        self.m = runpy.run_path(str(SCRIPTS / "baseline-bugs.py"))
        self.g = self.m["main"].__globals__
        self.gh = Gh()
        status = self.g["set_status"]
        for name, value in (("OWNER", "org"), ("OWNER_FIELD", "organization"), ("PROJECT", "1"), ("STATUS_FIELD", "Status"),
                            ("ITERATION_FIELD", "Iteration")):
            self.stack.enter_context(patch.object(status, name, value))
        self.stack.enter_context(patch.object(status, "graphql", self.gh))
        self.status_calls = []
        self.stack.enter_context(patch.object(status, "set_status", lambda number, name: self.status_calls.append(
            (number, name)) or 0))
        self.iteration_calls = []
        real_load = self.g["load"]

        def load(path, name):
            if name == "new_issue":
                module = real_load(str(SCRIPTS / "new_issue.py"), name)
                module.today = lambda: TODAY
                module.set_iteration = lambda project_id, number, target: self.iteration_calls.append((number, target))
                return module
            return real_load(path, name)
        self.stack.enter_context(patch.dict(self.g, {"load": load, "ROOT": str(self.root),
                                                     "PROJECT_FILE": str(self.root / ".process/project.json")}))
        self.stack.enter_context(patch.object(signal, "signal"))
        self.environ = {"TMPDIR": str(self.base), "PATH": os.environ["PATH"]}

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, *args], capture_output=True, text=True, check=True).stdout

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def write_project(self):
        self.write(".process/project.json", json.dumps(self.project))

    def detail(self, rows=None, **changes):
        document = {"train_head": "b" * 40, "main_sha": self.main, "main_evidence": str(self.evidence),
                    "rows": rows if rows is not None else [{"id": "unit", "verdict": "BASELINE", "tests": [
                        "mod.A.t1", "tests/ui/x.spec.ts > suite one"], "bugs": {
                        "mod.A.t1": None, "tests/ui/x.spec.ts > suite one": None}}]}
        document.update(changes)
        path = self.base / "detail-in.json"
        path.write_text(json.dumps(document))
        return str(path)

    def run_main(self, args, environ=None):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "stdout", out), patch.object(sys, "stderr", err):
            code = self.m["main"](args, dict(self.environ, **(environ or {})))
        return code, out.getvalue(), err.getvalue()

    @property
    def folder(self):
        return self.base / "process/baseline-bugs" / self.main


class ConfigurationTests(Harness):
    def refused(self, mutate, args=None):
        project = json.loads(json.dumps(self.project))
        mutate(project)
        self.project_backup, self.project = self.project, project
        self.write_project()
        try:
            code, out, err = self.run_main(args or ["--detail", self.detail()])
        finally:
            self.project = self.project_backup
        return code, out, err

    def test_missing_keys_turn_the_capability_off_and_wrong_values_name_the_key(self):
        def drop(path):
            def change(project):
                holder = project
                *parents, last = path.split(".")
                for part in parents:
                    holder = holder[part]
                del holder[last]
            return change
        for key in ("baselineBugs", "baselineBugs.milestone", "labels.streamDefault", "streamTests.pathBase",
                    "baselineCompare"):
            with self.subTest(missing=key):
                code, out, err = self.refused(drop(key))
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(out, "baseline-bugs: %s is missing from project.json; the capability is off\n" % key)

        def set_(path, value):
            def change(project):
                holder = project
                *parents, last = path.split(".")
                for part in parents:
                    holder = holder[part]
                holder[last] = value
            return change
        cases = [
            (set_("baselineBugs.milestone", ""), "baselineBugs.milestone must be a non-empty string"),
            (set_("baselineBugs.taskBudgetMinutes", 0), "taskBudgetMinutes must be a positive whole number"),
            (set_("baselineBugs.taskBudgetMinutes", True), "taskBudgetMinutes must be a positive whole number"),
            (set_("scripts.newIssue", "../x"), "scripts.newIssue must be a relative path with no .. part"),
            (set_("baselineBugs.status", "Nope"), "baselineBugs.status must be one of tracker.statuses"),
            (set_("labels.streamDefault", "stream:other"), "labels.streamDefault must be one of labels.stream"),
            (set_("baselineCompare.bugLabel", "other"), "bugLabel must be one of labels.type"),
        ]
        for change, text in cases:
            with self.subTest(text=text):
                code, out, err = self.refused(change)
                self.assertEqual(code, 1)
                self.assertIn(text, err)

    def test_arguments_detail_and_template_problems_stop_the_run_with_exit_one(self):
        for args, text in (([], "usage: baseline-bugs --detail"), (["--detail"], "usage"), (["--detail", "a", "--detail", "b"], "usage"),
                           (["--json", "x"], "usage"), (["--detail", ""], "usage"),
                           (["--detail", str(self.base / "none.json")], "can't be read")):
            with self.subTest(args=args):
                code, out, err = self.run_main(args)
                self.assertEqual(code, 1)
                self.assertIn(text, err)
        bad = self.base / "bad.json"
        bad.write_text("[]")
        self.assertIn("is not a JSON object", self.run_main(["--detail", str(bad)])[2])
        row = lambda **changes: [dict({"id": "unit", "verdict": "BASELINE", "tests": ["t"], "bugs": {"t": None}}, **changes)]
        cases = [
            (dict(train_head="x"), "detail train_head must be a 40-digit commit"),
            (dict(rows="x"), "detail rows must be a list"),
            (dict(rows=[1]), "must be an object with a row id"),
            (dict(rows=row(id="Bad Id")), "must be an object with a row id"),
            (dict(rows=row(verdict="MAYBE")), "verdict must be one of BASELINE, NEW"),
            (dict(rows=row(tests=[""])), "tests must be a list of names"),
            (dict(rows=row(verdict="NEW", bugs={})), "bugs must be null on a NEW row"),
            (dict(rows=row(bugs={"t": 0})), "bugs must map each test to a number or null"),
            (dict(rows=row(bugs={"u": None})), "bugs must map each test to a number or null"),
            (dict(rows=row(id="ghost")), "the row isn't in the project's matrix"),
            (dict(main_sha="zz"), "main_sha must be a 40-digit commit"),
            (dict(main_evidence=str(self.base / "no-folder")), "main_evidence must be a folder"),
        ]
        for changes, text in cases:
            with self.subTest(text=text):
                code, out, err = self.run_main(["--detail", self.detail(**changes)])
                self.assertEqual(code, 1, err)
                self.assertIn(text, err)
        self.project["baselineBugs"]["bugTemplate"] = "empty.md"
        self.write("empty.md", "no fenced block")
        self.write_project()
        code, out, err = self.run_main(["--detail", self.detail()])
        self.assertEqual(code, 1)
        self.assertIn("empty.md can't be used: it has no fenced markdown block", err)
        self.project["baselineBugs"]["bugTemplate"] = "absent.md"
        self.write_project()
        self.assertIn("absent.md can't be used", self.run_main(["--detail", self.detail()])[2])
        self.project["baselineBugs"]["bugTemplate"] = "@process"
        self.write_project()
        self.write("manifest.json", "not json")
        code, out, err = self.run_main(["--detail", self.detail()])
        self.assertEqual(code, 1)
        self.assertIn("manifest.json can't be read", err)

    def test_marker_text_and_streams_are_derived_from_the_test_name_and_the_manifest(self):
        marker, safe = self.m["marker"], self.m["safe"]
        self.assertEqual(safe("a--b -->\n\\"), "a-\\x2db -\\x2d>\\n\\\\")
        self.assertEqual(marker("Bug", "unit", "t --x"), "<!-- baseline-bug row=unit test=t -\\x2dx -->")
        self.assertEqual(marker("Task", "unit", "t"), "<!-- baseline-task row=unit test=t -->")
        config = {"slug": "o/r", "bug_label": "bug"}
        self.assertEqual(self.m["search_text"](config, "Bug", 'a "b"\n'), 'repo:o/r is:issue is:open label:"bug" "a  b  "')
        self.assertEqual(self.m["search_text"](config, "Task", "x" * 300), 'repo:o/r is:issue is:open "%s"' % ("x" * 200))
        holds = self.m["holds"]
        self.assertTrue(holds("a\n  <!-- m -->  \nb", "<!-- m -->"))
        self.assertFalse(holds("a <!-- m --> b", "<!-- m -->"))
        self.assertFalse(holds(None, "<!-- m -->"))
        config = dict(self.m["configure"](self.m["read_project"]()), pathBase="tests")
        mapping = self.m["stream_mapping"](config)
        self.assertEqual(mapping, {"ui/x.spec.ts": "stream:ui", "ui/y.ts": "stream:ui", "unit/z.py": "stream:unit"})
        stream = self.m["stream_of"]
        self.assertEqual(stream(config, mapping, "tests/ui/x.spec.ts > a > b"), "stream:ui")
        self.assertEqual(stream(config, mapping, "./tests//unit/z.py > t"), "stream:unit")
        self.assertEqual(stream(config, mapping, "tests/other.ts > t"), "stream:unit")
        self.assertEqual(stream(config, mapping, "elsewhere/ui/x.spec.ts > t"), "stream:unit")
        self.assertEqual(stream(config, mapping, "Ns.Class.Test"), "stream:unit")


class FilingTests(Harness):
    def many(self, k=1):
        return json.loads((self.folder / ("many-%d.json" % k)).read_text())

    def test_untracked_tests_are_filed_as_one_bug_per_stream_with_their_tasks_and_a_journal(self):
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": [{"name": "area:a"}, {"name": "other"}]}}]}
        code, out, err = self.run_main(["--detail", self.detail()])
        lines = out.splitlines()
        self.assertEqual(code, 2, out + err)
        self.assertEqual(err, "")
        self.assertEqual(len(lines), 2)
        self.assertIn("unit: #100 filed, #102 filed; Tasks #101, #103; baseline (fails on main %s): mod.A.t1, "
                      "tests/ui/x.spec.ts > suite one — #100, #102" % self.main, lines[0])
        self.assertIn("; no area label (no open Bug in stream:ui)", lines[0])
        self.assertNotIn("Test added in not found", lines[0])
        self.assertTrue(lines[1].startswith("baseline-bugs: 1 rows: 2 Bugs filed, 0 cited, 2 Tasks filed; iteration Iter 3;"))
        entries = self.many()["entries"]
        self.assertEqual([entry[0] for entry in entries], [
            "Baseline: unit fails on main (1 tests)", "mod.A.t1 passes on main", "Baseline: unit fails on main (1 tests)",
            "tests/ui/x.spec.ts > suite one passes on main"])
        self.assertEqual(entries[0][2:], ["Todo", "--kind", "Bug", "--milestone", "M1", "--label", "stream:unit", "--label", "area:a"])
        self.assertEqual(entries[1][-2:], ["--parent", "@1"])
        self.assertEqual(entries[3][-2:], ["--parent", "@3"])
        self.assertEqual(entries[2][entries[2].index("--label") + 1], "stream:ui")
        self.assertEqual(entries[2].count("--label"), 1)
        journal = json.loads((self.folder / "journal-1.json").read_text())["entries"]
        self.assertEqual([entry["kind"] for entry in journal], ["Bug", "Task", "Bug", "Task"])
        self.assertEqual(journal[1]["parent"], {"entry": 0})
        self.assertEqual(journal[0]["labels"], ["stream:unit", "area:a", "bug"])
        self.assertEqual(json.loads((self.folder / "journal-1.end").read_text()), {"exit": 0, "created": 4})
        state = json.loads((self.folder / "state.json").read_text())
        self.assertEqual((state["resumable"], state["created"], state["journal"]), (False, [100, 101, 102, 103], 1))
        detail = json.loads((self.folder / "detail.json").read_text())
        self.assertEqual((detail["exit"], detail["iteration"], detail["how"]["100"]), (2, "Iter 3", "filed"))
        self.assertEqual(sorted(self.folder.glob("body-*")), [])  # bodies are removed on every way out
        self.assertEqual(len(self.gh.calls), 1)  # one aliased read; the child makes its own calls

    def test_bodies_carry_the_evidence_marker_and_the_commit_that_added_each_test(self):
        captured = {}
        run_class = self.m["Run"]
        build = run_class.add_entry

        def spy(run, title, body, *args, **kwargs):
            captured[title] = body
            return build(run, title, body, *args, **kwargs)
        with patch.object(run_class, "add_entry", spy):
            code, out, err = self.run_main(["--detail", self.detail(rows=[{
                "id": "unit", "verdict": "BASELINE", "tests": ["mod.A.t1", "never.added"], "bugs": {
                    "mod.A.t1": None, "never.added": None}}])])
        self.assertEqual(code, 2)
        bug = captured["Baseline: unit fails on main (2 tests)"]
        self.assertIn("Row unit fails on main at %s." % self.main, bug)
        self.assertIn("1. At %s, run: `run 'the tests'`" % self.main, bug)
        self.assertIn("- mod.A.t1: Test added in: %s (the commit that added this test" % self.main, bug)
        self.assertIn("- never.added: Test added in: not found (the commit", bug)
        self.assertIn("FAIL: t1 (mod.A.t1)", bug)
        self.assertTrue(bug.rstrip().endswith("<!-- baseline-bug row=unit test=never.added -->"))
        self.assertIn("<!-- baseline-bug row=unit test=mod.A.t1 -->", bug)
        self.assertIn("; Test added in not found for never.added", out)
        task = captured["mod.A.t1 passes on main"]
        self.assertIn("- Lane: fast", task)
        self.assertIn("- Budget: 30 minutes", task)
        self.assertIn("- Parent: the Bug filed in this run", task)
        self.assertIn("1. Given main at %s" % self.main, task)
        self.assertTrue(task.rstrip().endswith("<!-- baseline-task row=unit test=mod.A.t1 -->"))

    def test_excerpts_use_the_report_lines_that_name_the_test_and_say_why_one_is_missing(self):
        run = self.m["Run"]({})
        run.config = {"parsers": {"unit": ("unittest", "unit.txt"), "gone": ("unittest", "absent.txt")}}
        run.detail = {"main_evidence": str(self.evidence)}
        (self.evidence / "unit.txt").write_text("noise\n" + "".join("ok %d\n" % n for n in range(80))
                                                + "FAIL: t1 (mod.A.t1) ```` x\n" + "y" * 400 + " mod.A.t1\n")
        text, why = run.excerpt("unit", ["mod.A.t1"])
        self.assertIsNone(why)
        lines = text.splitlines()
        self.assertEqual(lines[0], "`````")
        self.assertEqual(lines[-1], "`````")
        self.assertEqual(len(lines), 4)
        self.assertEqual(len(lines[2]), 300)
        text, why = run.excerpt("unit", ["not named anywhere"])
        self.assertEqual(len(text.splitlines()), 62)  # the last 60 lines, fenced
        self.assertEqual(run.excerpt("none", ["x"]), (None, "the row has no failures report"))
        self.assertIn("missing, not a file", run.excerpt("gone", ["x"])[1])
        (self.evidence / "unit.txt").write_text("")
        self.assertEqual(run.excerpt("unit", ["x"])[0], "```\n\n```")

    def test_many_tests_are_read_in_batches_and_an_existing_bug_and_task_are_cited_not_filed(self):
        tests = ["mod.A.t%d" % n for n in range(12)]
        row = {"id": "unit", "verdict": "BASELINE", "tests": tests, "bugs": {test: None for test in tests}}
        bug_marker = lambda test: "<!-- baseline-bug row=unit test=%s -->" % test
        task_marker = lambda test: "<!-- baseline-task row=unit test=%s -->" % test
        index = tests.index("mod.A.t3")
        self.gh.answers["bb_bug%d" % index] = search({"number": 50, "state": "OPEN", "body": "x\n" + bug_marker("mod.A.t3")},
                                                      {"number": 49, "state": "CLOSED", "body": bug_marker("mod.A.t3")})
        self.gh.answers["bb_task%d" % index] = search({"number": 51, "state": "OPEN", "body": task_marker("mod.A.t3")})
        # #50 also names mod.A.t4 and already holds 10 Tasks: t4 goes to a new Bug, never an eleventh Task under #50
        other = tests.index("mod.A.t4")
        both = bug_marker("mod.A.t3") + "\n" + bug_marker("mod.A.t4")
        self.gh.answers["bb_bug%d" % other] = search({"number": 50, "state": "OPEN", "body": both})
        self.gh.issues[50] = dict(node(50, body=both), subIssues={"nodes": [{"issueType": {"name": "Task"}}] * 10})
        self.gh.issues[51] = node(51, kind="Task", labels=("stream:unit", "area:a"), parent=50, body=task_marker("mod.A.t3"))
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": [{"name": "area:a"}]}}]}
        code, out, err = self.run_main(["--detail", self.detail(rows=[row])])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([len(re.findall(r"bb_\w+:", call[0])) for call in self.gh.calls], [20, 7, 2])  # 27 aliases, then the cited
        entries = self.many()["entries"]
        self.assertEqual(len(entries), 13)  # 11 tests with no usable Bug: two Bugs of at most 10 tests, and 11 Tasks
        self.assertEqual([entry[0] for entry in entries if entry[0].startswith("Baseline:")],
                         ["Baseline: unit fails on main (10 tests), part 1 of 2",
                          "Baseline: unit fails on main (1 tests), part 2 of 2"])
        parents = [entry[entry.index("--parent") + 1] for entry in entries if "--parent" in entry]
        self.assertEqual(parents, ["@1"] * 10 + ["@2"])
        self.assertIn("#50 cited", out)
        self.assertIn("#51", out)
        self.assertEqual(sum(1 for entry in entries if "--parent" in entry), 11)
        self.assertNotIn("mod.A.t3 passes", "\n".join(entry[0] for entry in entries))

    def test_a_misplaced_cited_bug_and_a_task_under_another_parent_are_reported_and_not_extended(self):
        tests = ["mod.A.t1", "mod.A.t2", "mod.A.t3"]
        row = {"id": "unit", "verdict": "BASELINE", "tests": tests, "bugs": {test: None for test in tests}}
        mark = lambda kind, test: "<!-- baseline-%s row=unit test=%s -->" % (kind, test)
        self.gh.answers["bb_bug0"] = search({"number": 50, "state": "OPEN", "body": mark("bug", tests[0])})
        self.gh.answers["bb_task2"] = search({"number": 53, "state": "OPEN", "body": mark("task", tests[2])})
        self.gh.issues[50] = node(50, status="Done", labels=("stream:unit", "bug"), body=mark("bug", tests[0]), milestone="M9")
        self.gh.issues[53] = node(53, kind="Task", labels=("stream:unit", "area:a"), parent=99, body=mark("task", tests[2]))
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": []}}]}
        code, out, err = self.run_main(["--detail", self.detail(rows=[row])])
        self.assertEqual(code, 3, out + err)
        self.assertIn("baseline-bugs: #50 Status is Done, expected Todo", err)
        self.assertIn("baseline-bugs: #50 Milestone is M9, expected M1", err)
        self.assertIn("#53 Parent is #99, not the Bug this run files for mod.A.t3; nothing filed for that test", err)
        line = out.splitlines()[0]
        self.assertIn("; placement: #50 Status is Done", line)
        self.assertIn("; no area label (#70, the newest open Bug in stream:unit, has none)", line)
        entries = self.many()["entries"]
        self.assertEqual([entry[0] for entry in entries], ["Baseline: unit fails on main (1 tests)", "mod.A.t2 passes on main"])
        self.assertEqual(self.gh.mutations, [])

    def test_a_closed_cited_issue_is_a_state_mismatch(self):
        row = {"id": "unit", "verdict": "BASELINE", "tests": ["mod.A.t1"], "bugs": {"mod.A.t1": None}}
        mark = "<!-- baseline-bug row=unit test=mod.A.t1 -->"
        self.gh.answers["bb_bug0"] = search({"number": 50, "state": "OPEN", "body": mark})
        self.gh.issues[50] = node(50, body=mark, state="CLOSED", iteration=None)
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": [{"name": "area:a"}]}}]}
        code, out, err = self.run_main(["--detail", self.detail(rows=[row])])
        self.assertEqual(code, 3)
        self.assertIn("#50 Iteration is none (backlog), expected Iter 3", err)
        self.assertIn("#50 State is CLOSED, expected OPEN", err)


class RecoveryTests(Harness):
    def journal(self, entries, out="", end=None, k=1):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / ("journal-%d.json" % k)).write_text(json.dumps({"entries": entries}))
        if out is not None:
            (self.folder / ("new-issue-%d.out" % k)).write_text(out)
        if end is not None:
            (self.folder / ("journal-%d.end" % k)).write_text(json.dumps(end))

    def entry(self, kind, tests, parent=None, title=None):
        mark = "<!-- baseline-%s row=unit test=%s -->" % ("bug" if kind == "Bug" else "task", tests[0])
        return {"title": title or "%s entry" % kind, "kind": kind, "row": "unit", "tests": tests, "markers": [mark],
                "parent": parent, "kind_name": kind, "labels": ["stream:unit", "area:a"] + (["bug"] if kind == "Bug" else []),
                "milestone": "M1", "sha256": "0" * 64}

    def single(self):
        return [{"id": "unit", "verdict": "BASELINE", "tests": ["mod.A.t1"], "bugs": {"mod.A.t1": None}}]

    def test_a_created_but_unfinished_bug_and_task_are_completed_then_read_back(self):
        bug, task = self.entry("Bug", ["mod.A.t1"]), self.entry("Task", ["mod.A.t1"], parent={"entry": 0})
        self.journal([bug, task], out="Iteration: Iter 3 (rule: x)\nCreated #60: u\nIteration: Iter 3 (rule: x)\nCreated #61: u\n",
                     end={"exit": 0, "created": 2})
        self.gh.issues[60] = node(60, body=bug["markers"][0], status=None, iteration=None, on_project=True)
        self.gh.issues[61] = node(61, kind="Task", labels=("stream:unit", "area:a"), body=task["markers"][0], status=None,
                                  iteration=None)
        fixed = {60: node(60, body=bug["markers"][0]),
                 61: node(61, kind="Task", labels=("stream:unit", "area:a"), parent=60, body=task["markers"][0])}
        self.gh.answers["bb_iss0"] = [{"issue": fixed[60]}]
        self.gh.answers["bb_iss1"] = [{"issue": fixed[61]}]
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": [{"name": "area:a"}]}}]}
        code, out, err = self.run_main(["--detail", self.detail(rows=self.single())])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.status_calls, [(60, "Todo"), (61, "Todo")])
        self.assertEqual([call[0] for call in self.iteration_calls], [60, 61])
        self.assertEqual(self.gh.mutations, [{"issue": "ID60", "sub": "ID61"}])
        self.assertIn("unit: #60 filed; Tasks #61; baseline", out)
        self.assertEqual(sorted(self.folder.glob("many-*")), [])  # nothing left to file, so no second child
        state = json.loads((self.folder / "state.json").read_text())
        self.assertEqual(state["created"], [60, 61])

    def test_an_entry_that_may_have_been_created_is_adopted_by_its_marker_or_refuses_the_run(self):
        bug = self.entry("Bug", ["mod.A.t1"], title="Maybe made")
        self.journal([bug], out="Iteration: Iter 3 (rule: x)\n", end=None)
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": [{"name": "area:a"}]}}]}
        code, out, err = self.run_main(["--detail", self.detail(rows=self.single())])
        self.assertEqual(code, 3, out)
        self.assertIn('baseline-bugs: "Maybe made" may have been created; search the repository for %s, then delete' % bug["markers"][0], err)
        self.assertIn("journal-1.json to file it again", err)
        self.assertEqual(self.gh.mutations, [])
        self.assertFalse((self.folder / "many-2.json").exists())
        self.gh.calls.clear()
        found = node(61, body=bug["markers"][0], status=None)
        self.gh.answers["bb_rec0"] = search({"id": "ID61", "number": 61, "state": "OPEN", "body": bug["markers"][0],
                                             **{key: found[key] for key in ("issueType", "labels", "milestone", "parent",
                                                                            "blockedBy", "projectItems")}})
        self.gh.answers["bb_iss0"] = [{"issue": node(61, body=bug["markers"][0])}]
        code, out, err = self.run_main(["--detail", self.detail(rows=self.single())])
        self.assertEqual(self.status_calls, [(61, "Todo")])
        self.assertIn("#61 filed", out)
        self.assertEqual(code, 0, err)

    def test_journals_without_an_out_file_or_with_a_clean_end_are_filed_again_and_a_broken_one_stops_the_run(self):
        bug = self.entry("Bug", ["mod.A.t1"])
        self.journal([bug], out=None)
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": [{"name": "area:a"}]}}]}
        code, out, err = self.run_main(["--detail", self.detail(rows=self.single())])
        self.assertEqual(code, 0, err)
        self.assertTrue((self.folder / "many-2.json").exists())
        (self.folder / "journal-3.json").write_text("{")
        code, out, err = self.run_main(["--detail", self.detail(rows=self.single())])
        self.assertEqual(code, 3)
        self.assertIn("journal-3.json can't be read", err)

    def test_a_recovered_issue_of_the_wrong_type_or_without_its_marker_stops_the_run(self):
        bug = self.entry("Bug", ["mod.A.t1"])
        self.journal([bug], out="Iteration: Iter 3 (rule: x)\nCreated #60: u\n", end={"exit": 0, "created": 1})
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": [{"name": "area:a"}]}}]}
        self.gh.issues[60] = node(60, body="no marker here")
        code, out, err = self.run_main(["--detail", self.detail(rows=self.single())])
        self.assertEqual(code, 3)
        self.assertIn("#60 doesn't hold the marker of \"Bug entry\"", err)
        self.gh.issues[60] = node(60, body=bug["markers"][0], kind="Task", milestone="M7")
        code, out, err = self.run_main(["--detail", self.detail(rows=self.single())])
        self.assertEqual(code, 3)
        self.assertIn("#60 Type is Task, expected Bug", err)
        self.assertIn("#60 Milestone is M7, expected M1", err)
        self.gh.issues[60] = node(60, body=bug["markers"][0], status=None)
        with patch.object(self.g["set_status"], "set_status", lambda number, name: 1):
            code, out, err = self.run_main(["--detail", self.detail(rows=self.single())])
        self.assertEqual(code, 3)
        self.assertIn("finishing #60 failed: set-status refused", err)
        self.gh.issues[60] = node(60, body=bug["markers"][0], iteration=None)
        self.gh.answers["bb_iss0"] = [{"issue": node(60, body=bug["markers"][0])}]
        code, out, err = self.run_main(["--detail", self.detail(rows=self.single())])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.iteration_calls[-1][0], 60)

    def many(self, k):
        return json.loads((self.folder / ("many-%d.json" % k)).read_text())


class ChildAndLimitTests(Harness):
    def setUp(self):
        super().setUp()
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": [{"name": "area:a"}]}}]}
        self.rows = [{"id": "unit", "verdict": "BASELINE", "tests": ["mod.A.t1", "mod.A.t2"], "bugs": {
            "mod.A.t1": None, "mod.A.t2": None}}]

    def go(self, mode, **env):
        return self.run_main(["--detail", self.detail(rows=self.rows)], dict(FAKE_MODE=mode, **env))

    def test_a_failing_child_names_its_entry_and_first_error_line_and_a_rate_limit_is_resumable(self):
        code, out, err = self.go("fail")
        self.assertEqual(code, 3)
        self.assertIn('baseline-bugs: new-issue exited 4 on entry 2 ("mod.A.t1 passes on main"): boom', err)
        self.assertEqual(json.loads((self.folder / "journal-1.end").read_text())["exit"], 4)
        self.assertIn("#100 filed", out)
        shutil_target = self.folder
        for path in shutil_target.glob("*"):
            path.unlink()
        code, out, err = self.go("limit")
        self.assertEqual(code, 75)
        self.assertIn("rate limited; state saved in %s; rerun to resume" % (self.folder / "state.json"), err)
        self.assertTrue(json.loads((self.folder / "state.json").read_text())["resumable"])
        for path in self.folder.glob("*"):
            path.unlink()
        code, out, err = self.go("short")
        self.assertEqual(code, 3)
        self.assertIn("new-issue printed 2 Created lines for 3 entries", err)
        for path in self.folder.glob("*"):
            path.unlink()
        code, out, err = self.go("status")
        self.assertEqual(code, 3)
        self.assertIn("#100 Status is Wrong, expected Todo", err)

    def test_a_rate_limited_gh_read_and_unexpected_answers_end_the_run_without_filing(self):
        failure = self.g["set_status"].Failure
        limited = self.g["set_status"].RateLimited
        for error, code, text in ((limited("API rate limit"), 75, "rate limited; state saved"),
                                  (failure("gh api\nfailed  badly"), 3, "baseline-bugs: gh api failed badly")):
            with patch.object(self.g["set_status"], "graphql", side_effect=error):
                got, out, err = self.go("ok")
            self.assertEqual(got, code)
            self.assertIn(text, err)
        with patch.object(self.g["set_status"], "graphql", return_value={}):
            got, out, err = self.go("ok")
        self.assertEqual(got, 3)
        self.assertIn("baseline-bugs: unexpected gh output: KeyError(", err)
        self.assertFalse(list(self.folder.glob("many-*")))

    def test_searches_that_cannot_be_read_completely_file_nothing(self):
        self.rows[0]["tests"] = ["mod.A.t1"]
        self.rows[0]["bugs"] = {"mod.A.t1": None}
        self.gh.answers["bb_bug0"] = search(count=1001)
        code, out, err = self.go("ok")
        self.assertEqual(code, 3)
        self.assertIn("has 1001 results, more than can be read (1,000); nothing filed", err)
        self.gh.answers["bb_bug0"] = search(count=2, more=False)
        code, out, err = self.go("ok")
        self.assertIn("ended before its 2 results were read; nothing filed", err)
        mark = "<!-- baseline-bug row=unit test=mod.A.t1 -->"
        self.gh.answers["bb_bug0"] = search({"number": 50, "state": "OPEN", "body": "x"}, count=2, more=True, cursor="c1")
        self.gh.answers["bb_more"] = search({"number": 51, "state": "OPEN", "body": mark}, count=2)
        self.gh.issues[50] = node(50)
        self.gh.issues[51] = node(51, body=mark)
        code, out, err = self.go("ok")
        self.assertEqual(code, 0, err)
        self.assertIn("#51 cited", out)
        after = [call for call in self.gh.calls if "$after" in call[0]]
        self.assertEqual(after[0][1]["after"], "c1")
        entries = json.loads((self.folder / "many-1.json").read_text())["entries"]
        self.assertEqual([(entry[0], entry[-2:]) for entry in entries], [("mod.A.t1 passes on main", ["--parent", "51"])])


class EnvironmentTests(Harness):
    def test_nothing_to_work_and_environment_problems_end_before_any_gh_call(self):
        rows = [{"id": "unit", "verdict": "BASELINE", "tests": ["t"], "bugs": {"t": 3}},
                {"id": "ui", "verdict": "NEW", "tests": ["x"], "bugs": None}]
        code, out, err = self.run_main(["--detail", self.detail(rows=rows)])
        self.assertEqual((code, out, err), (0, "baseline-bugs: no row has a test with no open Bug\n", ""))
        self.assertEqual(self.gh.calls, [])
        work = self.detail()
        for environ, text in (({"TMPDIR": ""}, "TMPDIR is unset or not a folder"),
                              ({"TMPDIR": str(self.base / "nope")}, "TMPDIR is unset or not a folder")):
            code, out, err = self.run_main(["--detail", work], environ)
            self.assertEqual(code, 1)
            self.assertIn(text, err)
        (self.base / "process").write_text("a file in the way")
        code, out, err = self.run_main(["--detail", work])
        self.assertEqual(code, 1)
        self.assertIn("the run folder", err)
        (self.base / "process").unlink()
        code, out, err = self.run_main(["--detail", work, "--json", str(self.base)])
        self.assertEqual(code, 1)
        self.assertIn("--json %s is a folder" % self.base, err)
        self.assertEqual(self.gh.calls, [])

    def test_a_calendar_without_room_is_exit_one_and_a_failed_report_write_is_exit_three(self):
        short = {"iterations": ITERATIONS["iterations"][:2], "completedIterations": []}
        self.gh.answers["bb_iteration"] = {"projectV2": {"field": {"id": "IF", "configuration": short}}}
        code, out, err = self.run_main(["--detail", self.detail()])
        self.assertEqual(code, 1)
        self.assertIn("fewer than two iterations after the current one (Iter 1); nothing filed", err)
        far = {"iterations": [{"id": "x", "title": "Old", "startDate": "2020-01-01", "duration": 7}], "completedIterations": []}
        self.gh.answers["bb_iteration"] = {"projectV2": {"field": {"id": "IF", "configuration": far}}}
        code, out, err = self.run_main(["--detail", self.detail()])
        self.assertIn("2026-01-10 is in no iteration of the project's Iteration field", err)
        del self.gh.answers["bb_iteration"]
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": [{"name": "area:a"}]}}]}
        target = self.base / "report.json"
        code, out, err = self.run_main(["--detail", self.detail(), "--json", str(target)])
        self.assertEqual(json.loads(target.read_text())["exit"], code)
        self.assertEqual(code, 2)  # the stream:ui group has no area label
        self.gh.calls.clear()
        locked = self.base / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        if os.geteuid() != 0:
            code, out, err = self.run_main(["--detail", self.detail(), "--json", str(locked / "r.json")])
            self.assertEqual(code, 1)
            self.assertIn("its folder can't be written", err)
        with patch.dict(self.g, {"write_atomic": lambda path, text: (_ for _ in ()).throw(self.m["Stop"](3, "baseline-bugs: no write"))}):
            code, out, err = self.run_main(["--detail", self.detail()])
        self.assertEqual(code, 3)
        self.assertIn("baseline-bugs: no write", err)

    def test_long_output_is_cut_and_the_interrupt_handler_and_atomic_writes_clean_up(self):
        lines = self.m["lines_out"]
        self.assertEqual(lines(["a", "b"], 3, "x %d"), ["a", "b"])
        self.assertEqual(lines(list("abcdef"), 3, "%d more"), ["a", "b", "4 more"])
        with self.assertRaises(self.m["Interrupted"]) as caught:
            self.m["terminated"](signal.SIGTERM, None)
        self.assertEqual(caught.exception.number, signal.SIGTERM)
        target = self.base / "w.json"
        self.m["write_atomic"](str(target), "{}")
        self.assertEqual(target.read_text(), "{}")
        self.assertEqual(oct(target.stat().st_mode & 0o777), "0o600")
        self.assertFalse((self.base / "w.json.tmp").exists())
        with self.assertRaises(self.m["Stop"]) as stopped:
            self.m["write_atomic"](str(self.base / "no-folder" / "w.json"), "{}")
        self.assertIn("can't be written", stopped.exception.message)
        self.assertEqual(self.g["TEMPS"], [])
        self.m["discard"](str(self.base / "absent"))
        converted = self.m["converted"]
        self.assertEqual(converted(self.g["compare"].Stop(1, "baseline-compare: x")).message, "baseline-bugs: x")
        self.assertEqual(converted(self.g["compare"].Stop(1, "other")).message, "other")
        self.assertEqual(converted(self.g["compare"].Stop(1)).message, "")
        failing = self.m["load"]
        (self.base / "broken.py").write_text("def (")
        with self.assertRaises(self.m["Stop"]) as stopped:
            failing(str(self.base / "broken.py"), "broken")
        self.assertIn("broken.py can't be loaded", stopped.exception.message)

    def test_an_interrupted_child_gets_the_signal_and_the_run_exits_130(self):
        self.gh.areas = {0: [{"number": 70, "labels": {"nodes": [{"name": "area:a"}]}}]}
        real = subprocess.Popen

        def popen(*args, **kwargs):
            process = real(*args, **kwargs)
            if not str(args[0][0]).endswith("new-issue"):
                return process
            original = process.wait
            calls = []

            def wait(*a, **k):
                calls.append(1)
                if len(calls) == 1:
                    raise self.m["Interrupted"](signal.SIGTERM)
                return original(*a, **k)
            process.wait = wait
            return process
        with patch.object(subprocess, "Popen", popen):
            code, out, err = self.run_main(["--detail", self.detail()])
        self.assertEqual((code, err), (130, "baseline-bugs: interrupted\n"))
        self.assertTrue((self.folder / "journal-1.end").exists())


if __name__ == "__main__":
    unittest.main()
