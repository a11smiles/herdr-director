import contextlib
import io
import json
import os
import re
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

TRAIN = "train/one"
PROJECT = {"repository": {"slug": "o/n", "defaultBranch": "main"},
           "tracker": {"owner": "org", "number": 4, "statusField": "Status",
                       "statuses": [{"name": "Todo"}, {"name": "Not Ready"}]},
           "train": {"branchPrefix": "train/", "dropStatus": "Not Ready",
                     "messages": {"conflict": "{train} conflicts in {files} against #{against_pr}",
                                  "build": "{check} failed:\n{excerpt}"}}}


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, env=env).stdout.strip()


class FakeGitHub:
    """The gh boundary of one run: a repository with its open PRs and each dropped PR's closing issues."""

    def __init__(self, failure):
        self.Failure = failure
        self.calls, self.trains, self.issues, self.pages, self.script = [], [], {}, [], {}
        self.body = ""
        self.created = b"https://github.com/o/n/pull/12\n"
        self.statuses = {}

    def issue(self, pr, number=60, total=1, repo="o/n", status="Todo", comments=(), on_project=True, more=False):
        item = {"id": "it%d" % number, "project": {"number": 4, "owner": {"login": "org"}},
                "fieldValueByName": {"name": status} if status else None}
        node = {"id": "I%d" % number, "number": number, "repository": {"nameWithOwner": repo},
                "projectItems": {"nodes": [item] if on_project else []},
                "comments": {"pageInfo": {"hasPreviousPage": more, "startCursor": "c1" if more else None},
                             "nodes": [{"body": text} for text in comments]}}
        self.issues[pr] = {"closingIssuesReferences": {"totalCount": total, "nodes": [node] if total else []}}
        self.statuses["it%d" % number] = status
        return node

    def __call__(self, *args, parse=True):
        self.calls.append(args)
        step = self.script.get(len(self.calls))
        if step is not None:
            raise step
        query = next((a[6:] for a in args if a.startswith("query=")), "")
        if args[:2] == ("api", "graphql"):
            if "pullRequests(headRefName" in query:
                return {"data": {"repository": dict({"train": {"nodes": self.trains}},
                                                    **{"d%d" % pr: v for pr, v in self.issues.items()}),
                                 "board": {"projectV2": {"id": "P", "field": {
                                     "id": "F", "name": "Status", "options": [{"id": "o1", "name": "Not Ready"}]}}}}}
            if "pr: pullRequest(number" in query:
                return {"data": {"repository": {"pr": {"body": self.body, "headRefName": TRAIN}}}}
            if "comments(last: 100, before" in query:
                page = self.pages.pop(0)
                return {"data": {"i" + re.search(r"i(\d+): node", query).group(1): {"comments": page}}}
            if "updateProjectV2ItemFieldValue" in query:
                self.statuses[next(a[5:] for a in args if a.startswith("item="))] = "Not Ready"
                return {"data": {}}
            item = next(a[5:] for a in args if a.startswith("item="))
            return {"data": {"node": {"fieldValueByName": {"name": self.script.get("readback", self.statuses[item])}}}}
        if args[:2] == ("pr", "create"):
            return self.created
        if args[:2] == ("pr", "edit"):
            self.body = Path(args[args.index("--body-file") + 1]).read_text()
            for node in self.trains:
                node["body"] = self.body
            return b""
        return b""


class TrainPublishTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        patches = [patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules)]
        for each in patches:
            each.start()
            self.addCleanup(each.stop)
        self.tool = runpy.run_path(str(scripts / "train-publish.py"))
        import gh_process
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / ".process").mkdir()
        self.config(PROJECT)
        env = patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.dir), "TMPDIR": str(self.dir)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(setattr, tempfile, "tempdir", None)
        tempfile.tempdir = None
        self.tool["main"].__globals__["effective_project"] = lambda value: value
        self.fake = FakeGitHub(gh_process.Failure)
        gh = patch.object(gh_process, "gh", self.fake)
        gh.start()
        self.addCleanup(gh.stop)
        self.origin, self.repo = self.dir / "origin.git", self.dir / "repo"
        git(self.dir, "init", "-q", "--bare", "-b", "main", "origin.git")
        git(self.dir, "clone", "-q", "origin.git", "repo")
        (self.repo / "f").write_text("1")
        git(self.repo, "add", "f")
        git(self.repo, "commit", "-qm", "one")
        git(self.repo, "branch", "-M", "main")
        git(self.repo, "branch", TRAIN)
        self.head = git(self.repo, "rev-parse", TRAIN)
        self.record = {"train": TRAIN, "base": self.head, "head": self.head,
                       "included": [{"pr": 5, "head": "c" * 40, "issue": None, "added_at": "t", "added_by_run": "r1",
                                     "exemption": None, "resolutions": []}],
                       "dropped": [], "runs": [], "matrix": None}

    def config(self, value):
        (self.dir / ".process/project.json").write_text(json.dumps(value))

    def drop(self, pr=6, reason="conflict", run="r1", **extra):
        self.record["dropped"].append({"pr": pr, "head": "d" * 40, "reason": reason, "files": ["a.py", "b.py"],
                                       "against_pr": 5, "run": run, "at": "t2", **extra})

    def publish(self, *extra, record=True, repo=None):
        path = self.dir / "record.json"
        if record:
            path.write_text(json.dumps(self.record))
        argv = [str(path), "--repo", str(repo or self.repo), "--run", "r1", *extra]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.tool["main"](argv)
        return code, out.getvalue()

    def remote_head(self):
        return git(self.origin, "for-each-ref", "--format=%(objectname)", "refs/heads/" + TRAIN)

    def test_config_and_arguments_are_checked_before_git_or_gh_runs(self):
        import copy
        run = lambda *argv: self.tool["main"](list(argv))  # noqa: E731
        base = [str(self.dir / "r.json"), "--repo", "x", "--run", "r1"]
        for mutate, code, text in (
                (lambda p: p.pop("train"), 0, "has no train.messages; train-publish is off"),
                (lambda p: p["train"].pop("dropStatus"), 0, "has no train.dropStatus"),
                (lambda p: p["train"].pop("branchPrefix"), 0, "has no train.branchPrefix"),
                (lambda p: p.update(train=3), 1, "train in project.json isn't an object"),
                (lambda p: p["train"].update(messages=[]), 1, "train.messages in project.json isn't an object"),
                (lambda p: p["train"]["messages"].pop("build"), 1, "project.json has no train.messages.build"),
                (lambda p: p["train"]["messages"].update(build=" "), 1, "isn't a non-empty text"),
                (lambda p: p["train"]["messages"].update(build="{nope}"), 1, "uses {nope}"),
                (lambda p: p["train"]["messages"].update(build="{train"), 1, "isn't a valid template"),
                (lambda p: p["train"]["messages"].update(build="{train!z}"), 1, "isn't a valid template"),
                (lambda p: p["repository"].update(slug="nope"), 1, "isn't <owner>/<name>"),
                (lambda p: p["tracker"].update(number=0), 1, "isn't a positive whole number"),
                (lambda p: p["tracker"].update(statuses="x"), 1, "isn't one of tracker.statuses"),
                (lambda p: p.pop("tracker"), 1, "has no project.json's top level.tracker"),
                (lambda p: p["repository"].pop("defaultBranch"), 1, "has no repository.defaultBranch")):
            with self.subTest(text=text):
                project = copy.deepcopy(PROJECT)
                mutate(project)
                self.config(project)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(run(*base), code)
                self.assertIn(text, out.getvalue())
        (self.dir / ".process/project.json").write_text("[]")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(run(*base), 1)
        self.assertIn("isn't a JSON object", out.getvalue())
        (self.dir / ".process/project.json").write_text("{")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(run(*base), 1)
        self.assertIn("can't read project.json", out.getvalue())
        self.config(PROJECT)
        usage = self.tool["USAGE"]
        for argv in ([], ["r"], ["r", "--repo", "x"], ["r", "--repo", "x", "--run", " "], ["a", "b", "--repo", "x", "--run", "1"],
                     base + ["--rebuilt-from", "abc"], base + ["--run", "r2"], base + ["--build-evidence", "x"],
                     base + ["--bogus"], base + ["--json", "--json"], ["r", "--repo"]):
            with self.subTest(argv=argv):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(run(*argv), 1)
                self.assertEqual(out.getvalue().strip(), "train-publish: " + usage)
        self.assertEqual(self.fake.calls, [])

    def test_record_and_evidence_files_are_refused_before_any_call(self):
        self.drop(7, "build")
        self.drop(8, "build", run="other")
        good = self.dir / "ev.json"
        good.write_text(json.dumps({"check": "make  test", "log": "x"}))
        cases = [(["--build-evidence", "6=" + str(good)], "which isn't a build drop of run r1"),
                 (["--build-evidence", "8=" + str(good)], "which isn't a build drop of run r1"),
                 (["--build-evidence", "7=" + str(good), "--build-evidence", "7=" + str(good)], "given twice"),
                 (["--build-evidence", "7=" + str(self.dir / "missing")], "build evidence "),
                 (["--build-evidence", "7=" + os.devnull], "not a regular file"),
                 (["--promotion-drops", str(good)], "promotion drops requires issue-only reporting")]
        for extra, text in cases:
            with self.subTest(text=text, extra=extra):
                code, out = self.publish(*extra)
                self.assertEqual(code, 1)
                self.assertIn(text, out)
        for content, text in (("[]", "not a JSON object with text check and log"),
                              ('{"check":" ","log":"x"}', "not a JSON object"), ('{"check":"c","log":""}', "not a JSON"),
                              ("nope", "build evidence"), (" " * ((1 << 20) + 1), "over 1048576 bytes")):
            good.write_text(content)
            code, out = self.publish("--build-evidence", "7=" + str(good))
            self.assertEqual(code, 1)
            self.assertIn(text, out)
        self.record["head"] = "nope"
        code, out = self.publish()
        self.assertEqual(code, 1)
        self.assertIn("head isn't 40 lowercase hex characters", out)
        for train, text in (("main", "it is the default branch main"), ("refs/heads/main", "default branch"),
                            ("other/x", "isn't under train.branchPrefix train/")):
            self.record.update(train=train, head=self.head)
            code, out = self.publish()
            self.assertEqual(code, 1)
            self.assertIn("refusing to push", out)
            self.assertIn(text, out)
        self.assertEqual(self.fake.calls, [])

    def test_push_step_pushes_resumes_and_refuses_each_unsafe_state(self):
        self.fake.trains = [{"number": 12, "isDraft": True, "body": ""}]
        code, out = self.publish()
        self.assertEqual(code, 0, out)
        self.assertIn("pushed " + "0" * 12 + ".." + self.head[:12], out)
        self.assertEqual(self.remote_head(), self.head)
        code, out = self.publish()  # the remote already holds the head: no push runs
        self.assertIn("pushed %s..%s" % (self.head[:12], self.head[:12]), out)
        # Run folders are named by the second: a rerun in the same second rewrites the log, a later one adds a folder.
        git_log = sorted((self.dir / "process/train-publish").glob("*/git.log"))[-1].read_text()
        self.assertNotIn("git push", git_log)
        # the local branch moved on while the remote kept the old head: a forced replace needs --rebuilt-from
        (self.repo / "f").write_text("2")
        git(self.repo, "commit", "-qam", "two", "--amend")
        new = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "branch", "-f", TRAIN, new)
        self.record.update(head=new)
        code, out = self.publish()
        self.assertEqual((code, "git push failed" in out), (3, True))
        self.assertEqual(self.remote_head(), self.head)
        code, out = self.publish("--rebuilt-from", "e" * 40)  # a lease on the wrong value is rejected too
        self.assertEqual(code, 3)
        self.assertEqual(self.remote_head(), self.head)
        code, out = self.publish("--rebuilt-from", self.head)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote_head(), new)
        self.assertIn("--force-with-lease=refs/heads/%s:%s" % (TRAIN, self.head),
                      sorted((self.dir / "process/train-publish").glob("*/git.log"))[-1].read_text())
        # a record head that isn't the local head, no local branch, an unreachable origin
        self.record["head"] = "f" * 40
        code, out = self.publish()
        self.assertEqual(code, 2)
        self.assertIn("isn't train/one's local head", out)
        self.record.update(train="train/none", head=new)
        code, out = self.publish()
        self.assertEqual(code, 3)
        self.assertIn("no local branch train/none", out)
        self.record.update(train=TRAIN)
        git(self.repo, "remote", "set-url", "origin", str(self.dir / "gone.git"))
        code, out = self.publish()
        self.assertEqual(code, 3)
        self.assertIn("git ls-remote failed", out)
        code, out = self.publish(repo=self.dir / "not-a-repo")
        self.assertEqual((code, "git rev-parse failed" in out), (3, True))
        with patch.object(subprocess, "run", side_effect=OSError("no git")):
            code, out = self.publish()
        self.assertIn("can't run git: no git", out)

    def test_description_step_creates_or_writes_the_pull_request(self):
        code, out = self.publish("--json")
        facts = json.loads(out)
        self.assertEqual((code, facts["pr"]), (0, "PR #12 draft description written"))
        create = [call for call in self.fake.calls if call[:2] == ("pr", "create")][0]
        self.assertEqual(create[2:9], ("-R", "o/n", "--draft", "--base", "main", "--head", TRAIN))
        self.assertIn("## Included PRs", Path(facts["run_folder"], "description.md").read_text())
        self.assertIn("published at %s; dropped 0" % self.head[:12], facts["summary"])
        for created in (b"no url\n", b""):
            self.fake.created = created
            code, out = self.publish()
            self.assertEqual(code, 3)
            self.assertIn("printed no pull request URL", out)
        # an existing PR: write through train-record, then a rerun finds it unchanged
        self.fake.trains = [{"number": 12, "isDraft": False, "body": self.fake.body}]
        code, out = self.publish()
        self.assertEqual(code, 0, out)
        self.assertIn("PR #12 ready description written", out)
        self.fake.trains[0]["body"] = self.fake.body
        code, out = self.publish()
        self.assertIn("PR #12 ready description unchanged", out)
        self.fake.trains = [{"number": 12, "isDraft": True, "body": None}, {"number": 13, "isDraft": True, "body": ""}]
        code, out = self.publish()
        self.assertEqual(code, 2)
        self.assertIn("2 open PRs have head train/one: #12, #13; nothing written", out)
        huge = dict(self.record["included"][0], resolutions=["w " * 40000])
        self.record["included"] = [huge]
        self.fake.trains = []
        code, out = self.publish()
        self.assertEqual(code, 2)
        self.assertIn("characters after folding", out)

    def test_dropped_pull_requests_are_commented_once_and_their_status_written(self):
        log = self.dir / "build.log"
        log.write_text("\n".join("line %d" % n for n in range(40)))
        evidence = self.dir / "ev.json"
        evidence.write_text(json.dumps({"check": "make  test", "log": str(log)}))
        for pr, reason in ((6, "conflict"), (7, "build"), (8, "conflict"), (9, "conflict"), (10, "conflict"),
                           (11, "build"), (13, "conflict"), (14, "conflict"), (15, "conflict")):
            self.drop(pr, reason)
        self.drop(6, "conflict")  # a repeat of run, PR and head counts once
        self.drop(16, "matrix")  # not a conflict or build drop: ignored
        marker = lambda pr: "x\n<!-- train-drop train=train/one pr=%d head=%s -->" % (pr, "d" * 40)  # noqa: E731
        self.fake.trains = [{"number": 12, "isDraft": True, "body": ""}]
        self.fake.issue(6, 60)
        self.fake.issue(7, 70)
        self.fake.issue(8, 80, total=0)
        self.fake.issue(9, 90, repo="Other/Repo")
        self.fake.issue(10, 100, on_project=False)
        self.fake.issue(11, 110)
        self.fake.issue(13, 130, status="Not Ready", comments=[marker(13)])
        self.fake.issue(14, 140, status="Todo", comments=[marker(14)])
        self.fake.issue(15, 150, status=None, more=True)
        self.fake.pages = [{"pageInfo": {"hasPreviousPage": False, "startCursor": None}, "nodes": [{"body": marker(15)}]}]
        code, out = self.publish("--build-evidence", "7=" + str(evidence), "--json")
        self.assertEqual(code, 2, out)
        facts = json.loads(out)
        result = {item["pr"]: item["result"] for item in facts["dropped"]}
        self.assertEqual(result, {6: "commented", 7: "commented", 8: "no issue", 9: "other repository",
                                  10: "not on project", 11: "no evidence", 13: "already done",
                                  14: "marker, other status", 15: "marker, other status"})
        self.assertIn("commented 2, already done 1", facts["summary"])
        comment = next(Path(facts["run_folder"]).glob("comment-7.md")).read_text()
        self.assertIn("make test failed:\nline 20\n", comment)
        self.assertNotIn("line 19\n", comment)
        self.assertTrue(comment.endswith("<!-- train-drop train=train/one pr=7 head=%s -->" % ("d" * 40)))
        self.assertIn("conflicts in a.py, b.py against #5", Path(facts["run_folder"], "comment-6.md").read_text())
        self.assertEqual(self.fake.statuses["it60"], "Not Ready")
        self.assertEqual(self.fake.statuses["it110"], "Todo")
        comments = [call for call in self.fake.calls if call[:2] == ("issue", "comment")]
        self.assertEqual([call[2] for call in comments], ["60", "70"])
        self.assertEqual(json.loads(out)["gh_calls"], len(self.fake.calls))
        # the same drop reported twice by one issue shares its comment list; rerun with markers present is idempotent
        self.fake.issue(6, 60, status="Not Ready", comments=[marker(6)])
        self.fake.pages = [{"pageInfo": {"hasPreviousPage": False, "startCursor": None}, "nodes": []}]
        code, out = self.publish("--build-evidence", "7=" + str(evidence))
        self.assertIn("#6 conflict issue #60: already done", out)
        self.assertIn("#8 conflict: 0 closing issues, need 1; nothing posted", out)
        self.assertIn("#14 conflict issue #140: already done; marker present, Status is Todo, not changed", out)
        self.assertIn("#15 conflict issue #150: already done; marker present, Status is empty, not changed", out)
        self.assertEqual(out.splitlines()[-1].startswith("train-publish: state: "), True)

    def test_a_status_that_reads_back_wrong_or_a_gh_failure_ends_the_run(self):
        self.drop(6)
        self.fake.trains = [{"number": 12, "isDraft": True, "body": ""}]
        self.fake.issue(6, 60)
        self.fake.script["readback"] = "Todo"
        code, out = self.publish()
        self.assertEqual(code, 3)
        self.assertIn("#6 conflict issue #60: Status read back Todo, not Not Ready", out)
        self.assertNotIn("published at", out)  # no summary after a stop
        self.fake.script = {}
        F = self.fake.Failure
        for failure, want_code, text in (
                (F("API rate limit exceeded"), 75, "rate limited; rerun the same command to resume"),
                (F("HTTP 500\nmore"), 3, "train-publish: HTTP 500"),
                (F("secondary rate limit"), 75, "rate limited")):
            with self.subTest(text=text):
                self.fake.calls.clear()
                self.fake.script = {3: failure}  # the batch read after ls-remote
                code, out = self.publish()
                self.assertEqual(code, want_code)
                self.assertIn(text, out)
        self.fake.script = {}
        self.fake.issues[6] = "bad"
        code, out = self.publish()
        self.assertEqual(code, 3)
        self.assertIn("wrong shape", out)

    def test_many_dropped_prs_are_cut_to_the_line_limit_and_interrupt_removes_the_folder(self):
        self.fake.trains = [{"number": 12, "isDraft": True, "body": ""}]
        for pr in range(20, 70):
            self.drop(pr)
            self.fake.issue(pr, 1000 + pr, total=2)
        code, out = self.publish()
        lines = out.splitlines()
        self.assertEqual((code, len(lines)), (2, 40))
        self.assertIn("... 16 more in ", lines[-4])
        self.assertTrue(Path(shlex_path(lines[-4])).is_file())
        # the interrupt handler: second signals ignored, the folder removed, 130
        folder = self.dir / "run"
        folder.mkdir()
        self.tool["STATE"]["folder"] = str(folder)
        err = io.StringIO()
        with patch.object(signal, "signal") as handler, patch.object(sys, "stderr", err), self.assertRaises(SystemExit) as stop:
            self.tool["interrupt"](signal.SIGTERM, None)
        self.assertEqual((stop.exception.code, folder.exists()), (130, False))
        self.assertIn("interrupted by SIGTERM", err.getvalue())
        self.assertEqual(handler.call_count, 2)
        with patch.object(signal, "signal") as handler:
            self.tool["install_interrupt"]()
        self.assertEqual([call.args[0] for call in handler.call_args_list], [signal.SIGINT, signal.SIGTERM])
        with patch.object(os, "makedirs", side_effect=OSError("denied")):
            code, out = self.publish()
        self.assertEqual(code, 1)
        self.assertIn("can't make", out)

    def test_promotion_drops_report_measured_matrix_and_not_ready_drops_on_an_empty_train(self):
        self.record["included"] = []
        self.drop(6, "matrix")
        self.fake.issue(6, 60)
        measured = self.dir / "measured.json"
        row = {"head": "d" * 40, "issue": 60, "message": "Matrix dropped it"}
        measured.write_text(json.dumps({"6": row}))
        code, out = self.publish("--empty-drops-only", "--promotion-drops", str(measured))
        self.assertEqual(code, 0, out)
        self.assertIn("#6 matrix issue #60: commented, Not Ready set", out)
        self.assertIn("Matrix dropped it", Path(sorted((self.dir / "process/train-publish").iterdir())[-1], "comment-6.md").read_text())
        self.assertFalse(any(call[:2] == ("pr", "create") for call in self.fake.calls))
        self.assertEqual(self.remote_head(), "")
        self.fake.issue(6, 61)  # the closing issue moved since it was measured
        code, out = self.publish("--empty-drops-only", "--promotion-drops", str(measured))
        self.assertEqual(code, 2)
        self.assertIn("closing issue changed", out)
        for data, text in (({}, "requires issue-only"), ({"x": row}, "invalid promotion drop"),
                           ({"6": dict(row, issue=0)}, "invalid promotion drop"),
                           ({"6": dict(row, head="x")}, "invalid promotion drop"),
                           ({"6": dict(row, message=" ")}, "invalid promotion drop"),
                           ({"6": dict(row, extra=1)}, "invalid promotion drop"),
                           ({"7": row}, "do not match the record")):
            with self.subTest(text=text, data=data):
                measured.write_text(json.dumps(data))
                code, out = self.publish("--empty-drops-only", "--promotion-drops", str(measured))
                self.assertEqual(code, 1)
                self.assertIn(text, out)
        code, out = self.publish("--empty-drops-only", "--promotion-drops", str(measured), "--rebuilt-from", "a" * 40)
        self.assertEqual(code, 1)
        self.record["included"] = [{}]
        measured.write_text(json.dumps({"6": row}))
        code, out = self.publish("--empty-drops-only")
        self.assertEqual(code, 1)


def shlex_path(line):
    return line.split("more in ", 1)[1].strip("'")


if __name__ == "__main__":
    unittest.main()
