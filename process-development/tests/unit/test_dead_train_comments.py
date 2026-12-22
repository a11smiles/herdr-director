"""A review comment on a draft train that is closed without merging is carried to the pull request of the member that owes it.

Each test runs the real `review_threads.observe` (what every publication pass calls) against the GitHub stub with the real
draft-train reader: first while the train is open, so the member's Task owes the train's comment as the process records it,
then after the train is closed. Nothing here names a module that does the carrying."""
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

from kit.runtime import review_threads, train_threads
from kit.runtime.config import project_binding
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.authority import canonical
from tests.e2e_project import E2E, FILE, train_body

TRAIN_NAME = "train/2026-12-22-0130"
REVIEWER = "copilot-pull-request-reviewer"
# Member A's change to src/a.ts: the line the reviewer remarked on is line 11 of its new file.
A_PATCH = "@@ -10,3 +10,4 @@\n const a = 1;\n+const token = read();\n const b = 2;\n const c = 3;"
# The same line on the train: another member added three lines above it, so the train numbers it 14.
SHIFTED_HUNK = "@@ -10,3 +13,4 @@\n const a = 1;\n+const token = read();"
B_PATCH = "@@ -1,2 +1,3 @@\n export const b = 1;\n+export const twice = b * 2;\n export default b;"


def change(name, patch=None, **more):
    row = dict(filename=name, status="modified", additions=1, deletions=0, changes=1, sha="0" * 40, blob_url="u", raw_url="u",
               contents_url="u")
    if patch is not None:
        row["patch"] = patch
    return dict(row, **more)


class World(E2E):
    """Two member pull requests (456 of Task 123, 789 of Task 124) on an open draft train that lists both."""
    members = {456: ("m1", 123, [change("src/a.ts", A_PATCH)]), 789: ("m2", 124, [change("src/b.ts", B_PATCH)])}

    def setUp(self):
        super().setUp()
        self.out = io.StringIO()
        self.binding = project_binding(self.root)
        self.now = 10_000.0
        self.read_at = {}
        self.drafts = train_threads.DraftThreads(clock=lambda: self.now, out=self.out)
        self.heads = {}
        for pr, (branch, issue, files) in self.members.items():
            self.gh.branch(branch)
            self.heads[pr] = self.gh.commit(branch, "member", files=files)
            self.gh.pull(branch, title="member %d" % pr, number=pr)
            self.store.state.setdefault("tasks", {})[str(issue)] = dict(
                stage="complete", active=None, correction=None, artifact="dev%d" % issue, resolved=[], ownerTurns={},
                publication=dict(pr=pr, head=self.heads[pr], handoff="h"))
            self.store.state.setdefault("actions", {})["dev%d" % issue] = dict(id="dev%d" % issue, head=self.heads[pr])
        self.train = self.train_branch(TRAIN_NAME, body=train_body(TRAIN_NAME, members=[(pr, "a") for pr in self.members]))

    def remark(self, path, line, body, hunk="", pr=None):
        return self.gh.thread(pr or self.train, path=path, line=line, author=REVIEWER, body=body, hunk=hunk)

    def observe(self, step=1000, **more):
        """One publication pass over the owned pull requests, `step` seconds after the last."""
        self.now += step
        return review_threads.observe(self.store, self.binding, self.store.read()[1], lambda: True, self.read_at,
                                      clock=lambda: self.now, out=self.out, extra=self.drafts, **more)

    def owed(self, pr):
        return review_threads.recorded(self.store.read()[1], pr, self.heads[pr])

    def threads(self, pr):
        return self.gh.model()["threads"].get(str(pr), [])

    def carried(self, pr):
        return [t for t in self.threads(pr) if t["comments"][0]["body"].startswith("Carried from train")]

    def general(self, pr):
        return [c["body"] for c in self.gh.model()["comments"].get(str(pr), [])]

    def die(self, merged=False):
        self.gh.close_pull(self.train, merged=merged)


