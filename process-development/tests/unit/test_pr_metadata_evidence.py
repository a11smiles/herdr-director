from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_pr_metadata_pipeline import META, PROJECT, Fixture, FakeGitHub, pull, run_git

QA = "| Row | Head | Result |\n| --- | --- | --- |\n| Lint | %(h)s | PASS |\n| Targeted | %(h)s | PASS |\n| e2e | %(h)s | %(e2e)s |"


class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.fixture = Fixture(cls.folder.name)
        cls.settings = META["settings_of"](PROJECT)
        with chdir(cls.fixture.work):
            cls.found = META["notes"]()
            cls.paths = META["changed_paths"](cls.fixture.base, cls.fixture.head)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def call(self, name, github, *args, **kwargs):
        with chdir(self.fixture.work), patch.dict(META[name].__globals__, {"gh": github}):
            return META[name](*args, **kwargs)

    def pr(self, **changes):
        return pull(self.fixture, **changes)

    def table(self, e2e="PASS"):
        return QA % {"h": self.fixture.head, "e2e": e2e}

    def train(self, rows, **record):
        body = {"train": "train/t", "head": self.fixture.head, "base": self.fixture.base,
                "included": [{"pr": 9, "head": self.fixture.head, "issue": 7}],
                "runs": [{"kind": "other", "head": "0" * 40}, {"kind": "matrix", "head": self.fixture.head}],
                "matrix": rows}
        body.update(record)
        return {"number": 20, "state": "OPEN", "headRefName": "train/t", "body": "<!-- train-record v1\n%s\n-->" % json.dumps(body)}

    def confidence(self, github, pr, needs_review=False, settings=None):
        return self.call("confidence_of", github, "example/project", pr, self.fixture.head, settings or self.settings,
                         self.paths, needs_review)

    def test_each_kind_of_check_evidence_grades_the_confidence_ceiling(self):
        run = {"name": "unit-linux", "status": "completed", "conclusion": "success", "started_at": "2026-12-01T10:00:00Z"}
        old = dict(run, conclusion="failure", started_at="2026-11-01T10:00:00Z")
        pr = self.pr(body=self.table())
        result = self.confidence(FakeGitHub({}, runs=[old, run, {"name": 3}]), pr)
        self.assertEqual((result["ceiling"], result["failed"]), ("C4", []))
        self.assertEqual(result["basis"], ["Lint passed", "Unit tests passed", "Targeted passed", "E2E passed",
                                           "Acceptance passed"])
        self.assertEqual([(c["name"], c["source"], c["kind"]) for c in result["checks"]],
                         [("Lint", "qa-row", "static"), ("unit-linux", "check-run", "full-suite"),
                          ("Targeted", "qa-row", "targeted-test"), ("e2e", "qa-row", "e2e"), ("Accept", "command", "acceptance")])
        self.assertEqual(result["checks"][-1]["exit"], 0)
        self.assertEqual(result["securityReview"], "not-performed")
        # the e2e row comes from the train record when the description has none
        pr = self.pr(body=self.table("")[:self.table().index("| e2e")], trains=[self.train([{"id": "e2e", "result": "PASS x"}, {"id": 5}, "x"])])
        pr["body"] = pr["body"].rstrip("\n")
        result = self.confidence(FakeGitHub({}, runs=[run]), pr)
        self.assertEqual((result["ceiling"], result["checks"][3]["source"]), ("C4", "train-record"))
        # a failed run, a failed row and a command that fails to be a check
        failed = self.confidence(FakeGitHub({}, runs=[dict(run, conclusion="cancelled")]), self.pr(body=self.table("FAIL: x")))
        self.assertEqual((failed["ceiling"], failed["failed"]), ("C0", ["Unit tests", "E2E"]))
        self.assertEqual(failed["limitations"], ["Unit tests failed", "E2E failed"])
        unfinished = self.confidence(FakeGitHub({}, runs=[dict(run, status="in_progress")]), self.pr(body=""))
        self.assertEqual(unfinished["ceiling"], "C0")
        self.assertIn("Unit tests not run", unfinished["limitations"])
        without_token = self.confidence(FakeGitHub({}, token=False), self.pr(body=self.table()))
        self.assertEqual((without_token["ceiling"], META["NO_TOKEN"] in without_token["limitations"]), ("unknown", True))
        self.assertNotIn("Unit tests", " ".join(without_token["basis"] + without_token["limitations"]))

    def test_a_train_record_counts_only_for_its_own_head_and_ancestor_run(self):
        rows = [{"id": "e2e", "result": "PASS"}]
        pr = self.pr(trains=[self.train(rows)])
        train_rows = lambda pr: self.call("train_rows", FakeGitHub({}), pr, self.fixture.head, self.settings)  # noqa: E731
        self.assertEqual(train_rows(pr), {"e2e": "passed"})
        other_run = self.train(rows, runs=[{"kind": "matrix", "head": "f" * 40}])
        self.assertEqual(train_rows(self.pr(trains=[other_run])), {})
        unrelated = self.train(rows, included=[{"pr": 8, "head": self.fixture.head}])
        merged = dict(self.train([{"id": "e2e", "result": "FAIL"}]), number=21, state="MERGED")
        self.assertEqual(train_rows(self.pr(trains=[unrelated])), {})
        self.assertEqual(train_rows(self.pr(trains=[unrelated, merged])), {"e2e": "failed"})
        self.assertEqual(train_rows(self.pr(trains=[dict(merged, number=22), dict(merged, number=23, body="<!-- train-record v1\nnope\n-->"),
                                                    dict(merged, state="CLOSED", number=24), {"number": "x"}, "x",
                                                    dict(merged, headRefName="other/x", number=25)])), {"e2e": "failed"})
        self.assertEqual(train_rows(self.pr()), {})
        self.assertEqual(train_rows(self.pr(trains=[dict(merged, body="<!-- train-record v1\nnope\n-->")])), {})
        self.assertEqual(self.call("is_ancestor", FakeGitHub({}), self.fixture.base, "f" * 40, 20), False)
        self.assertEqual(self.call("is_ancestor", FakeGitHub({}), self.fixture.base, self.fixture.head, 20), True)

    def test_commands_run_in_the_clone_and_merged_prs_use_their_own_recorded_results(self):
        entry = lambda **changes: dict({"name": "n", "label": "L", "kind": "static", "source": "command",  # noqa: E731
                                        "command": [sys.executable, "-c", "import sys; sys.exit(%d)" % changes.pop("code", 0)]},
                                       **changes)
        pr = self.pr()
        root = str(self.fixture.work)
        run = META["run_command"]
        self.assertEqual(run(entry(), pr, root), ("passed", 0))
        self.assertEqual(run(entry(code=2), pr, root), ("failed", 2))
        self.assertEqual(run(entry(code=2, kind="acceptance"), pr, root), ("not run", 2))
        self.assertEqual(run(entry(code=5), pr, root), ("not run", 5))
        self.assertEqual(run(entry(command=["/definitely/not/a/program"]), pr, root), ("not run", None))
        self.assertEqual(run(entry(command=["@process/scripts/x"]), pr, root), ("not run", None))
        with_issue = entry(command=[sys.executable, "-c", "import sys; sys.exit(int(sys.argv[1]) - 7)", "<issue>"])
        self.assertEqual(run(with_issue, pr, root), ("passed", 0))
        self.assertEqual(run(with_issue, self.pr(closingIssuesReferences={"nodes": []}), root), ("not run", None))
        self.assertEqual(META["closing_issue"](self.pr(closingIssuesReferences={"nodes": [{"number": 1}, {"number": 2}]})), None)
        label = {"label": "L"}
        recorded = lambda **block: self.pr(body="<!-- pr-metadata:\n%s\n-->" % json.dumps(block))  # noqa: E731
        basis = {"attribution": {"basis": META["BASIS"] % self.fixture.head[:12]}}
        for block, expected in (
                (dict(basis, assessments={"confidence": {"basis": ["L passed"]}}), "passed"),
                (dict(basis, assessments={"confidence": {"limitations": ["L failed"]}}), "failed"),
                (dict(basis, assessments={"confidence": {"basis": ["M passed"]}}), "not run"),
                ({"attribution": {"basis": "other"}, "assessments": {"confidence": {"basis": ["L passed"]}}}, "not run")):
            with self.subTest(expected=expected):
                self.assertEqual(META["recorded_result"](label, recorded(**block), self.fixture.head), (expected, None))
        self.assertEqual(META["recorded_result"](label, self.pr(body="<!-- pr-metadata:\nnope\n-->"), self.fixture.head), ("not run", None))
        merged = self.pr(state="MERGED", body=recorded(**dict(basis, assessments={"confidence": {"basis": ["Acceptance passed"]}}))["body"])
        result = self.confidence(FakeGitHub({}, runs=[]), merged)
        self.assertEqual(result["checks"][-1], {"name": "Accept", "label": "Acceptance", "kind": "acceptance",
                                                "source": "command", "result": "passed"})

    def test_security_check_runs_are_trusted_only_with_the_right_app_and_workflow(self):
        head, slug = self.fixture.head, "example/project"
        trusted = META["trusted_security_check"]
        github = FakeGitHub({})
        run = {"head_sha": head, "name": "CodeQL", "app": {"id": 57789}}
        self.assertTrue(trusted(slug, head, run, {}))
        for changed in (dict(head_sha="x"), dict(app={"id": 1}), dict(name="Other")):
            self.assertFalse(trusted(slug, head, dict(run, **changed), {}))
        job = {"head_sha": head, "name": "Analyze (python)", "app": {"id": 15368}, "id": 55, "check_suite": {"id": 77},
               "details_url": "https://github.com/%s/actions/runs/33/job/55" % slug}
        workflow = {"event": "dynamic", "head_sha": head, "repository": {"full_name": slug}, "check_suite_id": 77,
                    "path": "dynamic/github-code-scanning/codeql"}
        fetched = []

        def api(*args, parse=True):
            fetched.append(args[1])
            return workflow
        cache = {}
        with patch.dict(META["trusted_security_check"].__globals__, {"gh": api}):
            self.assertTrue(trusted(slug, head, job, cache))
            self.assertTrue(trusted(slug, head, job, cache))
            for bad in (dict(id=56), dict(details_url="https://elsewhere/actions/runs/33/job/55"),
                        dict(check_suite={"id": 1}), dict(name="Build"), dict(details_url=None)):
                self.assertFalse(trusted(slug, head, dict(job, **bad), {}), bad)
        self.assertEqual(fetched[:1], ["repos/%s/actions/runs/33" % slug])
        self.assertEqual(fetched.count("repos/%s/actions/runs/33" % slug), 2)  # one cached read, one for the wrong suite
        runs = [dict(job, conclusion="success", status="completed", started_at="1"), dict(run, status="completed", conclusion="failure"),
                dict(run, name="CodeQL", app={"id": 5}, status="completed", conclusion="success"),
                {"name": "plain", "status": "queued"}]
        page = {"check_runs": runs}
        with patch.dict(META["check_runs"].__globals__, {"gh": lambda *a, parse=True: workflow if "/actions/" in a[1] else page}):
            results = META["check_runs"](slug, head, ["CodeQL", "Analyze (*)"])
        self.assertEqual(results, {"Analyze (python)": "passed", "CodeQL": "failed", "plain": "not run"})
        full = {"check_runs": [{"name": "n%d" % i, "status": "completed", "conclusion": "success"} for i in range(100)]}
        pages = [full, {"check_runs": [{"name": "last", "status": "completed", "conclusion": "timed_out"}]}]
        with patch.dict(META["check_runs"].__globals__, {"gh": lambda *a, parse=True: pages.pop(0)}):
            results = META["check_runs"](slug, head, [])
        self.assertEqual((len(results), results["last"]), (101, "failed"))
