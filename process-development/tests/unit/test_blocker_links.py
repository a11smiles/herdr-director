"""A blocked-by link to an issue that is merged or closed is removed, whichever way the blocker ended (the backlog on
GitHub is the record: whoever looks at an issue must see that it is no longer blocked). Tested against the GitHub stub
through the real entry points: the train's rollup, the sweep that closes a merged Task, a manual merge, and the repair sweep."""
import importlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests import github_stub
from kit.runtime import merged_close
from kit.runtime.backlog import reconcile_verified_merge
from kit.runtime.manual_merge import import_landed_task
from kit.runtime.train_tracker import TrainTracker
from kit.runtime.tracker import query


def links():
    return importlib.import_module("kit.runtime.blocker_links")


class World(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="blk-")
        self.addCleanup(self.tmp.cleanup)
        self.gh = github_stub.GitHub(Path(self.tmp.name))
        self.addCleanup(self.gh.patch_environment())
        gh = self.gh
        gh.issue(1, "A", status="Ready")                                    # the blocker that merged
        gh.issue(2, "B", blocked_by=[1], status="Not Ready")
        gh.issue(3, "C", blocked_by=[1, 4], status="Not Ready")
        gh.issue(4, "D open blocker")
        gh.issue(5, "E", blocked_by=[4])
        gh.mutate(lambda m: m["project"]["options"].update({"Ready": "o1", "Not Ready": "o2", "Merged": "o3", "Done": "o4"}))
        self.said = []

    def blocked_by(self, number):
        return sorted(self.gh.model()["issues"][str(number)]["blocked_by"])

    def close(self, number, reason="completed"):
        def work(m):
            m["issues"][str(number)].update(state="closed", state_reason=reason)
        self.gh.mutate(work)


class TrainMergeTests(World):
    def test_the_train_merge_of_a_task_removes_it_from_the_issues_it_blocked(self):
        gh = self.gh
        def write_status(_, project, item, field, name):
            number = next(n for n, row in gh.model()["project"]["items"].items() if row["id"] == item)
            gh.set_status(number, name)
            return name
        run = SimpleNamespace(call=lambda *args: query(list(args)), config=SimpleNamespace(ready="Ready", merged="Merged", done="Done"),
                              tools=SimpleNamespace(status_write=SimpleNamespace(write_status=write_status)), gh=None)
        reconcile_verified_merge(TrainTracker(run, "PVT_1", {"name": "Status"}), "I_1", verified=True)
        self.assertEqual((self.blocked_by(2), self.blocked_by(3)), ([], [4]))


class MergedCloseTests(World):
    def test_closing_the_issue_of_a_merged_task_removes_its_links(self):
        self.close(1)
        merged_close.LAST.clear(); merged_close.SEEN.clear()
        state = dict(project="o/r", tasks={"1": dict(stage="complete", publication=dict(pr=10))})
        channel = SimpleNamespace(store=Mock(read=lambda: (0, state)), enabled=lambda: True, cfg=dict(worktree="/w"))
        for now in (1000, 1000 + 2000):
            merged_close.sweep(channel, clock=lambda now=now: now, out=self.said.append, binding=dict(slug="o/r"),
                               read=lambda state, rows: {1: (10, "a" * 40)}, close=lambda *a: None, settle=lambda *a: None)
        self.assertEqual((self.blocked_by(2), self.blocked_by(3)), ([], [4]))


class ManualMergeTests(World):
    def test_a_manually_merged_task_that_is_landed_releases_the_issues_it_blocked(self):
        head, merge, tip = "a" * 40, "b" * 40, "c" * 40
        self.close(1)
        config = dict(slug="o/r", branch="main", project=dict(tracker=dict(doneStatus="Done"), train=dict(mergedStatus="Merged")))
        proof = dict(tasks=[dict(issue=1, node="I_1")], merge=merge, branch="main", tip=tip)
        state = dict(owner=dict(machine="mac"), project="o/r", epoch=2, actions={})
        store = Mock()
        store.read.return_value = ("revision", state)
        row = dict(id="item", content=dict(id="I_1"), status=dict(name="Merged"))
        with patch("kit.runtime.manual_merge.inspect_manual_merge", return_value=proof), patch(
                "kit.runtime.manual_merge.project_items", return_value=("board", 2, [row], None)):
            import_landed_task(store, "mac", config, 1, 7, head)
        self.assertEqual((self.blocked_by(2), self.blocked_by(3)), ([], [4]))