class Carried(World):
    def test_a_comment_whose_line_shifted_on_the_train_is_carried_to_the_line_of_the_same_code_in_the_member_s_own_change(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.assertEqual([row["thread"] for row in self.owed(456)], [dead])
        self.die()
        self.observe()
        thread, = self.carried(456)
        first = thread["comments"][0]["body"]
        self.assertEqual((thread["path"], thread["line"], thread["subjectType"], thread["isResolved"]), ("src/a.ts", 11, "LINE", False))
        self.assertIn("Carried from train #%d, by %s: [R1] Handle the empty token." % (self.train, REVIEWER), first)
        self.assertIn(dead, first, "the dead thread's id is the hidden marker that makes the carrying happen once")
        self.assertEqual(self.carried(789), [])
        # the dead thread is answered with where its comment went, and only then resolved
        old, = self.threads(self.train)
        self.assertEqual((old["isResolved"], len(old["comments"])), (True, 2))
        self.assertIn("carried to", old["comments"][1]["body"])
        self.assertIn("/pull/456#discussion_r", old["comments"][1]["body"])
        # the Task owes it once, as the comment of its own pull request
        rows = self.owed(456)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["thread"], rows[0]["path"], rows[0]["line"], rows[0]["finding"], rows[0].get("train")),
                         (thread["id"], "src/a.ts", 11, True, None))

    def test_a_comment_whose_code_is_not_in_the_member_s_diff_is_carried_as_a_comment_on_the_file_and_never_resolved_unanswered(self):
        self.remark("src/b.ts", 40, "Name this constant.", hunk="@@ -30,2 +30,3 @@\n context line\n+const unrelated = 1;")
        self.remark("src/b.ts", 7, "Why is this exported?")
        self.observe()
        self.die()
        self.observe()
        first, second = self.carried(789)
        for thread in (first, second):
            self.assertEqual((thread["path"], thread["line"], thread["subjectType"], thread["isResolved"]), ("src/b.ts", None, "FILE", False))
        self.assertIn("Name this constant.", first["comments"][0]["body"])
        self.assertIn("Why is this exported?", second["comments"][0]["body"])
        self.assertEqual({row["thread"] for row in self.owed(789)}, {first["id"], second["id"]})
        self.assertEqual([(t["isResolved"], len(t["comments"])) for t in self.threads(self.train)], [(True, 2), (True, 2)])

    def test_a_file_two_members_changed_is_owed_by_the_member_the_train_gave_it_to_and_the_carried_text_names_the_other(self):
        # member B also changes src/a.ts, which member A is first to change
        self.gh.mutate(lambda m: m["commits"].__setitem__(self.heads[789], dict(m["commits"][self.heads[789]],
                       files=[change("src/b.ts", B_PATCH), change("src/a.ts", "@@ -1,1 +1,2 @@\n x\n+y")])))
        self.remark("src/a.ts", 14, "[R2] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        self.observe()
        thread, = self.carried(456)
        self.assertIn("src/a.ts is also changed by pull request #789", thread["comments"][0]["body"])
        self.assertEqual(self.carried(789), [])
        self.assertEqual([row["thread"] for row in self.owed(789)], [])

    def test_a_comment_on_a_file_only_the_train_changed_is_a_general_comment_on_the_first_member_that_names_the_file_and_line(self):
        dead = self.remark("docs/train-only.md", 5, "This note contradicts the member's change.")
        self.observe()
        self.assertEqual([row["thread"] for row in self.owed(456)], [dead])
        self.die()
        self.observe()
        self.assertEqual(self.carried(456), [])
        body, = self.general(456)
        self.assertIn("Carried from train #%d, by %s: This note contradicts the member's change." % (self.train, REVIEWER), body)
        self.assertIn("docs/train-only.md", body)
        self.assertRegex(body, r"line 5\b")
        self.assertEqual(self.general(789), [])
        old, = self.threads(self.train)
        self.assertEqual((old["isResolved"], len(old["comments"])), (True, 2))
        rows = self.owed(456)
        self.assertEqual([(row["path"], row["line"]) for row in rows], [("docs/train-only.md", 5)])

    def test_a_ready_member_leaves_ready_and_is_routed_to_its_team_in_the_pass_that_carries_the_comment(self):
        self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        self.observe()
        state = self.store.read()[1]
        task = state["tasks"]["123"]
        storage = Path(self.tmp) / "evidence.pr-evidence"
        changes = review_threads.route_registered(self.binding, state, "123", task, storage)
        self.assertEqual(changes["stage"], "development")
        packet = json.loads(read_plan(storage, changes["correction"]))
        thread, = self.carried(456)
        self.assertEqual([(row["thread"], row.get("train")) for row in packet["threads"]], [(thread["id"], None)])
        self.assertIn("Handle the empty token.", packet["threads"][0]["body"])


class Guarded(World):
    def test_a_train_that_merged_or_is_still_open_or_was_promoted_is_never_written_to(self):
        self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.gh.clear_log()
        self.observe()
        self.assertEqual(self.gh.writes(), [])
        self.assertEqual(len(self.owed(456)), 1, "an open draft train's comment stays owed on the train")
        self.die(merged=True)
        self.observe()
        self.assertEqual(self.gh.writes(), [])
        self.assertEqual(self.carried(456), [])
        self.assertEqual([t["isResolved"] for t in self.threads(self.train)], [False])
        # a train that left draft but is open (promoted) is not dead either
        self.gh.mutate(lambda m: m["pulls"][str(self.train)].update(state="open", merged=False, draft=False))
        self.observe()
        self.assertEqual(self.gh.writes(), [])


if __name__ == "__main__":
    unittest.main()
