"""The one-time backfill pages the board and writes Merged over only the Done the project's own workflow wrote on a closed, merged Task."""
import unittest

from kit.runtime import merged_backfill
from test_merged_status import AUTO, BINDING

BINDING = dict(BINDING, slug="a/b")


class Channel:
    def __init__(self):
        self.state, self.store = dict(project="a/b"), self

    def read(self):
        return 0, self.state

    def append(self, tip, state):
        self.state = state

    def enabled(self):
        return True


def row(n, *, kind="Task", state="CLOSED", status="Done", writer=AUTO, merged=True):
    return dict(id="item%d" % n, isArchived=False, status=dict(name=status, creator=dict(login=writer)),
                content=dict(__typename="Issue", number=n, state=state, repository=dict(nameWithOwner="a/b"),
                             issueType=dict(name=kind), closedByPullRequestsReferences=dict(nodes=[dict(merged=merged)])))


class Board:
    def __init__(self, pages):
        self.pages, self.written, self.cursors = pages, [], []

    def page(self, binding, project, cursor):
        self.cursors.append(cursor)
        at = int(cursor or 0)
        return dict(nodes=self.pages[at], pageInfo=dict(hasNextPage=at + 1 < len(self.pages), endCursor=str(at + 1)))

    def write(self, project, item, field, option, name):
        self.written.append(item)
        for page in self.pages:
            for r in page:
                if r["id"] == item:
                    r["status"] = dict(name="Merged", creator=dict(login="a11smiles"))
        return "Merged"


class MergedBackfillTests(unittest.TestCase):
    def go(self, channel, board, memory, at, said):
        return merged_backfill.sweep(channel, memory, clock=lambda: at, out=said.append, page=board.page, project=lambda b: "P",
                                     write=board.write, fields=lambda p, n: ("F", {"Merged": "O"}), binding=BINDING)

    def test_only_a_workflow_done_on_a_closed_merged_task_is_written_and_the_last_page_finishes_it_for_good(self):
        board = Board([[row(1), row(2, writer="a11smiles"), row(3, kind="Requirement"), row(4, kind="Bug"), row(5, kind="Question")],
                       [row(6, state="OPEN"), row(7, merged=False), row(8, status="Ready"), row(9, status="Merged"), row(10)]])
        channel, memory, said = Channel(), {}, []
        self.assertEqual(self.go(channel, board, memory, 1000, said), [1])
        self.assertEqual(channel.state["mergedBackfill"], dict(cursor="1"))
        self.assertEqual(self.go(channel, board, memory, 1000 + 120, said), [10])
        self.assertEqual(channel.state["mergedBackfill"], dict(finished=True))
        self.assertEqual(self.go(channel, board, memory, 1000 + 240, said), [])
        self.assertEqual((board.written, board.cursors), (["item1", "item10"], [None, "1"]))
        self.assertEqual(said[-1], "Board backfill of Merged statuses finished")

    def test_a_page_with_more_than_ten_corrections_is_read_again_from_its_cursor_until_all_are_written(self):
        board = Board([[row(n) for n in range(1, 26)]])
        channel, memory, said, at = Channel(), {}, [], 1000
        counts = []
        for _ in range(3):
            counts.append(len(self.go(channel, board, memory, at, said)))
            at += 120
        self.assertEqual(counts, [10, 10, 5])
        self.assertEqual(board.cursors, [None, None, None])
        self.assertEqual(channel.state["mergedBackfill"], dict(finished=True))

    def test_a_restart_resumes_at_the_kept_cursor_and_a_pass_inside_the_interval_reads_nothing(self):
        board = Board([[row(1)], [row(2)]])
        channel = Channel()
        channel.state["mergedBackfill"] = dict(cursor="1")
        memory, said = {}, []
        self.assertEqual(self.go(channel, board, memory, 1000, said), [2])
        self.assertEqual(self.go(channel, board, memory, 1001, said), [])
        self.assertEqual((board.cursors, board.written), (["1"], ["item2"]))


if __name__ == "__main__":
    unittest.main()
