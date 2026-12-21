"""A write scope that overlaps a Task under work is an ordinary wait on that Task, never a process defect."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import admission, issue_team
from kit.runtime.dispatch import new_state
from kit.runtime.foresee import waiting


def overlapping():
    """Task 123 is to develop files that Task 456, which is under work, writes."""
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="m", terminal="t1"))
    claim = dict(launchAdmission=dict(writeFiles=["a.ts"], hotFiles=[]))
    state["tasks"] = {"123": dict(stage="development", active=None, slotEpoch=1, scope_evidence="e", **claim),
                      "456": dict(stage="development", active="x", slotEpoch=1, scope_evidence="e", **claim)}
    return state


class FileOverlapWaitTests(unittest.TestCase):
    def test_the_task_that_writes_the_same_files_is_named_and_the_wait_ends_when_it_leaves_development(self):
        state = overlapping()
        self.assertEqual(admission.overlap_holder(state, 123), 456)
        rows = {row["issue"]: row for row in waiting(state, 100)}
        self.assertEqual((rows[123]["who"], rows[123]["reason"]), ("Task #456", "waits for Task #456, whose work writes the same files"))
        self.assertNotEqual(rows[456]["who"], "Task #123")
        state["tasks"]["456"]["stage"] = "complete"
        self.assertIsNone(admission.overlap_holder(state, 123))
        self.assertNotEqual({row["issue"]: row for row in waiting(state, 100)}[123]["who"], "Task #456")

    def test_a_refused_development_dispatch_for_that_overlap_names_the_task_and_is_no_defect(self):
        channel = SimpleNamespace(cfg=dict(targets=dict(development={})))
        state = overlapping()
        state["tasks"]["123"]["stage"] = "development"
        with patch("kit.runtime.director_channel.dispatch_refusal", lambda *args: "write scope overlaps task #456"):
            wait = issue_team.admission_wait(channel, state, 123, "development", "developer")
        self.assertEqual((wait["owedBy"], wait["fileHolder"]), ("Task #456", 456))
        self.assertIn("waits for Task #456, whose work writes the same files", wait["reason"])
        with patch("kit.runtime.director_channel.dispatch_refusal", lambda *args: "the review receipt is missing"):
            other = issue_team.admission_wait(channel, state, 123, "development", "developer")
        self.assertNotIn("fileHolder", other)


if __name__ == "__main__":
    unittest.main()
