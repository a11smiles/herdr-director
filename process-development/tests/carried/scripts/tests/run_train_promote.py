"""Tests for ../train-promote. Each test copies train-promote, train-promote.py and the scripts it loads into a scratch
.process/scripts/ beside its own .process/project.json (the fixture project: repository acme/widgets, default branch
trunk, status field Stage, train/ branches), builds a temporary bare origin and a clone with real git commits, and runs
the wrapper in the clone with the fake gh (fake-gh-train-promote/) first on PATH, TMPDIR in the scratch folder and
GH_HOST unroutable, so no test reaches GitHub or another host. The data is synthetic: train PR #12 (branch
train/2026-11-20-1330) with included PRs #101 (closing #201 and #202) and #102 (closing #203), every issue at Ready. The
expected texts are literals, or the description train-record render builds for the same record (the oracle the plan
names). The fake gh's merge pushes a prepared branch to the bare origin, so the default branch holds the heads after it.
TRAIN_PROMOTE_SOURCE, when set, names a folder holding the train-promote.py to copy instead of the real one (how the
mutants are planted).

Usage: python3 -I -B run_train_promote.py
"""
import ast
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import attribution_fixtures as fx  # noqa: E402

from run_train_record import PROCESS

SCRIPTS = fx.SCRIPTS
FAKE_GH = os.path.join(HERE, "fake-gh-train-promote")
SLUG = "acme/widgets"
BRANCH = "trunk"
TRAIN = "train/2026-11-20-1330"
NAME = "2026-11-20-1330"
HEAD = "d" * 40
MERGE = "e" * 40
PROJECT = {
    "repository": {"slug": SLUG, "defaultBranch": BRANCH},
    "tracker": {"owner": "acme", "number": 2, "statusField": "Stage", "doneStatus": "Finished"},
    "baselineCompare": {"bugLabel": "bug"},
    "train": {"branchPrefix": "train/", "readyStatus": "Ready", "mergedStatus": "Merged", "mergeMethod": "merge"}}
OPTIONS = [{"id": "O1", "name": "Ready"}, {"id": "O2", "name": "Merged"}, {"id": "O3", "name": "Complete"},
           {"id": "O4", "name": "Finished"}, {"id": "O5", "name": "Shipped"}]
PREAMBLE = "Promoted by the product owner.\n\n"
OFF = "train-promote: project.json has no %s; train-promote is off."
PREFIX = "train-promote: "
WRITES = ("edit", "ready", "merge", "mutation")
# (the form in the docstring, the form in the source's format strings) of every line the script prints after its prefix.
TEMPLATES = [
    ("merged PR #<n> as <merge sha 12>", "merged PR #%d as %s"),
    ("already merged PR #<n> as <merge sha 12>", "already merged PR #%d as %s"),
    ("#<pr>: on <defaultBranch>; <issue results>", "#%d: on %s; %s"),
    ("#<pr>: not on <defaultBranch>", "#%d: not on %s"),
    ("#<pr>: not merged on GitHub", "#%d: not merged on GitHub"),
    ("#<issue> <mergedStatus> set", "#%d %s set"),
    ("#<issue> already <mergedStatus>", "#%d already %s"),
    ("#<issue> left at <status>", "left at %s"),
    ("#<issue> not set", "#%d not set"),
    ("run folder: <path>", "run folder: %s"),
    ("train <name>: <n> PRs on <defaultBranch>, <k> <mergedStatus> set, <j> already <mergedStatus>, <m> left",
     "train %s: %d PRs on %s, %d %s set, %d already %s, %d left"),
    ("and <k> more PRs (--json)", "and %d more PRs (--json)"),
    ("and <k> more lines (<file>)", "and %d more lines (%s)"),
    ("left: merge PR #<n>", "merge PR #%d"),
    ("left: verify #<pr> on <defaultBranch>", "verify #%d on %s"),
    ("left: set <mergedStatus> on #<issue>", "set %s on #%d"),
    ("and <k> more steps (--json)", "and %d more steps (--json)"),
    ("rerun: train-promote <n>", "train-promote %d"),
    ("refused: record head <sha12> isn't the train branch's head <sha12> on GitHub",
     "refused: record head %s isn't the train branch's head %s on GitHub"),
    ("refused: the train PR's head branch <name> isn't the record's train <train>",
     "refused: the train PR's head branch %s isn't the record's train %s"),
    ("refused: the train PR's base branch <name> isn't the default branch <defaultBranch>",
     "refused: the train PR's base branch %s isn't the default branch %s"),
    ("refused: the record has no matrix", "refused: the record has no matrix"),
    ("refused: matrix row <id>: <result>", "refused: matrix row %s: %s"),
    ("refused: matrix row <id>: BASELINE with no open Bug (<why>)",
     "refused: matrix row %s: BASELINE with no open Bug (%s)"),
    ("<defaultBranch> moved: rebuild the train on <new sha> and rerun the rows the new commits affect",
     "%s moved: rebuild the train on %s and rerun the rows the new commits affect"),
    ("commit <hash> <subject>", "commit %s"),
    ("and <k> more (<file>)", "and %d more (%s)"),
    ("not promoted: <k> refused; nothing written", "not promoted: %d refused; nothing written"),
    ("failed: <message>", "failed: %s"),
    ("rate limited: <message>", "rate limited: %s"),
    ("state: <path>", "state: %s"),
    ("project.json has no <key>; train-promote is off.", "project.json has no %s; train-promote is off."),
    ("usage: train-promote <train pr> [--json]", "usage: train-promote <train pr> [--json]")]


def missing_templates(docstring, source_texts):
    """The templates that the docstring or the source's string literals lack, one text each."""
    found = []
    for doc, code in TEMPLATES:
        if doc not in docstring:
            found.append("docstring lacks " + doc)
        if not any(code in text for text in source_texts):
            found.append("source lacks " + code)
    return found


def block(record):
    return "<!-- train-record v1\n%s\n-->" % json.dumps(record, indent=2, ensure_ascii=False).replace(">", "\\u003e")


def row(identifier, result, note=None):
    return {"id": identifier, "start": "s", "end": "e", "seconds": 5, "result": result, "note": note}


def included(pr, head, issue):
    return {"pr": pr, "head": head, "issue": issue, "added_at": "2026-11-20T13:30:00Z", "added_by_run": "run-1",
            "exemption": None, "resolutions": []}


def pull(number, head, closes, merged=False, draft=False):
    return {"state": "MERGED" if merged else "OPEN", "merged": merged, "mergeCommit": MERGE if merged else None,
            "isDraft": draft, "title": "PR %d" % number, "body": "", "headRefName": "feature-%d" % number,
            "baseRefName": BRANCH, "headRefOid": head, "closes": closes}


