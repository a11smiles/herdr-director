import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
PROJECT = {
    "repository": {"slug": "o/r", "defaultBranch": "main"},
    "review": {"noStackSince": "2020-01-01T00:00:00+00:00", "deliveryCheck": ["sh", "-c", "exit 0", "<pr>"]},
    "train": {"generatedFiles": ["gen/out.txt"]},
}
PASSING = [{"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"},
           {"__typename": "CheckRun", "name": "CodeQL", "status": "COMPLETED", "conclusion": "SUCCESS"}]


def load(root):
    """trunk-check.py as a module namespace with its signal handlers not installed in this process."""
    with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules), patch.object(signal, "signal"), \
            patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(root)}):
        return runpy.run_path(str(SCRIPTS / "trunk-check.py"))


class Gh:
    """A scripted gh: answers the aliased read, the head read and the alerts read."""

    def __init__(self, head, created="2024-01-01T00:00:00Z", base="main", closing=(5,), contexts=PASSING,
                 threads=(), opened=(), heads=None, alerts=(), error=None):
        self.head, self.created, self.base, self.closing = head, created, base, list(closing)
        self.contexts, self.threads, self.opened = list(contexts), list(threads), list(opened)
        self.heads, self.alerts, self.error, self.calls = heads or [head], list(alerts), error, []
        self.module = None  # the set_status module of the run this answers, set by the test's loader

    def __call__(self, *args):
        self.calls.append(args)
        if self.error:
            raise getattr(self.module, self.error[0])(self.error[1])
        if "--paginate" in args:
            return [self.alerts]
        query = next(word[6:] for word in args if word.startswith("query="))
        if "closingIssuesReferences" not in query:
            return {"data": {"pr": {"pullRequest": {"headRefOid": self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]}}}}
        page = lambda nodes: {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}
        return {"data": {"pr": {"pullRequest": {
            "baseRefName": self.base, "headRefOid": self.head, "createdAt": self.created,
            "closingIssuesReferences": page([{"number": n} for n in self.closing]),
            "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": page(self.contexts)}}}]},
            "reviewThreads": page(self.threads)}}, "open": {"pullRequests": page(self.opened)}}}


class Repository:
    """A clone with a bare origin: main, PR 5's head in refs/pull/5/head and optional other pull refs."""

    def __init__(self, base, conflict=False, other=False):
        self.base = Path(base).resolve()
        self.remote, self.repo = self.base / "remote.git", self.base / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.git("remote", "add", "origin", str(self.remote))
        self.write("a.txt", "base\n")
        self.commit("base")
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "-b", "pr")
        self.write("src/x.txt", "pr\n")
        self.write("gen/out.txt", "generated\n")
        self.commit("pr work")
        self.head = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "origin", "HEAD:refs/pull/5/head")
        if other:
            self.write("src/y.txt", "other\n")
            self.commit("other work")
            self.other = self.git("rev-parse", "HEAD")
            self.git("push", "-q", "origin", "HEAD:refs/pull/6/head")
        self.git("checkout", "-q", "main")
        if conflict:
            self.write("src/x.txt", "main\n")
            self.commit("main edits the same file")
            self.git("push", "-q", "origin", "main")

    def git(self, *args):
        done = subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@e.test", *args], cwd=self.repo,
                              capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)

    def project(self, **changes):
        project = json.loads(json.dumps(PROJECT))
        for key, value in changes.items():
            section, _, name = key.partition("__")
            project[section][name] = value
        (self.repo / ".process").mkdir(exist_ok=True)
        (self.repo / ".process/project.json").write_text(json.dumps(project))


class OfflineTrunkCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.m = load(self.base)

    def run_main(self, argv, repo=None, gh=None, env=None, pr_loader=None):
        """(exit code, stdout, stderr) of main in `repo`, with gh answered by `gh`."""
        out, err = io.StringIO(), io.StringIO()
        g = self.m["main"].__globals__
        real = g["load_module"]

        def loader(name, filename):
            module = real(name, filename)
            if name == "set_status" and gh is not None:
                module.gh = gh
                gh.module = module
            return module
        tmpdir = self.base / "tmp"
        tmpdir.mkdir(exist_ok=True)
        for leftover in (tmpdir / "process/trunk-check").glob("[0-9]*-*"):  # one process: its run folder name repeats
            shutil.rmtree(leftover)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict(g, {"load_module": loader, "PROJECT_FILE": str(
                (repo or self.base) / ".process/project.json")}))
            stack.enter_context(patch.object(signal, "signal"))
            stack.enter_context(patch.dict(os.environ, dict({"TMPDIR": str(tmpdir)}, **(env or {}))))
            stack.enter_context(patch.object(sys, "stdout", out))
            stack.enter_context(patch.object(sys, "stderr", err))
            if repo:
                before = os.getcwd()
                os.chdir(repo)
                stack.callback(os.chdir, before)
            code = self.m["main"](argv)
        return code, out.getvalue(), err.getvalue()

    def test_arguments_and_the_queue_file_are_refused_unless_they_name_one_pr_and_one_task(self):
        parse = self.m["parse_args"]
        self.assertEqual(parse(["7"]), (7, None, None, False))
        self.assertEqual(parse(["--json", "7", "--task", "3"]), (7, 3, None, True))
        self.assertEqual(parse(["7", "--queue", "q.json"]), (7, None, "q.json", False))
        for argv in ([], ["0"], ["7", "8"], ["7", "--json", "--json"], ["7", "--task"], ["7", "--task", "x"],
                     ["7", "--task", "1", "--task", "2"], ["7", "--queue", ""], ["7", "--task", "1", "--queue", "q"],
                     ["--json"]):
            with self.subTest(argv=argv), self.assertRaises(self.m["Stop"]) as caught:
                parse(argv)
            self.assertEqual((caught.exception.code, caught.exception.message), (1, self.m["USAGE"]))
        queue = self.base / "queue.json"
        task = self.m["queue_task"]
        queue.write_text(json.dumps({"items": [{"issue": 3, "pr": 7}, {"issue": 4, "pr": None}]}))
        self.assertEqual(task(str(queue), 7), (3, None))
        self.assertEqual(task(str(queue), 9), (None, "PR #9 is not in %s" % queue))
        queue.write_text(json.dumps({"items": [{"issue": 3, "pr": 7}, {"issue": 4, "pr": 7}]}))
        self.assertEqual(task(str(queue), 7), (None, "PR #7 is in %s 2 times" % queue))
        for text in ("{", '{"items": 1}', '{"items": [{"issue": "x", "pr": 7}]}', '{"items": [{"pr": 7}]}',
                     '{"items": [{"issue": true, "pr": 7}]}'):
            queue.write_text(text)
            with self.subTest(text=text), self.assertRaises(self.m["Stop"]) as caught:
                task(str(queue), 7)
            self.assertEqual(caught.exception.code, 1)
            self.assertIn("can't be used as a review-queue queue.json", caught.exception.message)
        with self.assertRaises(self.m["Stop"]):
            task(str(self.base / "absent.json"), 7)
        self.assertEqual(self.m["short"]("\n  first line\nsecond"), "first line")
        self.assertEqual(self.m["short"](""), "")

    def test_project_values_are_validated_and_a_missing_policy_key_turns_the_check_off(self):
        project_file = self.base / ".process/project.json"
        project_file.parent.mkdir()
        read = self.m["read_project"]
        g = read.__globals__

        def refusal(project, text=None, here=self.base / "scripts"):
            project_file.write_text(text if text is not None else json.dumps(project))
            with patch.dict(g, {"PROJECT_FILE": str(project_file), "HERE": str(here)}):
                with self.assertRaises(self.m["Stop"]) as caught:
                    read()
            self.assertEqual(caught.exception.code, 1)
            return caught.exception.message

        def altered(section, key, value):
            project = json.loads(json.dumps(PROJECT))
            project[section][key] = value
            return project
        project_file.write_text(json.dumps(PROJECT))
        with patch.dict(g, {"PROJECT_FILE": str(project_file), "HERE": str(self.base / "scripts")}):
            found = read()
        self.assertEqual((found["owner"], found["name"], found["default"], found["generated"], found["delivery"]),
                         ("o", "r", "main", ["gen/out.txt"], ["sh", "-c", "exit 0", "<pr>"]))
        self.assertEqual(found["since"].year, 2020)
        for section, key in (("review", "noStackSince"), ("train", "generatedFiles"), ("review", "deliveryCheck")):
            project = json.loads(json.dumps(PROJECT))
            del project[section][key]
            project_file.write_text(json.dumps(project))
            with patch.dict(g, {"PROJECT_FILE": str(project_file), "HERE": str(self.base / "scripts")}):
                self.assertEqual(read(), "trunk-check: project.json has no %s.%s; the capability is off." % (section, key))
        cases = [
            (None, "{", "can't be read as JSON"),
            (None, "[]", "must be a JSON object"),
            (altered("repository", "slug", "noslash"), None, "repository.slug must be owner/name"),
            (altered("repository", "slug", ""), None, "repository.slug must be a non-empty string"),
            (altered("repository", "defaultBranch", ""), None, "repository.defaultBranch must be"),
            (altered("review", "noStackSince", "yesterday"), None, "noStackSince must be an ISO 8601 time"),
            (altered("review", "noStackSince", "2020-01-01T00:00:00"), None, "with an offset"),
            (altered("train", "generatedFiles", "x"), None, "must be a list of paths or resolvers"),
            (altered("train", "generatedFiles", [""]), None, "generatedFiles[0] must be a non-empty string"),
            (altered("review", "deliveryCheck", ["sh", ""]), None, "deliveryCheck[1] must be a non-empty string"),
            (altered("review", "deliveryCheck", []), None, "must be a non-empty argument list"),
        ]
        for project, text, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, refusal(project, text))
        self.assertIn("generatedFiles", refusal(altered("train", "generatedFiles", [{"path": "p"}]), here=SCRIPTS))
        project_file.write_text(json.dumps(altered("train", "generatedFiles", ["a", {"path": "*.lock", "command": ["x"]},
                                                                          {"path": "t", "keepBothRows": "h"}])))
        with patch.dict(g, {"PROJECT_FILE": str(project_file), "HERE": str(SCRIPTS)}):
            found = read()
        self.assertEqual(found["generated"], ["a", {"path": "*.lock", "command": ["x"]}])

    def test_bad_arguments_and_an_off_project_end_before_any_gh_call(self):
        gh = Gh("a" * 40)
        self.assertEqual(self.run_main(["x"], gh=gh), (1, "", self.m["USAGE"] + "\n"))
        repo = Repository(self.base / "r1")
        repo.project(review__noStackSince=None)
        (repo.repo / ".process/project.json").write_text(json.dumps({"repository": {}}))
        code, out, err = self.run_main(["5"], repo=repo.repo, gh=gh)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("project.json has no review.noStackSince; the capability is off.", out)
        self.assertEqual(gh.calls, [])
        repo.project()
        code, out, err = self.run_main(["5", "--queue", str(self.base / "missing.json")], repo=repo.repo, gh=gh)
        self.assertEqual(code, 1)
        self.assertIn("--queue", err)

    def test_every_check_passes_for_a_clean_unstacked_pull_request_and_no_scratch_is_left(self):
        repo = Repository(self.base / "r2", other=True)
        repo.project(train__generatedFiles=["other/file"])
        gh = Gh(repo.head, opened=[{"number": 5, "headRefOid": repo.head}, {"number": 6, "headRefOid": repo.other}])
        # PR 6 builds on PR 5's commit, so the stack is found; make it independent first
        code, out, err = self.run_main(["5", "--task", "5"], repo=repo.repo, gh=gh)
        self.assertEqual(err, "")
        self.assertEqual(code, 2, out)
        lines = dict((line.split(" ")[0], line) for line in out.splitlines())
        self.assertIn("no-stack FAIL: #6 shares %s" % repo.head[:12], lines["no-stack"])
        self.assertIn("closing PASS: closes #5 (--task)", lines["closing"])
        self.assertIn("merge-main PASS: clean onto origin/main", lines["merge-main"])
        self.assertIn("generated-files PASS: none of 1 train-generated files", lines["generated-files"])
        self.assertIn("alerts PASS", lines["alerts"])
        self.assertIn("head-unchanged PASS: head %s at start and end" % repo.head[:12], lines["head-unchanged"])
        self.assertEqual(len(gh.calls), 3)
        self.assertFalse([p for p in (self.base / "tmp").iterdir() if p.name.startswith("trunk-check-")])
        # the same PR alone, as --json, is clean
        gh = Gh(repo.head, opened=[{"number": 5, "headRefOid": repo.head}])
        code, out, err = self.run_main(["5", "--task", "5", "--json"], repo=repo.repo, gh=gh)
        self.assertEqual((code, err), (0, ""))
        document = json.loads(out)
        self.assertEqual(document["counts"], {"PASS": 11, "FAIL": 0, "UNSETTLED": 0})
        self.assertEqual([row["name"] for row in document["lines"]][:3], ["base", "closing", "merge-main"])
        self.assertTrue(Path(document["details"]).is_file())

    def test_each_failing_condition_is_reported_on_its_own_line_with_exit_two(self):
        repo = Repository(self.base / "r3", conflict=True)
        repo.project(review__deliveryCheck=["sh", "-c", "echo broken thing; echo 'exempt (approved by po)'; exit 2"])
        gh = Gh(repo.head, base="release", closing=(8, 9), contexts=[
            {"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "FAILURE"},
            {"__typename": "StatusContext", "context": "lint", "state": "PENDING"},
            {"__typename": "CheckRun", "name": "Analyze", "status": "COMPLETED", "conclusion": "CANCELLED"}],
            threads=[{"isResolved": False}, {"isResolved": True}], alerts=[{"number": n} for n in range(1, 8)])
        code, out, err = self.run_main(["5", "--task", "5"], repo=repo.repo, gh=gh)
        self.assertEqual((code, err), (2, ""))
        lines = dict((line.split(" ")[0], line) for line in out.splitlines())
        self.assertIn("base FAIL: base is release, not main", lines["base"])
        self.assertIn("closing FAIL: closes #8, #9, not #5", lines["closing"])
        self.assertIn("merge-main FAIL: conflicts with origin/main in src/x.txt", lines["merge-main"])
        self.assertIn("checks FAIL: check build is fail", lines["checks"])
        self.assertIn("code-scanning FAIL: check Analyze is cancel", lines["code-scanning"])
        self.assertIn("threads FAIL: 1 review threads are unresolved", lines["threads"])
        self.assertIn("alerts FAIL: 7 code-scanning alerts are open; numbers 1, 2, 3, 4, 5, +2 more in alerts.txt", lines["alerts"])
        self.assertIn("generated-files FAIL: the PR itself changes gen/out.txt", lines["generated-files"])
        self.assertIn("delivery FAIL: exit 2", lines["delivery"])
        self.assertIn("broken thing", lines["delivery"])
        self.assertNotIn("exempt (approved by po)", lines["delivery"])
        folder = Path(out.splitlines()[-1].rsplit("details ", 1)[1]).parent
        self.assertEqual((folder / "conflicts.txt").read_text(), "src/x.txt\n")
        self.assertEqual((folder / "alerts.txt").read_text().split(), [str(n) for n in range(1, 8)])
        self.assertIn("broken thing", (folder / "delivery.log").read_text())

    def test_unsettled_lines_exit_four_and_a_moved_head_unsettles_every_line(self):
        repo = Repository(self.base / "r4")
        repo.project(train__generatedFiles=["other/file"])
        gh = Gh(repo.head, contexts=[{"__typename": "CheckRun", "name": "build", "status": "IN_PROGRESS"}], closing=(5,))
        code, out, err = self.run_main(["5"], repo=repo.repo, gh=gh)
        self.assertEqual((code, err), (4, ""))
        lines = dict((line.split(" ")[0], line) for line in out.splitlines())
        self.assertIn("closing UNSETTLED: no task: pass --task <n> or --queue", lines["closing"])
        self.assertIn("checks UNSETTLED: pending: check build is pending", lines["checks"])
        self.assertIn("code-scanning UNSETTLED: no code-scanning check", lines["code-scanning"])
        moved = "d" * 40
        gh = Gh(repo.head, heads=[moved])
        code, out, err = self.run_main(["5", "--task", "5"], repo=repo.repo, gh=gh)
        self.assertEqual(code, 4)
        self.assertIn("head-unchanged UNSETTLED: head moved: %s -> %s" % (repo.head[:12], moved[:12]), out)
        self.assertEqual(out.count("head moved during the check"), 10)
        gh = Gh(moved)  # the head read first is not what the PR ref now holds
        code, out, err = self.run_main(["5", "--task", "5"], repo=repo.repo, gh=gh)
        self.assertEqual(code, 4)
        self.assertEqual(len(gh.calls), 1)
        queue = self.base / "queue.json"
        queue.write_text(json.dumps({"items": [{"issue": 5, "pr": 5}]}))
        code, out, err = self.run_main(["5", "--queue", str(queue)], repo=repo.repo, gh=Gh(repo.head))
        self.assertIn("closing PASS: closes #5 (queue)", out)

    def test_a_rate_limited_delivery_check_leaves_a_checkpoint_that_only_the_same_inputs_resume(self):
        repo = Repository(self.base / "r5", conflict=True)
        gh = lambda: Gh(repo.head, opened=[])
        repo.project(review__deliveryCheck=["sh", "-c", "echo hit; exit 75"])
        code, out, err = self.run_main(["5", "--task", "5"], repo=repo.repo, gh=gh())
        self.assertEqual((code, err), (75, ""))
        checkpoint = Path(out.split("checkpoint in ")[1].strip())
        saved = json.loads(checkpoint.read_text())
        self.assertEqual(saved["key"]["head"], repo.head)
        self.assertEqual(saved["results"]["merge-main"]["paths"], ["src/x.txt"])
        self.assertEqual(saved["results"]["generated-files"]["line"][0], "FAIL")
        code, out, err = self.run_main(["5", "--task", "5"], repo=repo.repo, gh=gh())
        self.assertEqual(code, 75)
        logs = list((self.base / "tmp/process/trunk-check").glob("5-*/run.log"))
        self.assertIn("resumed merge-main, generated-files from %s" % checkpoint, logs[0].read_text())
        repo.project(review__deliveryCheck=["sh", "-c", "exit 0"])  # another project.json: the key no longer matches
        code, out, err = self.run_main(["5", "--task", "5"], repo=repo.repo, gh=gh())
        self.assertEqual(code, 2)
        self.assertFalse(list((self.base / "tmp/process/trunk-check").glob("5-*/run.log")))
        self.assertFalse(checkpoint.exists())

    def test_delivery_check_failures_that_are_not_findings_are_exit_three_unless_they_name_a_rate_limit(self):
        repo = Repository(self.base / "r7")
        repo.project(train__generatedFiles=["other/file"])
        cases = [(["sh", "-c", "exit 9"], 3, "delivery UNSETTLED: delivery check failed (exit 9)"),
                 (["definitely-not-a-command-xyz"], 3, "delivery check can't run"),
                 (["sh", "-c", "echo 'gh failed (exit 75)' >&2; exit 3"], 75, "rate limited"),
                 (["sh", "-c", "echo 'API rate limit exceeded' >&2; exit 3"], 75, "rate limited"),
                 (["sh", "-c", "echo ok; echo 'exempt (approved by po)'; exit 0"], 0, "delivery PASS: exit 0; 1 exempt")]
        for command, expected, text in cases:
            with self.subTest(command=command):
                repo.project(review__deliveryCheck=command, train__generatedFiles=["other/file"])
                code, out, err = self.run_main(["5", "--task", "5"], repo=repo.repo, gh=Gh(repo.head))
                self.assertEqual(code, expected, out + err)
                self.assertIn(text, out)

    def test_gh_failures_and_wrong_shapes_are_exit_three_and_a_rate_limit_is_exit_75(self):
        repo = Repository(self.base / "r6")
        repo.project()
        for error, code, text in ((("Failure", "gh api failed\nmore"), 3, "trunk-check: gh api failed"),
                                  (("RateLimited", "API rate limit exceeded"), 75, "rate limited; checkpoint in")):
            with self.subTest(code=code):
                out_code, out, err = self.run_main(["5"], repo=repo.repo, gh=Gh(repo.head, error=error))
                self.assertEqual(out_code, code)
                self.assertIn(text, err + out)
        self.assertEqual([p for p in (self.base / "tmp/process/trunk-check").glob("5-*")], [])
        for answer, text in (([], "unexpected shape"), ({"data": []}, "unexpected shape"), ({"data": {}}, "unexpected shape")):
            with self.subTest(answer=answer):
                self.assertIn(text, self.run_main(["5"], repo=repo.repo, gh=lambda *a, **k: answer)[2])
        broken = Gh(repo.head)
        original = broken.__call__

        def head_less(*args):
            data = original(*args)
            if "pr" in data["data"] and "baseRefName" in data["data"]["pr"]["pullRequest"]:
                data["data"]["pr"]["pullRequest"]["headRefOid"] = "short"
            return data
        self.assertIn("has no head commit SHA", self.run_main(["5"], repo=repo.repo, gh=head_less)[2])
        self.assertIn("unexpected shape for the code-scanning alerts", self.run_main(
            ["5"], repo=repo.repo, gh=lambda *a: ["x"] if "--paginate" in a else Gh(repo.head)(*a))[2])
        outside = self.base / "plain"
        outside.mkdir()
        (outside / ".process").mkdir()
        (outside / ".process/project.json").write_text(json.dumps(PROJECT))
        code, out, err = self.run_main(["5", "--task", "5"], repo=outside, gh=Gh(repo.head))
        self.assertEqual(code, 3)
        self.assertIn("git rev-parse failed", err)


class PagesAndLines(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.m = load(self.base)
        project = {"owner": "o", "name": "r", "default": "main", "since": None, "generated": [], "delivery": []}
        with patch.object(signal, "signal"):
            self.run = self.m["Run"](project, 5, 5, "--task", None)
        self.pages = []
        self.run.graphql = lambda query, **variables: self.pages.pop(0)

    def pull(self, numbers=(), nodes=PASSING, threads=(), prs=(), **more):
        page = lambda items, **extra: dict({"nodes": list(items), "pageInfo": {"hasNextPage": False, "endCursor": None}}, **{})
        data = {"pr": {"pullRequest": {
            "closingIssuesReferences": page({"number": n} for n in numbers),
            "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": page(nodes)}}}]},
            "reviewThreads": page(threads)}}, "open": {"pullRequests": page(prs)}}
        for key, (items, cursor) in more.items():
            target = {"closing": data["pr"]["pullRequest"]["closingIssuesReferences"],
                      "contexts": data["pr"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"],
                      "threads": data["pr"]["pullRequest"]["reviewThreads"], "prs": data["open"]["pullRequests"]}[key]
            target["nodes"], target["pageInfo"] = items, {"hasNextPage": cursor is not None, "endCursor": cursor}
        return data

    def test_every_connection_is_read_to_its_end_and_a_loop_or_wrong_shape_is_refused(self):
        first = self.pull(nodes=[PASSING[0]])
        first["pr"]["pullRequest"]["closingIssuesReferences"].update(nodes=[{"number": 1}], pageInfo={"hasNextPage": True, "endCursor": "c1"})
        first["open"]["pullRequests"].update(nodes=[{"number": 8}], pageInfo={"hasNextPage": True, "endCursor": "p1"})
        first["pr"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"]["pageInfo"] = {
            "hasNextPage": True, "endCursor": "k1"}
        second = self.pull(numbers=[2], prs=[{"number": 9}], nodes=[PASSING[1]])
        self.pages = [first, second]
        got = self.run.read()
        self.assertEqual(got[1], [1, 2])
        self.assertEqual([n["number"] for n in got[4]], [8, 9])
        self.assertEqual([c["name"] for c in got[2]], ["build", "CodeQL"])
        self.pages = [self.pull(nodes=[])]
        self.pages[0]["pr"]["pullRequest"]["commits"]["nodes"] = []
        self.assertIsNone(self.run.read()[2])
        loop = lambda: self.pull(**{"closing": ([{"number": 1}], "same")})
        self.pages = [loop(), loop(), loop()]
        with self.assertRaises(self.m["Stop"]) as caught:
            self.run.read()
        self.assertIn("closing cursor same twice", caught.exception.message)
        def broken(change):
            data = self.pull()
            change(data)
            return data
        cases = [
            (lambda d: d["pr"].update(pullRequest=None), "has no pull request"),
            (lambda d: d["pr"].update(pullRequest={}), "unexpected shape"),
            (lambda d: d["open"]["pullRequests"].update(nodes="x"), "aren't a list"),
            (lambda d: d["open"]["pullRequests"]["pageInfo"].update(hasNextPage="yes"), "isn't a boolean"),
            (lambda d: d["open"]["pullRequests"]["pageInfo"].update(hasNextPage=True, endCursor=None), "no cursor"),
        ]
        for change, text in cases:
            with self.subTest(text=text):
                self.pages = [broken(change)]
                with self.assertRaises(self.m["Stop"]) as caught:
                    self.run.read()
                self.assertEqual(caught.exception.code, 3)
                self.assertIn(text, caught.exception.message)

    def test_checks_and_code_scanning_lines_follow_the_bucket_rules(self):
        buckets = self.run.buckets([
            {"__typename": "StatusContext", "context": "s1", "state": "SUCCESS"},
            {"__typename": "StatusContext", "context": "s2", "state": "EXPECTED"},
            {"__typename": "StatusContext", "context": "s3", "state": "ERROR"},
            {"name": "c1", "status": "QUEUED"},
            {"name": "c2", "status": "COMPLETED", "conclusion": "NEUTRAL"},
            {"name": "c3", "status": "COMPLETED", "conclusion": "TIMED_OUT"}])
        self.assertEqual([b["bucket"] for b in buckets], ["pass", "pending", "fail", "pending", "skipping", "fail"])
        self.assertEqual(self.run.buckets(None), [])

        def line(contexts):
            self.run.lines = {}
            self.run.check_lines(contexts)
            return {name: self.run.lines[name][:2] for name in ("checks", "code-scanning")}
        self.assertEqual(line(PASSING), {"checks": ["PASS", "2 checks pass or are skipped"],
                                         "code-scanning": ["PASS", "the code-scanning check passes"]})
        self.assertEqual(line(None)["checks"], ["FAIL", "the head has no checks"])
        many = [{"__typename": "CheckRun", "name": "b%d" % n, "status": "COMPLETED", "conclusion": "FAILURE"} for n in range(7)]
        self.run.check_lines(many)
        self.assertIn("; +2 more", self.run.lines["checks"][2])
        self.assertNotIn("+2 more", self.run.lines["checks"][1])
        pending_scan = [PASSING[0], {"__typename": "CheckRun", "name": "CodeQL", "status": "IN_PROGRESS"}]
        self.assertEqual(line(pending_scan)["code-scanning"], ["UNSETTLED", "pending: check CodeQL is pending"])
        skipped = [PASSING[0], {"__typename": "CheckRun", "name": "CodeQL", "status": "COMPLETED", "conclusion": "SKIPPED"}]
        self.assertEqual(line(skipped)["code-scanning"][0], "FAIL")
        with patch.object(self.run.qa, "classify_checks", side_effect=self.run.qa.BadInput("odd check")):
            with self.assertRaises(self.m["Stop"]) as caught:
                self.run.check_lines(PASSING)
        self.assertEqual((caught.exception.code, caught.exception.message), (3, "trunk-check: odd check"))

    def test_the_head_read_and_the_git_helper_refuse_malformed_answers(self):
        self.pages = [{"pr": {"pullRequest": {"headRefOid": "f" * 40}}}]
        self.assertEqual(self.run.head_now(), "f" * 40)
        for answer, text in (({}, "unexpected shape"), ({"pr": {"pullRequest": {"headRefOid": 5}}}, "no head commit SHA"),
                             ({"pr": {"pullRequest": {"headRefOid": "abc"}}}, "no head commit SHA")):
            self.pages = [answer]
            with self.assertRaises(self.m["Stop"]) as caught:
                self.run.head_now()
            self.assertIn(text, caught.exception.message)
        self.run.scratch = None
        with self.assertRaises(self.m["Stop"]) as caught:
            self.run.git(str(self.base), "rev-parse", "HEAD")
        self.assertIn("git rev-parse failed", caught.exception.message)
        with patch.object(subprocess, "run", side_effect=OSError("gone")), self.assertRaises(self.m["Stop"]) as caught:
            self.run.git(str(self.base), "status")
        self.assertIn("can't run git: gone", caught.exception.message)
        self.assertEqual(self.run.git(str(self.base), "--version").returncode, 0)
        self.assertEqual(self.run.lines_of(str(self.base), "--version")[0][:11], "git version")


class Interrupts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.m = load(self.base)

    def test_an_interrupt_ends_the_delivery_group_removes_this_runs_folders_and_exits_130(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)"],
                                   stdout=subprocess.PIPE, text=True, start_new_session=True)
        self.addCleanup(process.stdout.close)
        self.assertEqual(process.stdout.readline(), "up\n")
        folder = self.base / "made"
        folder.mkdir()
        (folder / "x").write_text("x")
        g = self.m["interrupt"].__globals__
        err = io.StringIO()
        with patch.dict(g, {"GROUPS": [process], "CREATED": [str(folder)]}), patch.object(sys, "stderr", err):
            with self.assertRaises(SystemExit) as caught:
                self.m["interrupt"](signal.SIGTERM, None)
        self.assertEqual(caught.exception.code, 130)
        self.assertEqual(err.getvalue(), "trunk-check: interrupted by SIGTERM\n")
        self.assertFalse(folder.exists())
        self.assertIn(process.wait(5), (-signal.SIGTERM, -signal.SIGKILL))  # ended by a signal (end_group escalates to KILL under load)
        with patch.object(signal, "signal") as installed:
            self.m["install_interrupt"]()
        self.assertEqual([call.args[0] for call in installed.call_args_list],
                         [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
        self.assertIs(installed.call_args.args[1], self.m["interrupt"])

    def test_end_group_escalates_to_kill_for_a_group_that_ignores_termination(self):
        process = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
                                    "print('up', flush=True); time.sleep(60)"], stdout=subprocess.PIPE, text=True,
                                   start_new_session=True)
        self.addCleanup(process.stdout.close)
        self.assertEqual(process.stdout.readline(), "up\n")
        clock = iter(range(1000))  # a second a read: each five-second wait ends after a few short sleeps
        with patch.object(time, "monotonic", side_effect=lambda: next(clock)):
            self.m["end_group"](process)
        self.assertEqual(process.wait(5), -signal.SIGKILL)
        gone = subprocess.Popen(["true"], start_new_session=True)
        gone.wait()
        self.m["end_group"](gone)


if __name__ == "__main__":
    unittest.main()
