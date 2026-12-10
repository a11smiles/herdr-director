import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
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

SCOPES = [
    {"id": "web", "paths": ["web/**/*.ts", "web/*.json"], "checks": [{"id": "web-test", "command": ["npm", "test"], "note": "n"}]},
    {"id": "docs", "paths": ["docs/**", "*.md"], "docsOnly": True, "checks": [{"id": "mirrors", "command": ["x", "<f>"]}]},
]


def project_with(scopes=SCOPES, **extra):
    return {"repository": {"slug": "o/r", "defaultBranch": "main"}, "review": {"scopes": scopes}, **extra}


class ReviewScopeBase(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules), \
                patch.object(signal, "signal", lambda *a: None):
            self.rs = runpy.run_path(str(scripts / "review-scope.py"))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for patcher in (patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules),
                        patch.dict(os.environ, {"TMPDIR": str(self.root / "tmp")})):
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.root / "tmp").mkdir()
        self.rs["CREATED"].clear()

    def write_project(self, value):
        path = self.root / "project.json"
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        self.rs["read_project"].__globals__["PROJECT_FILE"] = str(path)

    def stop(self, fn, *args):
        with self.assertRaises(self.rs["Stop"]) as cm:
            fn(*args)
        return cm.exception


class ReviewScopeParsingTests(ReviewScopeBase):
    def test_parse_args_accepts_pr_since_and_json_once(self):
        self.assertEqual(self.rs["parse_args"](["12", "--since", "abc1234", "--json"]), (12, "abc1234", True))
        self.assertEqual(self.rs["parse_args"](["--json", "7"]), (7, None, True))
        for bad in ([], ["0"], ["x"], ["1", "2"], ["1", "--json", "--json"], ["1", "--since"], ["1", "--since", "zz"],
                    ["1", "--since", "abcdef0", "--since", "abcdef1"]):
            with self.subTest(bad=bad):
                e = self.stop(self.rs["parse_args"], bad)
                self.assertEqual((e.code, e.message), (1, self.rs["USAGE"]))

    def test_read_project_validates_every_entry_and_names_it(self):
        cases = [
            ("{bad", "can't be read as JSON"),
            ("[]", "must be a JSON object"),
            (project_with([{"id": "a", "paths": ["x"], "checks": [{"id": "c", "command": ["@process/../x"]}]}]), "shared script unavailable"),
            (project_with([{"id": "a", "paths": [], "checks": []}]), "review.scopes[0].paths must be a non-empty list"),
            (project_with([{"id": "a", "paths": ["x"], "docsOnly": "yes", "checks": [{"id": "c", "command": ["c"]}]}]), "docsOnly must be true or false"),
            (project_with([{"id": "a", "paths": ["x"], "checks": [{"id": "c", "command": ["c"], "note": 3}]}]), "checks[0].note must be a string"),
            (project_with([{"id": "a", "paths": ["x"], "checks": [3]}]), "checks[0] must be an object"),
            (project_with([{"id": "a", "paths": ["x"], "checks": [{"id": "c", "command": ["c"]}]}] * 2), "repeats a"),
            ({"repository": {"slug": "noslash", "defaultBranch": "m"}, "review": {"scopes": SCOPES}}, "owner/name"),
            ({"repository": {"slug": "o/r", "defaultBranch": 5}, "review": {"scopes": SCOPES}}, "repository.defaultBranch"),
            ({"repository": {"slug": "o/r", "defaultBranch": "m"}, "review": 3}, "review must be an object"),
        ]
        for value, message in cases:
            with self.subTest(message=message):
                self.write_project(value)
                e = self.stop(self.rs["read_project"])
                self.assertEqual(e.code, 1)
                self.assertIn(message, e.message)

    def test_read_project_returns_scopes_or_none_when_capability_is_off(self):
        self.write_project(project_with())
        got = self.rs["read_project"]()
        self.assertEqual((got["owner"], got["name"], got["default"]), ("o", "r", "main"))
        self.assertEqual([s["id"] for s in got["scopes"]], ["web", "docs"])
        self.assertEqual(got["scopes"][0]["checks"][0]["note"], "n")
        self.assertTrue(got["scopes"][1]["docsOnly"])
        for off in ({"repository": {"slug": "o/r", "defaultBranch": "m"}}, {"review": {}}):
            self.write_project(off)
            self.assertIsNone(self.rs["read_project"]())

    def test_glob_matching_keeps_star_inside_one_folder(self):
        scope = {"paths": ["web/**/*.ts", "docs/**", "*.md", "a?c/x"]}
        m = self.rs["matching"]
        for path, expected in (("web/a/b/c.ts", True), ("web/c.ts", True), ("web/c.js", False), ("docs/x/y", True),
                               ("docs", False), ("README.md", True), ("sub/README.md", False), ("abc/x", True),
                               ("a/c/x", False)):
            with self.subTest(path=path):
                self.assertEqual(m(scope, path), expected)

    def test_classify_text_lines_and_rule_text(self):
        scopes = [dict(s, docsOnly=s.get("docsOnly", False)) for s in SCOPES]
        hits, unmapped, only_docs = self.rs["classify"](scopes, ["docs/a.md", "README.md"])
        self.assertEqual((hits["docs"], unmapped, only_docs), (["docs/a.md", "README.md"], [], True))
        hits, unmapped, only_docs = self.rs["classify"](scopes, ["docs/a.md", "web/x.ts", "other"])
        self.assertEqual((hits["web"], unmapped, only_docs), (["web/x.ts"], ["other"], False))
        self.assertEqual(self.rs["classify"](scopes, [])[2], False)
        base, head = "b" * 40, "h" * 40
        self.assertEqual(self.rs["rule_text"](base, head, None), "rule: merge-base bbbbbbbbbbbb..hhhhhhhhhhhh")
        self.assertEqual(self.rs["rule_text"](base, head, "abcdef0123456789"),
                         "rule: since abcdef012345..hhhhhhhhhhhh within merge-base bbbbbbbbbbbb..hhhhhhhhhhhh")
        many = [{"id": "s%d" % n, "docsOnly": False, "paths": ["p"], "checks": [{"id": "c"}]} for n in range(60)]
        doc = self.rs["build_document"](5, head, base, None, scopes, ["docs/a.md"], "/d/scope.json")
        self.assertEqual(doc["docsOnly"], True)
        lines = self.rs["text_lines"](doc)
        self.assertEqual(lines[0], self.rs["DOCS_ONLY"])
        self.assertEqual(lines[-2], "unmapped: 0")
        doc["scopes"] = many
        lines = self.rs["text_lines"](doc)
        self.assertEqual(len(lines), 40)
        self.assertIn("... 26 more scopes in /d/scope.json", lines[-3])

    def test_interrupt_removes_run_folder_and_exits_130(self):
        folder = self.root / "made"
        folder.mkdir()
        self.rs["CREATED"].append(str(folder))
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            self.rs["interrupt"](signal.SIGTERM, None)
        self.assertEqual(cm.exception.code, 130)
        self.assertFalse(folder.exists())
        self.assertIn("interrupted by SIGTERM", err.getvalue())
        installed = []
        with patch.object(signal, "signal", lambda n, h: installed.append(n)):
            self.rs["install_interrupt"]()
        self.assertEqual(set(installed), {signal.SIGINT, signal.SIGTERM, signal.SIGHUP})


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class ReviewScopeRunTests(ReviewScopeBase):
    def setUp(self):
        super().setUp()
        origin = self.root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        self.clone = self.root / "clone"
        subprocess.run(["git", "clone", "-q", str(origin), str(self.clone)], check=True, capture_output=True)
        git(self.clone, "checkout", "-q", "-b", "main")
        self.put("README.md", "x")
        git(self.clone, "commit", "-qm", "base")
        self.base = git(self.clone, "rev-parse", "HEAD")
        git(self.clone, "push", "-q", "origin", "main")
        git(self.clone, "checkout", "-q", "-b", "pr")
        self.put("web/a.ts", "1")
        git(self.clone, "commit", "-qm", "one")
        self.mid = git(self.clone, "rev-parse", "HEAD")
        self.put("docs/z.md", "1")
        self.put("tools/unmapped.sh", "1")
        git(self.clone, "commit", "-qm", "two")
        self.head = git(self.clone, "rev-parse", "HEAD")
        git(self.clone, "push", "-q", "origin", "pr")
        self.write_project(project_with())
        self.gh_calls = []
        self.answer = {"data": {"pr": {"pullRequest": {"headRefOid": self.head}}}}
        owner = self

        class Failure(Exception):
            pass

        def gh(*args):
            owner.gh_calls.append(args)
            if isinstance(owner.answer, Exception):
                raise owner.answer
            return owner.answer

        self.Failure = Failure
        sys.modules["gh_process"] = SimpleNamespace(gh=gh, Failure=Failure)
        cwd = os.getcwd()
        os.chdir(self.clone)
        self.addCleanup(os.chdir, cwd)

    def put(self, name, text):
        p = self.clone / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        git(self.clone, "add", name)

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.rs["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def _main_reports_candidates_by_scope_and_exits_two_for_unmapped(self):
        code, out, _ = self.main("9")
        self.assertEqual(code, 2)
        lines = out.splitlines()
        self.assertEqual(lines[0], "review-scope #9 %s: candidates; the reviewer decides what to run" % self.head[:12])
        self.assertEqual(lines[1], "rule: merge-base %s..%s" % (self.base[:12], self.head[:12]))
        self.assertIn("web 1 paths -> web-test", lines)
        self.assertIn("docs 1 paths -> mirrors", lines)
        self.assertIn("unmapped: 1", lines)
        detail = json.loads((self.root / "tmp/process/review-scope/9-base/scope.json").read_text())
        self.assertEqual(detail["unmapped"], ["tools/unmapped.sh"])
        self.assertNotIn("tools/unmapped.sh", out)
        self.assertEqual(len(self.gh_calls), 1)

    def _main_since_narrows_paths_and_json_prints_the_document(self):
        code, out, _ = self.main("9", "--since", self.mid, "--json")
        self.assertEqual(code, 2)
        doc = json.loads(out)
        self.assertEqual(doc["since"], self.mid)
        self.assertEqual(doc["counts"], {"paths": 2, "scopesHit": 1, "unmapped": 1})
        self.assertEqual(doc["scopes"][0]["paths"], ["docs/z.md"])
        self.assertTrue((self.root / "tmp/process/review-scope" / ("9-" + self.mid) / "scope.json").is_file())
        code, _, err = self.main("9", "--since", "0123456")
        self.assertEqual(code, 1)
        self.assertIn("is not a commit", err)

    def _main_exit_zero_for_docs_only_and_off_switch(self):
        git(self.clone, "reset", "-q", "--hard", self.mid)
        only_docs = [dict(SCOPES[0], paths=["web/**"]), SCOPES[1]]
        self.write_project(project_with(only_docs))
        self.answer = {"data": {"pr": {"pullRequest": {"headRefOid": self.mid}}}}
        git(self.clone, "push", "-q", "-f", "origin", "pr")
        code, out, _ = self.main("3")
        self.assertEqual((code, "unmapped: 0" in out), (0, True))
        self.write_project({"repository": {"slug": "o/r", "defaultBranch": "main"}})
        self.gh_calls.clear()
        code, out, _ = self.main("3")
        self.assertEqual((code, out.strip(), self.gh_calls), (0, self.rs["OFF"], []))

    def _main_gh_failures_exit_three_and_rate_limit_writes_state(self):
        cases = [
            ({"data": {"pr": {"pullRequest": None}}}, "no head commit"),
            ({"data": 3}, "unexpected shape"),
            ({"data": {"pr": {"pullRequest": {"headRefOid": "short"}}}}, "no head commit"),
            (self.Failure("no such PR\nmore"), "no such PR"),
        ]
        for answer, message in cases:
            with self.subTest(message=message):
                self.answer = answer
                code, _, err = self.main("9")
                self.assertEqual(code, 3)
                self.assertIn(message, err)
                self.assertNotIn("more", err)
        self.answer = self.Failure("API rate limit exceeded")
        code, out, _ = self.main("9")
        self.assertEqual(code, 75)
        state = self.root / "tmp/process/review-scope/9-base/state.json"
        self.assertEqual(json.loads(state.read_text()), {"step": "head"})
        self.assertIn(str(state), out)
        sys.modules.pop("gh_process")
        with patch.dict(sys.modules, {"gh_process": None}):
            code, _, err = self.main("9")
        self.assertEqual(code, 3)
        self.assertIn("can't load set_status.py", err)

    def _git_failures_exit_three(self):
        self.answer = {"data": {"pr": {"pullRequest": {"headRefOid": "e" * 40}}}}
        code, _, err = self.main("9")
        self.assertEqual(code, 3)
        self.assertIn("git fetch failed", err)
        self.assertFalse((self.root / "tmp/process/review-scope/9-base").exists())
        with patch.dict(self.rs["run_git"].__globals__["subprocess"].__dict__, {"run": lambda *a, **k: (_ for _ in ()).throw(OSError("boom"))}):
            self.assertIn("can't run git: boom", self.stop(self.rs["git"], "status").message)

    def test_main_reports_paths_by_scope_and_narrows_with_since(self):
        self._main_reports_candidates_by_scope_and_exits_two_for_unmapped()
        self._main_since_narrows_paths_and_json_prints_the_document()

    def test_main_exits_zero_when_nothing_is_unmapped_or_capability_is_off(self):
        self._main_exit_zero_for_docs_only_and_off_switch()

    def test_main_maps_gh_and_git_failures_to_exit_codes(self):
        self._main_gh_failures_exit_three_and_rate_limit_writes_state()
        self._git_failures_exit_three()
