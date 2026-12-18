import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kit.runtime import train_threads
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan
from test_effects import MemoryStore


def node(thread, path, *, line=4, resolved=False, last=None, author="copilot-pull-request-reviewer"):
    first = dict(fullDatabaseId="9" + thread, url="https://github.com/o/r/pull/17#discussion_r" + thread,
                 body="Handle the empty token.", author=dict(login=author) if author else None)
    return dict(id=thread, isResolved=resolved, path=path, line=line, originalLine=2, first=dict(nodes=[first]),
                last=dict(nodes=[last or first]))


class Hosted:
    """A pull request's threads and the files each member pull request changed."""
    def __init__(self, nodes, files, *, unresolvable=()):
        self.nodes, self.files, self.unresolvable, self.calls = nodes, files, set(unresolvable), []

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[:2] == ["api", "graphql"] and argv[3].startswith("query=query"):
            return dict(data=dict(repository=dict(pullRequest=dict(reviewThreads=dict(
                pageInfo=dict(hasNextPage=False, endCursor=None), nodes=self.nodes)))))
        if argv[:2] == ["api", "graphql"]:
            thread = argv[-1][len("id="):]
            if thread in self.unresolvable:
                raise Refused("GitHub Project inventory unavailable")
            next(row for row in self.nodes if row["id"] == thread)["isResolved"] = True
            return dict(data={})
        if argv[1] == "--paginate":
            return [[dict(filename=name) for name in self.files[int(argv[3].split("/")[4])]]]
        comment = argv[3].split("/")[-2]
        row = next(row for row in self.nodes if row["first"]["nodes"][0]["fullDatabaseId"] == comment)
        row["last"] = dict(nodes=[dict(body=argv[-1][len("body="):], author=dict(login="process"))])
        return {}

    def replies(self):
        return [call for call in self.calls if "--method" in call]


class TrainThreadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(machine="local", witness=str(Path(self.tmp.name) / "witness"))
        self.store = MemoryStore()
        self.store.state.update(project="o/r", owner=dict(machine="local"))
        self.binding = dict(slug="o/r")
        self.train = dict(pr=17, head="a" * 40)
        self.members = [dict(pr=3, issue=157), dict(pr=5, issue=None), dict(pr=4, issue=159)]
        self.fence = Mock()

    def carry(self, hosted):
        return train_threads.carry_review_threads(self.cfg, self.store, self.binding, self.train, self.members, self.fence,
                                                  read=hosted)

    def findings(self):
        return self.store.state.get("incidentalFindings", {})

    def test_each_open_thread_is_recorded_against_the_task_that_changed_its_file_answered_and_resolved_once(self):
        hosted = Hosted([node("T1", "api/push.ts"), node("T2", "tools/check.mjs", line=None), node("T3", "docs/other.md"),
                         node("T4", "api/push.ts", resolved=True)],
                        {3: ["tools/check.mjs"], 4: ["api/push.ts"], 5: ["docs/other.md"]})
        self.assertEqual(self.carry(hosted), ["T1", "T2", "T3"])
        rows = {item["thread"]: item for item in self.findings().values()}
        # T3's file belongs to a member without a Task, so it falls back to the train's first Task.
        self.assertEqual({thread: item["issue"] for thread, item in rows.items()}, {"T1": 159, "T2": 157, "T3": 157})
        self.assertEqual({item["status"] for item in rows.values()}, {"awaiting-architect"})
        archive = Path(self.cfg["witness"]).with_suffix(".incidental-evidence")
        observation = json.loads(read_plan(archive, rows["T1"]["digest"]))
        self.assertEqual(set(observation), {"title", "observed", "outcome"})
        self.assertIn("copilot-pull-request-reviewer commented on api/push.ts line 4 of train pull request #17 "
                      "(https://github.com/o/r/pull/17#discussion_rT1): Handle the empty token.", observation["observed"])
        self.assertIn("tools/check.mjs line 2 ", json.loads(read_plan(archive, rows["T2"]["digest"]))["observed"])
        self.assertEqual([call[-1] for call in hosted.replies()],
                         ["body=" + train_threads.NOTE % issue for issue in (159, 157, 157)])
        self.assertNotIn("\n", train_threads.NOTE)
        self.assertTrue(all(row["isResolved"] for row in hosted.nodes))
        self.assertEqual(self.fence.call_count, 3)
        self.assertEqual(self.carry(hosted), [])
        self.assertEqual(len(self.findings()), 3)

    def test_a_thread_that_cannot_be_resolved_stays_recorded_once_and_is_not_answered_twice(self):
        hosted = Hosted([node("T1", "api/push.ts", author=None)], {3: ["api/push.ts"], 4: [], 5: []}, unresolvable={"T1"})
        self.assertEqual(self.carry(hosted), ["T1"])
        self.assertEqual(self.carry(hosted), ["T1"])
        (item,) = self.findings().values()
        self.assertEqual((item["issue"], item["thread"], item["source"]), (157, "T1", "train-thread/T1"))
        self.assertEqual(len(hosted.replies()), 1)
        # A lost owner or fence leaves the thread for the next pass without a reply.
        late = Hosted([node("T2", "api/push.ts")], {3: [], 4: [], 5: []})
        self.fence.side_effect = Refused("promotion lost its source or owner before publication")
        self.assertEqual(self.carry(late), ["T2"])
        self.assertEqual((late.replies(), late.nodes[0]["isResolved"]), ([], False))
        self.assertEqual(len(self.findings()), 2)

    def test_a_train_without_a_task_keeps_its_comment_and_an_unreadable_inventory_is_refused(self):
        self.members = [dict(pr=5, issue=None)]
        hosted = Hosted([node("T1", "api/push.ts")], {5: ["api/push.ts"]})
        self.assertEqual(self.carry(hosted), ["T1"])
        self.assertEqual((self.findings(), hosted.replies()), ({}, []))
        with self.assertRaisesRegex(Refused, "incomplete review threads"):
            self.carry(lambda argv: dict(errors=[dict(message="partial")]))
        self.store.state["owner"] = dict(machine="elsewhere")
        self.members = [dict(pr=3, issue=157)]
        with self.assertRaisesRegex(Refused, "lost its project owner"):
            self.carry(Hosted([node("T9", "a.ts")], {3: []}))


if __name__ == "__main__":
    unittest.main()
