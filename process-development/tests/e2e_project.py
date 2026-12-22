"""A real git checkout of an anonymous project for end-to-end tests that run the kit against the GitHub stub."""
import json
import os
import subprocess
from pathlib import Path

TRAIN = dict(branchPrefix="train/", timeZone="America/New_York", promotions=["01:30", "05:30", "09:30"], readyStatus="Ready",
             dropStatus="Not Ready", generatedFiles=[], allowDeliveryExemptions=False, mergedStatus="Merged",
             mergeMethod="merge")


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, env=env).stdout.strip()


def make_project(directory, slug="o/r", train=TRAIN, tracker=True, origin=False, feature_blockers=None):
    root = Path(directory) / "checkout"
    (root / ".process").mkdir(parents=True)
    config = {"repository": {"slug": slug, "defaultBranch": "main"}}
    if tracker:
        # a managed board: the kit's own defaults supply the owners, statuses and the rest of the tracker settings
        config["tracker"] = {"owner": "org", "number": 1, "ownerType": "User", "statuses": {"names": {}}}
        if feature_blockers:
            config["tracker"]["featureBlockers"] = feature_blockers
    if train is not None:
        config["train"] = dict(train)
    (root / ".process/project.json").write_text(json.dumps(config, indent=1))
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    if origin:
        bare = Path(directory) / "origin.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(root), str(bare)], check=True)
        git(root, "remote", "add", "origin", str(bare))
        git(root, "fetch", "-q", "origin")
    return root


import copy
import io
import os
import runpy
import shutil
from contextlib import redirect_stdout
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone

from tests import github_stub

FILE = dict(filename="a.txt", status="added", additions=1, deletions=0, changes=1, patch="@@ -0,0 +1 @@\n+a", sha="0" * 40,
            blob_url="u", raw_url="u", contents_url="u")


class MemoryJournal:
    """The journal store of the broker, in memory (the kit's own append contract)."""

    def __init__(self, slug):
        from kit.runtime.dispatch import new_state
        self.state, self.tip = new_state(slug), 0
        self.state["epoch"] = 1
        self.state.setdefault("tasks", {})
        self.state["owner"] = dict(machine="m", terminal="t1")

    def read(self):
        return self.tip, copy.deepcopy(self.state)

    def append(self, base, state):
        from kit.runtime.journal import Conflict
        if base != self.tip:
            raise Conflict()
        self.state, self.tip = copy.deepcopy(state), self.tip + 1
        return self.tip


class E2E(unittest.TestCase):
    """A stub GitHub first on PATH, a real checkout, a journal: the kit runs against them through its own entry points."""
    train = TRAIN
    feature_blockers = None

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="e2e-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.gh = github_stub.GitHub(self.tmp)
        self.addCleanup(self.gh.patch_environment())
        self.root = make_project(self.tmp, train=self.train)
        self.store = MemoryJournal("o/r")
        self.cfg = dict(project="o/r", machine="m", worktree=str(self.root), trainEnabled=True)
        self.window = lambda *_: dict(terminal="t1", sinceMs=0)

    def quiet(self):
        return redirect_stderr(io.StringIO())

    def train_branch(self, name, **kw):
        """An open draft train pull request on a branch `name`; returns its number."""
        self.gh.branch(name)
        self.gh.commit(name, "member", files=[FILE])
        return self.gh.pull(name, title="[train] " + name.split("/", 1)[1] + ": 1 PRs", **dict(dict(draft=True, body=train_body(name)), **kw))

    def writes(self):
        return self.gh.writes()

    def real_origin(self):
        """Back the stub's branches with the checkout's bare `origin` (real git, real shas)."""
        self.origin = self.tmp / "origin.git"
        self.gh.attach_git(self.origin)

    def member_branch(self, name, filename):
        """A branch `name` of one commit off main, pushed to origin and shown to the stub; returns its head."""
        git(self.root, "checkout", "-q", "-B", name, "origin/main")
        (self.root / filename).write_text(name + "\n")
        git(self.root, "add", filename)
        git(self.root, "commit", "-qm", "member " + name)
        git(self.root, "push", "-q", "origin", name)
        git(self.root, "checkout", "-q", "main")
        self.gh.sync()
        return git(self.root, "rev-parse", name)

    def train_of(self, name, members):
        """A train branch off main that merges the member branches, pushed; returns (base sha, head sha)."""
        base = git(self.root, "rev-parse", "origin/main")
        git(self.root, "checkout", "-q", "-B", name, "origin/main")
        for member in members:
            git(self.root, "merge", "-q", "--no-ff", "-m", "merge " + member, "origin/" + member)
        git(self.root, "push", "-q", "origin", name)
        head = git(self.root, "rev-parse", name)
        git(self.root, "checkout", "-q", "main")
        self.gh.sync()
        return base, head


