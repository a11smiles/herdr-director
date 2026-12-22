"""A real git checkout of an anonymous project for end-to-end tests that run the kit against the GitHub stub."""
import json
import os
import subprocess
from pathlib import Path

TRAIN = dict(branchPrefix="train/", timeZone="America/New_York", promotions=["01:30", "05:30", "09:30"], readyStatus="Ready",
             dropStatus="Not Ready", generatedFiles=[], allowDeliveryExemptions=False)


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, env=env).stdout.strip()


def make_project(directory, slug="o/r", train=TRAIN, tracker=True):
    root = Path(directory) / "checkout"
    (root / ".process").mkdir(parents=True)
    config = {"repository": {"slug": slug, "defaultBranch": "main"}}
    if tracker:
        config["tracker"] = {"kind": "github-project", "owner": "org", "number": 1, "statusField": "Status",
                             "statuses": [{"name": "Ready", "setBy": ["codex"]}] + [{"name": n} for n in ("Todo", "Done", "Merged", "Not Ready")]}
        config["codex"] = {"reviewer": "codex"}
    if train is not None:
        config["train"] = dict(train)
    (root / ".process/project.json").write_text(json.dumps(config, indent=1))
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    return root


import copy
import io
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


def train_body(name, members=((7, "a"),)):
    """A train description with a valid train-record block (schema: scripts/train-record.schema.json)."""
    record = dict(train=name, base="b" * 40, head="c" * 40, dropped=[], runs=[], matrix=None,
                  included=[dict(pr=pr, head=h * 40 if len(h) == 1 else h, issue=70 + pr, added_at="2026-12-21T20:00:00Z",
                                 added_by_run="r1", exemption=None, resolutions=[]) for pr, h in members])
    meta = dict(schemaVersion=1, train=name, prs=[dict(pr=pr, head=h * 40) for pr, h in members])
    return ("Preamble kept.\n\n<!-- train-record v1\n" + json.dumps(record, indent=2) + "\n-->\n\n<!-- train-metadata:\n"
            + json.dumps(meta, indent=2) + "\n-->\n")