class SweepTests(World):
    def setUp(self):
        super().setUp()
        self.module = links()
        self.module.LAST.clear(); self.module.SAID.clear()
        state = dict(project="o/r", tasks={})
        self.channel = SimpleNamespace(store=Mock(read=lambda: (0, state)), enabled=lambda: True, cfg=dict(worktree="/w"))
        self.now = 1000

    def run_sweep(self, advance=400):
        self.now += advance
        return self.module.sweep(self.channel, clock=lambda: self.now, out=self.said.append, binding=dict(slug="o/r"))

    def test_a_link_left_from_before_to_a_completed_blocker_is_removed_and_said_once(self):
        self.close(1)
        self.run_sweep()
        self.assertEqual((self.blocked_by(2), self.blocked_by(3)), ([], [4]))
        self.assertEqual(self.said, ["Issue #2: blocked-by #1 removed: #1 is merged/closed as completed",
                                     "Issue #3: blocked-by #1 removed: #1 is merged/closed as completed"])

    def test_a_link_to_an_open_issue_is_never_removed(self):
        self.run_sweep()
        self.assertEqual((self.blocked_by(2), self.blocked_by(3), self.blocked_by(5)), ([1], [1, 4], [4]))
        self.assertEqual(self.said, [])

    def test_a_blocker_closed_as_not_planned_is_released_like_a_completed_one(self):
        self.close(4, "not_planned")
        self.run_sweep()
        self.assertEqual((self.blocked_by(3), self.blocked_by(5)), ([1], []))
        self.assertEqual(self.said, ["Issue #3: blocked-by #4 removed: #4 is closed as not planned",
                                     "Issue #5: blocked-by #4 removed: #4 is closed as not planned"])

    def test_a_failed_write_is_not_raised_and_is_retried_on_the_next_sweep(self):
        self.close(1)
        self.gh.fault("(?s)POST graphql .*removeBlockedBy", times=1)
        self.run_sweep()
        self.assertEqual((self.blocked_by(2), self.blocked_by(3)), ([1], [4]))   # one failed, the other written
        self.run_sweep()
        self.assertEqual((self.blocked_by(2), self.blocked_by(3)), ([], [4]))
        self.assertEqual(len([line for line in self.said if "removed" in line]), 2)

    def test_it_reads_no_oftener_than_every_300_seconds_and_an_idle_sweep_writes_and_says_nothing(self):
        self.run_sweep()
        self.gh.clear_log()
        self.assertEqual(self.run_sweep(advance=100), [])
        self.assertEqual(self.gh.log(), [])
        self.run_sweep()
        self.assertEqual((self.gh.writes(), self.said), ([], []))

    def sweep_reading(self, change):
        """Run the sweep with the kit's real GitHub read, but the answer to the open-issues page altered by `change`."""
        def read(argv):
            found = query(argv)
            if any("issues(states:OPEN" in part for part in argv):
                change(found)
            return found
        self.now += 400
        return self.module.sweep(self.channel, clock=lambda: self.now, out=self.said.append, binding=dict(slug="o/r"), read=read)

    def test_an_answer_with_no_repository_is_a_failed_read_that_removes_nothing_and_is_tried_again(self):
        self.close(1)
        self.assertEqual(self.sweep_reading(lambda found: found["data"].update(repository=None)), [])
        self.assertEqual((self.blocked_by(2), self.blocked_by(3)), ([1], [1, 4]))
        self.assertEqual(len(self.said), 1)
        self.assertEqual(self.run_sweep(), [(2, 1), (3, 1)])

    def test_a_null_node_beside_a_closed_blocker_is_skipped_and_the_valid_link_is_still_removed(self):
        self.close(1)
        def spoil(found):
            nodes = found["data"]["repository"]["issues"]["nodes"]
            nodes.insert(0, None)
            for node in nodes:
                if node and node["number"] == 2:
                    node["blockedBy"]["nodes"].insert(0, None)
        self.assertEqual(self.sweep_reading(spoil), [(2, 1), (3, 1)])
        self.assertEqual((self.blocked_by(2), self.blocked_by(3)), ([], [4]))


if __name__ == "__main__":
    unittest.main()
