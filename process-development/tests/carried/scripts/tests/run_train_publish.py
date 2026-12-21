"""Tests for ../train-publish. Each test copies train-publish, train-publish.py, train-record, train-record.py and
set_status.py (with the hook library it loads) into a scratch .process/scripts/ beside its own .process/project.json,
builds a bare remote and a clone with real git, and runs the script with the fake gh (fake-gh-train-publish/) and a git
wrapper that logs each call first on PATH and TMPDIR in the scratch folder, so no test calls GitHub or another host or
leaves files behind. The data is synthetic: example/kit, the train branch train/2026-11-20-1330, PRs #103 and up. The
expected texts are literals or built here, never taken from the script; the one description a run writes is built by
the copied train-record's `render`, which the script is to reuse.
TRAIN_PUBLISH_SOURCE, when set, names a folder holding the train-publish.py to copy instead of the real one (how the
mutants are planted).

Usage: python3 -I -B run_train_publish.py
"""
import ast
import json
import os
import re
import shlex
import shutil
import signal
import stat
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
FAKE_GH = os.path.join(HERE, "fake-gh-train-publish")
P = "train-publish: "
SLUG, DEFAULT, PREFIX, BRANCH = "example/kit", "main", "train/", "train/2026-11-20-1330"
OWNER, NUMBER, FIELD, DROP = "example-org", 2, "Status", "Not Ready"
CONFLICT = ("Conflicts with today's train ({train}) in {files} against PR #{against_pr}. Merge current main into your "
            "branch if main has it; otherwise coordinate with #{against_pr}'s owner.")
BUILD = "Build failed on today's train ({train}) at `{check}`:\n\n```\n{excerpt}\n```"
RUN = "run-2"
WRITES = ("pr create", "pr edit", "issue comment", "mutation")
GIT_WRAPPER = """#!%s
import json, os, sys
with open(os.environ["FAKE_GIT_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"git": sys.argv[1:]}) + "\\n")
if os.environ.get("FAKE_GIT_PASS") == "1":
    os.execv(%r, ["git"] + sys.argv[1:])
sys.exit(0)
"""


def project(slug=SLUG, default=DEFAULT, prefix=PREFIX, owner=OWNER, number=NUMBER, field=FIELD, drop=DROP,
            conflict=CONFLICT, build=BUILD):
    names = ["Todo", "Complete", "Ready"] + ([] if drop in ("Todo", "Complete", "Ready") else [drop])
    return {"repository": {"slug": slug, "defaultBranch": default},
            "tracker": {"kind": "github-project", "owner": owner, "number": number, "statusField": field,
                        "statuses": [{"name": name, "setBy": ["architect"]} for name in names],
                        "scriptSetBy": ["architect"], "completion": {"status": "Complete", "finished": ["Complete"]},
                        "questions": {"type": "Question", "statuses": ["Todo"]}},
            "owners": {"architect": ["everything"]},
            "train": {"branchPrefix": prefix, "dropStatus": drop, "messages": {"conflict": conflict, "build": build}}}


def entry(pr, reason="conflict", run=RUN, files=("a.txt", "b.txt"), against=101):
    return {"pr": pr, "head": "%040x" % pr, "reason": reason, "files": list(files), "against_pr": against,
            "run": run, "at": "2026-11-20T13:41:00Z"}


def issue_of(pr):
    return pr + 100


def marker(pr, head=None, train=BRANCH):
    return "<!-- train-drop train=%s pr=%d head=%s -->" % (train, pr, head or "%040x" % pr)


def project_terms():
    """The portability terms that name this project's own repository, from project.json."""
    with open(os.path.join(PROCESS, "project.json"), encoding="utf-8") as f:
        return [re.escape(term) for term in json.load(f)["portability"]["terms"][:2]]


def kind(argv):
    """The name of a gh call, as the fake counts it."""
    if argv[:2] in (["pr", "create"], ["pr", "edit"], ["issue", "comment"]):
        return " ".join(argv[:2])
    query = next((arg for arg in argv if arg.startswith("query=")), "")
    for needle, name in (("updateProjectV2ItemFieldValue", "mutation"), ("pullRequests(headRefName", "batch"),
                         ("comments(last: 100, before:", "pages"), ("pr: pullRequest(number:", "trread"),
                         ("$item: ID!", "readback")):
        if needle in query:
            return name
    return "other"


def flag(argv, name):
    return argv[argv.index(name) + 1]


def variable(argv, name):
    """The value of `-f name=...` or `-F name=...`."""
    for item in argv:
        if item.startswith(name + "="):
            return item[len(name) + 1:]
    return None


class Result:
    def __init__(self, done, entries):
        self.rc, self.out, self.err = done.returncode, done.stdout, done.stderr
        self.gh = [argv for who, argv in entries if who == "gh"]
        self.git = [argv for who, argv in entries if who == "git"]
        self.entries = entries
        self.kinds = [kind(argv) for argv in self.gh]

    @property
    def lines(self):
        return self.out.splitlines()

    def path(self, name):
        found = [re.fullmatch(r"%s%s: (\S+)" % (P, name), line) for line in self.lines]
        found = [match.group(1) for match in found if match]
        return found[0] if found else None


