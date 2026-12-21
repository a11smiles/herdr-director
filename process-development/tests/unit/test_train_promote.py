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
        self.blocks = {}                                       # {pr: (exit, output)} of pr-metadata --validate
        self.g["member_metadata"] = lambda number, head: self.blocks.get(number, (0, ""))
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

    def test_a_train_that_carries_a_member_out_of_compliance_is_refused_naming_the_pull_request_and_field(self):
        unknown = "assessments.confidence.level is unknown: nobody assessed the confidence of this head"
        self.blocks = {5: (1, "pr-metadata: #5's pr-metadata block is invalid at x:\n- %s\n- another\n" % unknown),
                       6: (3, "pr-metadata: gh failed")}
        code, out, _ = self.promote()
        self.assertEqual(code, 2)
        self.assertIn("refused: PR #5 is out of compliance at %s: %s (and 1 more); rebuild the train without it"
                      % (self.heads[5][:12], unknown), out)
        self.assertIn("refused: PR #6's metadata could not be checked at %s (pr-metadata --validate exit 3)" % self.heads[6][:12], out)
        self.assertIn("not promoted: 2 refused; nothing written", out)
        self.assertEqual(self.commands(), [])
        # every member compliant: the train is promoted as before
        self.blocks = {}
        self.assertEqual(self.promote()[0], 0)
        self.assertEqual(self.commands(), [("pr", "edit"), ("pr", "ready"), ("pr", "merge")])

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

    def merged_train(self):
        self.fake.pr.update(merged=True, mergeCommit={"oid": MERGE}, isDraft=False)

    def test_a_merged_train_settles_each_issue_by_its_status_and_reports_unverified_prs(self):
        self.merged_train()
        self.fake.issues.clear()
        self.fake.closing(5, 101, status="Ready")
        self.fake.closing(5, 103, status="Merged")
        self.fake.closing(5, 104, status="In Progress")
        self.fake.closing(5, 105, status=None)
        self.fake.closing(5, 106, on_project=False)
        self.fake.closing(6, 103, status="Merged")  # one issue closed by two PRs
        code, out, _ = self.promote()
        self.assertEqual(code, 0, out)
        lines = [line.split(": ", 1)[1] for line in out.splitlines()]
        self.assertIn("#5: on main; #101 Merged set, #103 already Merged, #104 left at In Progress, #105 left at no Status, "
                      "#106 left at not on the project", lines)
        self.assertIn("#6: on main; #103 already Merged", lines)
        self.assertIn("train 2026-03-02-1800: 2 PRs on main, 1 Merged set, 1 already Merged, 3 left", lines)
        self.assertEqual(lines[0], "already merged PR #30 as " + MERGE[:12])
        self.fake.issues.clear()
        self.fake.closing(5, 101)
        code, out, _ = self.promote()
        self.assertIn("#6: on main; no closing issue", out)
        # a head the branch lacks or GitHub doesn't show merged leaves its issues unwritten and ends in exit 3
        self.fake.items["it101"] = "Ready"
        self.fake.merged[5] = False
        self.heads[6] = "d" * 40
        self.set_record()
        code, out, _ = self.promote()
        self.assertEqual(code, 3)
        self.assertIn("#5: not merged on GitHub", out)
        self.assertIn("#6: not on main", out)
        self.assertIn("left: set Merged on #101", out)
        self.assertEqual(self.fake.items["it101"], "Ready")
        self.assertIn("rerun: train-promote 30", out)

    def test_a_member_whose_head_moved_after_the_train_was_built_does_not_keep_the_reconciliation_failing(self):
        """A member pushed after the train was built: its old head is on main, its pull request is open at a newer head.
        Rerunning cannot change that, so the run is a success (exit 0), the other members are settled, and nothing is
        written for the moved member (it rides a later train). Before, it ended in exit 3 on every rerun."""
        self.merged_train()
        self.fake.issues.clear()
        self.fake.closing(5, 101, status="Ready")
        self.fake.closing(6, 102, status="Ready")
        self.fake.merged[5] = False
        self.fake.heads = {**self.heads, 5: "e" * 40}
        code, out, _ = self.promote()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.items["it101"], "Ready")
        self.assertEqual(self.fake.items["it102"], "Merged")
        self.assertNotIn("left: ", out)

    def test_status_writes_that_fail_keep_their_outcome_and_end_the_run_without_hiding_later_ones(self):
        self.merged_train()
        self.fake.closing(5, 103)
        for effect, code, text in (("Todo", 3, "failed: #101 read back Todo after writing Merged"),
                                   (self.gh_process.Failure("boom\nmore"), 3, "failed: #101: boom"),
                                   (self.gh_process.Failure("secondary rate limit"), 75, "rate limited: ")):
            with self.subTest(text=text):
                self.fake.items.update(it101="Ready", it102="Ready", it103="Ready")
                self.fake.inject, self.fake.read_back = {}, None
                if isinstance(effect, Exception):
                    self.fake.inject = {"updateProjectV2ItemFieldValue": effect}
                else:
                    self.fake.read_back = effect
                got, out, _ = self.promote()
                self.assertEqual(got, code, out)
                self.assertIn(text, out)
                self.assertIn("rerun: train-promote 30", out)
                if code == 3:
                    self.assertIn("#5: on main; #101 not set, #103 not set", out)
                    self.assertIn("#6: on main; #102 not set", out)
        self.fake.inject, self.fake.read_back = {}, None
        state = json.loads(next((self.dir / "process/train-promote").glob("*/state.json")).read_text())
        self.assertIn("rate limit", state["error"])

    def test_reads_that_come_back_malformed_or_unverified_end_in_a_failure_with_the_steps_left(self):
        self.merged_train()
        self.fake.items["it101"] = "Ready"
        # git cannot find a head: not on branch (an exit 1 of merge-base is the same answer)
        self.heads[5] = "e" * 40  # a commit this clone doesn't have
        self.set_record()
        code, out, _ = self.promote()
        self.assertEqual(code, 3)
        self.assertIn("#5: not on main", out)
        (self.clone / "other").write_text("o")
        git(self.clone, "checkout", "-q", "-b", "elsewhere")
        git(self.clone, "add", "-A")
        git(self.clone, "commit", "-qm", "not on main")
        stray = git(self.clone, "rev-parse", "HEAD")
        git(self.clone, "checkout", "-q", "main")
        self.heads[5] = stray  # a commit the clone has, but main doesn't
        self.set_record()
        code, out, _ = self.promote()
        self.assertIn("#5: not on main", out)
        self.assertEqual(code, 3)
        # PR #30 not merged on GitHub after the merge call, a missing PR and project, a short closing-issue list
        self.heads[5] = git(self.clone, "rev-parse", "main~1")
        self.set_record()
        self.fake.pr.update(merged=False, mergeCommit=None)
        self.fake.inject = {"pr merge": b""}
        code, out, _ = self.promote()
        self.assertIn("failed: PR #30 isn't merged on GitHub", out)
        self.fake.pr.update(merged=True, mergeCommit={"oid": MERGE})
        self.fake.inject = {}
        original = self.fake.graphql
        def shaped(query, args, change):
            data = original(query, args)
            change(data)
            return data
        for name, change, text in (
                ("board", lambda d: d["data"]["board"].update(projectV2=None), "wrong shape"),
                ("closing", lambda d: d["data"]["repository"]["p0"]["closingIssuesReferences"].update(totalCount=3),
                 "gh returned 1 of 3 closing issues of #5"),
                ("missing", lambda d: d["data"]["repository"].update(p0=None), "no pull request #5 in o/n"),
                ("no pr", lambda d: d["data"]["repository"].update(pr=None), "no pull request #30 in o/n")):
            with self.subTest(name), patch.object(self.fake, "graphql", lambda q, a, change=change: shaped(q, a, change)):
                if name == "no pr":
                    self.fake.pr, saved = None, self.fake.pr
                    code, out, _ = self.promote()
                    self.fake.pr = saved
                else:
                    code, out, _ = self.promote()
                self.assertEqual(code, 3, out)

    def test_arguments_and_project_config_are_refused_before_any_gh_call(self):
        sha = "a" * 64
        for argv in ([], ["x"], ["0"], ["30", "31"], ["30", "--bogus"], ["30", "--json", "--json"],
                     ["30", "--verified-body=zz"], ["30", "--verified-body=" + sha, "--verified-body=" + sha],
                     ["30", "--verified-body=" + sha, "--reconcile-only"]):
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = self.tool["main"](argv)
                self.assertEqual((code, out.getvalue(), err.getvalue()), (1, "", "train-promote: " + self.tool["USAGE"] + "\n"))
        cases = [(lambda p: p.pop("train"), 0, "project.json has no train; train-promote is off."),
                 (lambda p: p["train"].pop("mergeMethod"), 0, "project.json has no train.mergeMethod"),
                 (lambda p: p["train"].pop("branchPrefix"), 0, "project.json has no train.branchPrefix"),
                 (lambda p: p.update(train=[]), 1, "train in project.json isn't an object"),
                 (lambda p: p.pop("repository"), 1, "repository in project.json isn't an object"),
                 (lambda p: p["tracker"].update(number=0), 1, "tracker.number in project.json isn't a positive whole number"),
                 (lambda p: p["repository"].update(slug="x"), 1, "repository.slug in project.json isn't <owner>/<name>"),
                 (lambda p: p["tracker"].update(owner=" "), 1, "tracker.owner in project.json isn't a non-empty text"),
                 (lambda p: p["train"].update(mergeMethod="fast-forward"), 1, "isn't one of merge, squash, rebase"),
                 (lambda p: p["train"].update(mergedStatus="Done"), 1, "is tracker.doneStatus; the script never sets that"),
                 (lambda p: p.pop("baselineCompare"), 1, "baselineCompare in project.json isn't an object")]
        for mutate, code, text in cases:
            with self.subTest(text=text):
                project = copy.deepcopy(PROJECT)
                mutate(project)
                self.config(project)
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    got = self.tool["main"](["30"])
                self.assertEqual(got, code)
                self.assertIn(text, out.getvalue() + err.getvalue())
        for raw, text in (("[]", "project.json in project.json isn't an object"), ("{", "can't read project.json")):
            (self.dir / ".process/project.json").write_text(raw)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(self.tool["main"](["30"]), 1)
            self.assertIn(text, err.getvalue())
        self.assertEqual(self.fake.calls, [])

    def test_a_verified_description_is_merged_only_when_it_still_matches_title_and_refs(self):
        title = "[train] 2026-03-02-1800: 2 PRs"
        body = self.fake.pr["body"]
        digest = hashlib.sha256(body.encode()).hexdigest()
        self.fake.pr.update(title=title, isDraft=False)
        code, out, _ = self.promote("--verified-body=" + digest)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.commands(), [("pr", "merge")])  # the verified text is kept, so nothing is edited
        self.assertEqual(self.fake.pr["body"], body)
        for change, text in ((dict(title="other"), "independently verified"), (dict(baseRefName="dev"), "base branch dev"),
                             (dict(state="CLOSED"), "independently verified"), (dict(body=body + "x"), "independently verified")):
            with self.subTest(text=text):
                self.fake.pr.update(merged=False, mergeCommit=None, title=title, baseRefName="main", state="OPEN", body=body)
                self.fake.pr.update(change)
                self.fake.calls.clear()
                code, out, _ = self.promote("--verified-body=" + digest)
                self.assertEqual(code, 2, out)
                self.assertIn("refused", out)
                self.assertEqual(self.commands(), [])
        # a draft is readied, then read again; one that stays a draft is refused before the merge
        self.fake.pr.update(merged=False, mergeCommit=None, title=title, baseRefName="main", state="OPEN", body=body, isDraft=True)
        self.fake.inject = {"pr ready": b""}
        self.fake.calls.clear()
        code, out, _ = self.promote("--verified-body=" + digest)
        self.assertEqual(code, 2)
        self.assertIn("refused: the verified train is still a draft", out)
        self.assertEqual(self.commands(), [("pr", "ready")])

    def test_long_reports_fold_to_forty_lines_with_the_rest_in_json_or_a_file(self):
        self.merged_train()
        self.fake.issues.clear()
        many = range(100, 144)
        for n in many:
            self.heads[n] = self.base  # a head every PR shares keeps the clone small
            self.fake.merged[n] = True
            self.fake.closing(n, 1000 + n)
        self.fake.items.update({"it%d" % (1000 + n): "Ready" for n in many})
        self.set_record(base=self.base)
        code, out, _ = self.promote()
        lines = out.splitlines()
        self.assertEqual((code, len(lines)), (0, 40))
        self.assertTrue(lines[-1].startswith("train-promote: train 2026-03-02-1800: 46 PRs on main"), out)
        self.assertRegex("\n".join(lines), r"and \d+ more PRs \(--json\)")
        self.assertIn("46 PRs on main, 44 Merged set", out)
        # exit 3 lists at most ten left steps and folds the rest
        self.fake.items.update({"it%d" % (1000 + n): "Ready" for n in many})
        self.fake.inject = {"updateProjectV2ItemFieldValue": self.gh_process.Failure("boom")}
        code, out, _ = self.promote()
        self.assertEqual(code, 3)
        self.assertEqual(len([line for line in out.splitlines() if line.startswith("train-promote: left: ")]), 9)
        self.assertRegex(out, r"and \d+ more steps \(--json\)")

    def test_interrupt_removes_the_description_and_names_the_state_file(self):
        folder = self.dir / "run"
        folder.mkdir()
        description, state = folder / "description.md", folder / "state.json"
        description.write_text("d")
        state.write_text("{}")
        self.g["RUN"].update(description=str(description), state=str(state))
        err = io.StringIO()
        with patch.object(signal, "signal") as handler, patch.object(sys, "stderr", err), self.assertRaises(SystemExit) as stop:
            self.tool["interrupt"](signal.SIGINT, None)
        self.assertEqual((stop.exception.code, description.exists()), (130, False))
        self.assertEqual(err.getvalue(), "train-promote: interrupted by SIGINT; state: %s\n" % state)
        self.assertEqual(handler.call_count, 2)
        state.unlink()
        err = io.StringIO()
        with patch.object(signal, "signal"), patch.object(sys, "stderr", err), self.assertRaises(SystemExit):
            self.tool["interrupt"](signal.SIGTERM, None)
        self.assertEqual(err.getvalue(), "train-promote: interrupted by SIGTERM\n")
        real = runpy.run_path(str(Path(settings.__file__).resolve().parents[1] / "scripts/train-promote.py"))
        with patch.object(real["signal"], "signal") as install:
            real["install_interrupt"]()
        self.assertEqual([call.args[0] for call in install.call_args_list], [signal.SIGINT, signal.SIGTERM])


if __name__ == "__main__":
    unittest.main()