def real_train_body(name, base, head, members, matrix="PASS"):
    """A train description whose record names the real shas; members is [(pr, head, issue)]."""
    record = dict(train=name, base=base, head=head, dropped=[], runs=[],
                  matrix=[dict(id="build", start="2026-12-21T20:00:00Z", end="2026-12-21T20:01:00Z", seconds=60, result=matrix, note=None)],
                  included=[dict(pr=pr, head=h, issue=issue, added_at="2026-12-21T20:00:00Z", added_by_run="r1", exemption=None,
                                 resolutions=[]) for pr, h, issue in members])
    return "Preamble kept.\n\n<!-- train-record v1\n" + json.dumps(record, indent=2) + "\n-->\n"


def train_body(name, members=((7, "a"),)):
    """A train description with a valid train-record block (schema: scripts/train-record.schema.json)."""
    record = dict(train=name, base="b" * 40, head="c" * 40, dropped=[], runs=[], matrix=None,
                  included=[dict(pr=pr, head=h * 40 if len(h) == 1 else h, issue=70 + pr, added_at="2026-12-21T20:00:00Z",
                                 added_by_run="r1", exemption=None, resolutions=[]) for pr, h in members])
    meta = dict(schemaVersion=1, train=name, prs=[dict(pr=pr, head=h * 40) for pr, h in members])
    return ("Preamble kept.\n\n<!-- train-record v1\n" + json.dumps(record, indent=2) + "\n-->\n\n<!-- train-metadata:\n"
            + json.dumps(meta, indent=2) + "\n-->\n")


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if not (SCRIPTS / "train-promote.py").exists():
    SCRIPTS = Path(__import__("kit.runtime.settings", fromlist=["x"]).__file__).resolve().parents[1] / "scripts"
AUTOMATION = "github-project-automation"
TRAIN_BRANCH = "train/2026-12-22-0130"


class TrainBoard(E2E):
    """Feature 1 > Requirement 2 > Tasks 3, 4, 5 on a real git origin, each Task closed by a member pull request in one train."""

    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, os.getcwd())
        self.addCleanup(lambda: os.environ.pop("PROCESS_PROJECT_ROOT", None))
        os.environ["PROCESS_PROJECT_ROOT"] = str(self.root)
        # the clone's origin is the bare repository the stub is backed by
        shutil.rmtree(self.root)
        self.root = make_project(self.tmp, train=self.train, origin=True, feature_blockers=self.feature_blockers)
        os.environ["PROCESS_PROJECT_ROOT"] = str(self.root)
        self.real_origin()
        os.chdir(self.root)
        self.gh.mutate(lambda m: m["project"].update(options={"Todo": "o0", "Ready": "o1", "Merged": "o2", "Done": "o3", "In Progress": "o4"}))

    def board(self):
        """Feature 1 > Requirement 2 > Tasks 3, 4, 5 (Ready) each closed by its own member pull request."""
        self.gh.issue(1, kind="Feature", status="In Progress", creator=AUTOMATION)
        self.gh.issue(2, kind="Requirement", parent=1, status="Ready", creator=AUTOMATION)
        members = []
        for number in (3, 4, 5):
            self.gh.issue(number, kind="Task", parent=2, status="Ready", creator=AUTOMATION)
            head = self.member_branch("issue-%d" % number, "f%d.txt" % number)
            pr = self.gh.pull("issue-%d" % number, title="member %d" % number, closes=[number])
            members.append((pr, head, number))
        self.gh.issue(6, kind="Task", parent=2, status="Todo", blocked_by=[3], creator=AUTOMATION)
        base, head = self.train_of(TRAIN_BRANCH, ["issue-%d" % n for n in (3, 4, 5)])
        train = self.gh.pull(TRAIN_BRANCH, title="[train] 2026-12-22-0130: 3 PRs", draft=True,
                             body=real_train_body(TRAIN_BRANCH, base, head, members))
        return train, members

    def promote(self, train, *args):
        tool = runpy.run_path(str(SCRIPTS / "train-promote.py"))
        tool["main"].__globals__["member_metadata"] = lambda number, head: (0, "")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = tool["main"]([str(train), *args])
        return code, out.getvalue()

    def status(self, issue):
        item = self.gh.model()["project"]["items"][str(issue)]
        return item["status"], item["status_by"]

