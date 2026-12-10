import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
IDENTITY = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
RULES = {"branch": "^issue-([1-9][0-9]*)-.+$", "closing": "(?i)closes #([0-9]+)", "refs": "Refs #([0-9]+)"}
GOOD = "Lane: Standard\nRefs #5\n"


def completed(out="", code=0, err=""):
    return subprocess.CompletedProcess([], code, out, err)


class CommitCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        scripts = self.root / "kit/scripts"
        scripts.mkdir(parents=True)
        self.scripts = scripts
        self.module = runpy.run_path(str(SCRIPTS / "commit-check.py"))
        # as if the script sat in this folder, so a shared config.json is beside it only when a test writes one
        here = patch.dict(self.module["main"].__globals__, __file__=str(scripts / "commit-check.py"))
        here.start()
        self.addCleanup(here.stop)
        self.Failure = self.module["Failure"]
        patcher = patch.dict(os.environ, IDENTITY)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(os.chdir, os.getcwd())
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / ".process").mkdir()
        self.project({"repository": {"defaultBranch": "main"}, "commitCheck": RULES})
        self.commit("start")
        os.chdir(self.repo)

    def git(self, *args, **options):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True, **options).stdout.strip()

    def project(self, value):
        (self.repo / ".process/project.json").write_text(value if isinstance(value, str) else json.dumps(value))

    def commit(self, message):
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True)
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def body(self, text):
        path = self.root / "body.md"
        path.write_text(text)
        return str(path)

    def call(self, *argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), patch.object(sys, "stdin", io.StringIO(stdin)):
            code = self.module["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def helper(self, name, *argv, stdin=""):
        """Run one of main's two checks directly, reporting a Failure the way main does."""
        options, head = self.module["parse"](list(argv))
        root = self.module["run"](["git", "rev-parse", "--show-toplevel"]).stdout.strip()
        project = self.module["load_project"](root)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), patch.object(sys, "stdin", io.StringIO(stdin)):
            try:
                code = self.module[name](root, project, options, head)
            except self.Failure as error:
                print("commit-check: %s" % error, file=sys.stderr)
                code = 2
        return code, out.getvalue(), err.getvalue()

    def test_a_branch_passes_whose_commits_and_body_hold_the_delivery_lines(self):
        self.git("checkout", "-qb", "issue-5-feature")
        head = self.commit("one\n\n" + GOOD)
        body = self.body("Closes #5\nLane: Standard\nHead: %s\n" % head[:10])
        self.assertEqual(self.helper("check_current", "--body-file", body), (0, "commit-check: issue-5-feature: 1 commit, no problems found\n", ""))
        other = self.commit("two\n\n- Lane:\tHigh\nRefs #5\n")
        self.assertEqual(self.helper("check_current", "--body-file", body, "--branch", "issue-5-feature", other, "--base", "main")[0], 1)
        self.assertEqual(self.helper("check_current", "--base", "main", head)[1], "commit-check: issue-5-feature: 1 commit, no problems found\n")

    def test_a_branch_reports_one_line_per_problem_in_the_commits_and_the_body(self):
        self.git("checkout", "-qb", "issue-5-feature")
        self.commit("no lane\n\nRefs #5\n")
        self.commit("two lanes\n\nLane: High\nLane: Trivial\nRefs #5\n")
        self.commit("bad lane\n\nLane: Giant\nRefs #5\n")
        self.commit("no refs\n\nLane: Standard\n")
        head = self.commit("empty lane\n\nLane:\nRefs #5\n")
        body = self.body("Closes #6 and closes #7\nsee /Users/me/x and /tmp/y\nLane: High\nLane: High\nHead: 1234567\n"
                         "names deadbee and %s\n" % ("a" * 40))
        code, out, err = self.helper("check_current", "--body-file", body)
        self.assertEqual((code, out), (1, ""))
        for expected in ("has no Lane: line", "has 2 Lane: lines; it needs exactly one",
                         "Lane: line names Giant, not Trivial, Standard or High",
                         "has no Refs #5 line", "Lane: line names no lane",
                         "the PR body holds a local path: /Users/me/x", "holds a local path: /tmp/y",
                         "the PR body has 2 closing keywords; it needs exactly one",
                         "the PR body has 2 Lane: lines", "the body's Head: 1234567 isn't the PR head " + head,
                         "names deadbee, which isn't a commit", "names " + "a" * 40 + ", which isn't a commit"):
            self.assertIn(expected, err)
        self.assertTrue(all(line.startswith("commit-check: issue-5-feature: ") for line in err.splitlines()))
        self.assertEqual(self.helper("check_current", "--body-file", self.body("Closes #9\nLane: Standard\nHead: %s\n" % head))[2].count(
            "branch issue-5-feature names #5, but the PR closes #9"), 1)
        self.assertIn("the body has no Head: <sha> line", self.helper("check_current", "--body-file", self.body("Closes #5\nLane: High\n"))[2])

    def test_a_push_checks_only_the_commits_a_push_adds_and_skips_the_default_branch_and_tags(self):
        self.git("checkout", "-qb", "issue-5-feature")
        first = self.commit("one\n\n" + GOOD)
        second = self.commit("two\n\nno delivery lines\n")
        zero = "0" * 40
        lines = "\n".join(["refs/heads/main %s refs/heads/main %s" % (first, zero),
                           "(delete) %s refs/heads/old %s" % (zero, first),
                           "refs/tags/v1 %s refs/tags/v1 %s" % (first, zero),
                           "refs/heads/issue-5-feature %s refs/heads/issue-5-feature %s" % (second, first)])
        code, out, err = self.helper("check_pushed", "--pre-push", "origin", "url", stdin=lines)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("commit %s has no Lane: line" % second[:8], err)
        self.assertNotIn(first[:8], err)
        new = "refs/heads/issue-5-feature %s refs/heads/issue-5-feature %s\n" % (first, zero)
        self.assertEqual(self.helper("check_pushed", "--pre-push", "origin", "url", stdin=new),
                         (0, "commit-check: issue-5-feature: 1 commit, no problems found\n", ""))
        self.assertEqual(self.helper("check_pushed", "--pre-push", "origin", "url", stdin=""), (0, "", ""))
        unknown = "refs/heads/issue-5-feature %s refs/heads/issue-5-feature %s\n" % (second, "f" * 40)
        code, _, err = self.helper("check_pushed", "--pre-push", "origin", "url", stdin=unknown)
        self.assertEqual(code, 2)
        self.assertIn("this clone doesn't have; fetch, then push again", err)
        self.assertEqual(self.helper("check_pushed", "--pre-push", "origin", "url", stdin="one two\n")[0], 2)

    def test_main_exits_two_for_bad_arguments_unusable_projects_and_missing_bases_or_heads(self):
        usage = self.module["USAGE"]
        for argv in (["--bogus"], ["a", "b"], ["--base"], ["--pre-push", "origin"], ["--pre-push", "o", "u", "head"]):
            with self.subTest(argv):
                self.assertEqual(self.call(*argv), (2, "", "commit-check: %s\n" % usage))
        self.git("checkout", "-q", "--detach")
        self.assertIn("HEAD is detached; pass --branch", self.call()[2])
        self.git("checkout", "-q", "main")
        self.assertIn("rev-parse failed", self.call("--branch", "x", "--base", "main", "nonexistent")[2])
        self.project({"commitCheck": RULES})
        self.git("branch", "-m", "trunk")
        self.assertIn("no default branch found", self.call("--branch", "x")[2])
        self.git("branch", "-m", "main")
        self.assertEqual(self.call("--branch", "x", "--body-file", str(self.root / "absent"))[0], 2)
        os.chdir(self.root)
        self.assertEqual(self.call()[0], 2)

    def test_load_project_reads_the_rules_and_names_each_invalid_setting(self):
        load = self.module["load_project"]
        repository, rules = load(str(self.repo))
        self.assertEqual((repository, sorted(rules)), ({"defaultBranch": "main"}, ["branch", "closing", "refs"]))
        self.assertEqual(rules["closing"].findall("Closes #4\nCloses #5"), ["4", "5"])
        self.project({})
        self.assertEqual(load(str(self.repo)), ({}, {}))
        cases = [("{", "cannot read"), ("[]", "is not a JSON object"), ('{"repository": 1}', "repository is not an object"),
                 ('{"repository": {"slug": ""}}', "repository.slug is not a non-empty string"),
                 ('{"commitCheck": []}', "commitCheck is not an object"),
                 ('{"commitCheck": {"branch": ""}}', "commitCheck.branch is not a non-empty string"),
                 ('{"commitCheck": {"refs": "("}}', "commitCheck.refs is not a regular expression"),
                 ('{"commitCheck": {"closing": "a|b"}}', "needs exactly one capture group")]
        for text, message in cases:
            self.project(text)
            with self.subTest(text), self.assertRaises(self.Failure) as raised:
                load(str(self.repo))
            self.assertIn(message, str(raised.exception))
        with self.assertRaises(self.Failure) as raised:
            load(str(self.root))
        self.assertIn("no .process/project.json", str(raised.exception))
        shutil.copy2(SCRIPTS / "train_project.py", self.scripts / "train_project.py")
        (self.root / "kit/config.json").write_text("{}")
        (self.root / "kit/runtime").mkdir()
        (self.root / "kit/runtime/settings.py").write_text(
            "def project_settings(value):\n    return dict(value, repository={'slug': 'shared/x'})\n")
        self.project({})
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            sys.modules.pop("train_project", None)  # another test may have imported the kit's own copy
            self.assertEqual(load(str(self.repo))[0], {"slug": "shared/x"})

    def test_base_ref_prefers_the_argument_then_the_configured_branch_then_origins_head_then_main_or_master(self):
        base_ref = self.module["base_ref"]
        root = str(self.repo)
        self.assertEqual(base_ref(root, {}, "feature"), ("feature", None))
        self.assertEqual(base_ref(root, {"defaultBranch": "main"}, None), ("refs/heads/main", "main"))
        self.assertEqual(base_ref(root, {}, None), ("refs/heads/main", "main"))
        self.git("branch", "-m", "master")
        self.assertEqual(base_ref(root, {}, None), ("refs/heads/master", "master"))
        with self.assertRaises(self.Failure) as raised:
            base_ref(root, {"defaultBranch": "main"}, None)
        self.assertIn("the default branch main isn't here as origin/main or main", str(raised.exception))
        remote = self.root / "origin.git"
        self.git("init", "-q", "--bare", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", "master")
        self.git("fetch", "-q", "origin")
        self.git("remote", "set-head", "origin", "master")
        self.git("branch", "-m", "other")
        self.assertEqual(base_ref(root, {}, None), ("origin/master", "master"))
        self.assertEqual(base_ref(root, {"defaultBranch": "master"}, None), ("refs/remotes/origin/master", "master"))
        self.git("remote", "remove", "origin")
        with self.assertRaises(self.Failure) as raised:
            base_ref(root, {}, None)
        self.assertIn("no default branch found", str(raised.exception))

    def fake_gh(self, responses):
        """Stands in for gh: `responses` maps the command's first words to a CompletedProcess; the calls are kept."""
        self.calls = []

        def gh(root, *args):
            self.calls.append(args)
            for words, answer in responses.items():
                if args[:len(words)] == words:
                    return answer
            raise AssertionError("unexpected gh call %r" % (args,))
        return patch.dict(self.module["check_branch"].__globals__, gh=gh)

    def github_project(self):
        return ({"host": "github", "slug": "org/demo", "defaultBranch": "main"},
                {name: re.compile(pattern, 0 if name == "branch" else re.MULTILINE)
                 for name, pattern in RULES.items()})

    def test_check_branch_with_the_code_host_checks_the_task_issue_earlier_pull_requests_and_shas(self):
        self.git("checkout", "-qb", "issue-4-earlier")
        earlier = self.commit("earlier\n\nLane: Standard\nRefs #4\n")
        self.git("checkout", "-qb", "issue-5-feature")
        head = self.commit("mine\n\nLane: High\n")
        self.git("checkout", "-q", "main")
        self.git("checkout", "-qb", "side")
        side = self.commit("side")
        self.git("checkout", "-q", "issue-5-feature")
        body = "Closes #5\nLane: Standard\nHead: %s\nsee %s and %s and 1234567\n" % (head[:8], earlier[:9], side[:9])
        responses = {
            ("pr", "view"): completed(json.dumps({"body": body, "number": 8})),
            ("pr", "list"): completed(json.dumps([
                {"number": 3, "headRefName": "issue-4-earlier", "headRefOid": earlier},
                {"number": 7, "headRefName": "x", "headRefOid": "0" * 40}, {"number": 9, "headRefName": "y", "headRefOid": earlier}])),
            ("api",): completed(json.dumps({"body": "Lane: Trivial\n", "parent_issue_url": "https://api.github.com/repos/org/demo/issues/2"}))}
        with self.fake_gh(responses):
            problems, notes, count = self.module["check_branch"](str(self.repo), self.github_project(), "issue-5-feature",
                                                                  "HEAD", "main", None)
        self.assertEqual((notes, count), ([], 1))
        for expected in ("commit %s's Lane: line names High, but #5's is Trivial" % head[:8],
                         "the PR body's Lane: line names Standard, but #5's is Trivial",
                         "commit %s has no Refs #5 line" % head[:8], "the PR body has no Refs #2 line",
                         "the PR body names %s, which isn't an ancestor of the pushed commit %s" % (side[:9], head[:8])):
            self.assertIn(expected, "\n".join(problems))
        self.assertNotIn(earlier[:9], "\n".join(problems))  # an ancestor of the head is fine; a bare number is no commit
        self.assertEqual([c for c in self.calls if c[0] == "api"], [("api", "repos/org/demo/issues/5")])
        responses[("pr", "view")] = completed("", 1, "no pull requests found for branch")
        responses[("api",)] = completed(json.dumps({"body": None}))
        with self.fake_gh(responses):
            problems, notes, count = self.module["check_branch"](str(self.repo), self.github_project(), "issue-5-feature",
                                                                  "HEAD", "main", None)
        self.assertEqual(notes, ["no pull request for issue-5-feature yet; its body is not checked"])
        self.assertEqual(count, 1)
        self.assertFalse([p for p in problems if "PR body" in p])

    def test_pr_view_earlier_heads_and_task_issue_turn_gh_failures_into_named_failures(self):
        repository = {"slug": "org/demo"}
        root = str(self.repo)
        module = self.module
        cases = [
            (module["pr_view"], (root, repository, "b"), ("pr", "view"), completed("", 1, "boom\nreal reason"), "gh pr view failed: real reason"),
            (module["pr_view"], (root, repository, "b"), ("pr", "view"), completed("{"), "gh pr view output has no body and number"),
            (module["pr_view"], (root, repository, "b"), ("pr", "view"), completed('{"body": "x"}'), "no body and number"),
            (module["earlier_heads"], (root, repository, 3), ("pr", "list"), completed("", 1, ""), "gh pr list failed: exit 1"),
            (module["earlier_heads"], (root, repository, 3), ("pr", "list"), completed('[{"number": 1}]'), "gh pr list output is not a list"),
            (module["task_issue"], (root, repository, "5"), ("api",), completed("", 1, "denied"), "gh api issue #5 failed: denied"),
            (module["task_issue"], (root, repository, "5"), ("api",), completed("[]"), "gh api issue #5 output has no body"),
        ]
        for function, args, words, answer, message in cases:
            with self.subTest(message), self.fake_gh({words: answer}), self.assertRaises(self.Failure) as raised:
                function(*args)
            self.assertIn(message, str(raised.exception))
        with self.fake_gh({("pr", "view"): completed("", 1, "no pull requests found for x")}):
            self.assertIsNone(module["pr_view"](root, repository, "x"))
        with self.fake_gh({("pr", "view"): completed(json.dumps({"body": None, "number": 4}))}):
            self.assertEqual(module["pr_view"](root, repository, "x"), ("", 4))
        with self.fake_gh({("api",): completed(json.dumps({"body": "Lane: Bogus 2\nLane: High", "parent_issue_url": "u/issues/12"}))}):
            self.assertEqual(module["task_issue"](root, repository, "5"), ("Bogus", "12"))
        with self.fake_gh({("api",): completed(json.dumps({"body": "- Lane: High", "parent_issue_url": "elsewhere"}))}):
            self.assertEqual(module["task_issue"](root, repository, "5"), ("High", None))

    def test_lane_pushed_branch_and_option_parsers_return_their_documented_values(self):
        lane = self.module["lane_problems"]
        self.assertEqual(lane("x", "Lane: High\n", "5", "High"), [])
        self.assertEqual(lane("x", "Lane: High\n", "5", None), [])
        self.assertEqual(lane("x", "Lane:High", "5", "Trivial"), ["x's Lane: line names High, but #5's is Trivial"])
        self.assertEqual(lane("x", "Lane: 7\n", "5", None), ["x's Lane: line names no lane, not Trivial, Standard or High"])
        self.assertEqual(self.module["pushed_branches"]("refs/heads/a s refs/heads/b " + "0" * 40 + "\n"
                                                        "refs/heads/c t refs/heads/c u\n" + "0" * 40 + " x refs/heads/d y"),
                         [("b", "s", None), ("c", "t", "u")])
        self.assertEqual(self.module["parse"](["--base", "m", "--branch", "b", "--body-file", "f", "head"]),
                         ({"base": "m", "branch": "b", "body-file": "f"}, "head"))
        self.assertEqual(self.module["parse"](["--pre-push", "o", "u"]), ({"pre-push": True}, None))
