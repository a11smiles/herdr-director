"""A member that owes the comments of a draft train is worked, queued first and said when nobody works it."""
import io
import unittest
from unittest.mock import Mock, patch

from kit.runtime import director, review_threads, seat_yield, train_fault, train_threads
from kit.runtime.review_repair import with_train_rows
from kit.runtime.dispatch import Refused
from test_effects import MemoryStore

HEAD = "c" * 40
YIELD = 100


def row(thread, train=True):
    return dict(thread=thread, path="a.ts", line=3, author="copilot-pull-request-reviewer", finding=False,
                **(dict(train=dict(pr=900)) if train else {}))


def resting_member(**fields):
    """An existing pull request verified complete that gave its seat up while it needed no team."""
    entry = dict(next="resume-existing-pr", pr=440, head=HEAD, verifyCompletion=True, slotWait=YIELD, slotYielded=YIELD,
                 completionCheck=dict(next="complete", head=HEAD, pr=440, status="Ready"), **fields)
    state = dict(epoch=1, project="o/r", tasks={}, landedTasks={}, actions={}, issueTeams={}, stages={},
                 migrationInventory={"101": entry}, reviewThreads={})
    entry["seatYields"] = [dict(at=YIELD, kind="process", mark=seat_yield.mark(state, 101))]
    return state


def queued(state):
    return director.slot_queue(state, 5000)


def rests(state):
    return seat_yield.resting(state, 101, 5000)


def record(state, at, rows):
    state["reviewThreads"]["440"] = dict(at=at, head=HEAD, issue=101, threads=rows, logged=[r["thread"] for r in rows])


class MemberTests(unittest.TestCase):
    def test_a_member_resting_with_train_comments_recorded_after_its_yield_is_queued_not_resting(self):
        state = resting_member()
        self.assertEqual((rests(state), queued(state)), (True, []))
        record(state, YIELD - 10, [row("T1")])
        self.assertTrue(rests(state), "comments that were recorded before the yield change nothing")
        record(state, YIELD + 50, [row("T1"), row("T2")])
        self.assertEqual((rests(state), queued(state)), (False, [101]))

    def test_the_slot_queue_gives_the_next_seat_to_the_task_that_owes_a_trains_comments_and_keeps_the_rest_first_in_first_out(self):
        state = resting_member()
        record(state, YIELD + 50, [row("T1")])
        state["tasks"] = {"7": dict(stage="development", slotWait=1, iterationStart="a"),
                          "8": dict(stage="qa", slotWait=2, iterationStart="a"),
                          "9": dict(stage="verify-task-completion", slotWait=3, iterationStart="a", publication=dict(pr=9))}
        with patch.object(seat_yield, "no_team_reason", return_value=None):
            self.assertEqual(queued(state), [101, 7, 8, 9], "the others go first in, first out")
            state["reviewThreads"]["9"] = dict(at=1, head="x", issue=9, threads=[row("T5")], logged=[])
            self.assertEqual(queued(state)[:2], [101, 9], "a Task that owes comments goes ahead of the rest")

    def test_a_correction_is_sent_the_train_threads_recorded_for_the_pull_request_once_each(self):
        state = resting_member()
        record(state, YIELD + 50, [row("T1"), row("T2", train=False), row("T3")])
        own = [dict(thread="T2", path="a.ts", line=3)]
        found = with_train_rows(state, state["migrationInventory"]["101"], own)
        self.assertEqual([item["thread"] for item in found], ["T2", "T1", "T3"])
        self.assertEqual(with_train_rows(state, dict(pr=440, head="d" * 40), own), own)


