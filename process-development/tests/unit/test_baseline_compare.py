import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
SHA = "a" * 40
HEAD = "b" * 40


def load():
    with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
        return runpy.run_path(str(SCRIPTS / "baseline-compare.py"))


class Limited(Exception):
    pass


def fake_gh(answers):
    """A set_status stand-in whose gh() yields each of `answers` in turn; an exception instance is raised."""
    queue = list(answers)
    seen = []

    def gh(*args):
        seen.append(args)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    return SimpleNamespace(gh=gh, Failure=Limited, seen=seen)


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.m = load()

    def refused(self, parser, text):
        with self.assertRaises(self.m["ReportError"]) as caught:
            self.m[parser](text)
        return str(caught.exception)

    def test_xml_parsers_name_failed_results_and_refuse_foreign_or_hostile_reports(self):
        trx = ('<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results>'
               '<UnitTestResult testName="A.one" outcome="Failed"/><UnitTestResult testName="A.two" outcome="Passed"/>'
               '</Results></TestRun>')
        self.assertEqual(self.m["parse_trx"](trx), {"A.one"})
        junit = ('<testsuites><testsuite><testcase classname="c" name="n"><failure/></testcase>'
                 '<testcase name="bare"><error/></testcase><testcase classname="c" name="fine"/></testsuite></testsuites>')
        self.assertEqual(self.m["parse_junit"](junit), {"c.n", "bare"})
        self.assertIn("not a trx", self.refused("parse_trx", "<other/>"))
        self.assertIn("not a JUnit", self.refused("parse_junit", "<other/>"))
        self.assertIn("DTD", self.refused("parse_trx", '<!DOCTYPE x [<!ENTITY a "b">]><TestRun/>'))
        self.assertIn("well-formed", self.refused("parse_junit", "<testsuite"))
        self.assertEqual(self.m["local"](None), "")
        self.assertEqual(self.m["local"]("{ns}tag"), "tag")

    def test_unittest_and_vitest_parsers_name_failures_and_refuse_wrong_shapes(self):
        text = "FAIL: test_a (pkg.Mod.test_a)\nERROR: setUp (pkg.Mod)\nOK\n"
        self.assertEqual(self.m["parse_unittest"](text), {"pkg.Mod.test_a", "pkg.Mod.setUp"})
        report = {"testResults": [{"name": "/x/clone/src\\a.test.ts", "assertionResults": [
            {"status": "failed", "fullName": "suite one"}, {"status": "passed", "fullName": "ok"}]}]}
        self.assertEqual(self.m["parse_vitest"](json.dumps(report)), {"src/a.test.ts > suite one"})
        self.assertEqual(self.m["below_clone"]("plain.ts"), "plain.ts")
        for text, why in (("{", "not JSON"), ("[]", "not a vitest"), ('{"testResults": 1}', "not a vitest"),
                          ('{"testResults": [1]}', "not a vitest"),
                          ('{"testResults": [{"name": "a", "assertionResults": [1]}]}', "not a vitest")):
            with self.subTest(text=text):
                self.assertIn(why, self.refused("parse_vitest", text))

    def test_playwright_parser_walks_nested_suites_and_refuses_wrong_shapes(self):
        failed = {"results": [{"status": "passed"}, {"status": "timedOut"}]}
        report = {"suites": [{"title": "a.spec.ts", "file": "a.spec.ts", "specs": [
            {"title": "top", "file": "a.spec.ts", "tests": [failed]},
            {"title": "ok", "tests": [{"results": [{"status": "passed"}]}, {"results": []}]}],
            "suites": [{"title": "group", "specs": [{"title": "inner", "tests": [failed]}]}]}]}
        self.assertEqual(self.m["parse_playwright"](json.dumps(report)),
                         {"a.spec.ts > top", " > group > inner"})
        for text in ('{"suites": 1}', '{"suites": [1]}', '{"suites": [{"specs": 1}]}',
                     '{"suites": [{"specs": [1]}]}', '{"suites": [{"specs": [{"tests": 1}]}]}',
                     '{"suites": [{"specs": [{"tests": [{"results": 1}]}]}]}'):
            with self.subTest(text=text):
                self.assertIn("not a Playwright", self.refused("parse_playwright", text))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.m = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.good = {"repository": {"slug": "o/r", "defaultBranch": "main"}, "labels": {"type": ["bug"]},
                     "baselineCompare": {"qaMatrix": "qa.sh", "bugLabel": "bug"}, "sqlPools": {"variable": "POOL"},
                     "matrix": [{"id": "ut", "failures": {"parser": "unittest", "path": "ut.txt"}}, {"id": "plain"}]}

    def stop_message(self, project):
        with patch.dict(self.m["configure"].__globals__, {"PROCESS": str(self.root)}):
            with self.assertRaises(self.m["Stop"]) as caught:
                self.m["configure"](project)
        return caught.exception.code, str(caught.exception)

    def test_configure_reads_the_project_values_and_names_the_first_wrong_one(self):
        with patch.dict(self.m["configure"].__globals__, {"PROCESS": str(self.root)}):
            config = self.m["configure"](self.good)
        self.assertEqual((config["qa_matrix"], config["slug"], config["branch"], config["pool"]),
                         ("qa.sh", "o/r", "main", "POOL"))
        self.assertEqual(config["parsers"], {"ut": ("unittest", "ut.txt")})
        self.assertEqual(config["ids"], {"ut", "plain"})

        def changed(section, **values):
            project = json.loads(json.dumps(self.good))
            project[section].update(values)
            return project
        cases = [
            (changed("baselineCompare", extra=1), "unknown key extra"),
            (changed("baselineCompare", qaMatrix="../x"), "qaMatrix must be a relative path"),
            (changed("baselineCompare", bugLabel="other"), "bugLabel must be one of labels.type"),
            (changed("repository", slug="nope"), "repository.slug must be"),
            (changed("repository", defaultBranch="a..b"), "defaultBranch isn't a branch name"),
            (changed("sqlPools", variable=""), "sqlPools.variable must be"),
            (dict(self.good, matrix={}), "matrix must be a list"),
            (dict(self.good, matrix=[{"id": "x", "failures": {"parser": "nope", "path": "p"}}]),
             "matrix row x: failures must be a parser"),
            (dict(self.good, labels=[]), "labels must be an object"),
        ]
        for project, text in cases:
            with self.subTest(text=text):
                code, message = self.stop_message(project)
                self.assertEqual(code, 1)
                self.assertIn(text, message)
        for key, holder in (("baselineCompare", None), ("repository.defaultBranch", "repository")):
            project = json.loads(json.dumps(self.good))
            if holder:
                del project[holder]["defaultBranch"]
            else:
                del project[key]
            with self.subTest(missing=key), patch.dict(self.m["configure"].__globals__, {"PROCESS": str(self.root)}):
                with self.assertRaises(self.m["Off"]) as off:
                    self.m["configure"](project)
                self.assertIn("%s is missing from project.json; the capability is off" % key, str(off.exception))

    def test_configure_applies_the_installed_project_policy_when_the_kit_has_a_config(self):
        (self.root / "config.json").write_text("{}")
        marker = {"repository": {"slug": "o/r", "defaultBranch": "main"}}
        fake = {"effective_project": lambda project: dict(self.good, seen=project)}
        with patch.dict(self.m["configure"].__globals__, {"PROCESS": str(self.root)}), \
                patch.object(runpy, "run_path", return_value=fake):
            config = self.m["configure"](marker)
        self.assertEqual(config["slug"], "o/r")


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.m = load()

    def failure(self, text, ids=("one", "two")):
        with self.assertRaises(self.m["Stop"]) as caught:
            self.m["parse_evidence"](text, set(ids), "evidence.md")
        self.assertEqual(caught.exception.code, 3)
        return str(caught.exception)

    def test_evidence_is_read_whole_or_refused_with_the_line_that_is_wrong(self):
        text = "PR 4 at head %s.\n\n## one\n- Result: PASS\n## Row timing\nignored\n## two\n- Result: FAIL\n" % HEAD
        self.assertEqual(self.m["parse_evidence"](text, {"one", "two"}, "e"), (HEAD, {"one": "PASS", "two": "FAIL"}))
        self.assertEqual(self.m["parse_evidence"]("Commit %s.\n" % HEAD, set(), "e"), (HEAD, {}))
        cases = [
            ("## Bad Id\n", "line 1: the heading `Bad Id` isn't a matrix row id"),
            ("## three\n", "the row three isn't in the project's matrix"),
            ("## one\n- Result: PASS\n## one\n", "the row one is listed twice"),
            ("## one\n## two\n- Result: PASS\n", "line 1: the row one has no `- Result:` line"),
            ("## one\n", "the row one has no `- Result:` line"),
            ("- Result: PASS\n", "is a result line outside a row section"),
            ("## one\n- Result:PASS\n", "which isn't its one `- Result: <result>` line"),
            ("## one\n- Result: PASS\n- Result: FAIL\n", "which isn't its one"),
        ]
        for body, expected in cases:
            with self.subTest(body=body):
                self.assertIn(expected, self.failure(body))

    def test_evidence_folder_and_reports_are_checked_before_use(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for call, expected in ((lambda: self.m["read_evidence"](str(folder / "none"), set()), "is not a folder"),
                                   (lambda: self.m["read_evidence"](str(folder), set()), "has no evidence.md")):
                with self.assertRaises(self.m["Stop"]) as caught:
                    call()
                self.assertEqual(caught.exception.code, 1)
                self.assertIn(expected, str(caught.exception))
            (folder / "evidence.md").write_text("no head line\n")
            with self.assertRaises(self.m["Stop"]) as caught:
                self.m["read_evidence"](str(folder), set())
            self.assertIn("has no `PR <n> at head <sha>.`", str(caught.exception))
            (folder / "evidence.md").write_text("Commit %s.\n## one\n- Result: FAIL\n" % HEAD)
            self.assertEqual(self.m["read_evidence"](str(folder), {"one"}), (HEAD, {"one": "FAIL"}))
            (folder / "r.txt").write_text("FAIL: t (a.B.t)\n")
            (folder / "dir").mkdir()
            self.assertEqual(self.m["read_report"](str(folder), "r.txt"), "FAIL: t (a.B.t)\n")
            for relative, why in (("../x", "outside"), ("dir", "missing, not a file"), ("absent", "missing, not a file")):
                with self.subTest(relative=relative), self.assertRaises(self.m["ReportError"]) as caught:
                    self.m["read_report"](str(folder), relative)
                self.assertIn(why, str(caught.exception))
            with patch.dict(self.m["read_report"].__globals__, {"MAX_REPORT": 3}), \
                    self.assertRaises(self.m["ReportError"]):
                self.m["read_report"](str(folder), "r.txt")
            (folder / "locked.txt").write_text("x")
            (folder / "locked.txt").chmod(0)
            if os.geteuid() != 0:
                with self.assertRaises(self.m["ReportError"]) as caught:
                    self.m["read_report"](str(folder), "locked.txt")
                self.assertIn("can't be read", str(caught.exception))
            (folder / "locked.txt").chmod(0o600)
            config = {"parsers": {"ut": ("unittest", "r.txt"), "gone": ("unittest", "absent")}}
            self.assertEqual(self.m["failing_tests"](config, str(folder), "ut", "train"), ({"a.B.t"}, None))
            self.assertEqual(self.m["failing_tests"](config, str(folder), "x", "train"), (None, "no parser"))
            self.assertIn("main report unreadable", self.m["failing_tests"](config, str(folder), "gone", "main")[1])
            (folder / "r.txt").write_text("all fine\n")
            self.assertEqual(self.m["failing_tests"](config, str(folder), "ut", "main"),
                             (None, "main report names no failing test"))


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.m = load()

    def test_printed_names_are_escaped_and_listed_with_a_bounded_count(self):
        self.assertEqual(self.m["escaped"]("a\nb\\n\x1b "), "a\\nb\\\\n\\x1b\\u2028")
        names = ["t%d" % number for number in range(12)]
        self.assertEqual(self.m["listed"](names), ", ".join(names[:10]) + " and 2 more (--json)")
        self.assertEqual(self.m["listed"](names[:2]), "t0, t1")
        query = self.m["search_query"]({"slug": "o/r", "bug_label": "bug"}, ['x"y\n' + "z" * 300])
        self.assertIn('repo:o/r is:issue is:open label:\\"bug\\"', query)
        self.assertNotIn("\\n", query)
        self.assertIn("z" * 200, query)
        self.assertNotIn("z" * 201, query)

    def test_each_verdict_prints_its_line_and_baseline_groups_tests_by_bug(self):
        item = self.m["item_lines"]
        self.assertEqual(item({"id": "r", "verdict": "EXEMPT", "result": "EXEMPT x", "tests": None}, SHA), ["r: EXEMPT x"])
        self.assertEqual(item({"id": "r", "verdict": "UNSETTLED", "reason": "why", "tests": None}, SHA),
                         ["r: UNSETTLED: why"])
        self.assertEqual(item({"id": "r", "verdict": "NEW", "tests": ["a"]}, SHA), ["r: NEW: a"])
        self.assertEqual(item({"id": "r", "verdict": "TRAIN-ONLY", "tests": ["a"]}, SHA),
                         ["r: TRAIN-ONLY (passes on main %s)" % SHA])
        row = {"id": "r", "verdict": "BASELINE", "tests": ["a", "b", "c"], "bugs": {"a": 9, "b": 3, "c": None}}
        self.assertEqual(item(row, SHA), [
            "baseline (fails on main %s): b — #3" % SHA, "baseline (fails on main %s): a — #9" % SHA,
            "baseline (fails on main %s): c — no open Bug" % SHA])

    def test_bug_search_answers_are_shape_checked_and_the_lowest_naming_issue_wins(self):
        good = {"data": {"rateLimit": {"remaining": 5}, "t0": {"nodes": [{"number": 8, "title": "a.t", "body": None}]}}}
        self.assertEqual(self.m["read_answer"](good, 1), (5, [[{"number": 8, "title": "a.t", "body": None}]]))
        for answer in (None, {"data": {}}, {"data": {"rateLimit": {"remaining": True}}},
                       {"data": {"rateLimit": {"remaining": 1}}},
                       {"data": {"rateLimit": {"remaining": 1}, "t0": {"nodes": [{"number": "x"}]}}}):
            with self.subTest(answer=answer), self.assertRaises(self.m["Stop"]) as caught:
                self.m["read_answer"](answer, 1)
            self.assertEqual(caught.exception.code, 3)
        issues = [{"number": 9, "title": "has a.t"}, {"number": 4, "body": "x a.t y"}, {"number": 2, "title": "other"}]
        self.assertEqual(self.m["lowest_bug"]("a.t", issues), 4)
        self.assertIsNone(self.m["lowest_bug"]("zzz", issues))


class RunTests(unittest.TestCase):
    """baseline-compare end to end against a real git repository, a fake qa-matrix and a fake gh."""

    def setUp(self):
        self.m = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "repo"
        self.root.mkdir()
        for command in (["init", "-q", "-b", "main"], ["-c", "user.name=T", "-c", "user.email=t@e.test", "commit",
                                                        "--allow-empty", "-qm", "base"]):
            subprocess.run(["git", "-C", self.root] + command, check=True)
        subprocess.run(["git", "-C", self.root, "remote", "add", "origin", str(self.root)], check=True)
        self.main_sha = subprocess.check_output(["git", "-C", self.root, "rev-parse", "HEAD"], text=True).strip()
        self.process = self.base / "process"
        self.process.mkdir()
        self.tmpdir = self.base / "tmp"
        self.tmpdir.mkdir()
        self.train = self.base / "train"
        self.main_folder = self.base / "main"
        self.train.mkdir()
        self.main_folder.mkdir()
        self.rows = ["ut", "worse", "fixed", "blocked", "absent", "silent"]
        self.project = {
            "repository": {"slug": "o/r", "defaultBranch": "main"}, "labels": {"type": ["bug"]},
            "baselineCompare": {"qaMatrix": "qa.sh", "bugLabel": "bug"}, "sqlPools": {"variable": "POOL"},
            "matrix": [{"id": row, "failures": {"parser": "unittest", "path": row + ".txt"}} for row in self.rows]
            + [{"id": "exempt"}, {"id": "ok"}, {"id": "nop"}, {"id": "pending"}, {"id": "empty",
               "failures": {"parser": "unittest", "path": "empty.txt"}}]}
        qa = self.root / "qa.sh"
        qa.write_text("#!/bin/sh\necho \"$@\" > %s\necho %s\n" % (self.base / "qa.args", self.main_folder / "evidence.md"))
        qa.chmod(0o755)
        self.project_file = self.process / "project.json"
        self.project_file.write_text(json.dumps(self.project))
        fails = lambda *names: "\n".join("FAIL: %s (m.C.%s)" % (n, n) for n in names) + "\n"
        for row, tests in (("ut", ("a", "b")), ("worse", ("x",)), ("fixed", ("y",)), ("blocked", ("z",)),
                           ("absent", ("w",)), ("silent", ("v",))):
            (self.train / (row + ".txt")).write_text(fails(*tests))
        (self.train / "empty.txt").write_text("nothing failed\n")
        (self.main_folder / "ut.txt").write_text(fails("a", "b", "c"))
        (self.main_folder / "worse.txt").write_text(fails("other"))
        (self.main_folder / "silent.txt").write_text("no failures named\n")
        (self.train / "evidence.md").write_text(
            "PR 7 at head %s.\n\n" % HEAD + "".join("## %s\n- Result: %s\n" % pair for pair in [
                ("ut", "FAIL"), ("worse", "FAIL"), ("fixed", "FAIL"), ("blocked", "FAIL"), ("absent", "FAIL"),
                ("silent", "FAIL"), ("exempt", "FAIL EXEMPT (known)"), ("ok", "PASS"), ("nop", "FAIL"),
                ("pending", "PENDING"), ("empty", "FAIL")]))
        (self.main_folder / "evidence.md").write_text(
            "Commit %s.\n\n" % self.main_sha + "".join("## %s\n- Result: %s\n" % pair for pair in [
                ("ut", "FAIL"), ("worse", "FAIL"), ("fixed", "PASS"), ("blocked", "BLOCKED"), ("silent", "FAIL")]))
        self.env = {"TMPDIR": str(self.tmpdir), "POOL": "pool-3"}

    def go(self, args, answers=(), env=None, gh=None):
        gh = gh or fake_gh(answers)
        out, err = io.StringIO(), io.StringIO()
        patches = {"LOCAL_KIT": True, "PROJECT_FILE": str(self.project_file), "ROOT": str(self.root), "PROCESS": str(self.process),
                   "set_status_module": lambda: gh}
        with patch.dict(self.m["main"].__globals__, patches), patch.object(signal, "signal"), \
                patch.object(sys, "stdout", out), patch.object(sys, "stderr", err):
            code = self.m["main"](args, self.env if env is None else env)
        return code, out.getvalue(), err.getvalue(), gh

    def answer(self, remaining, **bugs):
        data = {"rateLimit": {"remaining": remaining}}
        for index, issues in enumerate(bugs.get("issues", [])):
            data["t%d" % index] = {"nodes": issues}
        return {"data": data}

    def test_failing_rows_get_a_verdict_each_and_baseline_tests_are_matched_to_open_bugs(self):
        detail = self.base / "detail.json"
        answer = self.answer(50, issues=[[{"number": 21, "title": "m.C.a fails"}], []])
        code, out, err, gh = self.go(["--evidence", str(self.train), "--json", str(detail)], [answer])
        self.assertEqual((code, err), (2, ""))
        self.assertEqual((self.base / "qa.args").read_text().split()[:2], ["--ref", self.main_sha])
        rows_arg = (self.base / "qa.args").read_text().split()[3]
        self.assertEqual(rows_arg, "ut,worse,fixed,blocked,absent,silent")
        lines = out.splitlines()
        self.assertIn("baseline (fails on main %s): m.C.a — #21" % self.main_sha, lines)
        self.assertIn("baseline (fails on main %s): m.C.b — no open Bug" % self.main_sha, lines)
        for expected in ("worse: NEW: m.C.x", "fixed: TRAIN-ONLY (passes on main %s)" % self.main_sha,
                         "blocked: UNSETTLED: main run BLOCKED", "absent: UNSETTLED: main run has no row absent",
                         "silent: UNSETTLED: main report names no failing test", "nop: UNSETTLED: no parser",
                         "pending: UNSETTLED: train row PENDING",
                         "empty: UNSETTLED: train report names no failing test", "exempt: FAIL EXEMPT (known)"):
            self.assertIn(expected, lines)
        self.assertIn("9 failing rows: 1 baseline, 1 new, 1 train-only, 6 unsettled, 1 exempt; 1 passed; main %s; POOL=pool-3"
                      % self.main_sha, lines[-1])
        data = json.loads(detail.read_text())
        self.assertEqual((data["train_head"], data["exit"], data["passed"]), (HEAD, 2, 1))
        self.assertEqual(next(row for row in data["rows"] if row["id"] == "ut")["bugs"], {"m.C.a": 21, "m.C.b": None})
        self.assertEqual(len(gh.seen), 1)

    def test_a_rate_limited_run_saves_state_and_a_rerun_resumes_without_a_second_main_run(self):
        args = ["--evidence", str(self.train)]
        first = self.answer(50, issues=[[{"number": 21, "title": "m.C.a"}], [{"number": 5, "body": "m.C.b"}]])
        first["data"]["rateLimit"]["remaining"] = 0
        code, out, err, _ = self.go(args, [first])
        self.assertEqual(code, 75)
        self.assertIn("rate limited; state saved in", err)
        state = json.loads((self.tmpdir / "process/baseline-compare" / HEAD / "state.json").read_text())
        self.assertTrue(state["resumable"])
        self.assertEqual(state["bugs"], {"m.C.a": 21, "m.C.b": 5})
        (self.base / "qa.args").unlink()
        code, out, err, gh = self.go(args, [])
        self.assertEqual((code, err), (2, ""))
        self.assertFalse((self.base / "qa.args").exists())
        self.assertIn("baseline-compare: resumed from", out.splitlines()[0])
        self.assertEqual(gh.seen, [])
        self.assertFalse(json.loads((self.tmpdir / "process/baseline-compare" / HEAD / "state.json").read_text())["resumable"])
        # a finished run is not resumed: a failed gh call naming the limit stops again, any other failure is exit 3
        code, out, err, _ = self.go(args, [Limited("API rate limit exceeded")])
        self.assertEqual(code, 75)
        code, out, err, _ = self.go(args, [Limited("boom\n  broke")])
        self.assertEqual((code, err.strip()), (3, "baseline-compare: boom broke"))

    def test_bad_arguments_configuration_and_environment_stop_the_run_before_any_rerun(self):
        evidence = ["--evidence", str(self.train)]
        folder = self.tmpdir / "process/baseline-compare" / HEAD
        cases = [
            ([], None, 1, "usage: baseline-compare"),
            (["--evidence", ""], None, 1, "usage"),
            (evidence + evidence, None, 1, "usage"),
            (["--bogus", "x"], None, 1, "usage"),
            (evidence + ["--json", str(self.base)], None, 1, "is a folder"),
            (evidence + ["--json", str(self.base / "no/dir/x.json")], None, 1, "its folder doesn't exist"),
            (evidence, {"POOL": "x"}, 1, "TMPDIR is unset or not a folder"),
        ]
        for args, env, code, text in cases:
            with self.subTest(args=args):
                got, out, err, _ = self.go(args, env=env)
                self.assertEqual(got, code)
                self.assertIn(text, err)
        self.assertFalse((self.base / "qa.args").exists())
        locked = self.base / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        if os.geteuid() != 0:
            got, out, err, _ = self.go(evidence + ["--json", str(locked / "x.json")])
            self.assertIn("its folder can't be written", err)
        self.project_file.write_text("not json")
        self.assertIn("can't be read", self.go(evidence)[2])
        self.project_file.write_text("[]")
        self.assertIn("is not a JSON object", self.go(evidence)[2])
        self.project_file.write_text(json.dumps({"baselineCompare": []}))
        self.assertIn("baselineCompare must be an object", self.go(evidence)[2])
        self.project_file.write_text("{}")
        got, out, err, _ = self.go(evidence)
        self.assertEqual(got, 0)
        self.assertIn("baselineCompare is missing from project.json; the capability is off", out)
        self.project_file.write_text(json.dumps(self.project))
        self.tmpdir.joinpath("process").mkdir()
        self.tmpdir.joinpath("process/baseline-compare").write_text("a file in the way")
        got, out, err, _ = self.go(evidence)
        self.assertIn("the run folder", err)
        self.assertFalse(folder.exists())

    def test_git_and_qa_matrix_failures_are_exit_three_and_an_interrupt_is_exit_130(self):
        args = ["--evidence", str(self.train)]
        run = self.m["main"].__globals__
        (self.root / "qa.sh").write_text("#!/bin/sh\nexit 4\n")
        code, out, err, _ = self.go(args, [])
        self.assertEqual((code, err.strip()), (3, "baseline-compare: qa-matrix exited 4"))
        (self.root / "qa.sh").write_text("#!/bin/sh\necho nothing\n")
        self.assertIn("last line isn't an evidence file", self.go(args, [])[2])
        os.remove(self.root / "qa.sh")
        self.assertIn("qa-matrix can't start", self.go(args, [])[2])
        subprocess.run(["git", "-C", self.root, "remote", "set-url", "origin", str(self.base / "missing")], check=True)
        code, out, err, _ = self.go(args, [])
        self.assertEqual((code, err.strip()), (3, "baseline-compare: git fetch failed (exit 128)"))
        with patch.dict(run, {"fetch_main": lambda config, folder: (_ for _ in ()).throw(KeyboardInterrupt())}):
            temp = str(self.base / "left.tmp")
            Path(temp).write_text("x")
            run["TEMPS"].append(temp)
            code, out, err, _ = self.go(args, [])
        self.assertEqual((code, err.strip()), (130, "baseline-compare: interrupted"))
        self.assertFalse(Path(temp).exists())
        with self.assertRaises(KeyboardInterrupt):
            self.m["terminated"](signal.SIGINT, None)

    def test_git_helpers_report_a_missing_git_and_a_malformed_revision(self):
        log = str(self.base / "git.log")
        with patch.object(subprocess, "run", side_effect=OSError(2, "nope")) as _:
            with patch.dict(self.m["git"].__globals__, {"ROOT": str(self.root)}):
                with self.assertRaises(self.m["Stop"]) as caught:
                    self.m["git"](["status"], log)
        self.assertIn("git can't start", str(caught.exception))
        calls = iter(["", "not-a-sha\n"])
        with patch.dict(self.m["fetch_main"].__globals__, {"git": lambda arguments, log: next(calls)}):
            with self.assertRaises(self.m["Stop"]) as caught:
                self.m["fetch_main"]({"branch": "main"}, str(self.base))
        self.assertIn("no 40-digit commit", str(caught.exception))

    def test_state_is_resumed_only_from_a_matching_resumable_run_and_qa_matrix_is_stopped_gracefully(self):
        state = {"version": 1, "resumable": True, "evidence": "e", "main_sha": SHA, "bugs": {},
                 "main_evidence": str(self.main_folder), "rows": ["a", "b"]}
        path = self.base / "state.json"
        path.write_text(json.dumps(state))
        self.assertEqual(self.m["load_state"](str(path), "e", ["a"]), state)
        for change in ({"evidence": "x"}, {"resumable": False}, {"main_sha": "z"}, {"rows": ["a"]}, {"bugs": []},
                       {"main_evidence": str(self.base)}, {"version": 2}):
            with self.subTest(change=change):
                path.write_text(json.dumps(dict(state, **change)))
                self.assertIsNone(self.m["load_state"](str(path), "e", ["a", "b"]))
        path.write_text("{")
        self.assertIsNone(self.m["load_state"](str(path), "e", ["a"]))
        process = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); "
                                   "print('up', flush=True); time.sleep(30)"], start_new_session=True,
                                   stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        self.assertEqual(process.stdout.readline(), "up\n")
        with patch.dict(self.m["stop_qa_matrix"].__globals__, {"QA_MATRIX_STOP": 0.2}):
            self.m["stop_qa_matrix"](process)
        self.assertEqual(process.returncode, -signal.SIGKILL)
        gone = subprocess.Popen(["true"], start_new_session=True)
        gone.wait()
        self.m["stop_qa_matrix"](gone)
        self.assertEqual(gone.returncode, 0)

    def test_output_beyond_the_line_limit_is_cut_and_the_detail_is_written(self):
        self.project["matrix"] += [{"id": "e%d" % n} for n in range(45)]
        self.project_file.write_text(json.dumps(self.project))
        text = (self.train / "evidence.md").read_text() + "".join(
            "## e%d\n- Result: FAIL EXEMPT\n" % n for n in range(45))
        (self.train / "evidence.md").write_text(text)
        code, out, err, _ = self.go(["--evidence", str(self.train)], [self.answer(9, issues=[[], []])])
        lines = out.splitlines()
        self.assertEqual(len(lines), 40)
        self.assertRegex(lines[38], r"^baseline-compare: \d+ more lines, see .*detail\.json$")
        self.assertTrue(lines[39].startswith("baseline-compare: 9 failing rows"))


if __name__ == "__main__":
    unittest.main()
