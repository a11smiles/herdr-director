"""A review comment of a closed draft train is never closed unread: what a reviewer wrote after the developer's answer is
read by the developer, and a comment is closed only by an answer made after it was carried.

Every packet is built by the process (`route_registered` on the comment the member owes), the turn's settling time is the
clock of the pass, and the time of each reply on the train's thread is the one the stub is given."""
import datetime
import json
from pathlib import Path

from kit.runtime import comment_rounds, review_threads
from kit.runtime.plans import read_plan
from test_dead_train_comments import World, A_PATCH, REVIEWER, TRAIN_NAME, change

HUNK = "@@ -10,3 +13,4 @@\n const a = 1;\n+const token = read();"
REMARK = "[R1] Handle the empty token."


def iso(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Settled(World):
    """Task 123 owes a train comment; its developer is sent the packet the process builds, answers it, and conformance approves."""
    def storage(self):
        return Path(self.tmp) / "evidence.pr-evidence"

    def observe(self, step=1000, **more):
        return super().observe(step, storage=self.storage(), **more)

    def route(self):
        state = self.store.read()[1]
        return review_threads.route_registered(self.binding, state, "123", state["tasks"]["123"], self.storage())

    def close(self, head):
        state = self.store.read()[1]
        closed = review_threads.close_registered(self.binding, state, 123, state["tasks"]["123"], self.storage(), lambda: None, head)
        if closed:
            state["tasks"]["123"].update({k: v for k, v in closed.items() if k != "closedThreads"})
            review_threads.forget(state, 456, closed["closedThreads"])
        return closed

    def send(self, name):
        """The process routes the comments the Task owes to its developer: the turn `name` is out on the packet it built."""
        changes = self.route()
        self.assertIsNotNone(changes, "the comment the Task owes is routed to its developer")
        state = self.store.state
        state["tasks"]["123"].update(changes, active=None)
        state["actions"][name] = dict(id=name, issue=123, stage="development", status="running", gateEvidence=changes["correction"],
                                      inputHead=self.heads[456], head=self.heads[456])
        state["stages"].setdefault("123/development", []).append(name)
        return changes["correction"]

    def settle(self, name, said):
        """The developer's correcting commit carries `said`; the turn settles at the clock of the pass and conformance approves it."""
        base = self.heads[456]
        head = self.gh.commit("m1", said, files=[change("src/a.ts", A_PATCH)])
        state = self.store.state
        state["actions"][name].update(status="settled", disposition="approved", head=head, inputHead=base, settledAt=int(self.now))
        state["actions"]["conf" + name] = dict(id="conf" + name, issue=123, stage="conformance", status="settled",
                                               disposition="approved", inputHead=head)
        state["stages"].setdefault("123/conformance", []).append("conf" + name)
        state["tasks"]["123"].update(stage="complete", active=None, correction=None, gateCorrection=None, artifact=name,
                                     publication=dict(pr=456, head=head, handoff="h", pushed=head))
        self.heads[456] = head
        return head

    def train_takes(self, head):
        """The draft train carries the member's corrected head, as the closing path asks before it answers a train comment."""
        self.gh.commit(TRAIN_NAME, "the train takes the corrected head", parent=head)

    def reply(self, dead, body, later):
        """The reviewer writes on the train's thread `later` seconds after the pass that last ran."""
        at = iso(self.now + later)
        self.gh.mutate(lambda m: next(t for t in m["threads"][str(self.train)] if t["id"] == dead)["comments"].append(
            dict(author=REVIEWER, body=body, id="r%d" % later, dbid=900 + later, createdAt=at)))

    def rounds(self):
        state = self.store.read()[1]
        return comment_rounds.rounds(state, 123, state["tasks"]["123"], self.storage())


class Renewed(Settled):
    def test_a_reviewer_reply_after_the_answer_is_sent_to_the_developer_and_only_an_answer_made_after_the_carrying_closes_it(self):
        dead = self.remark("src/a.ts", 14, REMARK, hunk=HUNK)
        self.observe()
        self.send("first")
        old = self.settle("first", "Thread 1: corrected - guarded the token")
        self.reply(dead, "[R1] Still unguarded: the retry path is empty.", 300)
        self.die()
        self.observe()
        self.observe()
        thread, = self.carried(456)
        self.assertEqual([row["thread"] for row in self.owed(456)], [thread["id"]])
        # the old answer does not close the carried thread: it answered what was written before the reply
        closed = self.close(old)
        self.assertNotIn(thread["id"], (closed or {}).get("closedThreads", []))
        self.assertFalse([t for t in self.carried(456) if t["id"] == thread["id"]][0]["isResolved"])
        # the developer is sent it, once, with the reviewer's reply
        packet = json.loads(read_plan(self.storage(), self.send("second")))
        self.assertEqual([row["thread"] for row in packet["threads"]], [thread["id"]])
        self.assertIn("Still unguarded", packet["threads"][0]["body"])
        self.assertIsNone(self.route(), "routed once")
        # and only the answer made after it closes it
        new = self.settle("second", "Thread 1: corrected - guarded the retry path")
        closed = self.close(new)
        self.assertEqual(closed["closedThreads"], [thread["id"]])
        self.assertTrue([t for t in self.carried(456) if t["id"] == thread["id"]][0]["isResolved"])
        self.assertEqual(self.rounds(), 2)

    def test_a_reviewer_reply_in_the_second_the_answer_settled_is_newer_and_is_carried_and_sent(self):
        dead = self.remark("src/a.ts", 14, REMARK, hunk=HUNK)
        self.observe()
        self.send("first")
        self.settle("first", "Thread 1: corrected - guarded the token")
        self.reply(dead, "[R1] Still unguarded: the retry path is empty.", 0)
        self.die()
        self.observe()
        self.observe()
        thread, = self.carried(456)
        self.assertIn("Still unguarded", thread["comments"][0]["body"])
        self.assertIn("Still unguarded", json.loads(read_plan(self.storage(), self.route()["correction"]))["threads"][0]["body"])

    def test_the_process_s_own_reply_with_the_developer_s_reason_is_not_a_reviewer_reply_and_the_answered_thread_is_not_carried(self):
        dead = self.remark("src/a.ts", 14, REMARK, hunk=HUNK)
        self.observe()
        self.send("first")
        head = self.settle("first", "Thread 1: not an issue - the token is checked upstream")
        self.train_takes(head)
        # the closing posts the reason on the train's thread, after the turn settled, and its resolve fails once
        self.gh.reply_time(iso(self.now + 60))
        self.gh.fault(r"MUTATION resolveReviewThread", status=502, times=1)
        with self.assertRaises(Exception):
            self.close(head)
        self.assertIn("checked upstream", self.threads(self.train)[0]["comments"][-1]["body"])
        self.die()
        self.observe()
        self.observe()
        self.assertEqual((self.carried(456), self.owed(456)), ([], []))
        self.assertTrue(self.threads(self.train)[0]["isResolved"])


class Long(Settled):
    """A thread with more replies than one read holds: a reviewer's reply after the answer is found wherever it stands."""
    def long_thread(self, count, newer_at=None):
        talk = [(REVIEWER, "[R1] more %d" % n, iso(1000)) for n in range(count)]
        if newer_at is not None:
            talk[newer_at] = (REVIEWER, "[R1] Still unguarded: the retry path is empty.", iso(500_000))
        dead = self.gh.thread(self.train, path="src/a.ts", line=14, author=REVIEWER, body=REMARK, hunk=HUNK, replies=talk)
        self.observe()
        self.send("first")
        self.settle("first", "Thread 1: corrected - guarded the token")
        self.die()
        self.observe()
        self.observe()
        return dead

    def test_a_reviewer_reply_after_the_thirtieth_comment_is_found_and_the_comment_is_carried(self):
        self.long_thread(40, newer_at=34)
        thread, = self.carried(456)
        self.assertIn("Still unguarded", thread["comments"][0]["body"])
        self.assertEqual([row["thread"] for row in self.owed(456)], [thread["id"]])

    def test_a_thread_longer_than_the_bound_may_hold_a_newer_reply_and_is_carried_as_owed(self):
        self.long_thread(320)
        thread, = self.carried(456)
        self.assertEqual([row["thread"] for row in self.owed(456)], [thread["id"]])


class Closing(Settled):
    """A draft train the process itself closes: its members' owed comments are carried on the next pass, not after the
    draft-train cache and the per-pull-request wait."""
    def other_task(self):
        self.gh.branch("m3")
        head = self.gh.commit("m3", "member", files=[change("src/c.ts", A_PATCH)])
        self.gh.pull("m3", title="member 777", number=777)
        self.store.state["tasks"]["125"] = dict(stage="complete", active=None, correction=None, artifact="dev125", resolved=[], ownerTurns={},
                                                publication=dict(pr=777, head=head, handoff="h"))
        self.store.state["actions"]["dev125"] = dict(id="dev125", head=head)

    def close_by_the_process(self):
        from unittest.mock import patch
        from kit.runtime import job_cli, train_cleanup
        with patch.object(train_cleanup, "build_branch", return_value=TRAIN_NAME):
            return job_cli.close_emptied(self.binding, "o/r/train-build/2026-12-22T01:00:00+00:00", self.store)

    def reads_of(self, pr):
        import re
        return [r for r in self.gh.log() if re.search(r"(?<![0-9a-f])%d(?![0-9a-f])" % pr, str(r.get("path")) + str(r.get("body")))]

    def test_a_train_the_process_closed_has_its_members_comments_carried_on_the_next_pass_and_no_other_task_is_read(self):
        self.other_task()
        self.remark("src/a.ts", 14, REMARK, hunk=HUNK)
        self.observe(step=1000)
        self.assertEqual(self.carried(456), [])
        self.gh.clear_log()
        self.assertEqual(self.close_by_the_process(), self.train)
        self.observe(step=30)
        thread, = self.carried(456)
        self.assertEqual([row["thread"] for row in self.owed(456)], [thread["id"]])
        self.assertEqual(self.reads_of(777), [], "a Task that is not a member of the train is not read before its turn")


class Quiet(Settled):
    """What a pass costs when nothing is owed: nothing."""
    def train_reads(self):
        return [r for r in self.gh.log() if r["method"] == "GET" and r["path"].endswith("pulls/%d" % self.train)]

    def tips(self, passes, step):
        seen = set()
        for _ in range(passes):
            self.observe(step=step)
            seen.add(str(self.store.read()[0]))
        return seen

    def test_a_packet_naming_a_thread_already_resolved_on_an_open_train_costs_no_read_and_no_journal_write_over_two_hours(self):
        dead = self.remark("src/a.ts", 14, REMARK, hunk=HUNK)
        self.observe()
        self.send("first")
        self.gh.mutate(lambda m: m["threads"][str(self.train)][0].update(isResolved=True))
        self.observe()
        self.observe()
        self.gh.clear_log()
        before = str(self.store.read()[0])
        self.assertEqual(self.tips(10, 720), {before})
        self.assertEqual(self.train_reads(), [])

    def test_the_records_of_a_carried_comment_are_gone_once_its_task_has_merged(self):
        self.remark("src/a.ts", 14, REMARK, hunk=HUNK)
        self.observe()
        self.send("first")
        self.settle("first", "Thread 1: corrected - guarded the token")
        self.die()
        self.observe()
        self.observe()
        state = self.store.read()[1]
        self.assertTrue(state.get("deadTrainCarry") or state.get("deadTrainSeen"), "the carrying left its records")
        self.store.state["tasks"]["123"]["publication"]["merged"] = True
        self.observe()
        state = self.store.read()[1]
        self.assertEqual((state.get("deadTrainCarry") or {}, state.get("deadTrainSeen") or {}), ({}, {}))