class FaultTests(unittest.TestCase):
    def test_an_unworked_member_is_said_once_for_its_state_and_a_queued_one_never(self):
        train_fault.SAID.clear()
        train_fault.IDLE.clear()
        state = resting_member(dispatchWait=dict(reason="the process holds its dispatch"))
        record(state, 1000, [row("T1")])
        out = io.StringIO()
        with patch.object(seat_yield, "no_team_reason", return_value=None):
            train_fault.say(state, 5000, out=out)
            train_fault.say(state, 5000 + train_fault.GRACE - 1, out=out)
            self.assertEqual(out.getvalue(), "", "a Task is given a moment, counted from when nothing worked it")
            for _ in range(10):
                train_fault.say(state, 5000 + train_fault.GRACE, out=out)
            self.assertEqual(out.getvalue().count("Train comment fault: Task #101 owes 1 review comment on PR #440"), 1)
            self.assertEqual(out.getvalue().count("\n"), 1)
            state["migrationInventory"]["101"].pop("dispatchWait")
            state["migrationInventory"]["101"].update(slotWait=YIELD + 1, slotYielded=None)
            train_fault.say(state, 9000, out=out)
        self.assertEqual(out.getvalue().count("fault"), 1)
        self.assertIn("Train comment on #900 for PR #440: Task #101 is seated to answer it", out.getvalue())

    def test_a_comment_fault_is_not_said_when_the_comments_are_not_a_trains_or_something_is_working_them(self):
        def said(state, rows, *, at=1000, rec_head=HEAD):
            train_fault.SAID.clear()
            train_fault.IDLE.clear()
            state["reviewThreads"]["440"] = dict(at=at, head=rec_head, issue=101, threads=rows, logged=[])
            out = io.StringIO()
            with patch.object(seat_yield, "no_team_reason", return_value=None):
                train_fault.say(state, 5000, out=out)
                train_fault.say(state, 5000 + train_fault.GRACE, out=out)
            return out.getvalue()

        plain = said(resting_member(dispatchWait=dict(reason="held")), [row("T1", train=False)])
        with self.subTest("not a train"):
            self.assertIn("Review comment fault: Task #101 owes 1 review comment on PR #440", plain)
            self.assertNotIn("Train", plain)
        for name, task in (("verify", dict(stage="verify-task-completion", publication=dict(pr=440, head=HEAD),
                                           completionCheck=dict(next="await-task-checks", head=HEAD))),
                           ("publish", dict(stage="publish-task-pr", publication=dict(pr=440, head=HEAD))),
                           ("adjudicate", dict(stage="adjudicate-delivery-gate", publication=dict(pr=440, head=HEAD)))):
            with self.subTest(name):
                state = resting_member()
                state["tasks"]["101"] = task
                self.assertEqual(said(state, [row("T1", train=False)]), "")
        with self.subTest("governor case"):
            state = resting_member()
            state["tasks"]["101"] = dict(stage="development", publication=dict(pr=440, head=HEAD))
            state["actions"]["g1"] = dict(issue=101, status="launched", epoch=2)
            state["governorCases"] = {"d": "g1"}
            self.assertEqual(said(state, [row("T1", train=False)]), "")
        with self.subTest("recorded on an older head"):
            self.assertEqual(said(resting_member(dispatchWait=dict(reason="held")), [row("T1")], rec_head="d" * 40), "")
        with self.subTest("clock starts when idle, not when seen"):
            state = resting_member()
            state["reviewThreads"]["440"] = dict(at=1, head=HEAD, issue=101, threads=[row("T1")], logged=[])
            out = io.StringIO()
            train_fault.SAID.clear()
            train_fault.IDLE.clear()
            with patch.object(seat_yield, "no_team_reason", return_value=None):
                train_fault.say(state, 9000, out=out)
            self.assertEqual(out.getvalue(), "")

    def test_ten_idle_passes_append_nothing_and_say_the_comments_once(self):
        store, out = MemoryStore(), io.StringIO()
        store.state.update(migrationInventory=dict(resting_member()["migrationInventory"]))
        store.state["owner"] = dict(machine="m")
        found = dict(head=HEAD, state="OPEN", threads=[])
        extra = Mock(return_value={440: [row("T1"), row("T2")]})
        at, now = {}, [1000]
        for _ in range(10):
            now[0] += review_threads.EVERY
            review_threads.observe(store, dict(slug="o/r"), store.read()[1], lambda: True, at, read=Mock(return_value=found),
                                   clock=lambda: now[0], out=out, extra=extra)
        self.assertEqual((store.tip, out.getvalue().count("owes each a correction or a reason")), (1, 1))


class AttributionTests(unittest.TestCase):
    def test_a_thread_stays_with_the_pull_request_that_changed_its_file_after_it_left_the_train(self):
        files = {440: {"api/push.ts"}, 621: {"web/b.ts"}}
        node = dict(thread="T1", path="api/push.ts", line=3, comment=1, url="u", body="x", author="copilot", lastAuthor="copilot", lastBody="x")
        with patch.object(train_threads, "open_threads", return_value=[node]), \
                patch("kit.runtime.train_cleanup.open_trains", return_value=[dict(number=900, isDraft=True, body="b")]), \
                patch("kit.runtime.train_cleanup.members", return_value=[621]):
            found = train_threads.owed_on_trains(dict(slug="o/r"), {440, 621}, files=lambda binding, pr, read=None: files[pr])
        self.assertEqual({pr: [item["thread"] for item in rows] for pr, rows in found.items()}, {440: ["T1"]})
        self.assertEqual(found[440][0]["train"], dict(pr=900))

    def test_a_thread_holds_only_the_candidate_that_owns_it_never_an_innocent_first_member(self):
        files = {440: {"api/push.ts"}, 621: {"infra/a.yml"}, 721: {"web/b.ts"}}
        for path, held in (("api/push.ts", {}), ("infra/a.yml", {621: ["T1"]}), ("nobody.ts", {})):
            node = dict(thread="T1", path=path, line=3, comment=1, url="u", body="x", author="copilot", lastAuthor="copilot", lastBody="x")
            with patch.object(train_threads, "open_threads", return_value=[node]), \
                    patch("kit.runtime.train_cleanup.open_trains", return_value=[dict(number=900, isDraft=True, body="b")]), \
                    patch("kit.runtime.train_cleanup.members", return_value=[440, 621, 721]):
                found = train_threads.owed_on_trains(dict(slug="o/r"), {621, 721}, files=lambda binding, pr, read=None: files[pr])
            self.assertEqual({pr: [item["thread"] for item in rows] for pr, rows in found.items()}, held, path)
        failing = Mock(side_effect=Refused("no files"))
        self.assertIsNone(train_threads.owning_member(dict(slug="o/r"), [dict(pr=440)], "a.ts", {}, files=failing, fallback=False))

    def test_only_a_thread_on_a_file_the_train_still_carries_holds_it_and_an_unreadable_train_holds_on_every_thread(self):
        rows = [dict(thread="T1", path="api/push.ts"), dict(thread="T2", path="web/b.ts"), dict(thread="T3", path=None)]
        carried = lambda binding, pr: {"web/b.ts"}
        self.assertEqual([r["thread"] for r in train_threads.blocking(dict(slug="o/r"), 900, rows, files=carried)], ["T2", "T3"])
        broken = Mock(side_effect=Refused("no files"))
        self.assertEqual(train_threads.blocking(dict(slug="o/r"), 900, rows, files=broken), rows)
        self.assertEqual(train_threads.blocking(dict(slug="o/r"), 900, [], files=broken), [])
        broken.assert_called_once()


if __name__ == "__main__":
    unittest.main()
