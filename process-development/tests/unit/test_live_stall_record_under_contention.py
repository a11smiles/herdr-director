"""A finished measurement of a Task's pull request is recorded even when other writers keep moving the journal.

Live shape: a Task at its completion check whose hosted checks were green for forty minutes kept the recorded answer
'waits for hosted checks'. Each pass measured it again (a clone, a read of the pull request), lost the race for the
journal twelve times in a row in `_record`, raised 'PR publication readback needs journal reconciliation' and threw the
measurement away; the same line was said again only half an hour later. Nothing owed any reconciliation: the step
gave up one try short of landing."""
import runtime_loaded  # noqa: F401
import copy
import unittest
from unittest.mock import patch

from kit.runtime import task_publication
from kit.runtime.journal import Conflict


class BusyJournal:
    """Other writers move the journal under every write but the `free`-th."""

    def __init__(self, state, free):
        self.state, self.free, self.writes = state, free, 0

    def read(self):
        return ("tip%d" % self.writes, copy.deepcopy(self.state))

    def append(self, tip, live):
        self.writes += 1
        if self.writes < self.free:
            raise Conflict("moved")
        self.state = live


def turn_for(store):
    _, live = store.read()
    task = live["tasks"]["101"]
    from types import SimpleNamespace
    return SimpleNamespace(key="101", task=task, fence=store.read, measured_tip=None)


class RecordUnderContentionTests(unittest.TestCase):
    def record(self, free):
        store = BusyJournal(dict(tasks={"101": dict(stage="verify-task-completion", completionCheck=dict(next="await-task-checks"))}), free)
        publisher = object.__new__(task_publication.TaskPublication)
        publisher.store = store
        with patch.object(task_publication.time, "sleep"):
            publisher._record(turn_for(store), dict(completionCheck=dict(next="complete")))
        return store

    def test_a_write_that_wins_on_the_thirteenth_try_is_recorded(self):
        self.assertEqual(self.record(13).state["tasks"]["101"]["completionCheck"], dict(next="complete"))

    def test_a_write_that_wins_on_the_fortieth_try_is_recorded(self):
        self.assertEqual(self.record(40).state["tasks"]["101"]["completionCheck"], dict(next="complete"))

    def test_a_write_that_wins_on_the_twelfth_try_is_recorded(self):
        self.assertEqual(self.record(12).state["tasks"]["101"]["completionCheck"], dict(next="complete"))


if __name__ == "__main__":
    unittest.main()
