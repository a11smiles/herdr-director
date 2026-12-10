import contextlib
import copy
import hashlib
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
import unittest
from unittest.mock import patch

from kit.runtime import settings

TRAIN = "train/2026-03-02-1800"
PROJECT = {"repository": {"slug": "o/n", "defaultBranch": "main"},
           "tracker": {"owner": "org", "number": 4, "statusField": "Status", "doneStatus": "Done"},
           "baselineCompare": {"bugLabel": "Bug"},
           "train": {"branchPrefix": "train/", "readyStatus": "Ready", "mergedStatus": "Merged", "mergeMethod": "squash"}}
MERGE = "c" * 40


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, env=env).stdout.strip()


class FakeGitHub:
    """gh as the train PR, its included PRs, their closing issues and the project look to one run."""

    def __init__(self, failure, base, heads):
        self.Failure, self.calls, self.inject = failure, [], {}
        self.status = {}
        self.heads, self.base = heads, base
        self.pr = {"state": "OPEN", "merged": False, "mergeCommit": None, "isDraft": True, "title": "old",
                   "body": "", "baseRefName": "main", "headRefName": TRAIN, "headRefOid": "b" * 40}
        self.merged = {number: True for number in heads}
        self.issues = {}
        self.bugs = {}
        self.read_back = None
        self.items = {}

    def closing(self, pr, number, status="Ready", on_project=True, kind=None, total=None):
        self.items["it%d" % number] = status
        node = {"number": number, "id": "I%d" % number, "issueType": {"name": kind} if kind else None,
                "projectItems": {"nodes": [{"id": "it%d" % number,
                                            "project": {"number": 4, "owner": {"login": "org"}},
                                            "fieldValueByName": {"name": status} if status else None}]
                                 if on_project else []}}
        self.issues.setdefault(pr, []).append(node)

    def __call__(self, *args, parse=True):
        self.calls.append(args)
        for key, effect in self.inject.items():
            if key in " ".join(args):
                if isinstance(effect, Exception):
                    raise effect
                return effect
        query = next((a[6:] for a in args if a.startswith("query=")), "")
        if args[:2] == ("pr", "merge"):
            self.pr.update(merged=True, mergeCommit={"oid": MERGE})
        if args[:2] == ("pr", "ready"):
            self.pr["isDraft"] = False
        if args[:2] == ("api", "graphql"):
            return json.dumps(self.graphql(query, args)).encode()
        return b""

    def graphql(self, query, args):
        if "pr: pullRequest(number" in query:
            return {"data": {"repository": {"pr": self.pr}}}
        if "board: repositoryOwner" in query:
            repository = {}
            for index, number in enumerate(self.heads):
                nodes = copy.deepcopy(self.issues.get(number, []))
                for node in nodes:  # the Status each item holds now
                    item = node["projectItems"]["nodes"]
                    if item:
                        now = self.items[item[0]["id"]]
                        item[0]["fieldValueByName"] = {"name": now} if now else None
                repository["p%d" % index] = {"state": "MERGED", "merged": True, "closingIssuesReferences": {
                    "totalCount": len(nodes), "nodes": nodes}}
            for index, number in enumerate(self.bugs):
                bug = self.bugs[number]
                repository["b%d" % index] = None if bug is None else {
                    "state": bug[0], "labels": {"nodes": [{"name": name} for name in bug[1]]}}
            return {"data": {"repository": repository, "board": {"projectV2": {"id": "P", "field": {
                "id": "F", "name": "Status", "options": [{"id": "o1", "name": "Merged"}]}}}}}
        if "t: pullRequest(number" in query:
            repository = {"t": {"merged": self.pr["merged"], "mergeCommit": {"oid": MERGE} if self.pr["merged"] else None}}
            for index, (number, head) in enumerate(self.heads.items()):
                repository["p%d" % index] = {"merged": self.merged[number], "headRefOid": head}
            return {"data": {"repository": repository}}
        if "updateProjectV2ItemFieldValue" in query:
            item = next(a[5:] for a in args if a.startswith("item="))
            self.items[item] = "Merged"
            return {"data": {}}
        item = next(a[5:] for a in args if a.startswith("item="))
        return {"data": {"node": {"fieldValueByName": {"name": self.read_back or self.items[item]}}}}


class TrainPromoteTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        for each in (patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules)):
            each.start()
            self.addCleanup(each.stop)
        self.tool = runpy.run_path(str(scripts / "train-promote.py"))
        import gh_process
        self.gh_process = gh_process
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / ".process").mkdir()
        self.config(PROJECT)
        env = patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(self.dir), "TMPDIR": str(self.dir)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(os.chdir, os.getcwd())
        self.g = self.tool["main"].__globals__
        self.g["effective_project"] = lambda value: value
        self.g["RUN"].update(state=None, description=None)
        # origin holds the heads of PRs 5 and 6 and the train's base on main; the clone is the working folder
        git(self.dir, "init", "-q", "--bare", "-b", "main", "origin.git")
        git(self.dir, "clone", "-q", "origin.git", "clone")
        self.clone = self.dir / "clone"
        self.heads = {}
        for number in (5, 6):
            (self.clone / ("f%d" % number)).write_text("x")
            git(self.clone, "add", "-A")
            git(self.clone, "commit", "-qm", "pr %d" % number)
            self.heads[number] = git(self.clone, "rev-parse", "HEAD")
        git(self.clone, "branch", "-M", "main")
        git(self.clone, "push", "-q", "origin", "main")
        os.chdir(self.clone)
        self.base = self.heads[6]
        self.fake = FakeGitHub(gh_process.Failure, self.base, self.heads)
        patcher = patch.object(gh_process, "gh", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fake.closing(5, 101)
        self.fake.closing(6, 102)
        self.set_record()

    def config(self, value):
        (self.dir / ".process/project.json").write_text(json.dumps(value))

    def set_record(self, **change):
        rows = [{"id": "m1", "start": "s", "end": "e", "seconds": 1, "result": "PASS", "note": None}]
        record = {"train": TRAIN, "base": self.base, "head": "b" * 40,
                  "included": [{"pr": n, "head": head, "issue": 100 + n, "added_at": "t", "added_by_run": "r",
                                "exemption": None, "resolutions": []} for n, head in self.heads.items()],
                  "dropped": [], "runs": [], "matrix": rows}
        record.update(change)
        self.record = record
        self.fake.pr["body"] = "intro\n<!-- train-record v1\n%s\n-->" % json.dumps(record)

    def promote(self, *argv):
        shutil.rmtree(self.dir / "process", True)  # a run's folder is named for its second and pid
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.tool["main"](["30", *argv])
        return code, out.getvalue(), err.getvalue()

    def commands(self):
        return [call[:2] for call in self.fake.calls if call[0] != "api"]

    def test_a_green_train_is_edited_readied_merged_verified_and_its_issues_set(self):
        code, out, err = self.promote()
        self.assertEqual((code, err), (0, ""), out)
        lines = out.splitlines()
        self.assertEqual(lines[0], "train-promote: merged PR #30 as " + MERGE[:12])
        self.assertIn("train-promote: #5: on main; #101 Merged set", lines)
        self.assertIn("train-promote: #6: on main; #102 Merged set", lines)
        self.assertEqual(lines[-1], "train-promote: train 2026-03-02-1800: 2 PRs on main, 2 Merged set, 0 already Merged, 0 left")
        self.assertEqual(self.commands(), [("pr", "edit"), ("pr", "ready"), ("pr", "merge")])
        edit = next(call for call in self.fake.calls if call[:2] == ("pr", "edit"))
        self.assertEqual(edit[edit.index("--title") + 1], "[train] 2026-03-02-1800: 2 PRs")
        merge = next(call for call in self.fake.calls if call[:2] == ("pr", "merge"))
        self.assertEqual(merge[2:], ("30", "-R", "o/n", "--squash", "--match-head-commit", "b" * 40))
        self.assertEqual(self.fake.items, {"it101": "Merged", "it102": "Merged"})
        folder = Path(next(line for line in lines if line.startswith("train-promote: run folder")).split(": ", 2)[2])
        self.assertTrue(folder.joinpath("description.md").read_text().startswith("intro\n"))
        self.assertEqual(json.loads(folder.joinpath("state.json").read_text())["left"], [])
        # a rerun after the merge only verifies: an issue already merged is reported, not written again
        self.fake.pr.update(merged=True, mergeCommit={"oid": MERGE}, isDraft=False)
        self.fake.calls.clear()
        code, out, err = self.promote("--json")
        facts = json.loads(out)
        self.assertEqual((code, facts["merge"]), (0, "already merged PR #30 as " + MERGE[:12]))
        self.assertEqual([item["issues"][0]["outcome"] for item in facts["included"]], ["already", "already"])
        self.assertEqual(self.commands(), [])
        self.assertEqual(facts["gh_calls"], 3)

    def test_each_failed_precondition_refuses_before_anything_is_written(self):
        rows = [{"id": "r%d" % n, "start": "s", "end": "e", "seconds": 1, "result": result, "note": note}
                for n, (result, note) in enumerate((("FAIL", None), ("BASELINE", None), ("BASELINE", "see #7 and #8 #9 #10"),
                                                    ("EXEMPT (reason)", None), ("BASELINE", "#11")))]
        self.fake.bugs = {7: ("OPEN", ["Bug"]), 8: ("CLOSED", ["Bug"]), 9: ("OPEN", ["Other"]), 10: None, 11: ("OPEN", ["Bug"])}
        self.set_record(matrix=rows, head="a" * 40)
        self.fake.pr.update(headRefName="train/other")
        code, out, _ = self.promote()
        self.assertEqual(code, 2)
        for text in ("refused: record head aaaaaaaaaaaa isn't the train branch's head bbbbbbbbbbbb on GitHub",
                     "refused: the train PR's head branch train/other isn't the record's train " + TRAIN,
                     "refused: matrix row r0: FAIL", "BASELINE with no open Bug (its note names no issue)",
                     "BASELINE with no open Bug (#8 isn't open, #9 isn't a Bug, #10 not found)",
                     "not promoted: 5 refused; nothing written"):
            self.assertIn(text, out)
        self.assertNotIn("matrix row r3", out)  # an exempt row passes
        self.assertNotIn("matrix row r4", out)  # a baseline row naming an open Bug passes
        self.assertEqual(self.commands(), [])
        self.set_record(matrix=None)
        code, out, _ = self.promote()
        self.assertEqual(code, 2)
        self.assertIn("refused: the record has no matrix", out)
        # the default branch moved: the new commits are listed, at most 10, the rest in a file
        for number in range(12):
            (self.clone / ("m%d" % number)).write_text("x")
            git(self.clone, "add", "-A")
            git(self.clone, "commit", "-qm", "later %d" % number)
        git(self.clone, "push", "-q", "origin", "main")
        tip = git(self.clone, "rev-parse", "HEAD")
        self.set_record(base=self.base)
        self.fake.pr["headRefName"] = TRAIN
        code, out, _ = self.promote()
        self.assertEqual(code, 2)
        lines = out.splitlines()
        self.assertIn("train-promote: main moved: rebuild the train on %s and rerun the rows the new commits affect" % tip, lines)
        self.assertEqual(len([line for line in lines if line.startswith("train-promote: commit ")]), 10)
        more = next(line for line in lines if "and 2 more (" in line)
        self.assertEqual(len(Path(more.split("(")[1].rstrip(")")).read_text().splitlines()), 12)
        self.assertIn("not promoted: 1 refused", out)
        self.assertEqual(self.commands(), [])

    def test_records_and_pull_requests_that_cannot_be_promoted_are_refused_or_fail(self):
        good = self.fake.pr["body"]
        block = good[good.index("<!-- train-record"):]
        cases = [(dict(baseRefName="dev"), 2, "base branch dev isn't the default branch main"),
                 (dict(headRefName="feature/x"), 2, "head branch feature/x isn't under train.branchPrefix train/"),
                 (dict(body="no record"), 2, "no record in #30; rebuild it"),
                 (dict(body=block + "\n" + block), 3, "#30 holds 2 train-record blocks"),
                 (dict(body="<!-- train-record v1\n{nope\n-->"), 3, "block isn't JSON"),
                 (dict(body="<!-- train-record v1\n{}\n-->"), 3, "failed: #30's block: train is missing"),
                 (dict(body=block.replace(TRAIN, "other/x")), 2, "the record's train other/x isn't under"),
                 (dict(title=5), 3, "output of the wrong shape"),
                 (dict(body=5), 3, "output of the wrong shape")]
        for change, code, text in cases:
            with self.subTest(text=text):
                self.fake.pr = dict(self.fake.pr, body=good, headRefName=TRAIN, baseRefName="main", title="old")
                self.fake.pr.update(change)
                got, out, _ = self.promote()
                self.assertEqual(got, code, out)
                self.assertIn(text, out)
        self.fake.pr = dict(self.fake.pr, body=good, title="old", baseRefName="main", headRefName=TRAIN)
        self.assertEqual(self.promote("--reconcile-only")[0], 2)
        self.fake.pr["merged"] = False
        for failure, code, text in ((self.gh_process.Failure("HTTP 502\nmore"), 3, "failed: HTTP 502"),
                                    (self.gh_process.Failure("API rate limit exceeded"), 75, "rate limited: "),
                                    (self.gh_process.Failure("boom"), 3, "left: merge PR #30")):
            with self.subTest(text=text):
                self.fake.inject = {"pr merge": failure}
                got, out, _ = self.promote()
                self.assertEqual(got, code, out)
                self.assertIn(text, out)
                self.assertIn("rerun: train-promote 30", out)
                self.assertEqual("state: " in out, code == 75)
        self.fake.inject = {}
        self.fake.pr["headRefName"] = TRAIN
        self.fake.inject = {"graphql": b"not json"}
        self.assertEqual(self.promote()[0], 3)
        self.fake.inject = {}
        subprocess.run(["git", "-C", str(self.clone), "remote", "remove", "origin"], check=True)
        code, out, _ = self.promote()
        self.assertEqual(code, 3)
        self.assertIn("failed: git fetch origin failed", out)
