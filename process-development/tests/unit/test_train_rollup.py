import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime.backlog import reconcile_verified_merge, Refused
from kit.runtime.train_tracker import TrainTracker


class TrackerFixture:
    def __init__(self):
        self.status = {1: "Ready", 2: "In Progress", 3: "In Progress", 4: "Done", 5: "Merged"}
        self.children = {2: [1, 4], 3: [2, 5]}
        self.parent = {1: 2, 2: 3}
        self.kinds = {1: "Task", 2: "Requirement", 3: "Feature", 4: "Task", 5: "Requirement"}
        self.links = {(1, 10), (1, 11), (2, 10), (3, 10), (99, 10)}
        self.writes = []

    def read(self, issue):
        return self.kinds[issue], self.status[issue]

    def read_children(self, issue):
        return list(self.children[issue])

    def read_parent(self, issue):
        return self.parent.get(issue)

    def dependents(self, issue):
        return sorted(b for a, b in self.links if a == issue)

    def remove_block(self, source, target):
        self.links.discard((source, target))

    def set_merged(self, issue, expected):
        if self.status[issue] == expected:
            self.status[issue] = "Merged"
            self.writes.append(issue)


class TrainRollupTests(unittest.TestCase):
    def test_bug_is_the_terminal_parent_of_its_verified_tasks(self):
        tracker = TrackerFixture()
        tracker.kinds[2] = "Bug"
        tracker.parent.pop(2)
        reconcile_verified_merge(tracker, 1, verified=True)
        self.assertEqual(tracker.writes, [1, 2])
        self.assertNotIn((2, 10), tracker.links)
        self.assertIn((3, 10), tracker.links)

    def test_a_failed_or_missing_task_status_readback_preserves_dependencies_and_retry_finishes(self):
        with self.subTest('failed task status readback preserves every dependency'):
            tracker=TrackerFixture()
            initial=set(tracker.links)
            tracker.set_merged=lambda *args,**kwargs:None
            with self.assertRaisesRegex(Refused,"status write"):
                reconcile_verified_merge(tracker,1,verified=True)
            self.assertEqual(tracker.links,initial)
            self.assertEqual(tracker.status[1],"Ready")
        with self.subTest('missing task status preserves requirement and retry finishes the cascade'):
            tracker=TrackerFixture()
            tracker.status[4]=None
            with self.assertRaisesRegex(Refused,"incomplete child status"):
                reconcile_verified_merge(tracker,1,verified=True)
            self.assertEqual(tracker.writes,[1])
            self.assertIn((2,10),tracker.links)
            tracker.status[4]="Done"
            reconcile_verified_merge(tracker,1,verified=True)
            self.assertEqual(tracker.writes,[1,2,3])
            self.assertEqual(tracker.status[4],"Done")

    def test_partial_edge_removal_resumes_on_retry_and_the_feature_waits_for_its_last_requirement(self):
        with self.subTest('feature waits for its last requirement and resumes after partial removal'):
            tracker=TrackerFixture()
            tracker.status[5]="Ready"
            reconcile_verified_merge(tracker,1,verified=True)
            self.assertEqual(tracker.writes,[1,2])
            self.assertEqual(tracker.status[3],"In Progress")
            self.assertIn((3,10),tracker.links)
            tracker.status[5]="Done"
            remove=tracker.remove_block
            def fail(source,target):
                if source==3:
                    raise ConnectionError("unconfirmed removal")
                remove(source,target)
            tracker.remove_block=fail
            with self.assertRaises(ConnectionError):
                reconcile_verified_merge(tracker,1,verified=True)
            tracker.remove_block=remove
            reconcile_verified_merge(tracker,1,verified=True)
            self.assertEqual(tracker.writes,[1,2,3])
            self.assertEqual(tracker.links,{(99,10)})
            self.assertEqual(tracker.status[5],"Done")
        with self.subTest('retry after partial edge removal'):
            tracker = TrackerFixture()
            actual_remove = tracker.remove_block
            def interrupted(source, target):
                actual_remove(source, target)
                raise ConnectionError("lost receipt")
            tracker.remove_block = interrupted
            with self.assertRaises(ConnectionError):
                reconcile_verified_merge(tracker, 1, verified=True)
            tracker.remove_block = actual_remove
            reconcile_verified_merge(tracker, 1, verified=True)
            self.assertEqual(tracker.writes, [1, 2, 3])
            self.assertEqual(tracker.links, {(99, 10)})

    def test_non_task_sibling_does_not_hold_requirement_rollup(self):
        tracker = TrackerFixture()
        tracker.children[2].append(6)
        tracker.kinds[6],tracker.status[6] = "Question", None
        reconcile_verified_merge(tracker,1,verified=True)
        self.assertEqual(tracker.writes,[1,2,3])

    def test_graphql_rollup_refuses_an_incomplete_dependency_read_before_removal(self):
        run = Mock(config=SimpleNamespace(ready="Ready",merged="Merged",done="Done"))
        run.call.return_value = {"data":{"node":{"id":"source","blocking":dict(totalCount=2,
                nodes=[dict(id="one")],pageInfo=dict(hasNextPage=False,endCursor=None))}}}
        tracker = TrainTracker(run,"project",dict(name="Stage"))
        with self.assertRaisesRegex(Refused,"incomplete rollup page count"):
            tracker.dependents("source")
        run.call.assert_called_once()
        self.assertNotIn("mutation",run.call.call_args.args[3])

    def test_cascade_preserves_other_dependencies_and_owner_done(self):
        tracker = TrackerFixture()
        tracker.status[2] = "Done"
        reconcile_verified_merge(tracker, 1, verified=True)
        reconcile_verified_merge(tracker, 1, verified=True)
        self.assertEqual(tracker.writes, [1, 3])
        self.assertEqual(tracker.links, {(99, 10)})

    def test_unverified_merge_or_missing_sibling_never_promotes_ancestor(self):
        tracker = TrackerFixture()
        with self.assertRaises(Refused):
            reconcile_verified_merge(tracker, 1, verified=False)
        self.assertEqual(tracker.writes, [])
        tracker.status[4] = "Complete"
        reconcile_verified_merge(tracker, 1, verified=True)
        self.assertEqual(tracker.writes, [1])
        self.assertEqual(tracker.links, {(2, 10), (3, 10), (99, 10)})
        # inconsistent hierarchy or unremoved edges refuse; unready tasks wait
        def broken(name):
            tracker = TrackerFixture()
            if name == "task is not a task":
                tracker.kinds[1] = "Bug"
            elif name == "parent lost the child":
                tracker.children[2] = [4]
            elif name == "child type unreadable":
                tracker.kinds[4] = None
            else:
                tracker.remove_block = lambda source, target: None
            return tracker
        for name, message in (("task is not a task", "inconsistent tracker hierarchy"),
                              ("parent lost the child", "links disagree"),
                              ("child type unreadable", "incomplete child type"),
                              ("edges stay", "dependency removal has not been verified")):
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                reconcile_verified_merge(broken(name), 1, verified=True)
        waiting = TrackerFixture()
        waiting.status[1] = "In Progress"
        reconcile_verified_merge(waiting, 1, verified=True)
        self.assertEqual((waiting.writes, waiting.status[2]), ([], "In Progress"))
        orphan = TrackerFixture()
        orphan.parent.pop(2)
        orphan.status[2] = "Merged"
        reconcile_verified_merge(orphan, 1, verified=True)
        self.assertEqual(orphan.writes, [1])
