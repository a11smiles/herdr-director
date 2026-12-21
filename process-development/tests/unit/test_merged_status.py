"""A Task the train merged reads Merged, not the Done the project's own workflow wrote when its issue closed."""
import unittest

from kit.runtime import merged_status

AUTO = merged_status.PROJECT_AUTOMATION
TRACKER = dict(number=7, statusField="Status", doneStatus="Done")
BINDING = dict(project=dict(tracker=TRACKER, train=dict(mergedStatus="Merged")))


class Channel:
    cfg = dict(worktree="/w")

    def __init__(self, count=3):
        tasks = {str(n): dict(stage="complete", publication=dict(pr=100 + n)) for n in range(1, count + 1)}
        tasks["99"] = dict(stage="plan")
        self.store = self
        self.state = dict(project="a/b", tasks=tasks)

    def read(self):
        return 0, self.state

    def enabled(self):
        return True


class Board:
    """The project's items by issue: (landed, status, writer); records every write."""

    def __init__(self, rows):
        self.rows, self.writes, self.reads = rows, [], []

    def read(self, state, issues, field):
        self.reads.append(sorted(issues))
        return {n: (self.rows[n][0], [("item%d" % n, "P", 7, self.rows[n][1], self.rows[n][2])]) for n in issues}

    def write(self, project, item, field, option, name):
        self.writes.append(item)
        self.rows[int(item[4:])] = (True, "Merged", "a11smiles")
        return "Merged"


class MergedStatusTests(unittest.TestCase):
    def run_pass(self, board, memory, at, channel=None, say=None):
        return merged_status.sweep(channel or Channel(len(board.rows)), memory, clock=lambda: at, out=(say or [].append),
                                   read=board.read, write=board.write, fields=lambda p, n: ("F", {"Merged": "O"}),
                                   binding=BINDING)

    def test_a_done_the_projects_workflow_wrote_becomes_merged_once_and_an_owners_done_stays(self):
        board = Board({1: (True, "Done", AUTO), 2: (True, "Done", "a11smiles"), 3: (False, "Done", AUTO)})
        said, memory = [], {}
        self.assertEqual(self.run_pass(board, memory, 1000, say=said.append), [1])
        self.assertEqual(board.writes, ["item1"])
        self.assertEqual(said, ["Status of #1 corrected to Merged: the project's own workflow had set Done when the issue closed"])
        self.assertEqual(self.run_pass(board, memory, 1000 + merged_status.EVERY, say=said.append), [])
        self.assertEqual((board.writes, len(board.reads)), (["item1"], 1))

    def test_a_pass_reads_at_most_ten_tasks_and_the_rest_follow_on_later_passes(self):
        board = Board({n: (True, "Done", AUTO) for n in range(1, 33)})
        memory, at, passes = {}, 1000, 0
        while len(board.writes) < 32:
            self.assertLessEqual(len(self.run_pass(board, memory, at)), merged_status.LIMIT)
            at, passes = at + merged_status.EVERY, passes + 1
        self.assertEqual(passes, 4)
        self.assertEqual(self.run_pass(board, memory, at), [])
        self.assertEqual(len(board.writes), 32)

    def test_a_failed_write_is_said_and_a_failed_read_is_made_again_next_pass(self):
        board = Board({1: (True, "Done", AUTO)})
        said, memory = [], {}
        board.write = lambda *args: "Done"
        self.assertEqual(self.run_pass(board, memory, 1000, say=said.append), [])
        self.assertIn("could not be corrected", said[0])
        failing = Board({1: (True, "Done", AUTO)})
        failing.read = lambda *args: (_ for _ in ()).throw(OSError("down"))
        with self.assertRaises(OSError):
            self.run_pass(failing, {}, 1000)
        retry = {}
        with self.assertRaises(OSError):
            self.run_pass(failing, retry, 1000)
        self.assertEqual(retry["read"], {})


if __name__ == "__main__":
    unittest.main()