class Base(unittest.TestCase):
    SLUG, DEFAULT, PREFIX, BRANCH, OWNER, NUMBER, FIELD, DROP = SLUG, DEFAULT, PREFIX, BRANCH, OWNER, NUMBER, FIELD, DROP
    PROJECT = None  # the project.json to install; the module's default when None
    PASS = "1"  # FAKE_GIT_PASS: "1" runs the real git behind the logging wrapper, "0" answers every call with exit 0

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="train-publish-")
        self.root = self.scratch.name
        self.home = os.path.join(self.root, "home")
        self.tmp = os.path.join(self.root, "tmp")
        self.bin = os.path.join(self.root, "bin")
        for folder in (self.tmp, self.bin):
            os.makedirs(folder)
        self.state_file = os.path.join(self.root, "state.json")
        self.log_file = os.path.join(self.root, "calls.log")
        real_git = shutil.which("git")
        wrapper = os.path.join(self.bin, "git")
        with open(wrapper, "w", encoding="utf-8") as f:
            f.write(GIT_WRAPPER % (sys.executable, real_git))
        os.chmod(wrapper, 0o755)
        self.genv = fx.environment(self.home)
        self.remote = os.path.join(self.root, "remote.git")
        self.repo = os.path.join(self.root, "repo")
        self.git("init", "-q", "--bare", "--initial-branch=main", self.remote, cwd=self.root)
        self.git("init", "-q", "--initial-branch=main", self.repo, cwd=self.root)
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        self.git("remote", "add", "origin", self.remote)
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "-b", self.BRANCH)
        for message in ("one", "two"):
            self.git("commit", "-q", "--allow-empty", "-m", message)
        self.base = self.git("rev-parse", "main")
        self.install(self.PROJECT or project())
        self.mark = 0

    def tearDown(self):
        self.scratch.cleanup()

    def git(self, *args, cwd=None, rc=0):
        done = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.genv, capture_output=True, text=True)
        self.assertEqual(done.returncode, rc, done.stderr)
        return done.stdout.strip()

    def local_head(self):
        return self.git("rev-parse", "refs/heads/" + self.BRANCH)

    def remote_head(self):
        done = subprocess.run(["git", "-C", self.remote, "rev-parse", "-q", "--verify", "refs/heads/" + self.BRANCH],
                              env=self.genv, capture_output=True, text=True)
        return done.stdout.strip()

    def rebuild(self):
        """Push the train as it is, then rewrite its tip: the old head (on the remote) and the new one (local)."""
        self.git("push", "-q", "origin", self.BRANCH)
        old = self.local_head()
        self.git("commit", "-q", "--amend", "--allow-empty", "-m", "rebuilt")
        return old

    def install(self, project_value):
        scripts = os.path.join(self.root, ".process", "scripts")
        self.scripts = scripts
        os.makedirs(scripts, exist_ok=True)
        source = os.environ.get("TRAIN_PUBLISH_SOURCE", SCRIPTS)
        for name in ("train-publish", "train-record", "train-record.py", "gh_process.py", "status_write.py",
                     "train_project.py", "train_record_block.py", "board.py", "launch_argv.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), scripts)
        shutil.copy2(os.path.join(source, "train-publish.py"), scripts)
        with open(os.path.join(self.root, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump(project_value, f)
        self.script = os.path.join(scripts, "train-publish")

    def env(self, **extra):
        values = {"TMPDIR": self.tmp, "FAKE_GH_STATE": self.state_file, "FAKE_GH_LOG": self.log_file,
                  "FAKE_GIT_LOG": self.log_file, "FAKE_GIT_PASS": self.PASS}
        values.update(extra)
        return fx.environment(self.home, values, path_first=[FAKE_GH, self.bin])

    # ---- the world: the record, the fake gh's state ----

    def world(self, drops=(), prs="default", issues=None, fail=(), **more):
        if prs == "default":
            prs = {"7": {"body": "Intro text.\n", "headRefName": self.BRANCH, "headRefOid": "1" * 40, "isDraft": True}}
        state = {"slug": self.SLUG, "board": {"owner": self.OWNER, "number": self.NUMBER, "field": self.FIELD,
                                              "options": ["Todo", "Complete", "Ready", self.DROP]},
                 "prs": prs, "closing": {}, "issues": {}, "fail": list(fail)}
        for item in drops:
            state["closing"][str(item["pr"])] = [issue_of(item["pr"])]
            state["issues"][str(issue_of(item["pr"]))] = {"comments": [], "status": "Ready", "onBoard": True}
        for number, issue in (issues or {}).items():
            state["issues"][str(number)] = {**state["issues"].get(str(number), {"comments": [], "status": "Ready",
                                                                                  "onBoard": True}), **issue}
        state.update(more)
        return state

    def prepare(self, drops=(), train=None, head=None, **world_args):
        self.drops = list(drops)
        self.record = {"train": train or self.BRANCH, "base": self.base, "head": head or self.local_head(),
                       "included": [], "dropped": self.drops, "runs": [], "matrix": None}
        self.record_path = self.file("record.json", self.record)
        self.set_state(self.world(drops, **world_args))

    def file(self, name, content):
        path = os.path.join(self.root, name)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        return path

    def set_state(self, state):
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(state, f)

    def state(self):
        with open(self.state_file, encoding="utf-8") as f:
            return json.load(f)

    def comments(self, pr):
        return self.state()["issues"][str(issue_of(pr))]["comments"]

    def status(self, pr):
        return self.state()["issues"][str(issue_of(pr))]["status"]

    def rendered(self):
        """The description train-record's `render` builds for the record (the script is to write this text)."""
        out = os.path.join(self.root, "rendered.md")
        done = subprocess.run([os.path.join(self.scripts, "train-record"), "render", self.record_path, "--out", out],
                              env=self.env(), capture_output=True, text=True, cwd=self.root)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(out, encoding="utf-8", newline="") as f:
            return f.read()

    def describe_pr(self):
        """The open PR #7 already holds the description train-record writes, so a run writes none."""
        state = self.state()
        state["prs"]["7"]["body"] = "Intro text.\n" + self.rendered()
        self.set_state(state)

    def evidence(self, pr, check, log_lines):
        log = self.file("build-%d.log" % pr, "\n".join(log_lines) + "\n")
        return "%d=%s" % (pr, self.file("evidence-%d.json" % pr, {"check": check, "log": log}))

    # ---- running ----

    def entries(self):
        if not os.path.exists(self.log_file):
            return []
        with open(self.log_file, encoding="utf-8") as f:
            found = [json.loads(line) for line in f]
        return [("gh", item["argv"]) if "argv" in item else ("git", item["git"]) for item in found]

    def command(self, *extra):
        return [self.script, self.record_path, "--repo", self.repo, "--run", RUN, *extra]

    def run_raw(self, argv, cwd=None, env=None, timeout=120):
        before = len(self.entries())
        try:
            done = subprocess.run(argv, env=env or self.env(), capture_output=True, text=True, cwd=cwd or self.root,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            self.fail("the script was still running after %d seconds" % timeout)
        return Result(done, self.entries()[before:])

    def run_script(self, *extra, **options):
        return self.run_raw(self.command(*extra), **options)

    def everything(self):
        """Every gh call of every run so far."""
        return [kind(argv) for who, argv in self.entries() if who == "gh"]

    def run_folders(self):
        folder = os.path.join(self.tmp, "process", "train-publish")
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def call(self, done, name):
        """The first gh call of that kind in the run."""
        found = [argv for argv in done.gh if kind(argv) == name]
        self.assertTrue(found, "no %s call in %r" % (name, done.kinds))
        return found[0]

    def no_writes(self, done):
        self.assertEqual([name for name in done.kinds if name in WRITES], [])


class Push(Base):
    """Criterion 1."""

    def test_plain_push_creates_the_remote_branch(self):
        self.prepare()
        done = self.run_script()
        head = self.local_head()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(done.lines[:1], [P + "pushed 000000000000.." + head[:12]])
        self.assertEqual(self.remote_head(), head)
        pushes = [argv for argv in done.git if "push" in argv]
        ref = "refs/heads/" + BRANCH
        self.assertEqual(pushes, [["-C", self.repo, "push", "origin", ref + ":" + ref]])

    def test_plain_push_names_the_head_the_remote_held(self):
        self.git("push", "-q", "origin", "HEAD~1:refs/heads/" + BRANCH)
        old = self.remote_head()
        self.prepare()
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(done.lines[:1], [P + "pushed %s..%s" % (old[:12], self.local_head()[:12])])
        self.assertEqual(self.remote_head(), self.local_head())

    def test_a_rejected_non_fast_forward_is_exit_3_and_pushes_nothing(self):
        old = self.rebuild()
        self.prepare()
        done = self.run_script()
        self.assertEqual(done.rc, 3, done.out + done.err)
        self.assertTrue(done.lines[0].startswith(P + "git push failed"), done.out)
        self.assertEqual(self.remote_head(), old)
        self.assertNotIn("--force-with-lease", " ".join(" ".join(argv) for argv in done.git))

    def test_force_with_lease_after_a_rebuild_names_the_head_fetched_before(self):
        old = self.rebuild()
        self.prepare()
        done = self.run_script("--rebuilt-from", old)
        new = self.local_head()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(done.lines[:1], [P + "pushed %s..%s" % (old[:12], new[:12])])
        self.assertEqual(self.remote_head(), new)
        ref = "refs/heads/" + BRANCH
        self.assertEqual([argv for argv in done.git if "push" in argv],
                         [["-C", self.repo, "push", "--force-with-lease=%s:%s" % (ref, old), "origin",
                           ref + ":" + ref]])

    def test_the_lease_is_refused_when_the_remote_moved(self):
        old = self.rebuild()
        self.git("commit", "-q", "--allow-empty", "-m", "someone else")
        moved = self.local_head()
        self.git("push", "-q", "-f", "origin", BRANCH)
        self.git("reset", "-q", "--hard", old)
        self.git("commit", "-q", "--amend", "--allow-empty", "-m", "rebuilt again")
        self.prepare()
        done = self.run_script("--rebuilt-from", old)
        self.assertEqual(done.rc, 3, done.out + done.err)
        self.assertTrue(done.lines[0].startswith(P + "git push failed"), done.out)
        self.assertEqual(self.remote_head(), moved)

    def test_a_name_outside_the_prefix_is_refused_before_git_runs(self):
        self.PASS = "0"
        self.prepare(train="other/2026-11-20")
        done = self.run_script()
        self.assertEqual(done.rc, 1, done.out)
        self.assertEqual(done.lines, [P + "refusing to push other/2026-11-20: it isn't under train.branchPrefix train/"])
        self.assertEqual((done.git, done.gh), ([], []))

    def test_the_records_head_must_be_the_local_head(self):
        self.prepare(head="e" * 40)
        done = self.run_script()
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertEqual(done.lines[:1], [P + "the record's head %s isn't %s's local head %s; nothing pushed" % (
            "e" * 12, BRANCH, self.local_head()[:12])])
        self.assertEqual((self.remote_head(), done.gh), ("", []))


class Description(Base):
    """Criterion 2."""

    def test_opens_a_draft_pr_when_no_open_pr_has_the_train_as_its_head(self):
        self.prepare(prs={})
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        creates = [argv for argv in done.gh if kind(argv) == "pr create"]
        self.assertEqual(len(creates), 1)
        argv = creates[0]
        self.assertEqual(argv[:2], ["pr", "create"])
        self.assertEqual((flag(argv, "-R"), flag(argv, "--base"), flag(argv, "--head"), flag(argv, "--title")),
                         (SLUG, DEFAULT, BRANCH, "[train] " + BRANCH))
        self.assertIn("--draft", argv)
        self.assertEqual(os.path.basename(flag(argv, "--body-file")), "description.md")
        self.assertEqual(self.state()["prs"]["900"]["body"], self.rendered())
        self.assertEqual(done.lines[1:2], [P + "PR #900 draft description written"])
        self.assertEqual([name for name in done.kinds if name == "pr edit"], [])

    def test_writes_the_description_of_the_open_pr_with_the_preamble_kept(self):
        self.prepare()
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(self.state()["prs"]["7"]["body"], "Intro text.\n" + self.rendered())
        self.assertEqual(done.lines[1:2], [P + "PR #7 draft description written"])
        self.assertEqual((done.kinds.count("pr edit"), done.kinds.count("pr create")), (1, 0))

    def test_a_description_already_written_is_unchanged_and_not_edited(self):
        self.prepare()
        self.set_state(self.world(prs={"7": {"body": self.rendered(), "headRefName": BRANCH, "headRefOid": "1" * 40,
                                             "isDraft": False}}))
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(done.lines[1:2], [P + "PR #7 ready description unchanged"])
        self.assertEqual(done.kinds.count("pr edit"), 0)

    def test_two_open_prs_on_the_head_are_exit_2_and_nothing_is_written(self):
        two = {number: {"body": "x\n", "headRefName": BRANCH, "headRefOid": "1" * 40, "isDraft": True}
               for number in ("7", "8")}
        self.prepare(drops=[entry(103)], prs=two)
        done = self.run_script()
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertIn(P + "2 open PRs have head %s: #7, #8; nothing written" % BRANCH, done.lines)
        self.no_writes(done)

    def test_no_comment_is_posted_when_nothing_was_dropped(self):
        self.prepare(prs={})
        done = self.run_script()
        self.assertEqual(done.lines[-3:-2], [P + "train %s published at %s; dropped 0: commented 0, already done 0" % (
            BRANCH, self.local_head()[:12])])
        self.assertEqual(done.kinds.count("issue comment"), 0)

    def test_every_call_names_the_configured_repository_whatever_the_working_folder(self):
        elsewhere = os.path.join(self.root, "elsewhere")
        self.git("init", "-q", elsewhere, cwd=self.root)
        self.prepare(drops=[entry(103)], prs={})
        done = self.run_script(cwd=elsewhere)
        self.assertEqual(done.rc, 0, done.out + done.err)
        owner, name = SLUG.split("/")
        for argv in done.gh:
            name_of = kind(argv)
            if name_of in ("pr create", "issue comment"):
                self.assertEqual(flag(argv, "-R"), SLUG)
            elif name_of in ("batch", "trread"):
                self.assertEqual((variable(argv, "owner"), variable(argv, "name")), (owner, name))
        self.assertIn("batch", done.kinds)
        batch = self.call(done, "batch")
        self.assertEqual((variable(batch, "projectOwner"), variable(batch, "projectNumber"), variable(batch, "field")),
                         (OWNER, str(NUMBER), FIELD))
        mutation = self.call(done, "mutation")
        self.assertEqual((variable(mutation, "project"), variable(mutation, "item"), variable(mutation, "field"),
                          variable(mutation, "option")),
                         ("PROJECT_%s_%d" % (OWNER, NUMBER), "ITEM_%s_%d" % (SLUG, issue_of(103)), "FIELD_" + FIELD,
                          "OPTION_" + DROP))
        self.assertEqual(self.status(103), DROP)


class Dropped(Base):
    def test_promotion_drop_confirms_issue_before_any_write_and_reuses_the_comment(self):
        row = entry(103,"matrix",files=(),against=None)
        self.prepare([row])
        evidence = dict(head=row["head"],issue=204,message="Row ui failed at the captured train head.")
        def apply():
            path = self.file("observed.json",{"103":evidence})
            return self.run_script("--empty-drops-only","--promotion-drops",path,"--json")
        self.assertEqual(apply().rc,2)
        self.assertEqual(self.comments(103),[])
        evidence["issue"]=203
        for _ in range(2):
            done = apply()
            self.assertEqual(done.rc,0,done.err+done.out)
        self.assertEqual(self.comments(103),[evidence["message"]+"\n\n"+marker(103)])
        self.assertEqual(self.status(103),DROP)

    def test_empty_drop_only_run_preserves_branch_and_pr_and_reports_each_issue_once(self):
        self.prepare([entry(103)])
        before = self.remote_head()
        prs = self.state()["prs"]
        for _ in range(2):
            done = self.run_script("--empty-drops-only","--json")
            self.assertEqual(done.rc,0,done.out+done.err)
            receipt = json.loads(done.out)
            self.assertIsNone(receipt["pushed"])
            self.assertIsNone(receipt["pr"])
        self.assertEqual(self.remote_head(),before)
        self.assertEqual(self.state()["prs"],prs)
        self.assertEqual(len(self.comments(103)),1)
        self.assertEqual(self.status(103),DROP)

    """Criterion 3."""

    def test_a_conflict_drop_gets_its_comment_and_the_drop_status(self):
        self.prepare(drops=[entry(103)])
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        text = ("Conflicts with today's train (%s) in a.txt, b.txt against PR #101. Merge current main into your "
                "branch if main has it; otherwise coordinate with #101's owner." % BRANCH)
        self.assertEqual(self.comments(103), [text + "\n\n" + marker(103)])
        self.assertEqual(self.status(103), DROP)
        self.assertIn(P + "#103 conflict issue #203: commented, Not Ready set", done.lines)

    def test_two_build_drops_each_get_their_own_check_and_excerpt(self):
        self.prepare(drops=[entry(104, "build", files=()), entry(105, "build", files=())])
        first = ["first %d" % number for number in range(1, 31)]
        second = ["second 1", "second 2", "second 3"]
        done = self.run_script("--build-evidence", self.evidence(104, "pytest", first),
                               "--build-evidence", self.evidence(105, "dotnet build", second))
        self.assertEqual(done.rc, 0, done.out + done.err)
        head = "Build failed on today's train (%s) at `%%s`:\n\n```\n%%s\n```\n\n%%s" % BRANCH
        self.assertEqual(self.comments(104), [head % ("pytest", "\n".join(first[-20:]), marker(104))])
        self.assertEqual(self.comments(105), [head % ("dotnet build", "\n".join(second), marker(105))])
        self.assertIn(P + "#104 build issue #204: commented, Not Ready set", done.lines)
        self.assertIn(P + "#105 build issue #205: commented, Not Ready set", done.lines)

    def test_the_excerpt_is_cut_to_2000_characters(self):
        self.prepare(drops=[entry(104, "build", files=())])
        lines = ["%02d " % number + "x" * 147 for number in range(20)]
        done = self.run_script("--build-evidence", self.evidence(104, "pytest", lines))
        self.assertEqual(done.rc, 0, done.out + done.err)
        excerpt = "\n".join(lines)[-2000:]
        self.assertEqual(len(excerpt), 2000)
        self.assertEqual(self.comments(104), ["Build failed on today's train (%s) at `pytest`:\n\n```\n%s\n```\n\n%s"
                                              % (BRANCH, excerpt, marker(104))])

    def test_only_this_runs_conflict_and_build_drops_are_selected(self):
        other = [entry(104, "matrix"), entry(105, run="run-1"), entry(106, "not-ready")]
        self.prepare(drops=[entry(103)] + other)
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(len(self.comments(103)), 1)
        self.assertEqual([self.comments(pr) for pr in (104, 105, 106)], [[], [], []])
        self.assertIn(P + "train %s published at %s; dropped 1: commented 1, already done 0" % (
            BRANCH, self.local_head()[:12]), done.lines)

    def test_a_rerun_with_the_marker_writes_nothing(self):
        self.prepare(drops=[entry(103)])
        first = self.run_script()
        self.assertEqual(first.rc, 0, first.out + first.err)
        second = self.run_script()
        self.assertEqual(second.rc, 0, second.out + second.err)
        self.no_writes(second)
        self.assertIn(P + "#103 conflict issue #203: already done", second.lines)
        self.assertEqual(len(self.comments(103)), 1)

    def test_a_marker_for_another_head_comments_again(self):
        self.prepare(drops=[entry(103)], issues={203: {"comments": [marker(103, "f" * 40)], "status": DROP}})
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(len(self.comments(103)), 2)
        self.assertEqual(self.comments(103)[1].splitlines()[-1], marker(103))
        self.assertIn(P + "#103 conflict issue #203: commented, Not Ready set", done.lines)

    def test_a_marker_and_the_drop_status_mean_already_done_with_no_write(self):
        self.prepare(drops=[entry(103)], issues={203: {"comments": ["hello", "x\n" + marker(103)], "status": DROP}})
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(done.kinds.count("issue comment") + done.kinds.count("mutation"), 0)
        self.assertIn(P + "#103 conflict issue #203: already done", done.lines)

    def test_a_marker_with_another_status_is_exit_2_with_no_write(self):
        self.prepare(drops=[entry(103)], issues={203: {"comments": [marker(103)], "status": "Ready"}})
        done = self.run_script()
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertIn(P + "#103 conflict issue #203: already done; marker present, Status is Ready, not changed",
                      done.lines)
        self.assertEqual(done.kinds.count("issue comment") + done.kinds.count("mutation"), 0)
        self.assertEqual(self.status(103), "Ready")

    def test_a_read_back_that_differs_is_exit_3(self):
        self.prepare(drops=[entry(103)], ignoreStatus=True)
        done = self.run_script()
        self.assertEqual(done.rc, 3, done.out + done.err)
        self.assertIn(P + "#103 conflict issue #203: Status read back Ready, not Not Ready", done.lines)

    def test_a_missing_evidence_argument_is_exit_2_and_the_others_continue(self):
        self.prepare(drops=[entry(103), entry(104, "build", files=())])
        done = self.run_script()
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertIn(P + "#104 build issue #204: no build evidence; nothing posted", done.lines)
        self.assertIn(P + "#103 conflict issue #203: commented, Not Ready set", done.lines)
        self.assertEqual((self.comments(104), self.status(104)), ([], "Ready"))

    def test_an_unreadable_log_is_exit_2_and_posts_nothing(self):
        self.prepare(drops=[entry(104, "build", files=())])
        evidence = self.file("evidence.json", {"check": "pytest", "log": os.path.join(self.root, "missing.log")})
        done = self.run_script("--build-evidence", "104=" + evidence)
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertIn(P + "#104 build issue #204: no build evidence; nothing posted", done.lines)
        self.assertEqual((self.comments(104), self.status(104)), ([], "Ready"))

    def test_a_closing_issue_in_another_repository_is_refused_before_either_write(self):
        self.prepare(drops=[entry(103), entry(104)], issues={203: {"repository": "example/other"}})
        done = self.run_script()
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertIn(P + "#103 conflict issue #203: in example/other, not %s; nothing posted" % SLUG, done.lines)
        self.assertIn(P + "#104 conflict issue #204: commented, Not Ready set", done.lines)
        self.assertEqual((self.comments(103), self.status(103), len(self.comments(104))), ([], "Ready", 1))
        self.assertEqual((done.kinds.count("issue comment"), done.kinds.count("mutation")), (1, 1))

    def test_a_repeated_dropped_entry_makes_one_comment_and_one_write(self):
        self.prepare(drops=[entry(103), entry(103)])
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual((len(self.comments(103)), self.status(103)), (1, DROP))
        self.assertEqual((done.kinds.count("issue comment"), done.kinds.count("mutation")), (1, 1))
        self.assertEqual(len([line for line in done.lines if line.startswith(P + "#103 ")]), 1)

    def test_two_dropped_prs_closing_one_issue_both_see_its_oldest_comments(self):
        comments = [marker(104)] + ["filler %d" % number for number in range(249)]
        self.prepare(drops=[entry(104), entry(103)], closing={"103": [203], "104": [203]},
                     issues={203: {"comments": comments, "status": DROP}})
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertIn(P + "#104 conflict issue #203: already done", done.lines)
        self.assertEqual(len([text for text in self.comments(103) if marker(104) in text]), 1)
        self.assertEqual(done.kinds.count("issue comment"), 1)

    def test_another_repository_s_issue_with_the_same_number_does_not_hide_the_local_one(self):
        comments = [marker(103)] + ["filler %d" % number for number in range(249)]
        self.prepare(drops=[entry(103), entry(104)], closing={"103": [203], "104": ["example/other#203"]},
                     issues={203: {"comments": comments, "status": DROP}},
                     foreignIssues={"example/other#203": {"comments": []}})
        done = self.run_script()
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertIn(P + "#103 conflict issue #203: already done", done.lines)
        self.assertIn(P + "#104 conflict issue #203: in example/other, not %s; nothing posted" % SLUG, done.lines)
        self.assertEqual((len(self.comments(103)), done.kinds.count("issue comment")), (250, 0))

    def test_a_drop_after_a_confirmed_write_sees_the_new_status_of_the_shared_issue(self):
        self.prepare(drops=[entry(103), entry(104)], closing={"103": [203], "104": [203]},
                     issues={203: {"comments": [marker(104)], "status": "Ready"}})
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertIn(P + "#103 conflict issue #203: commented, Not Ready set", done.lines)
        self.assertIn(P + "#104 conflict issue #203: already done", done.lines)
        self.assertEqual((self.status(103), done.kinds.count("mutation")), (DROP, 1))

    def test_zero_or_two_closing_issues_are_exit_2_for_that_pr_only(self):
        self.prepare(drops=[entry(103), entry(104), entry(105)], closing={"103": [], "104": [204, 205], "105": [205]})
        done = self.run_script()
        self.assertEqual(done.rc, 2, done.out + done.err)
        self.assertIn(P + "#103 conflict: 0 closing issues, need 1; nothing posted", done.lines)
        self.assertIn(P + "#104 conflict: 2 closing issues, need 1; nothing posted", done.lines)
        self.assertIn(P + "#105 conflict issue #205: commented, Not Ready set", done.lines)
        self.assertEqual((self.comments(103), len(self.comments(105))), ([], 1))

    def test_a_marker_in_the_oldest_of_250_comments_is_found(self):
        comments = [marker(103)] + ["filler %d" % number for number in range(249)]
        self.prepare(drops=[entry(103)], issues={203: {"comments": comments, "status": DROP}})
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(done.kinds.count("pages"), 2)
        self.assertEqual(done.kinds.count("issue comment") + done.kinds.count("mutation"), 0)
        self.assertIn(P + "#103 conflict issue #203: already done", done.lines)

    def test_a_marker_is_found_before_the_exit_2_for_a_missing_build_check(self):
        self.prepare(drops=[entry(104, "build", files=())], issues={204: {"comments": [marker(104)], "status": DROP}})
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertIn(P + "#104 build issue #204: already done", done.lines)


class BadEvidence(Base):
    """Criterion 3 (v4): bad --build-evidence arguments end the run with exit 1 before any git or gh call."""
    PASS = "0"

    def refused(self, *extra, line=None, pattern=None):
        self.prepare(drops=[entry(103), entry(104, "build", files=())])
        done = self.run_script(*extra)
        self.assertEqual(done.rc, 1, done.out + done.err)
        self.assertEqual(len(done.lines), 1, done.out)
        if line is not None:
            self.assertEqual(done.lines[0], P + line)
        else:
            self.assertRegex(done.lines[0], pattern)
        self.assertEqual((done.git, done.gh), ([], []))

    def test_two_evidence_arguments_for_one_pr(self):
        one = self.evidence(104, "pytest", ["x"])
        self.refused("--build-evidence", one, "--build-evidence", one, line="build evidence for #104 given twice")

    def test_evidence_for_a_pr_that_is_not_a_build_drop_of_this_run(self):
        self.refused("--build-evidence", self.evidence(103, "pytest", ["x"]),
                     line="build evidence for #103, which isn't a build drop of run %s" % RUN)

    def test_evidence_that_is_not_a_json_object_with_text_check_and_log(self):
        for content in ("not json", "[1]", json.dumps({"check": "pytest"}), json.dumps({"check": 1, "log": "x"})):
            with self.subTest(content=content):
                self.refused("--build-evidence", "104=" + self.file("bad.json", content),
                             pattern=r"^%sbuild evidence \S*bad\.json: " % re.escape(P))


class Order(Base):
    """Criterion 4."""

    def test_push_then_the_description_then_comments_and_statuses(self):
        self.prepare(drops=[entry(103)])
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        names = [("git push" if who == "git" and "push" in argv else who + " " + (kind(argv) if who == "gh" else ""))
                 for who, argv in done.entries]
        for name in ("git push", "gh pr edit", "gh issue comment", "gh mutation"):
            self.assertIn(name, names)
        order = [names.index(name) for name in ("git push", "gh pr edit", "gh issue comment", "gh mutation")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(len(set(order)), 4)

    def test_a_failing_push_makes_no_gh_call_at_all(self):
        self.rebuild()
        self.prepare(drops=[entry(103)])
        done = self.run_script()
        self.assertEqual(done.rc, 3, done.out + done.err)
        self.assertTrue(done.lines[0].startswith(P + "git push failed"), done.out)
        self.assertEqual(done.gh, [])


class Output(Base):
    """Criteria 5 and 10."""

    def test_the_lines_are_exactly_these(self):
        self.prepare(drops=[entry(103), entry(104, "build", files=())])
        done = self.run_script("--build-evidence", self.evidence(104, "pytest", ["boom"]))
        head = self.local_head()[:12]
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(done.lines[:-2], [
            P + "pushed 000000000000.." + head,
            P + "PR #7 draft description written",
            P + "#103 conflict issue #203: commented, Not Ready set",
            P + "#104 build issue #204: commented, Not Ready set",
            P + "train %s published at %s; dropped 2: commented 2, already done 0" % (BRANCH, head)])
        self.assertRegex(done.lines[-2], r"^%srun folder: \S+$" % P)
        self.assertRegex(done.lines[-1], r"^%sstate: \S+$" % P)

    def test_files_go_to_the_run_folder_under_tmpdir_and_their_paths_are_printed(self):
        self.prepare(drops=[entry(103)])
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        folder = done.path("run folder")
        self.assertIsNotNone(folder, done.out)
        self.assertEqual(os.path.dirname(folder), os.path.join(self.tmp, "process", "train-publish"))
        self.assertRegex(os.path.basename(folder), r"^[0-9]{8}T[0-9]{6}Z-[0-9]+$")
        self.assertEqual(done.path("state"), os.path.join(folder, "state.json"))
        for name in ("gh.log", "git.log", "state.json", "comment-103.md", "dropped.json"):
            self.assertTrue(os.path.isfile(os.path.join(folder, name)), name)
        with open(os.path.join(folder, "comment-103.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), self.comments(103)[0])
        self.assertNotIn("Conflicts with", done.out)

    def prepare_many(self, count):
        """Drops whose marker and drop status are already on their issues and a PR that already holds the description:
        the run makes no write (3 fake gh starts per drop, and the train-record write), and the line budget is what
        the test checks, not the writes."""
        drops = [entry(1000 + number) for number in range(count)]
        self.prepare(drops=drops, issues={issue_of(item["pr"]): {"comments": [marker(item["pr"])], "status": DROP}
                                          for item in drops})
        self.describe_pr()

    def many(self, count):
        self.prepare_many(count)
        return self.run_script()

    def test_35_dropped_prs_make_exactly_40_lines(self):
        done = self.many(35)
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(len(done.lines), 40)
        self.no_writes(done)
        self.assertEqual([line for line in done.lines if line.startswith(P + "...")], [])
        self.assertEqual(len([line for line in done.lines if line.endswith(": already done")]), 35)

    def test_36_dropped_prs_print_34_then_a_line_naming_the_2_more(self):
        done = self.many(36)
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual(len(done.lines), 40)
        self.no_writes(done)
        dropped = os.path.join(done.path("run folder"), "dropped.json")
        self.assertEqual(done.lines[2 + 34], P + "... 2 more in " + shlex.quote(dropped))
        self.assertEqual(len([line for line in done.lines if line.endswith(": already done")]), 34)
        with open(dropped, encoding="utf-8") as f:
            self.assertEqual([item["pr"] for item in json.load(f)], [1000 + number for number in range(36)])

    def test_json_lists_every_dropped_pr_as_one_object(self):
        self.prepare_many(36)
        done = self.run_script("--json")
        self.assertEqual(done.rc, 0, done.out + done.err)
        try:
            value = json.loads(done.out)
        except ValueError:
            self.fail("stdout isn't one JSON object: %r" % done.out[:200])
        self.assertEqual([item["pr"] for item in value["dropped"]], [1000 + number for number in range(36)])
        self.assertEqual(value["train"], BRANCH)
        self.assertEqual(len(done.lines), 1)
        self.no_writes(done)


class Exits(Base):
    """Criterion 11."""

    def test_bad_arguments_are_exit_1_with_a_usage_line_and_no_call(self):
        self.PASS = "0"
        self.prepare()
        cases = ([], [self.record_path], [self.record_path, "--repo", self.repo],
                 [self.record_path, "--repo", self.repo, "--run", RUN, "--nope"],
                 [self.record_path, "--repo", self.repo, "--run", RUN, "--rebuilt-from", "abc"],
                 [self.record_path, "--repo", self.repo, "--run", RUN, "--build-evidence", "104"],
                 [self.record_path, "--repo", self.repo, "--run", RUN, "--json", "--json"])
        for args in cases:
            with self.subTest(args=args):
                done = self.run_raw([self.script, *args])
                self.assertEqual(done.rc, 1, done.out + done.err)
                self.assertEqual(len(done.lines), 1)
                self.assertTrue(done.lines[0].startswith(P + "usage: "), done.out)
                self.assertEqual((done.git, done.gh), ([], []))

    def test_output_of_the_wrong_shape_is_exit_3(self):
        self.prepare(drops=[entry(103)], fail=[{"call": "batch", "mode": "garbage"}])
        done = self.run_script()
        self.assertEqual(done.rc, 3, done.out + done.err)
        self.assertTrue(any(line.startswith(P + "gh api graphql returned output that isn't UTF-8 JSON")
                            for line in done.lines), done.out)

    def test_a_reply_without_the_repository_is_exit_3(self):
        self.prepare(drops=[entry(103)], slug="example/elsewhere")
        done = self.run_script()
        self.assertEqual(done.rc, 3, done.out + done.err)
        self.assertIn(P + "gh api graphql returned no repository or project data", done.lines)

    def test_a_failed_gh_call_is_exit_3_with_its_first_line(self):
        self.prepare(drops=[entry(103)], fail=[{"call": "comment", "mode": "fail"}])
        done = self.run_script()
        self.assertEqual(done.rc, 3, done.out + done.err)
        self.assertIn(P + "gh issue comment failed (exit 1): boom", done.lines)
        self.assertEqual(self.status(103), "Ready")


class RateLimits(Base):
    """Criterion 9: every gh call, those inside the reused train-record write and status write included, ends a rate
    limit in exit 75, whatever form the signal takes."""

    def limited(self, call, mode, nth=1):
        self.prepare(drops=[entry(103)], fail=[{"call": call, "mode": mode, "nth": nth}])
        done = self.run_script()
        self.assertEqual(done.rc, 75, "%s %s: %s %s" % (call, mode, done.out, done.err))
        self.assertTrue(any(line.startswith(P + "rate limited") for line in done.lines), done.out)
        self.assertTrue(os.path.isfile(done.path("state")), done.out)

    def fresh(self):
        self.tearDown()
        self.setUp()

    def test_inside_the_train_record_write(self):
        for call, nth, modes in (("trread", 1, ("rate", "typed", "graphql", "match")),
                                 ("trread", 2, ("rate", "typed", "graphql", "match")),
                                 ("edit", 1, ("rate", "typed", "match"))):
            for mode in modes:
                with self.subTest(call=call, nth=nth, mode=mode):
                    self.fresh()
                    self.limited(call, mode, nth)

    def test_inside_the_status_write(self):
        for call in ("mutation", "readback"):
            for mode in ("rate", "typed", "graphql", "match"):
                with self.subTest(call=call, mode=mode):
                    self.fresh()
                    self.limited(call, mode)

    def test_in_the_batched_read_and_the_comment(self):
        for call, mode in (("batch", "rate"), ("batch", "typed"), ("comment", "rate"), ("comment", "match")):
            with self.subTest(call=call, mode=mode):
                self.fresh()
                self.limited(call, mode)


class Resume(Base):
    """Criterion 9 (v3): a rerun with the same arguments resumes from git and GitHub and repeats no write."""

    def stopped(self, fault, rebuilt=False, drops=1, prs="default", described=False):
        """Run until `fault` ends it with exit 75, rerun; return both Results. `described`: the PR already holds the
        description, so the runs make no train-record write (a test about the drop need not pay for it)."""
        old = self.rebuild() if rebuilt else None
        self.prepare(drops=[entry(103 + number) for number in range(drops)], prs=prs, fail=[fault])
        if described:
            self.describe_pr()
        extra = ("--rebuilt-from", old) if rebuilt else ()
        first = self.run_script(*extra)
        self.assertEqual(first.rc, 75, first.out + first.err)
        second = self.run_script(*extra)
        return first, second

    def total(self, name):
        return self.everything().count(name)

    def test_after_the_forced_push_the_rerun_does_not_push_again(self):
        first, second = self.stopped({"call": "batch", "mode": "rate"}, rebuilt=True)
        head = self.local_head()
        self.assertEqual(second.rc, 0, second.out + second.err)
        self.assertEqual(self.remote_head(), head)
        self.assertEqual(second.lines[:1], [P + "pushed %s..%s" % (head[:12], head[:12])])
        self.assertEqual(len([argv for who, argv in first.entries + second.entries if who == "git" and "push" in argv]), 1)
        self.assertEqual(len(self.comments(103)), 1)

    def test_on_pr_create_after_the_pr_was_made_the_rerun_does_not_create_again(self):
        first, second = self.stopped({"call": "create", "mode": "rate", "after": True}, prs={})
        self.assertEqual(second.rc, 0, second.out + second.err)
        self.assertEqual(self.total("pr create"), 1)
        self.assertEqual(second.lines[1:2], [P + "PR #900 draft description unchanged"])

    def test_on_the_train_record_edit_after_it_landed(self):
        first, second = self.stopped({"call": "edit", "mode": "rate", "after": True})
        self.assertEqual(second.rc, 0, second.out + second.err)
        self.assertEqual(self.total("pr edit"), 1)
        self.assertEqual(second.lines[1:2], [P + "PR #7 draft description unchanged"])

    def test_on_the_train_record_read_back(self):
        first, second = self.stopped({"call": "trread", "nth": 2, "mode": "rate"})
        self.assertEqual(second.rc, 0, second.out + second.err)
        self.assertEqual(self.total("pr edit"), 1)
        self.assertEqual(second.lines[1:2], [P + "PR #7 draft description unchanged"])

    def test_on_a_comment_that_did_not_land_the_rerun_comments_once(self):
        first, second = self.stopped({"call": "comment", "mode": "rate"})
        self.assertEqual(second.rc, 0, second.out + second.err)
        self.assertEqual((len(self.comments(103)), self.status(103)), (1, DROP))
        self.assertEqual(self.total("issue comment"), 2)

    def test_on_a_comment_that_landed_the_rerun_reports_the_status_not_set(self):
        first, second = self.stopped({"call": "comment", "mode": "rate", "after": True})
        self.assertEqual(second.rc, 2, second.out + second.err)
        self.assertIn(P + "#103 conflict issue #203: already done; marker present, Status is Ready, not changed",
                      second.lines)
        self.assertEqual((len(self.comments(103)), self.total("issue comment"), self.total("mutation")), (1, 1, 0))

    def test_on_a_status_mutation_that_did_not_land(self):
        first, second = self.stopped({"call": "mutation", "mode": "rate"})
        self.assertEqual(second.rc, 2, second.out + second.err)
        self.assertIn(P + "#103 conflict issue #203: already done; marker present, Status is Ready, not changed",
                      second.lines)
        self.assertEqual((len(self.comments(103)), self.total("mutation")), (1, 1))

    def test_on_a_status_mutation_that_landed(self):
        first, second = self.stopped({"call": "mutation", "mode": "rate", "after": True})
        self.assertEqual(second.rc, 0, second.out + second.err)
        self.assertIn(P + "#103 conflict issue #203: already done", second.lines)
        self.assertEqual((len(self.comments(103)), self.total("mutation"), self.status(103)), (1, 1, DROP))

    def test_on_the_status_read_back(self):
        first, second = self.stopped({"call": "readback", "mode": "rate"}, described=True)
        self.assertEqual(self.total("pr edit"), 0)
        self.assertEqual(second.rc, 0, second.out + second.err)
        self.assertIn(P + "#103 conflict issue #203: already done", second.lines)
        self.assertEqual((len(self.comments(103)), self.total("mutation")), (1, 1))

    def test_state_json_names_the_steps_done_and_nothing_reads_it_back(self):
        first, second = self.stopped({"call": "mutation", "mode": "rate"})
        with open(first.path("state"), encoding="utf-8") as f:
            state = json.load(f)
        self.assertEqual((state["train"], state["steps"]), (BRANCH, ["pushed", "described", "commented #103"]))
        self.assertEqual(second.rc, 2, second.out)


class GhCalls(Base):
    """Criterion 9: the most gh calls one run makes."""

    def test_a_run_with_two_drops_and_250_comments_makes_12_calls(self):
        comments = ["filler %d" % number for number in range(250)]
        self.prepare(drops=[entry(103), entry(104)], issues={203: {"comments": comments}})
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        counts = {name: done.kinds.count(name) for name in set(done.kinds)}
        self.assertEqual(counts, {"batch": 1, "pages": 2, "trread": 2, "pr edit": 1, "issue comment": 2,
                                  "mutation": 2, "readback": 2})
        self.assertEqual(len(done.gh), 12)


class Interrupts(Base):
    """Criterion 11: SIGINT removes the run folder and ends the run with exit 130 and no traceback."""

    def interrupted(self, call, delay=None):
        """Run until the fake gh sleeps in `call` (after `delay` seconds of slow start), interrupt it there."""
        fault = {"call": call, "mode": "sleep", "ready": os.path.join(self.root, "ready")}
        if delay:
            fault["delay"] = delay
        self.prepare(drops=[entry(103)], fail=[fault])
        process = subprocess.Popen(self.command(), env=self.env(), cwd=self.root, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        ready = os.path.join(self.root, "ready")
        deadline = time.time() + 600  # a start under load may be slow; the signal never goes before the fake says ready
        while not os.path.exists(ready):
            if process.poll() is not None:
                out, err = process.communicate()
                self.fail("the script exited %s before the fake gh reached the %s call: %s" % (
                    process.returncode, call, out + err))
            if time.time() > deadline:
                process.kill()
                process.communicate()
                self.fail("the fake gh never reached the %s call in 600 seconds" % call)
            time.sleep(0.05)
        process.send_signal(signal.SIGINT)
        try:
            out, err = process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            self.fail("the script didn't end after SIGINT")
        self.assertEqual(process.returncode, 130, out + err)
        self.assertNotIn("Traceback", err)
        self.assertIn("interrupted", err)
        self.assertEqual(self.run_folders(), [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "process", "train-record")))

    def test_in_the_train_record_edit_then_a_rerun_completes_without_a_duplicate_write(self):
        self.interrupted("edit")
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual((self.everything().count("pr edit"), len(self.comments(103))), (2, 1))
        self.assertEqual(self.state()["prs"]["7"]["body"], "Intro text.\n" + self.rendered())

    def test_in_a_comment_then_a_rerun_completes_without_a_duplicate_write(self):
        self.interrupted("comment")
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual((len(self.comments(103)), self.status(103)), (1, DROP))
        self.assertEqual(self.everything().count("pr edit"), 1)

    def test_a_start_slower_than_30_seconds_is_waited_for_not_interrupted_early(self):
        self.interrupted("comment", delay=35)
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        self.assertEqual((len(self.comments(103)), self.status(103)), (1, DROP))


class Configuration(Base):
    """Criteria 7 and 8."""
    PASS = "0"

    def installed(self, value):
        self.install(value)
        self.prepare()

    def test_a_project_without_train_messages_is_off_and_calls_nothing(self):
        self.installed({"repository": {"slug": SLUG, "defaultBranch": DEFAULT}})
        done = self.run_script()
        self.assertEqual((done.rc, done.lines), (0, [P + "project.json has no train.messages; train-publish is off."]))
        self.assertEqual((done.git, done.gh), ([], []))

    def test_a_train_without_a_drop_status_is_off_naming_the_key(self):
        value = project()
        del value["train"]["dropStatus"]
        self.installed(value)
        done = self.run_script()
        self.assertEqual((done.rc, done.lines), (0, [P + "project.json has no train.dropStatus; train-publish is off."]))
        self.assertEqual((done.git, done.gh), ([], []))

    def test_an_unknown_placeholder_is_bad_config(self):
        self.installed(project(conflict="Conflicts in {files} with {nope}"))
        done = self.run_script()
        self.assertEqual(done.rc, 1, done.out + done.err)
        self.assertEqual(done.lines, [P + "train.messages.conflict uses {nope}, which isn't one of {train}, {files}, "
                                          "{against_pr}, {check} or {excerpt}"])
        self.assertEqual((done.git, done.gh), ([], []))

    def test_a_template_whose_format_syntax_or_nested_field_is_bad_is_bad_config(self):
        for template in ("Conflicts {train:{nope}}", "Conflicts {files!z}", "Conflicts {train:{files}"):
            with self.subTest(template=template):
                self.installed(project(conflict=template))
                done = self.run_script()
                self.assertEqual(done.rc, 1, done.out + done.err)
                self.assertEqual(len(done.lines), 1, done.out)
                self.assertTrue(done.lines[0].startswith(P + "train.messages.conflict isn't a valid template: "), done.out)
                self.assertEqual((done.git, done.gh), ([], []))

    def test_a_drop_status_the_tracker_lacks_is_bad_config(self):
        value = project()
        value["train"]["dropStatus"] = "Nowhere"
        self.installed(value)
        done = self.run_script()
        self.assertEqual(done.rc, 1, done.out + done.err)
        self.assertEqual(done.lines, [P + "train.dropStatus Nowhere isn't one of tracker.statuses"])
        self.assertEqual((done.git, done.gh), ([], []))


class Elsewhere(Base):
    """Criterion 7: a second project.json with every value different drives the whole run."""
    SLUG, DEFAULT, PREFIX, BRANCH = "example/other", "trunk", "rel/", "rel/2026-11-21"
    OWNER, NUMBER, FIELD, DROP = "other-org", 9, "Stage", "Rejected"
    PROJECT = project("example/other", "trunk", "rel/", "other-org", 9, "Stage", "Rejected",
                      conflict="Rel conflict {train} {files} #{against_pr}", build="Rel build {train} {check}\n{excerpt}")

    def test_every_value_follows_the_project(self):
        self.prepare(drops=[entry(103)], prs={})
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out + done.err)
        ref = "refs/heads/rel/2026-11-21"
        self.assertEqual([argv for argv in done.git if "push" in argv],
                         [["-C", self.repo, "push", "origin", ref + ":" + ref]])
        create = self.call(done, "pr create")
        self.assertEqual((flag(create, "-R"), flag(create, "--base"), flag(create, "--title")),
                         ("example/other", "trunk", "[train] rel/2026-11-21"))
        batch = self.call(done, "batch")
        self.assertEqual((variable(batch, "owner"), variable(batch, "name"), variable(batch, "projectOwner"),
                          variable(batch, "projectNumber"), variable(batch, "field"), variable(batch, "train")),
                         ("example", "other", "other-org", "9", "Stage", "rel/2026-11-21"))
        mutation = self.call(done, "mutation")
        self.assertEqual((variable(mutation, "field"), variable(mutation, "option"), variable(mutation, "project")),
                         ("FIELD_Stage", "OPTION_Rejected", "PROJECT_other-org_9"))
        self.assertEqual(self.comments(103), ["Rel conflict rel/2026-11-21 a.txt, b.txt #101\n\n" +
                                              marker(103, train="rel/2026-11-21")])
        self.assertEqual(self.status(103), "Rejected")
        self.assertIn(P + "#103 conflict issue #203: commented, Rejected set", done.lines)

    def test_a_refspec_naming_the_default_branch_is_refused_before_git_runs(self):
        self.PASS = "0"
        self.prepare(train="trunk")
        done = self.run_script()
        self.assertEqual(done.rc, 1, done.out)
        self.assertEqual(done.lines, [P + "refusing to push trunk: it is the default branch trunk"])
        self.assertEqual((done.git, done.gh), ([], []))


class Definition(Base):
    """Criteria 6, 7, 9 and 14: the script's one definition, no project value in it, the project files."""

    def source(self):
        with open(os.path.join(SCRIPTS, "train-publish.py"), encoding="utf-8") as f:
            return f.read()

    def test_the_wrapper_is_the_one_exec_line_of_a_bash_script(self):
        path = os.path.join(SCRIPTS, "train-publish")
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], "#!/usr/bin/env bash")
        self.assertTrue(lines[1].startswith("#"))
        self.assertEqual(lines[-1], 'exec python3 -I -B "$(dirname "$0")/train-publish.py" "$@"')
        self.assertTrue(os.stat(path).st_mode & stat.S_IXUSR)

    def test_the_docstring_names_every_output_line_check_and_exit_code(self):
        doc = ast.get_docstring(ast.parse(self.source())) or ""
        for text in ("pushed <old 12>..<new 12>", "PR #<n> <draft|ready> description <written|unchanged>",
                     "#<pr> <reason> issue #<i>: commented, <status> set", "#<pr> <reason> issue #<i>: already done",
                     "train <name> published at <12>; dropped <k>: commented <a>, already done <b>",
                     "run folder: <path>", "state: <path>", "... <n> more in <path>", "no build evidence; nothing posted",
                     "marker present, Status is <name>, not changed", "<k> closing issues, need 1; nothing posted",
                     "refusing to push", "open PRs have head", "project.json has no train.<key>; train-publish is off.",
                     "1 + P + 3 + 3*D", "--force-with-lease", "--rebuilt-from", "--build-evidence", "--json",
                     "<!-- train-drop train=<name> pr=<n> head=<sha> -->", "uses no pool"):
            self.assertIn(text, doc)
        for code in ("0", "1", "2", "3", "75", "130"):
            self.assertRegex(doc, r"(?m)^\s+%s\s" % code)

    def test_no_project_value_and_no_direct_gh_call_in_the_script(self):
        tree = ast.parse(self.source())
        doc = ast.get_docstring(tree, clean=False)
        constants = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)
                     and node.value != doc]
        self.assertTrue(constants)
        for banned in ("main", "master", "Not Ready", "Ready", "Status", "train/", "gh", "item-list", "field-list"):
            self.assertNotIn(banned, constants)
        self.assertEqual([c for c in constants if re.search("(?i)" + "|".join(project_terms()), c)], [])
        self.assertEqual([c for c in constants if re.fullmatch(r"[0-9a-f]{40}", c)], [])

    def test_the_schema_and_project_json_hold_the_new_keys(self):
        with open(os.path.join(PROCESS, "project.schema.json"), encoding="utf-8") as f:
            train = json.load(f)["properties"]["train"]
        self.assertNotIn("required", train)
        for key in ("messages", "dropStatus"):
            self.assertIn(key, train["properties"])
            self.assertTrue(train["properties"][key]["description"])
        messages = train["properties"]["messages"]
        self.assertEqual((messages["type"], sorted(messages["properties"])), ("object", ["build", "conflict"]))
        self.assertFalse(messages["additionalProperties"])
        for key in ("build", "conflict"):
            self.assertTrue(messages["properties"][key]["description"])
        with open(os.path.join(PROCESS, "project.json"), encoding="utf-8") as f:
            value = json.load(f)
        self.assertEqual(value["train"]["dropStatus"], "Not Ready")
        self.assertIn("Not Ready", [status["name"] for status in value["tracker"]["statuses"]])
        self.assertEqual(value["train"]["messages"]["conflict"], CONFLICT)
        self.assertEqual(value["train"]["messages"]["build"], BUILD)


if __name__ == "__main__":
    unittest.main(verbosity=1)
