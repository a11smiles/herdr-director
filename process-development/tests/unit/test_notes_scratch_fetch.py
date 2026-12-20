"""The attribution-notes scratch repository borrows from the checkout, fetches no file contents, remembers a complete
head across processes, and gives a member whose notes are not read in time a place outside the build."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

from kit.runtime import metadata_assessment, scratch_repo
from test_train_compliance import git


class Fixture(unittest.TestCase):
    def setUp(self):
        metadata_assessment.RECORDED.clear()
        metadata_assessment.NOTICES.clear()
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        git(self.dir, "init", "-q", "--bare", "-b", "main", "origin.git")
        git(self.dir/"origin.git", "config", "uploadpack.allowFilter", "true")
        git(self.dir, "clone", "-q", "origin.git", "clone")
        self.clone = self.dir/"clone"
        (self.clone/"large").write_bytes(os.urandom(2_000_000))
        self.commits = []
        for name in ("base", "first", "second"):
            (self.clone/name).write_text("a\nb\n")
            git(self.clone, "add", "-A")
            git(self.clone, "commit", "-qm", name)
            self.commits.append(git(self.clone, "rev-parse", "HEAD"))
        base, first, second = self.commits
        git(self.clone, "push", "-q", "origin", base+":refs/heads/main", second+":refs/pull/12/head")
        self.cfg = dict(targets=dict(development=dict(harness="claude", role="developer", model="model-5")),
                        cache=str(self.dir/"cache"))
        turn = lambda key, head, at: dict(id=key*64, issue=123, stage="development", status="settled", disposition="approved",
                                          head=head, settledAt=at, acknowledgedAt=1797685040)
        self.state = dict(tasks={"123": dict(started=dict(head=base))}, actions={"a": turn("a", first, 1), "b": turn("b", second, 2)})
        self.binding = dict(root=str(self.clone), branch="main", slug="o/n")
        self.seen, self.sizes = [], []

    def spy(self, *args, **kw):
        """subprocess.run that records each scratch-repository git command and the pack the scratch holds after it."""
        command = list(args[0])
        if "-C" in command and "process-notes-" in command[command.index("-C")+1]:
            self.seen.append(command[command.index("-C")+2:])
            scratch = command[command.index("-C")+1]
            if command[command.index("-C")+2] in ("notes", "rev-list"):
                counted = subprocess.run(["git", "-C", scratch, "count-objects", "-v"], capture_output=True, text=True).stdout
                self.sizes.append({k: int(v) for k, v in (line.split(": ") for line in counted.splitlines()) if v.isdigit()})
                self.alternates = (Path(scratch)/"objects/info/alternates").read_text().strip()
        return subprocess.run(*args, **kw)

    def notes(self, repo=None):
        repo = repo or self.dir/"origin.git"
        return {line.split()[1]: git(repo, "notes", "--ref=agent", "show", line.split()[1])
                for line in git(repo, "notes", "--ref=agent", "list").splitlines()} if git(repo, "for-each-ref", "refs/notes/agent") else {}


class Scratch(Fixture):
    def test_a_worktree_checkout_is_resolved_to_the_shared_object_directory(self):
        git(self.clone, "worktree", "add", "-q", str(self.dir/"wt"), "-b", "side")
        self.assertEqual(scratch_repo.checkout_objects(self.dir/"wt"), str((self.clone/".git/objects").resolve()))

    def test_the_scratch_repository_borrows_fetches_no_blobs_and_is_remembered(self):
        base, first, second = self.commits
        refuse = lambda *a, **kw: self.fail("git ran: %s" % (a[0],))
        again = lambda: (git(self.dir/"origin.git", "update-ref", "-d", "refs/notes/agent"), shutil.rmtree(self.cfg["cache"], True),
                         metadata_assessment.RECORDED.clear(), self.seen.clear())
        # 1. the checkout has every object: it is borrowed from, the fetch asks for no file contents, nothing is stored
        self.assertEqual(metadata_assessment.backfill_notes(self.cfg, self.state, self.binding, 12, second, 123, run=self.spy), 2)
        self.assertEqual(Path(self.alternates), (self.clone/".git/objects").resolve())
        self.assertTrue(any("--filter=blob:none" in command for command in self.seen))
        self.assertLess(max(row["size-pack"]+row["size"] for row in self.sizes), 64)      # KiB, against a 2 MB blob
        self.assertLess(max(row["in-pack"]+row["count"] for row in self.sizes), 20)
        with_filter = self.notes()
        self.assertEqual(sorted(with_filter), sorted([first, second]))
        # 2. the next process finds the head complete in the cache and runs no git at all
        metadata_assessment.RECORDED.clear()
        self.assertEqual(metadata_assessment.backfill_notes(self.cfg, self.state, self.binding, 12, second, 123, run=refuse), 0)
        self.assertEqual(len(list(Path(self.cfg["cache"]).glob("notes-complete/*.json"))), 1)
        self.assertEqual(list(Path(self.cfg["cache"]).glob("notes-complete/.*")), [])
        # a moved head, other turns, and a head not yet complete are read again
        for state, head in ((self.state, first), (dict(self.state, actions={"a": next(iter(self.state["actions"].values()))}), second)):
            with self.assertRaises(AssertionError):
                metadata_assessment.backfill_notes(self.cfg, state, self.binding, 12, head, 123, run=refuse)
        # 3. a server that ignores the filter, and one that refuses it: the same notes
        for allow, deny in (("false", False), ("true", True)):
            again()
            git(self.dir/"origin.git", "config", "uploadpack.allowFilter", allow)
            def run(command, deny=deny, **kw):
                if deny and "--filter=blob:none" in command:
                    return subprocess.CompletedProcess(command, 128, "", "fatal: filter refused")
                return self.spy(command, **kw)
            self.assertEqual(metadata_assessment.backfill_notes(self.cfg, self.state, self.binding, 12, second, 123, run=run), 2)
            self.assertEqual(self.notes(), with_filter)
        fetches = [command for command in self.seen if command[0] == "fetch"]
        self.assertEqual(len(fetches), 1)                  # the refused filtered fetch never ran; the unfiltered one did
        self.assertNotIn("--filter=blob:none", fetches[0])
        # 4. a checkout without the commits: the 2 MB file of the default branch is still not downloaded
        again()
        empty = self.dir/"empty"
        git(self.dir, "init", "-q", "empty")
        git(empty, "remote", "add", "origin", str(self.dir/"origin.git"))
        git(self.dir/"origin.git", "config", "uploadpack.allowFilter", "true")
        self.assertEqual(metadata_assessment.backfill_notes(self.cfg, self.state, dict(self.binding, root=str(empty)), 12, second, 123,
                                                            run=self.spy), 2)
        self.assertLess(self.sizes[-1]["size-pack"]+self.sizes[-1]["size"], 500)
        self.assertEqual(self.notes(), with_filter)
        # 5. a worker's note is never replaced
        again()
        value = json.dumps(dict(schemaVersion=1, recordedBy="worker"), sort_keys=True)
        git(self.clone, "notes", "--ref=agent", "add", "-m", value, second)
        git(self.clone, "push", "-q", "origin", "refs/notes/agent")
        self.assertEqual(metadata_assessment.backfill_notes(self.cfg, self.state, self.binding, 12, second, 123, run=self.spy), 1)
        self.assertEqual(self.notes()[second], value)
        # 6. out of time: nothing runs past the deadline, and a command that times out is pending, not a failure
        again()
        with self.assertRaises(metadata_assessment.NotesPending):
            metadata_assessment.backfill_notes(self.cfg, self.state, self.binding, 12, second, 123, run=refuse,
                                               deadline=time.monotonic()-1)
        def slow(command, **kw):
            if "fetch" in command:
                raise subprocess.TimeoutExpired(command, kw["timeout"])
            return subprocess.run(command, **kw)
        with self.assertRaises(metadata_assessment.NotesPending):
            metadata_assessment.backfill_notes(self.cfg, self.state, self.binding, 12, second, 123, run=slow,
                                               deadline=time.monotonic()+30)


class Budget(Fixture):
    def test_a_member_not_read_in_time_is_left_out_and_the_rest_are_built(self):
        inventory = dict(candidates=[dict(pr=pr, head=str(pr)*40, created="2026-01-01T00:00:00Z", issues=[pr+100]) for pr in (1, 2, 3)],
                         excluded=[])
        def count(cfg, state, binding, pr, head, issue, **kw):
            if pr == 2:
                raise metadata_assessment.NotesPending("slow")
            return 0
        said = []
        held = metadata_assessment.without_unrecorded(self.cfg, self.state, self.binding, inventory, count=count, log=said.append)
        self.assertEqual([row["pr"] for row in held["candidates"]], [1, 3])
        self.assertEqual(held["excluded"], [dict(issue=102, pr=2, head="2"*40, detail="not ready this build: notes pending",
                                                 reason="metadata-out-of-compliance")])
        self.assertEqual(said, ["PR #2 is held out of this build at %s: not ready this build: notes pending" % ("2"*12)])
        # the whole check has a budget too: the members after it wait
        inventory = dict(candidates=[dict(pr=pr, head=str(pr)*40, created="x", issues=[pr+100]) for pr in (1, 2)], excluded=[])
        held = metadata_assessment.without_unrecorded(self.cfg, self.state, self.binding, inventory, count=lambda *a, **kw: 0,
                                                      log=lambda line: None, check_seconds=-1)
        self.assertEqual([row["pr"] for row in held["candidates"]], [])
        self.assertEqual({row["detail"] for row in held["excluded"]}, {"not ready this build: notes pending"})
        # and so does the scheduled check as a whole: the notes of a member are not read past its end
        from kit.runtime import check_budget
        check_budget.start(-5)
        self.addCleanup(check_budget.clear)
        held = metadata_assessment.without_unrecorded(self.cfg, self.state, self.binding, inventory, count=lambda *a, **kw: 0,
                                                      log=lambda line: None)
        self.assertEqual([row["pr"] for row in held["candidates"]], [])


if __name__ == "__main__":
    unittest.main()
