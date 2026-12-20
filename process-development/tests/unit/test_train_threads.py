"""A draft train's open review threads are owed by the member Task that changed the file, and none is carried away."""
import io
import unittest
from unittest.mock import Mock

from kit.runtime import review_threads, security_threads, train_threads
from kit.runtime.dispatch import Refused
from test_effects import MemoryStore

HEAD, NEXT = "a" * 40, "b" * 40


def node(thread, path, *, resolved=False, body="Handle the empty token."):
    first = dict(fullDatabaseId="9" + thread, url="https://example.test/" + thread, body=body, author=dict(login="reviewer"))
    return dict(id=thread, isResolved=resolved, path=path, line=4, originalLine=2, first=dict(nodes=[first]),
                last=dict(nodes=[first]))


def hosted(nodes, files):
    def read(argv):
        if argv[:2] == ["api", "graphql"]:
            return dict(data=dict(repository=dict(pullRequest=dict(reviewThreads=dict(
                pageInfo=dict(hasNextPage=False, endCursor=None), nodes=nodes)))))
        return [[dict(filename=name) for name in files[int(argv[3].split("/")[4])]]]
    return Mock(side_effect=read)


MEMBERS = [dict(pr=456, issue=123), dict(pr=789, issue=124)]
BINDING = dict(slug="o/r")


class AssignmentTests(unittest.TestCase):
    def test_a_thread_is_owed_by_the_member_that_changed_its_file_and_a_thread_no_member_changed_by_the_first_member(self):
        read = hosted([node("T1", "api/a.ts"), node("T2", "web/b.ts"), node("T3", "docs/none.md"), node("T4", "api/a.ts", resolved=True)],
                      {456: ["api/a.ts"], 789: ["web/b.ts"]})
        found = train_threads.assign(BINDING, 321, MEMBERS, read=read)
        self.assertEqual({pr: [row["thread"] for row in rows] for pr, rows in found.items()}, {456: ["T1", "T3"], 789: ["T2"]})
        self.assertEqual(found[456][0]["train"], dict(pr=321))

    def test_the_drafts_are_read_once_in_a_while_and_a_failed_read_keeps_the_last_good_one(self):
        now, out = [0], io.StringIO()
        trains = [dict(number=321, isDraft=True, body="b")]
        state = dict(tasks={"123": dict(publication=dict(pr=456))})
        reader = train_threads.DraftThreads(clock=lambda: now[0], out=out)
        from unittest.mock import patch
        with patch("kit.runtime.train_cleanup.open_trains", return_value=trains) as opened, \
                patch("kit.runtime.train_cleanup.members", return_value=[456]), \
                patch.object(train_threads, "assign", return_value={456: [dict(thread="T1")]}):
            self.assertEqual(reader(BINDING, state), {456: [dict(thread="T1")]})
            now[0] = 100
            reader(BINDING, state)
            self.assertEqual(opened.call_count, 1)
            now[0] = 400
            opened.side_effect = Refused("GitHub returned an incomplete list of open trains")
            self.assertEqual(reader(BINDING, state), {456: [dict(thread="T1")]})
        self.assertIn("Draft train review threads not read", out.getvalue())

    def test_a_train_thread_is_recorded_as_a_comment_its_member_task_owes(self):
        store = MemoryStore()
        store.state.update(epoch=1, owner=dict(machine="m"), project="o/r", tasks={"123": dict(stage="complete", publication=dict(pr=456, head=HEAD))})
        row = dict(thread="T1", path="api/a.ts", line=4, author="reviewer", finding=False, train=dict(pr=321))
        read = Mock(return_value=dict(head=HEAD, state="OPEN", threads=[]))
        out = io.StringIO()
        review_threads.observe(store, BINDING, store.read()[1], lambda: True, {}, read=read, clock=lambda: 1000, out=out,
                               extra=lambda binding, state: {456: [row]})
        self.assertEqual(review_threads.recorded(store.read()[1], 456, HEAD), [row])
        self.assertIn("Task #123 owes each a correction or a reason", out.getvalue())
        self.assertIn("1 on its draft train", out.getvalue())


class AnswerTests(unittest.TestCase):
    def test_an_answered_train_thread_is_replied_to_and_resolved_on_the_train_and_never_with_a_backlog_note(self):
        calls = []
        def read(argv):
            calls.append(argv)
            if argv[1] == "user":
                return dict(login="process")
            if argv[3].startswith("query=query($id"):
                return dict(data=dict(node=dict(id="T1", isResolved=False, pullRequest=dict(number=321, state="OPEN", headRefOid=NEXT),
                                                first=dict(nodes=[dict(fullDatabaseId=77)]), last=dict(nodes=[dict(body="x", author=dict(login="r"))]))))
            return dict(data={})
        row = dict(thread="T1", path="a.ts", train=dict(pr=321))
        closed = security_threads.resolve_answered(BINDING, 456, HEAD, [row], {1: "not an issue - already handled"}, lambda: None, read=read)
        self.assertEqual(closed, ["T1"])
        reply = next(call for call in calls if "--method" in call)
        self.assertIn("pulls/321/comments/77/replies", reply[-3])
        self.assertIn("already handled", reply[-1])
        self.assertNotIn("backlog", reply[-1])
        self.assertFalse(hasattr(train_threads, "carry_review_threads"))

    def test_a_correction_answers_a_train_thread_only_once_the_train_carries_the_corrected_head(self):
        row = dict(thread="T1", path="a.ts", train=dict(pr=321))
        for ahead, carried in (("diverged", False), ("ahead", True)):
            read = Mock(side_effect=lambda argv: dict(head=dict(sha=NEXT)) if argv[1].endswith("/pulls/321") else dict(status=ahead))
            self.assertIs(review_threads.on_train(BINDING, HEAD, [row], read=read), carried)
        self.assertTrue(review_threads.on_train(BINDING, HEAD, [dict(thread="T2")], read=Mock()))


if __name__ == "__main__":
    unittest.main()