class Result:
    def __init__(self, done, calls):
        self.rc, self.out, self.err, self.calls = done.returncode, done.stdout, done.stderr, calls

    @property
    def lines(self):
        return self.out.splitlines()

    def at(self, index):
        """The line at `index` of stdout, or "" when there is none (so a missing line fails an assertion)."""
        return self.lines[index] if -len(self.lines) <= index < len(self.lines) else ""

    def data(self):
        try:
            return json.loads(self.out)
        except ValueError:
            return {}

    def kinds(self):
        return [kind_of(argv) for argv in self.calls]


def kind_of(argv):
    if argv[:2] in (["pr", "edit"], ["pr", "ready"], ["pr", "merge"]):
        return argv[1]
    query = next(arg for arg in argv if arg.startswith("query="))
    if "updateProjectV2ItemFieldValue" in query:
        return "mutation"
    return "readback" if "node(id:" in query else "read"


class Base(unittest.TestCase):
    prs = ((101, (201, 202)), (102, (203,)))

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="train-promote-")
        self.root = self.scratch.name
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        self.tmp = os.path.join(self.root, "tmp")
        os.makedirs(self.tmp)
        self.state_file = os.path.join(self.root, "state.json")
        self.log_file = os.path.join(self.root, "calls.log")
        self.project = json.loads(json.dumps(PROJECT))
        self.pending_env = {}

    def tearDown(self):
        self.scratch.cleanup()

    # ---- the scratch tree ----
    def install(self):
        scripts = os.path.join(self.root, ".process", "scripts")
        os.makedirs(scripts, exist_ok=True)
        for name in ("train-promote", "status_write.py", "gh_process.py", "train_project.py", "train-record.py",
                     "train_record_block.py", "launch_argv.py", "board.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), scripts)
        shutil.copy2(os.path.join(os.environ.get("TRAIN_PROMOTE_SOURCE", SCRIPTS), "train-promote.py"), scripts)
        # Each included PR's block is checked through pr-metadata --validate; here every member is compliant.
        with open(os.path.join(scripts, "pr-metadata"), "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(os.path.join(scripts, "pr-metadata"), 0o755)
        with open(os.path.join(self.root, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump(self.project, f)
        self.script = os.path.join(scripts, "train-promote")
        runtime = os.path.join(self.root,".process","runtime")
        os.makedirs(runtime,exist_ok=True)
        for name in ("__init__.py","train_tracker.py","dispatch.py","backlog.py"):
            shutil.copy2(os.path.join(SCRIPTS,"..","runtime",name),runtime)

    def env(self):
        extra = {"TMPDIR": self.tmp, "FAKE_GH_STATE": self.state_file, "FAKE_GH_LOG": self.log_file,
                 "GH_HOST": "gh.invalid"}
        return fx.environment(self.home, extra, path_first=[FAKE_GH])

    def git(self, repo, *args):
        return fx.git(repo, self.env(), *args).stdout.strip()

    def build_git(self, heads=None, stray=None):
        """origin (bare), seed (the pusher) and clone; the PR heads are a chain on seed's `merged` branch, which the
        fake gh's merge pushes to origin's default branch. `stray` names a PR whose head is on no pushed branch."""
        env = self.env()
        self.origin, self.seed, self.clone = [os.path.join(self.root, name) for name in ("origin.git", "seed", "clone")]
        for path in (self.origin, self.seed, self.clone, self.log_file):
            if os.path.isdir(path):
                shutil.rmtree(path)
            elif os.path.exists(path):
                os.unlink(path)
        subprocess.run(["git", "init", "--bare", self.origin], env=env, check=True, capture_output=True)
        subprocess.run(["git", "init", self.seed], env=env, check=True, capture_output=True)
        self.git(self.seed, "checkout", "-b", BRANCH)
        self.commit("base")
        self.base = self.git(self.seed, "rev-parse", "HEAD")
        self.git(self.seed, "remote", "add", "origin", self.origin)
        self.git(self.seed, "push", "origin", BRANCH)
        self.git(self.origin, "symbolic-ref", "HEAD", "refs/heads/" + BRANCH)
        self.git(self.seed, "checkout", "-b", "merged")
        self.heads = {}
        for number, _ in self.prs:
            if number == stray:
                self.git(self.seed, "checkout", "-b", "stray")
            self.commit("pr %d" % number)
            self.heads[number] = self.git(self.seed, "rev-parse", "HEAD")
            if number == stray:
                self.git(self.seed, "checkout", "merged")
        subprocess.run(["git", "clone", self.origin, self.clone], env=env, check=True, capture_output=True)

    def commit(self, subject):
        path = os.path.join(self.seed, "file.txt")
        with open(path, "a", encoding="utf-8") as f:
            f.write(subject + "\n")
        self.git(self.seed, "add", "file.txt")
        self.git(self.seed, "commit", "-m", subject)

    def record(self):
        return {"train": TRAIN, "base": self.base, "head": HEAD,
                "included": [included(number, self.heads[number], issues[0]) for number, issues in self.prs],
                "dropped": [], "runs": [],
                "matrix": [row("unit-a", "PASS"), row("unit-b", "BASELINE", "fails on trunk too: #7"),
                           row("web", "EXEMPT (approved in a comment)")]}

    def build_state(self, record=None, **changes):
        record = record or self.record()
        self.rec = record
        self.body = PREAMBLE + "## Included PRs\n\nold\n\n" + block(record)
        prs = {"12": dict(pull(12, HEAD, []), title="WIP", body=self.body, headRefName=TRAIN, isDraft=True)}
        issues = {}
        for number, closes in self.prs:
            prs[str(number)] = pull(number, self.heads[number], list(closes))
            for issue in closes:
                issues[str(issue)] = {"item": "PVTI_%d" % issue, "status": "Ready"}
        state = {"prs": prs, "issues": issues, "bugs": {"7": {"state": "OPEN", "labels": ["bug", "debt"]}},
                 "board": {"id": "PVT_1", "field": {"id": "F1", "name": "Stage", "options": OPTIONS}},
                 "projectNumber": 2, "projectOwner": "acme", "mergeSha": MERGE,
                 "markMerged": [number for number, _ in self.prs],
                 "mergeCommand": ["git", "-C", self.seed, "push", "origin", "merged:" + BRANCH]}
        state.update(changes)
        self.set_state(state)

    def prepare(self, **changes):
        self.build_git()
        self.build_state(**changes)
        self.install()

    def set_state(self, state):
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(state, f)

    def state(self):
        with open(self.state_file, encoding="utf-8") as f:
            return json.load(f)

    def change(self, mutate):
        state = self.state()
        mutate(state)
        self.set_state(state)

    def calls(self):
        if not os.path.exists(self.log_file):
            return []
        with open(self.log_file, encoding="utf-8") as f:
            return [json.loads(line)["argv"] for line in f]

    def run_promote(self, *args, cwd=None):
        before = len(self.calls())
        done = subprocess.run([self.script, *args], env=self.env(), capture_output=True, text=True,
                              cwd=cwd or getattr(self, "clone", self.root), timeout=120)
        return Result(done, self.calls()[before:])

    def promote(self, **changes):
        self.prepare(**changes)
        return self.run_promote("12")

    def folder(self):
        base = os.path.join(self.tmp, "process", "train-promote")
        names = sorted(os.listdir(base)) if os.path.isdir(base) else []
        self.assertTrue(names, "no run folder")
        return os.path.join(base, names[-1])

    def description(self, record, preamble=PREAMBLE):
        """The description train-record render builds for the record, after the preamble."""
        source = os.path.join(self.root, "record.json")
        out = os.path.join(self.root, "rendered.md")
        with open(source, "w", encoding="utf-8") as f:
            json.dump(record, f)
        done = subprocess.run([sys.executable, "-I", "-B", os.path.join(self.root, ".process", "scripts",
                                                                      "train-record.py"), "render", source, "--out", out],
                              env=self.env(), capture_output=True, text=True, cwd=self.root)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(out, encoding="utf-8", newline="") as f:
            return preamble + f.read()

    def assertNothingWritten(self, done):
        self.assertEqual([kind for kind in done.kinds() if kind in WRITES], [])


HAPPY = [PREFIX + "merged PR #12 as " + "e" * 12,
         PREFIX + "#101: on trunk; #201 Merged set, #202 Merged set",
         PREFIX + "#102: on trunk; #203 Merged set"]
SUMMARY = PREFIX + "train " + NAME + ": 2 PRs on trunk, 3 Merged set, 0 already Merged, 0 left"


class Criteria1to6(Base):
    def test_verified_body_preserves_the_provenance_section_and_refuses_stale_evidence(self):
        import hashlib
        self.prepare()
        body = self.description(self.rec)+"\n### Provenance check\nVerified by the assigned reviewer.\n"
        title = "[train] %s: 2 PRs" % NAME
        self.change(lambda state:state["prs"]["12"].update(title=title,body=body))
        stale = self.run_promote("12","--verified-body="+"0"*64)
        self.assertEqual(stale.rc,2,stale.out)
        self.assertNotIn("ready",stale.kinds())
        self.assertNotIn("merge",stale.kinds())
        result = self.run_promote("12","--verified-body="+hashlib.sha256(body.encode()).hexdigest())
        self.assertEqual(result.rc,0,result.out+result.err)
        self.assertNotIn("edit",result.kinds())
        self.assertEqual(self.state()["prs"]["12"]["body"],body)
        self.assertEqual(result.kinds()[result.kinds().index("merge")-1],"read")

    def test_reconciliation_cannot_merge_an_open_train(self):
        self.prepare()
        result = self.run_promote("12","--json","--reconcile-only")
        self.assertEqual(result.rc,2,result.out)
        self.assertEqual(result.kinds(),["read"])
        self.assertFalse(self.state()["prs"]["12"]["merged"])

    def test_train_rolls_up_all_merged_children_and_retries_partial_dependency_release(self):
        self.prepare()
        def setup(state):
            issues = state["issues"]
            issues["201"].update(issueType=dict(name="Task"),parent="I301")
            for number,kind,status,parent in [("301","Requirement","In Progress","I401"),
                                               ("302","Task","Finished","I301"),
                                               ("401","Feature","In Progress",None),
                                               ("303","Requirement","Finished","I401"),
                                               ("304","Task","Merged","I303")]:
                issues[number] = dict(issueType=dict(name=kind),item="ITEM"+number,status=status,parent=parent)
            state["blocks"] = [["I201","D1"],["I201","D2"],["I301","D1"],["I401","D2"],["OTHER","D1"]]
            state["fail"] = {"remove-block":"synthetic interruption"}
        self.change(setup)
        first = self.run_promote("12")
        self.assertEqual(first.rc,3,first.out)
        self.assertEqual(self.state()["issues"]["201"]["status"],"Merged")
        self.assertEqual(len(self.state()["blocks"]),5)
        self.change(lambda state: state.pop("fail"))
        done = self.run_promote("12","--json","--reconcile-only")
        self.assertEqual(done.rc,0,done.out)
        observed = json.loads(done.out)["verified_tasks"]
        self.assertEqual([(row["issue"],row["node"]) for row in observed],[(201,"I201")])
        self.assertEqual(observed[0]["changes"],[dict(pr=101,head=self.heads[101])])
        self.assertEqual(self.state()["blocks"],[["OTHER","D1"]])
        self.assertEqual([self.state()["issues"][number]["status"] for number in ("301","302","401")],
                         ["Merged","Finished","Merged"])
        self.assertEqual([self.state()["issues"][number]["status"] for number in ("201","303","304")],
                         ["Merged","Finished","Merged"])

    """Preconditions, promote, verify, Merged, resume and output (criteria 1 to 6)."""

    def test_pass_case_prints_the_exact_lines(self):
        done = self.promote()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(done.lines, HAPPY + [PREFIX + "run folder: " + self.folder(), SUMMARY])
        self.assertEqual({k: v["status"] for k, v in self.state()["issues"].items()},
                         {"201": "Merged", "202": "Merged", "203": "Merged"})

    def test_promote_retitles_edits_readies_then_merges_in_order(self):
        done = self.promote()
        self.assertEqual(done.kinds()[:6], ["read", "read", "edit", "ready", "merge", "read"])
        edit = done.calls[2]
        self.assertEqual(edit[:6], ["pr", "edit", "12", "-R", SLUG, "--title"])
        self.assertEqual(edit[6], "[train] %s: 2 PRs" % NAME)
        with open(edit[edit.index("--body-file") + 1], encoding="utf-8", newline="") as f:
            self.assertEqual(f.read(), self.description(self.rec))
        self.assertEqual(done.calls[3], ["pr", "ready", "12", "-R", SLUG])
        self.assertEqual(done.calls[4], ["pr", "merge", "12", "-R", SLUG, "--merge", "--match-head-commit", HEAD])
        self.assertEqual(self.state()["prs"]["12"]["title"], "[train] %s: 2 PRs" % NAME)

    def test_the_merge_method_comes_from_the_project(self):
        self.project["train"]["mergeMethod"] = "squash"
        done = self.promote()
        self.assertEqual([argv[5:] for argv in done.calls[4:5]], [["--squash", "--match-head-commit", HEAD]])

    def test_a_title_and_body_already_set_and_a_ready_pr_make_no_edit_or_ready_call(self):
        self.prepare()
        title, body = "[train] %s: 2 PRs" % NAME, self.description(self.rec)
        self.change(lambda s: s["prs"]["12"].update(title=title, body=body, isDraft=False))
        done = self.run_promote("12")
        self.assertEqual((done.rc, done.kinds()[:3]), (0, ["read", "read", "merge"]))

    def test_a_title_or_a_body_that_differs_alone_is_edited(self):
        self.prepare()
        title, body = "[train] %s: 2 PRs" % NAME, self.description(self.rec)
        self.change(lambda s: s["prs"]["12"].update(title=title, isDraft=False))
        done = self.run_promote("12")
        self.assertEqual(done.kinds()[:3], ["read", "read", "edit"], done.out + done.err)
        self.prepare()
        body = self.description(self.rec)
        self.change(lambda s: s["prs"]["12"].update(body=body, isDraft=False))
        done = self.run_promote("12")
        self.assertEqual(done.kinds()[:3], ["read", "read", "edit"], done.out + done.err)

    def test_gh_calls_are_bounded_and_never_list_the_project(self):
        done = self.promote()
        self.assertEqual(len(done.calls), 12)
        text = json.dumps(done.calls)
        for banned in ("item-list", "project view", "field-list", '"project"'):
            self.assertNotIn(banned, text)

    def test_every_refusal_is_printed_and_nothing_is_written(self):
        def refused(mutate, *expected):
            self.prepare()
            self.change(mutate)
            done = self.run_promote("12")
            self.assertEqual(done.rc, 2, done.out + done.err)
            for line in expected:
                self.assertIn(PREFIX + line, done.lines)
            self.assertNothingWritten(done)
            return done

        def head(s):
            s["prs"]["12"]["headRefOid"] = "f" * 40

        def record_edit(change):
            def mutate(s):
                record = json.loads(json.dumps(self.rec))
                change(record)
                s["prs"]["12"]["body"] = PREAMBLE + block(record)
            return mutate

        def set_row(index, result, note=None):
            def change(record):
                record["matrix"][index].update(result=result, note=note)
            return record_edit(change)

        refused(head, "refused: record head %s isn't the train branch's head %s on GitHub" % ("d" * 12, "f" * 12))
        refused(set_row(0, "FAIL"), "refused: matrix row unit-a: FAIL")
        refused(set_row(1, "BASELINE", "nothing named"),
                "refused: matrix row unit-b: BASELINE with no open Bug (its note names no issue)")
        refused(lambda s: s["bugs"]["7"].update(state="CLOSED"),
                "refused: matrix row unit-b: BASELINE with no open Bug (#7 isn't open)")
        refused(lambda s: s["bugs"]["7"].update(labels=["debt"]),
                "refused: matrix row unit-b: BASELINE with no open Bug (#7 isn't a Bug)")
        refused(record_edit(lambda record: record.update(matrix=None)), "refused: the record has no matrix")
        both = refused(lambda s: (head(s), s["bugs"]["7"].update(state="CLOSED")))
        self.assertEqual(len([line for line in both.lines if "refused:" in line]), 2)
        self.assertIn(PREFIX + "not promoted: 2 refused; nothing written", both.lines)

    def test_a_moved_default_branch_is_named_with_its_new_commits(self):
        self.prepare()
        self.git(self.seed, "checkout", BRANCH)
        for index in range(12):
            self.commit("later %d" % index)
        self.git(self.seed, "push", "origin", BRANCH)
        tip = self.git(self.seed, "rev-parse", "HEAD")
        done = self.run_promote("12")
        self.assertEqual(done.rc, 2, done.out)
        moved = PREFIX + "trunk moved: rebuild the train on %s and rerun the rows the new commits affect" % tip
        self.assertEqual(done.at(0), moved)
        commits = [line for line in done.lines if line.startswith(PREFIX + "commit ")]
        self.assertEqual(len(commits), 10)
        self.assertRegex(commits[0], r"^train-promote: commit [0-9a-f]+ later 11$")
        full = os.path.join(self.folder(), "moved-commits.txt")
        self.assertIn(PREFIX + "and 2 more (%s)" % full, done.lines)
        with open(full, encoding="utf-8") as f:
            self.assertEqual(len(f.read().splitlines()), 12)
        self.assertNothingWritten(done)

    def test_a_refused_merge_is_exit_3_and_lists_what_is_left(self):
        done = self.promote(fail={"merge": "Head branch was modified"})
        self.assertEqual(done.rc, 3, done.out)
        self.assertIn(PREFIX + "failed: gh pr merge failed (exit 1): Head branch was modified", done.lines)
        self.assertEqual([line for line in done.lines if line.startswith(PREFIX + "left: ")], [
            PREFIX + "left: merge PR #12", PREFIX + "left: verify #101 on trunk", PREFIX + "left: verify #102 on trunk",
            PREFIX + "left: set Merged on #201", PREFIX + "left: set Merged on #202", PREFIX + "left: set Merged on #203"])
        self.assertEqual(done.at(-1), PREFIX + "rerun: train-promote 12")
        self.assertNotIn("mutation", done.kinds())

    def test_a_head_absent_from_the_default_branch_gets_no_status_write(self):
        self.build_git(stray=102)
        self.build_state()
        self.install()
        done = self.run_promote("12")
        self.assertEqual(done.rc, 3, done.out)
        self.assertEqual(done.lines[:3], [HAPPY[0], HAPPY[1], PREFIX + "#102: not on trunk"])
        self.assertEqual([line for line in done.lines if "left: " in line],
                         [PREFIX + "left: verify #102 on trunk", PREFIX + "left: set Merged on #203"])
        self.assertEqual(self.state()["issues"]["203"]["status"], "Ready")
        self.assertEqual(done.kinds().count("mutation"), 2)

    def test_a_pr_gh_does_not_show_merged_is_not_verified(self):
        done = self.promote(markMerged=[101])
        self.assertEqual(done.rc, 3, done.out)
        self.assertIn(PREFIX + "#102: not merged on GitHub", done.lines)
        self.assertEqual(self.state()["issues"]["203"]["status"], "Ready")

    def test_verification_is_one_batched_read_after_the_merge(self):
        done = self.promote()
        self.assertEqual(done.kinds().count("read"), 3)
        self.assertEqual(done.kinds()[5], "read")
        self.assertIn("p1: pullRequest(number: 102)", next(a for a in done.calls[5] if a.startswith("query=")))

    def test_an_issue_already_merged_is_reported_and_not_written(self):
        self.prepare()
        self.change(lambda s: s["issues"]["201"].update(status="Merged"))
        done = self.run_promote("12")
        self.assertEqual(done.rc, 0, done.out)
        self.assertIn(PREFIX + "#101: on trunk; #201 already Merged, #202 Merged set", done.lines)
        self.assertEqual(done.kinds().count("mutation"), 2)

    def test_an_issue_at_another_status_is_left_and_never_set_done(self):
        self.prepare()
        self.change(lambda s: s["issues"]["202"].update(status="Complete"))
        done = self.run_promote("12")
        self.assertEqual(done.rc, 0, done.out)
        self.assertIn(PREFIX + "#101: on trunk; #201 Merged set, #202 left at Complete", done.lines)
        self.assertEqual(done.at(-1), PREFIX + "train %s: 2 PRs on trunk, 2 Merged set, 0 already Merged, 1 left" % NAME)
        self.assertEqual(self.state()["issues"]["202"]["status"], "Complete")

    def test_the_merged_status_is_the_projects(self):
        self.project["train"]["mergedStatus"] = "Shipped"
        done = self.promote()
        self.assertEqual(done.rc, 0, done.out)
        self.assertIn(PREFIX + "#102: on trunk; #203 Shipped set", done.lines)
        self.assertEqual(self.state()["issues"]["203"]["status"], "Shipped")

    def test_a_read_back_that_differs_is_exit_3_naming_the_issue(self):
        done = self.promote(ignoreItems=["PVTI_201"])
        self.assertEqual(done.rc, 3, done.out)
        self.assertIn(PREFIX + "failed: #201 read back Ready after writing Merged", done.lines)
        self.assertEqual([line for line in done.lines if "left: " in line], [
            PREFIX + "left: set Merged on #201", PREFIX + "left: set Merged on #202", PREFIX + "left: set Merged on #203"])

    def test_a_failed_status_write_lists_exactly_the_steps_left(self):
        done = self.promote(failItem={"PVTI_202": "HTTP 502 bad gateway"})
        self.assertEqual(done.rc, 3, done.out)
        self.assertEqual(done.at(0), HAPPY[0])
        self.assertEqual(done.lines[-3:], [PREFIX + "left: set Merged on #202", PREFIX + "left: set Merged on #203",
                                           PREFIX + "rerun: train-promote 12"])
        self.assertEqual(self.state()["issues"]["201"]["status"], "Merged")

    def test_a_merged_train_pr_resumes_with_only_verification_and_status_writes(self):
        self.prepare()
        self.git(self.seed, "push", "origin", "merged:" + BRANCH)
        self.change(lambda s: (s["prs"]["12"].update(merged=True, state="MERGED", mergeCommit=MERGE),
                               s["prs"]["101"].update(merged=True), s["prs"]["102"].update(merged=True),
                               s["issues"]["201"].update(status="Merged")))
        done = self.run_promote("12")
        self.assertEqual(done.rc, 0, done.out)
        self.assertEqual(done.lines[:2], [PREFIX + "already merged PR #12 as " + "e" * 12,
                                          PREFIX + "#101: on trunk; #201 already Merged, #202 Merged set"])
        self.assertEqual(done.kinds().count("mutation"), 2)
        for kind in ("edit", "ready", "merge"):
            self.assertNotIn(kind, done.kinds())

    def test_a_rate_limit_on_a_status_write_ends_75_and_a_rerun_resumes(self):
        self.prepare(fail={"mutation": "API rate limit exceeded for user"})
        first = self.run_promote("12")
        self.assertEqual(first.rc, 75, first.out)
        state = os.path.join(self.folder(), "state.json")
        self.assertTrue(os.path.exists(state))
        self.assertIn(PREFIX + "state: " + state, first.lines)
        self.assertEqual(first.at(-1), PREFIX + "rerun: train-promote 12")
        self.change(lambda s: s.pop("fail"))
        second = self.run_promote("12")
        self.assertEqual(second.rc, 0, second.out)
        self.assertNotIn("merge", second.kinds())
        self.assertEqual(second.at(0), PREFIX + "already merged PR #12 as " + "e" * 12)

    def test_a_rate_limit_on_the_merge_writes_state_and_exits_75(self):
        done = self.promote(fail={"merge": "secondary rate limit"})
        self.assertEqual(done.rc, 75, done.out)
        self.assertTrue(os.path.exists(os.path.join(self.folder(), "state.json")))

    def test_a_description_without_a_record_is_refused(self):
        self.prepare()
        self.change(lambda s: s["prs"]["12"].update(body="no block here"))
        done = self.run_promote("12")
        self.assertEqual((done.rc, done.at(0)), (2, PREFIX + "no record in #12; rebuild it"))


class Branches(Base):
    """Every refusal and failure branch of the reads and the checks, each with its own case (QA round 1: F2 to F5)."""

    def edit_record(self, change):
        def mutate(state):
            record = json.loads(json.dumps(self.rec))
            change(record)
            state["prs"]["12"]["body"] = PREAMBLE + block(record)
        self.change(mutate)

    def test_a_train_pr_whose_head_branch_isnt_the_records_train_is_refused(self):
        self.prepare()
        self.edit_record(lambda record: record.update(train="train/other-run"))
        done = self.run_promote("12")
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertIn(PREFIX + "refused: the train PR's head branch %s isn't the record's train train/other-run" % TRAIN,
                      done.lines)
        self.assertIn(PREFIX + "not promoted: 1 refused; nothing written", done.lines)
        self.assertNothingWritten(done)

    def test_a_head_the_clone_holds_but_the_default_branch_doesnt_is_not_verified(self):
        self.build_git(stray=102)
        self.git(self.seed, "push", "origin", "stray")
        self.git(self.clone, "fetch", "origin", "stray")
        self.assertEqual(self.git(self.clone, "cat-file", "-t", self.heads[102]), "commit")
        self.build_state()
        self.install()
        done = self.run_promote("12")
        self.assertEqual(done.rc, 3, done.out)
        self.assertEqual(done.lines[:3], [HAPPY[0], HAPPY[1], PREFIX + "#102: not on trunk"])
        self.assertEqual(self.state()["issues"]["203"]["status"], "Ready")

    def test_the_moved_commit_list_folds_past_ten_and_not_at_ten(self):
        for count, folded in ((11, True), (10, False)):
            self.prepare()
            self.git(self.seed, "checkout", BRANCH)
            for index in range(count):
                self.commit("later %d" % index)
            self.git(self.seed, "push", "origin", BRANCH)
            done = self.run_promote("12")
            self.assertEqual(done.rc, 2, done.out)
            self.assertEqual(len([line for line in done.lines if line.startswith(PREFIX + "commit ")]), 10, count)
            full = os.path.join(self.folder(), "moved-commits.txt")
            self.assertEqual([line for line in done.lines if line.startswith(PREFIX + "and ")],
                             [PREFIX + "and 1 more (%s)" % full] if folded else [], count)

    def test_no_such_train_pr_is_exit_3(self):
        self.prepare()
        self.change(lambda s: s["prs"].pop("12"))
        done = self.run_promote("12")
        self.assertEqual((done.rc, done.at(0)), (3, PREFIX + "failed: no pull request #12 in acme/widgets"), done.out)
        self.assertNothingWritten(done)

    def test_a_head_branch_outside_the_prefix_is_exit_2(self):
        self.prepare()
        self.change(lambda s: s["prs"]["12"].update(headRefName="feature-12"))
        done = self.run_promote("12")
        self.assertEqual((done.rc, done.at(0)), (2, PREFIX + "#12's head branch feature-12 isn't under train.branchPrefix train/"))
        self.assertNothingWritten(done)

    def test_two_record_blocks_are_exit_3(self):
        self.prepare()
        self.change(lambda s: s["prs"]["12"].update(body=self.body + "\n\n" + block(self.rec)))
        done = self.run_promote("12")
        self.assertEqual((done.rc, done.at(0)), (3, PREFIX + "failed: #12 holds 2 train-record blocks"), done.out)
        self.assertNothingWritten(done)

    def test_a_record_train_outside_the_prefix_is_exit_2(self):
        self.prepare()
        self.edit_record(lambda record: record.update(train="other/2026-11-20-1330"))
        done = self.run_promote("12")
        self.assertEqual((done.rc, done.at(0)), (2, PREFIX + "the record's train other/2026-11-20-1330 isn't under "
                                                           "train.branchPrefix train/"), done.out)
        self.assertNothingWritten(done)

    def test_a_closing_issue_count_that_differs_from_the_nodes_is_exit_3(self):
        self.prepare()
        self.change(lambda s: s["prs"]["101"].update(closingTotal=3))
        done = self.run_promote("12")
        self.assertEqual((done.rc, done.at(0)), (3, PREFIX + "failed: gh returned 2 of 3 closing issues of #101"), done.out)
        self.assertNothingWritten(done)

    def test_a_train_pr_github_doesnt_show_merged_after_the_merge_is_exit_3_with_no_status_write(self):
        for changes in ({"leaveUnmerged": True}, {"mergeSha": None}):
            done = self.promote(**changes)
            self.assertEqual(done.rc, 3, done.out)
            self.assertIn(PREFIX + "failed: PR #12 isn't merged on GitHub", done.lines)
            self.assertNotIn("mutation", done.kinds())
            self.assertIn(PREFIX + "left: verify #101 on trunk", done.lines)

    def test_an_issue_not_on_the_project_is_left_and_not_written(self):
        self.prepare()
        self.change(lambda s: s["issues"]["202"].update(item=None, status=None))
        done = self.run_promote("12")
        self.assertEqual(done.rc, 0, done.out)
        self.assertIn(PREFIX + "#101: on trunk; #201 Merged set, #202 left at not on the project", done.lines)
        self.assertEqual(done.at(-1), PREFIX + "train %s: 2 PRs on trunk, 2 Merged set, 0 already Merged, 1 left" % NAME)
        self.assertEqual(done.kinds().count("mutation"), 2)


class Reporting(Base):
    """What a refusal or a failure prints, in lines and in --json (Copilot's threads on the PR)."""

    def test_json_on_a_refusal_or_a_failure_before_verification_prints_its_object_and_exit(self):
        self.prepare()
        self.change(lambda s: s["prs"]["12"].update(headRefOid="f" * 40))
        done = self.run_promote("12", "--json")
        detail = done.data()
        self.assertEqual((done.rc, detail.get("exit"), "Traceback" in done.err), (2, 2, False), done.out + done.err)
        self.assertIn("refused: record head %s isn't the train branch's head %s on GitHub" % ("d" * 12, "f" * 12),
                      detail.get("messages", []))
        self.prepare(fail={"merge": "Head branch was modified"})
        done = self.run_promote("12", "--json")
        detail = done.data()
        self.assertEqual((done.rc, detail.get("exit"), "Traceback" in done.err), (3, 3, False), done.out + done.err)
        self.assertEqual(detail.get("left", [])[:1], ["merge PR #12"])

    def test_the_local_gates_refusal_is_a_rate_limit_exit_75(self):
        for kind in ("merge", "mutation"):
            self.prepare(fail={kind: "the hourly budget is spent"}, failExit={kind: 75})
            done = self.run_promote("12")
            self.assertEqual(done.rc, 75, done.out + done.err)
            self.assertTrue(done.at(0 if kind == "merge" else 1).startswith(PREFIX + "rate limited: gh "), done.out)
            self.assertIn(PREFIX + "state: " + os.path.join(self.folder(), "state.json"), done.lines)
            self.assertEqual(done.at(-1), PREFIX + "rerun: train-promote 12")

    def test_an_issue_left_unset_by_a_malformed_write_still_prints_its_left_lines(self):
        done = self.promote(badReadBack=True)
        self.assertEqual(done.rc, 3, done.out + done.err)
        self.assertNotIn("Traceback", done.err)
        self.assertTrue(done.at(1).startswith(PREFIX + "failed: output of the wrong shape"), done.out)
        self.assertIn(PREFIX + "#101: on trunk; #201 not set, #202 not set", done.lines)
        self.assertIn(PREFIX + "#102: on trunk; #203 not set", done.lines)
        self.assertIn(PREFIX + "train %s: 2 PRs on trunk, 0 Merged set, 0 already Merged, 3 left" % NAME, done.lines)
        self.assertEqual([line for line in done.lines if "left: " in line],
                         [PREFIX + "left: set Merged on #%d" % number for number in (201, 202, 203)])

    def test_forty_five_failing_rows_print_at_most_40_lines_and_keep_every_line_in_json_and_a_file(self):
        self.prepare()
        rows = [row("row-%d" % n, "FAIL") for n in range(45)]
        self.change(lambda s: s["prs"]["12"].update(body=PREAMBLE + block(dict(self.rec, matrix=rows))))
        done = self.run_promote("12")
        self.assertEqual(done.rc, 2, done.out)
        self.assertLessEqual(len(done.lines), 40)
        full = os.path.join(self.folder(), "messages.txt")
        self.assertIn(PREFIX + "and 8 more lines (%s)" % full, done.lines)
        self.assertIn(PREFIX + "not promoted: 45 refused; nothing written", done.lines)
        self.assertEqual(done.at(0), PREFIX + "refused: matrix row row-0: FAIL")
        with open(full, encoding="utf-8") as f:
            saved = f.read().splitlines()
        self.assertEqual((len(saved), saved[0], saved[-1]), (46, "refused: matrix row row-0: FAIL",
                                                             "not promoted: 45 refused; nothing written"))
        detail = self.run_promote("12", "--json").data()
        self.assertEqual(len(detail.get("messages", [])), 46)


class Round2(Base):
    """QA round 2: the fold's boundary, the train PR's base branch and an interrupt during a supervised gh call."""

    def failing_rows(self, count):
        self.prepare()
        rows = [row("row-%d" % n, "FAIL") for n in range(count)]
        self.change(lambda s: s["prs"]["12"].update(body=PREAMBLE + block(dict(self.rec, matrix=rows))))
        return self.run_promote("12")

    def test_messages_that_exactly_fit_are_not_folded_and_one_more_is(self):
        fits = self.failing_rows(38)  # 38 refusals and the count: 39 lines, and the run folder line makes 40
        self.assertEqual((fits.rc, len(fits.lines)), (2, 40), fits.out)
        self.assertEqual([line for line in fits.lines if " more lines (" in line], [])
        self.assertFalse(os.path.exists(os.path.join(self.folder(), "messages.txt")))
        over = self.failing_rows(39)
        self.assertEqual((over.rc, len(over.lines)), (2, 40), over.out)
        self.assertIn(PREFIX + "and 2 more lines (%s)" % os.path.join(self.folder(), "messages.txt"), over.lines)

    def test_a_train_pr_into_another_branch_is_refused_before_any_edit_ready_or_merge(self):
        self.prepare()
        self.change(lambda s: s["prs"]["12"].update(baseRefName="release"))
        done = self.run_promote("12")
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertEqual(done.at(0), PREFIX + "refused: the train PR's base branch release isn't the default branch trunk")
        self.assertEqual(done.kinds(), ["read"])
        self.assertNothingWritten(done)

    def test_a_merged_train_pr_into_another_branch_is_reported_not_verified(self):
        self.prepare()
        self.change(lambda s: s["prs"]["12"].update(baseRefName="release", merged=True, state="MERGED", mergeCommit=MERGE))
        done = self.run_promote("12")
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertEqual(done.at(0), PREFIX + "refused: the train PR's base branch release isn't the default branch trunk")
        self.assertEqual(done.kinds(), ["read"])

    def test_read_a_asks_for_the_base_branch_and_a_train_into_the_default_branch_passes(self):
        done = self.promote()
        self.assertEqual(done.rc, 0, done.out)
        self.assertIn("baseRefName", next(a for a in done.calls[0] if a.startswith("query=")))

    def interrupt_merge(self, **grandchild):
        """Run train-promote against a fake gh supervisor whose grandchild records the merge after `delay` seconds,
        send SIGINT once the grandchild runs; (exit code, stderr, the grandchild's pid, the record file)."""
        marker, record = os.path.join(self.root, "grandchild"), os.path.join(self.root, "merge-recorded")
        self.prepare(grandchild=dict(grandchild, op="merge", marker=marker, record=record))
        child = subprocess.Popen([self.script, "12"], env=self.env(), cwd=self.clone, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        for _ in range(300):
            if os.path.exists(marker) and os.path.getsize(marker):
                break
            time.sleep(0.1)
        self.assertTrue(os.path.exists(marker), "the fake gh never reached the merge")
        with open(marker, encoding="utf-8") as f:
            pid = int(f.read())
        child.send_signal(signal.SIGINT)
        _, err = child.communicate(timeout=60)
        return child.returncode, err, pid, record

    @staticmethod
    def running(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def test_an_interrupt_during_a_supervised_gh_call_stops_the_whole_gh_process_tree(self):
        code, err, grandchild, record = self.interrupt_merge(delay=6, forwardDelay=1.5)
        self.assertEqual(code, 130, err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(self.running(grandchild), "the gh grandchild still runs when the run has exited")
        time.sleep(8)  # past the grandchild's delay
        self.assertFalse(os.path.exists(record), "the merge was recorded after the interrupt")

    def test_gh_runs_in_a_process_group_of_its_own_and_none_of_it_is_left_after_an_interrupt(self):
        marker = os.path.join(self.root, "grandchild")
        self.prepare(grandchild={"op": "merge", "marker": marker, "record": os.path.join(self.root, "recorded"),
                                 "delay": 6, "forwardDelay": 0.5})
        run = subprocess.Popen([self.script, "12"], env=self.env(), cwd=self.clone, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
        for _ in range(300):
            if os.path.exists(marker) and os.path.getsize(marker):
                break
            time.sleep(0.1)
        self.assertTrue(os.path.exists(marker), "the fake gh never reached the merge")
        with open(marker, encoding="utf-8") as f:
            grandchild = int(f.read())
        with open(marker + ".supervisor", encoding="utf-8") as f:
            supervisor = int(f.read())
        self.assertEqual((os.getpgid(supervisor), os.getpgid(grandchild)), (supervisor, supervisor),
                         "gh and what it started aren't one process group led by gh")
        run.send_signal(signal.SIGINT)
        _, err = run.communicate(timeout=60)
        self.assertEqual(run.returncode, 130, err)
        with self.assertRaises(ProcessLookupError, msg="a process of the gh group is left"):
            os.killpg(supervisor, 0)
        self.assertTrue(os.path.exists(os.path.join(self.root, "recorded.term")),
                        "gh was killed before it finished stopping after SIGTERM")

    def test_a_supervisor_and_a_gh_that_outlast_sigterm_are_killed_before_the_run_exits(self):
        code, err, grandchild, record = self.interrupt_merge(delay=9, stubborn=True)
        self.assertEqual(code, 130, err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(self.running(grandchild), "the gh grandchild still runs when the run has exited")
        time.sleep(6)  # past the grandchild's delay
        self.assertFalse(os.path.exists(record), "the merge was recorded after the interrupt")


class Output(Base):
    """Criteria 11 and 12: short output, the --json detail and the exit codes."""
    prs = tuple((200 + n, (500 + n,)) for n in range(50))

    def test_fifty_prs_print_at_most_40_lines_with_a_fold_line(self):
        done = self.promote()
        self.assertEqual(done.rc, 0, done.out)
        self.assertLessEqual(len(done.lines), 40)
        self.assertRegex(done.out, r"and \d+ more PRs \(--json\)")
        self.assertIn("50 PRs on trunk, 50 Merged set", done.at(-1))

    def test_json_is_one_object_holding_every_pr(self):
        self.prepare()
        done = self.run_promote("12", "--json")
        detail = done.data()
        self.assertEqual((done.rc, detail.get("exit"), len(detail.get("included", [])), detail.get("gh_calls")),
                         (0, 0, 50, 6 + 100))


class Failures(Base):
    def test_a_gh_failure_with_a_long_message_prints_one_line(self):
        long = "\n".join("detail line %d" % n for n in range(300))
        done = self.promote(fail={"read": long})
        self.assertEqual(done.rc, 3)
        self.assertEqual(done.at(0), PREFIX + "failed: gh api graphql failed (exit 1): detail line 0")
        self.assertNotIn("detail line 1", done.out)

    def test_an_answer_of_the_wrong_shape_is_exit_3(self):
        done = self.promote(badRead=True)
        self.assertEqual(done.rc, 3)
        self.assertTrue(done.at(0).startswith(PREFIX + "failed: output of the wrong shape"), done.out)

    def test_a_git_failure_is_exit_3(self):
        self.prepare()
        self.git(self.clone, "remote", "set-url", "origin", os.path.join(self.root, "missing.git"))
        done = self.run_promote("12")
        self.assertEqual(done.rc, 3, done.out)
        self.assertTrue(done.at(0).startswith(PREFIX + "failed: git fetch origin failed"), done.out)
        self.assertNothingWritten(done)

    def test_bad_arguments_are_exit_1(self):
        self.prepare()
        for args in ((), ("abc",), ("12", "--bogus"), ("0",)):
            done = self.run_promote(*args)
            self.assertEqual(done.rc, 1, args)
            self.assertIn("usage: train-promote <train pr> [--json]", done.err)
            self.assertEqual(done.calls, [])

    def test_sigint_leaves_no_traceback_or_description_and_names_the_state(self):
        marker = os.path.join(self.root, "marker")
        self.prepare(sleepOn={"op": "merge", "marker": marker})
        child = subprocess.Popen([self.script, "12"], env=self.env(), cwd=self.clone, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        for _ in range(300):
            if os.path.exists(marker) and os.path.getsize(marker):
                break
            time.sleep(0.1)
        self.assertTrue(os.path.exists(marker), "the fake gh never reached the merge")
        child.send_signal(signal.SIGINT)
        _, err = child.communicate(timeout=60)
        self.assertEqual(child.returncode, 130)
        self.assertNotIn("Traceback", err)
        self.assertIn("interrupted by SIGINT; state: " + os.path.join(self.folder(), "state.json"), err)
        self.assertFalse(os.path.exists(os.path.join(self.folder(), "description.md")))


class Config(Base):
    """Criteria 8 and 9: values come from project.json; the capability is opt-in."""

    def off(self, project, key):
        self.project = project
        self.install()
        done = self.run_promote("12", cwd=self.root)
        self.assertEqual((done.rc, done.lines, done.calls), (0, [OFF % key], []))

    def test_a_minimal_project_turns_the_script_off(self):
        self.off({"repository": PROJECT["repository"]}, "train")

    def test_each_missing_train_key_is_named_in_turn(self):
        for key in ("readyStatus", "mergedStatus", "mergeMethod"):
            train = {k: v for k, v in PROJECT["train"].items() if k != key}
            self.off({"repository": PROJECT["repository"], "train": train}, "train." + key)
        self.off({"train": {"branchPrefix": "train/"}}, "train.readyStatus")
        self.off({"train": {}}, "train.branchPrefix")

    def test_a_key_of_the_wrong_shape_is_exit_1(self):
        for change in ({"mergeMethod": "fast"}, {"readyStatus": ""}, {"mergedStatus": 3}, {"mergedStatus": "Finished"}):
            self.project["train"].update(change)
            self.install()
            done = self.run_promote("12", cwd=self.root)
            self.assertEqual((done.rc, done.calls), (1, []), change)
            self.project = json.loads(json.dumps(PROJECT))

    def test_the_source_holds_none_of_the_projects_values(self):
        with open(os.path.join(os.environ.get("TRAIN_PROMOTE_SOURCE", SCRIPTS), "train-promote.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        literals = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        self.assertEqual(literals & {"Ready", "Merged", "main", "Status", "Done", "bug", "train/"}, set())


class OneDefinition(Base):
    """Criteria 7 and 15."""

    def test_the_wrapper_execs_the_python_file_and_is_executable(self):
        path = os.path.join(SCRIPTS, "train-promote")
        with open(path, encoding="utf-8") as f:
            last = f.read().splitlines()[-1]
        self.assertEqual(last, 'exec python3 -I -B "$(dirname "$0")/train-promote.py" "$@"')
        self.assertTrue(os.access(path, os.X_OK))

    def source(self):
        with open(os.path.join(os.environ.get("TRAIN_PROMOTE_SOURCE", SCRIPTS), "train-promote.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        texts = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
        return ast.get_docstring(tree, clean=False) or "", texts[1:]

    def test_every_printed_line_template_is_in_the_docstring(self):
        docstring, texts = self.source()
        self.assertEqual(missing_templates(docstring, texts), [])

    def test_a_docstring_missing_one_template_is_caught(self):
        docstring, texts = self.source()
        self.assertTrue(texts)
        self.assertEqual(missing_templates(docstring.replace("left: merge PR #<n>", ""), texts),
                         ["docstring lacks left: merge PR #<n>"])

    def test_no_portability_term_is_in_the_new_files(self):
        with open(os.path.join(PROCESS, "project.json"), encoding="utf-8") as f:
            terms = json.load(f)["portability"]["terms"]
        names = [os.path.join(SCRIPTS, "train-promote"), os.path.join(SCRIPTS, "train-promote.py"),
                 os.path.join(HERE, "run_train_promote.py")]
        names += [os.path.join(FAKE_GH, name) for name in os.listdir(FAKE_GH)
                  if os.path.isfile(os.path.join(FAKE_GH, name))]
        for name in names:
            with open(name, encoding="utf-8") as f:
                content = f.read()
            self.assertEqual([term for term in terms if term in content], [], name)


if __name__ == "__main__":
    unittest.main()
