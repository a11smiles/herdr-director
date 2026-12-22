"""After the process closes a merged Task's issue, its status is written Merged by the train's own rules."""
import unittest

from kit.runtime import merged_status
from test_merged_status import BINDING

AUTO = "github-project-automation"

BINDING = dict(BINDING)
BINDING["project"] = dict(BINDING["project"], train=dict(mergedStatus="Merged", readyStatus="Ready"))


class SettleClosedTests(unittest.TestCase):
    def settle(self, status, writer, landed=True):
        wrote, said = [], []
        merged_status.settle_closed(BINDING, {}, 5, 50, {}, said.append,
                                    read=lambda s, rows, f: {5: (landed, [("it", "P", 7, status, writer)])},
                                    write=lambda *a: wrote.append(a) or "Merged", fields=lambda p, n: ("F", {"Merged": "O"}))
        return wrote, said

    def test_a_ready_status_is_written_merged(self):
        for status, writer in (("Ready", "a11smiles"), ("Ready", AUTO)):
            with self.subTest(status=status):
                self.assertEqual(len(self.settle(status, writer)[0]), 1)

    def test_an_owners_done_merged_or_other_status_and_an_unmerged_pull_request_are_left(self):
        for status, writer, landed in (("Done", "a11smiles", True), ("Done", AUTO, True), ("Merged", AUTO, True), ("In progress", "x", True), ("Ready", "x", False)):
            with self.subTest(status=status, landed=landed):
                self.assertEqual(self.settle(status, writer, landed), ([], []))


if __name__ == "__main__":
    unittest.main()
