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
        self.assertEqual((old["isResolved"], len(old["comments"])), (False, 2), "the dead thread is resolved once the finding is answered")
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


REFUSED = dict(message="Validation Failed", status="422", documentation_url="https://docs.github.com/rest",
               errors=[dict(resource="PullRequestReviewComment", code="custom", field="pull_request_review_thread.line",
                            message="pull_request_review_thread.line must be part of the diff")])


class Once(World):
    def restart(self):
        """A new broker: nothing kept in memory."""
        self.read_at = {}
        self.drafts = train_threads.DraftThreads(clock=lambda: self.now, out=self.out)

    def test_passes_and_a_restart_after_the_train_closed_carry_the_comment_once_and_reply_once(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        for _ in range(3):
            self.observe()
        self.restart()
        self.observe()
        self.observe()
        self.assertEqual(len(self.carried(456)), 1)
        old, = self.threads(self.train)
        self.assertEqual((old["isResolved"], [c["body"].startswith("This draft train") for c in old["comments"][1:]]), (True, [True]))
        self.assertEqual([row["thread"] for row in self.owed(456)], [self.carried(456)[0]["id"]])
        self.assertEqual(dead, old["id"])

    def test_a_resolve_that_fails_after_the_post_is_retried_without_a_second_post_or_a_second_reply(self):
        self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        self.gh.fault(r"MUTATION resolveReviewThread", status=502)
        self.observe()
        old, = self.threads(self.train)
        self.assertEqual((len(self.carried(456)), old["isResolved"], len(old["comments"])), (1, False, 2))
        self.assertEqual(len(self.owed(456)), 1, "the Task owes the carried comment once, not the dead one too")
        for _ in range(3):
            self.observe(step=1000)
        old, = self.threads(self.train)
        self.assertEqual((len(self.carried(456)), old["isResolved"], len(old["comments"])), (1, True, 2))
        self.assertEqual(len(self.owed(456)), 1)

    def test_a_reply_that_fails_after_the_post_is_made_once_on_a_later_pass(self):
        self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        self.gh.fault(r"MUTATION addPullRequestReviewThreadReply", status=502)
        self.observe()
        self.assertEqual((len(self.carried(456)), self.threads(self.train)[0]["isResolved"]), (1, False))
        self.observe(step=1000)
        self.observe(step=1000)
        old, = self.threads(self.train)
        self.assertEqual((len(self.carried(456)), old["isResolved"], len(old["comments"])), (1, True, 2))

    def test_a_comment_already_carried_by_an_earlier_run_that_lost_its_record_is_found_by_its_marker_and_not_posted_again(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        earlier = self.gh.thread(456, path="src/a.ts", line=11, author="bot",
                                 body="Carried from train #%d, by x: [R1] Handle the empty token.\n\n<!-- carried-from:%s -->" % (self.train, dead))
        self.observe()
        self.assertEqual([t["id"] for t in self.carried(456)], [earlier])
        self.assertEqual([row["thread"] for row in self.owed(456)], [earlier])
        old, = self.threads(self.train)
        self.assertEqual((old["isResolved"], len(old["comments"])), (True, 2))


class Returned(World):
    def test_a_task_already_in_development_for_the_dead_comment_is_corrected_on_the_carried_thread(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        storage = Path(self.tmp) / "evidence.pr-evidence"
        row = dict(thread=dead, path="src/a.ts", line=14, author=REVIEWER, body="[R1] Handle the empty token.", number=1,
                   train=dict(pr=self.train))
        packet = dict(gate="threads", issue=123, pr=456, head=self.heads[456], checks=[], threads=[row], numbered=True,
                      instruction="Answer every comment.")
        digest = save_bytes(storage, canonical(packet))
        task = self.store.state["tasks"]["123"]
        task.update(stage="development", correction=digest, gateCorrection=dict(head=self.heads[456], digest=digest), gateFindings=[digest])
        self.observe()
        self.die()
        self.observe(storage=storage)
        task = self.store.read()[1]["tasks"]["123"]
        thread, = self.carried(456)
        self.assertNotEqual(task["correction"], digest)
        self.assertEqual((task["gateCorrection"]["digest"], task["gateFindings"], task["gateCorrection"]["head"]),
                         (task["correction"], [task["correction"]], self.heads[456]))
        moved = json.loads(read_plan(storage, task["correction"]))
        self.assertEqual([(t["thread"], t["number"], t.get("train"), t["path"]) for t in moved["threads"]], [(thread["id"], 1, None, "src/a.ts")])
        self.assertIn("Handle the empty token.", moved["threads"][0]["body"])
        self.assertEqual((moved["gate"], moved["numbered"], moved["head"]), ("threads", True, self.heads[456]))
        self.assertEqual(json.loads(read_plan(storage, digest))["threads"][0]["thread"], dead, "the sent packet is kept as it was")


class Refusals(World):
    def posts(self):
        return [w for w in self.gh.attempted_writes() if w[1].endswith("pulls/456/comments")]

    def test_a_line_github_refuses_falls_back_to_the_file_and_then_to_a_general_comment_and_never_retries_forever(self):
        self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        self.gh.fault(r"POST repos/o/r/pulls/456/comments", status=422, body=REFUSED, times=1)
        self.observe()
        thread, = self.carried(456)
        self.assertEqual((thread["subjectType"], thread["line"], len(self.posts())), ("FILE", None, 2))
        self.assertEqual(self.general(456), [])
        self.assertEqual([row["thread"] for row in self.owed(456)], [thread["id"]])

    def test_a_file_comment_github_also_refuses_becomes_a_general_comment_naming_the_file_and_line(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        self.gh.fault(r"POST repos/o/r/pulls/456/comments", status=422, body=REFUSED, times=2)
        self.observe()
        self.assertEqual(self.carried(456), [])
        body, = self.general(456)
        self.assertIn("Handle the empty token.", body)
        self.assertIn("src/a.ts", body)
        self.assertRegex(body, r"line 14\b")
        row, = self.owed(456)
        self.assertEqual((row["path"], row["general"], row["thread"] != dead), ("src/a.ts", True, True))
        self.assertEqual(self.threads(self.train)[0]["isResolved"], False)


class Waits(World):
    def attempts(self):
        return len([w for w in self.gh.attempted_writes() if w[1].endswith("pulls/456/comments")])

    def test_a_failed_post_keeps_the_comment_owed_and_is_tried_again_after_a_wait_that_doubles_with_a_fault_from_the_third_failure(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        self.gh.fault(r"POST repos/o/r/pulls/456/comments", status=500, times=3)
        seen = []
        for step in (1000, 130, 130, 130, 130):
            self.observe(step=step)
            seen.append((self.attempts(), dead in self.out.getvalue() and "could not be carried" in self.out.getvalue()))
            self.assertEqual([row["thread"] for row in self.owed(456)], [dead] if len(seen) < 5 else [self.carried(456)[0]["id"]])
        # attempts at passes 1, 2, 3 (waits 60 s, 120 s, 240 s); the pass after the third is inside its wait; then it lands
        self.assertEqual(seen, [(1, False), (2, False), (3, True), (3, True), (4, True)])
        self.assertEqual(len(self.carried(456)), 1)
        self.assertEqual(self.threads(self.train)[0]["isResolved"], True)

    def test_a_failed_read_of_the_comment_leaves_it_owed_and_nothing_is_written(self):
        dead = self.remark("src/a.ts", 14, "[R1] Handle the empty token.", hunk=SHIFTED_HUNK)
        self.observe()
        self.die()
        self.gh.fault(r"GET repos/o/r/pulls/%d$" % self.train, status=502, times=1)
        self.gh.clear_log()
        self.observe()
        self.assertEqual(self.gh.writes(), [])
        self.assertEqual([row["thread"] for row in self.owed(456)], [dead])
        self.observe(step=130)
        self.assertEqual(len(self.carried(456)), 1)


class Answered(World):
    def close(self, row, said, confirmed):
        """The closing path of a registered Task (review_threads.close_registered) for one developer turn that answered `row`."""
        storage = Path(self.tmp) / "evidence.pr-evidence"
        packet = dict(gate="threads", issue=123, pr=456, head=self.heads[456], checks=[], threads=[dict(row, number=1)], numbered=True)
        digest = save_bytes(storage, canonical(packet))
        state = self.store.read()[1]
        state["actions"]["turn"] = dict(id="turn", issue=123, stage="development", status="settled", disposition="approved",
                                        head=self.heads[456], inputHead=self.heads[456], gateEvidence=digest)
        state["stages"]["123/development"] = ["turn"]
        if confirmed:
            state["actions"]["conf"] = dict(id="conf", issue=123, stage="conformance", status="settled", disposition="approved",
                                            inputHead=self.heads[456])
            state["stages"]["123/conformance"] = ["conf"]
        return review_threads.close_registered(self.binding, state, 123, state["tasks"]["123"], storage, lambda: None, self.heads[456],
                                               answers=lambda binding, base, head: {1: said})

    def test_a_general_comment_is_closed_by_the_developer_s_answer_through_the_usual_path_and_leaves_the_record(self):
        dead = self.remark("docs/train-only.md", 5, "This note contradicts the member's change.")
        self.observe()
        self.die()
        self.observe()
        row, = self.owed(456)
        self.assertTrue(row["general"])
        self.assertEqual(self.close(row, "corrected - the note was removed", confirmed=False)["closedThreads"], [row["thread"]])
        self.assertEqual(self.general(456)[1:], [], "a correction is its own answer: nothing is posted for it")
        # a reason is posted once as a comment on the pull request, once a review has confirmed the head
        self.assertEqual(self.close(row, "not an issue - generated file", confirmed=False)["closedThreads"], [])
        self.assertEqual(self.close(row, "not an issue - generated file", confirmed=True)["closedThreads"], [row["thread"]])
        self.assertIn("not an issue - generated file", self.general(456)[-1])
        self.assertEqual(self.close(row, "", confirmed=True)["closedThreads"], [])
        self.store.state["tasks"]["123"]["generalSettled"] = [row["thread"]]
        self.observe(step=1000)
        self.assertEqual(self.owed(456), [], "an answered general comment is not owed again")


class Wired(unittest.TestCase):
    def test_the_publication_pass_gives_the_comment_reader_the_evidence_folder_a_correction_is_moved_in(self):
        from unittest.mock import patch
        from kit.runtime import task_publication
        from test_effects import MemoryStore
        with tempfile.TemporaryDirectory() as folder:
            store = MemoryStore()
            store.state.update(owner=dict(machine="m"), project="o/r", tasks={})
            cfg = dict(machine="m", witness=folder + "/head", worktree=folder, targets={})
            job = task_publication.TaskPublication(cfg, store, lambda: True)
            self.addCleanup(job.close)
            with patch.object(task_publication.review_threads, "observe") as observe, patch.object(task_publication, "advance_migrations"), \
                    patch("kit.runtime.owner_park.park_exhausted"), patch("kit.runtime.carried_checks.record_delivered"), \
                    patch("kit.runtime.check_report.file_faults"):
                job._follow_up(dict(slug="o/r"), store.state)
            self.assertEqual(observe.call_args.kwargs.get("storage"), Path(folder + "/head").with_suffix(".pr-evidence"))


if __name__ == "__main__":
    unittest.main()
