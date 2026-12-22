"""End to end: a Done is never rewritten, and Merged is written only when the train merges (scripts/train-promote.py with
runtime/train_tracker.py and runtime/backlog.py), against the GitHub stub with a real git origin.

The board is the one GitHub keeps: the `creator` of every status value is the project's automation (its first writer),
whoever wrote the value last. The owner sets Done before, during and after the merge."""
import io
import json
import runpy
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import unittest

from kit.runtime import train_tracker, settings
from tests.e2e_project import AUTOMATION, SCRIPTS, TrainBoard



class Promote(TrainBoard):
    def status_writes(self):
        return [w for w in self.writes() if w[0] == "MUTATION" and "updateProjectV2ItemFieldValue" in w[1]]

    def test_the_train_merge_writes_merged_on_ready_tasks_and_never_on_a_done_the_owner_set_before(self):
        train, members = self.board()
        self.gh.set_status(4, "Done")                       # the owner closes Task 4 by hand before the merge
        code, out = self.promote(train)
        self.assertEqual(code, 0, out)
        self.assertEqual([self.status(n) for n in (3, 4, 5)], [("Merged", AUTOMATION), ("Done", AUTOMATION), ("Merged", AUTOMATION)])
        written = [w[2]["variables"]["item"] for w in self.status_writes()]
        self.assertNotIn("PVTI_4", written)
        self.assertEqual(sorted(written), ["PVTI_3", "PVTI_5"])
        self.assertEqual([w[0] if w[0] != "MUTATION" else w[1] for w in self.writes()],
                         ["PR EDIT", "PR READY", "PR MERGE", "updateProjectV2ItemFieldValue", "removeBlockedBy",
                          "updateProjectV2ItemFieldValue"])
        self.assertEqual(self.status(1)[0], "In Progress")       # a Requirement with an unmerged Task is not rolled up
        self.assertEqual(self.status(2)[0], "Ready")
        self.assertIn("left at Done", out)

    def test_a_done_the_owner_sets_while_the_merge_is_under_way_is_left_and_the_dependent_is_released(self):
        train, members = self.board()
        self.gh.on(r"gh pr merge", status=(3, "Done"))      # the owner sets Done on Task 3 as the merge is requested
        code, out = self.promote(train)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.status(3), ("Done", AUTOMATION))
        self.assertNotIn("PVTI_3", [w[2]["variables"]["item"] for w in self.status_writes()])
        self.assertEqual(self.gh.model()["issues"]["6"]["blocked_by"], [])
        self.assertEqual([w for w in self.writes() if w[0] == "MUTATION" and w[1] == "removeBlockedBy"][0][2]["variables"].keys(),
                         {"source", "target"})

    def test_a_done_the_owner_sets_after_the_merge_survives_a_rerun_of_the_reconcile(self):
        train, members = self.board()
        code, out = self.promote(train)
        self.assertEqual((code, self.status(5)), (0, ("Merged", AUTOMATION)), out)
        self.gh.set_status(5, "Done")
        before = len(self.status_writes())
        code, out = self.promote(train, "--reconcile-only")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.status(5), ("Done", AUTOMATION))
        self.assertEqual(len(self.status_writes()), before)
        self.assertEqual(self.status(3), ("Merged", AUTOMATION))

    def finished_board(self, requirement_status):
        train, members = self.board()
        self.gh.mutate(lambda m: m["issues"].pop("6"))
        self.gh.mutate(lambda m: m["project"]["items"].pop("6"))
        self.gh.set_status(2, requirement_status, by=AUTOMATION)
        return train

    def test_the_parents_of_merged_tasks_are_rolled_up_to_merged_when_the_process_put_them_where_they_are(self):
        train = self.finished_board("In Progress")
        code, out = self.promote(train)
        self.assertEqual(code, 0, out)
        self.assertEqual([self.status(n)[0] for n in (2, 1)], ["Merged", "Merged"])

    def test_a_requirement_the_owner_set_to_done_is_not_rewritten_by_the_rollup(self):
        train = self.finished_board("Done")
        code, out = self.promote(train)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.status(2), ("Done", AUTOMATION))
        self.assertNotIn("PVTI_2", [w[2]["variables"]["item"] for w in self.status_writes()])

    def test_nothing_is_written_to_the_board_before_the_train_merges(self):
        train, members = self.board()
        self.gh.fault(r"gh pr merge", status=1)
        code, out = self.promote(train)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.status_writes(), [])
        self.assertEqual([self.status(n)[0] for n in (3, 4, 5)], ["Ready"] * 3)


if __name__ == "__main__":
    unittest.main()
