"""A merged Task whose issue stays open is closed by the process (never Done), and a disabled "Item closed" workflow is said once."""
import unittest
from types import SimpleNamespace

from kit.runtime import merged_close
from test_refused_handoff import Store


def channel(state):
    return SimpleNamespace(store=Store(state), enabled=lambda: True, cfg=dict(worktree="/w"))


class MergedCloseTests(unittest.TestCase):
    def setUp(self):
        for table in (merged_close.LAST, merged_close.SEEN, merged_close.SAID):
            table.clear()
        self.state = dict(project="o/r", landedTasks={"8": dict(record=dict(closedByOwner=1), status="closed-by-owner")},
                          tasks={"7": dict(stage="complete", publication=dict(pr=70, merged=False)),
                                 "8": dict(stage="done", publication=dict(pr=80)),
                                 "9": dict(stage="development", publication=dict(pr=90))})
        self.said, self.closed = [], []

    def run_at(self, now, *, open_issues=(7,), workflows=None):
        return merged_close.sweep(channel(self.state), clock=lambda: now, out=self.said.append, binding=dict(),
                                  read=lambda state, rows: {n: (rows[n], "a" * 40) for n in rows if n in open_issues},
                                  workflows=lambda b: {"Item closed": True} if workflows is None else workflows,
                                  close=lambda *a: self.closed.append(a))

    def test_an_issue_open_past_the_bound_after_its_merge_is_closed_with_a_comment_naming_the_merge(self):
        self.assertEqual(self.run_at(1000), [])
        self.assertEqual(self.run_at(1000 + 600), [])          # inside the bound: nothing
        self.assertEqual(self.run_at(1000 + 1900), [7])
        self.assertEqual(self.closed, [(dict(), 7, 70, "a" * 40)])
        self.assertIn("Merged Task #7", self.said[0])
        self.assertNotIn(8, [row[1] for row in self.closed])  # closed by the owner: not a train merge

    def test_an_idle_pass_says_and_writes_nothing(self):
        self.run_at(1000, open_issues=())
        self.said.clear()
        self.assertEqual(self.run_at(1000 + 4000, open_issues=()), [])
        self.assertEqual((self.said, self.closed), ([], []))

    def test_a_disabled_item_closed_workflow_is_said_once(self):
        self.run_at(1000, open_issues=(), workflows={"Item closed": False})
        self.run_at(1000 + 4000, open_issues=(), workflows={"Item closed": False})
        self.assertEqual(len([line for line in self.said if "Item closed" in line]), 1)


if __name__ == "__main__":
    unittest.main()
