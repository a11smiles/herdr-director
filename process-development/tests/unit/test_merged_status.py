"""Done is the owner's status: the process never rewrites it, whoever the board names as the value's creator."""
import unittest

from kit.runtime import merged_status

BINDING = dict(project=dict(tracker=dict(number=7, statusField="Status", doneStatus="Done"),
                            train=dict(mergedStatus="Merged", readyStatus="Ready")))


class MergedStatusTests(unittest.TestCase):
    def correct(self, status, writer, also=("Ready",), back="Merged"):
        writes, said = [], []

        def write(project, item, field, option, name):
            writes.append((item, option))
            return back
        done = merged_status.correct(5, ("item5", "P", 7, status, writer), BINDING, {}, said.append, write,
                                     lambda project, name: ("F", {"Merged": "O"}), also=also)
        return done, writes, said

    def test_a_done_is_never_rewritten_whoever_the_board_names_as_its_creator(self):
        for writer in ("github-project-automation", "a11smiles", None):
            for also in ((), ("Ready",), ("Ready", "Done")):
                with self.subTest(writer=writer, also=also):
                    self.assertEqual(self.correct("Done", writer, also), (False, [], []))
        self.assertFalse(hasattr(merged_status, "sweep"))

    def test_a_ready_status_of_a_merged_task_is_written_merged_and_any_other_status_is_left(self):
        self.assertEqual(self.correct("Ready", "a11smiles"),
                         (True, [("item5", "O")], ["Status of #5 set to Merged: its change merged"]))
        for status in ("Merged", "In Progress", "Todo", None):
            with self.subTest(status=status):
                self.assertEqual(self.correct(status, "a11smiles"), (False, [], []))

    def test_a_write_that_reads_back_another_status_is_said_and_not_counted(self):
        done, writes, said = self.correct("Ready", "a11smiles", back="Ready")
        self.assertFalse(done)
        self.assertIn("could not be corrected", said[0])


if __name__ == "__main__":
    unittest.main()
