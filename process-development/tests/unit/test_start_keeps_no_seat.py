"""A Task's start does not depend on its seat: a yield does not undo it, and a recorded start ends the rest."""
import copy
import unittest

from kit.runtime import seat_yield
from kit.runtime.dispatch import Refused
from kit.runtime.task_publication import RecordMoved, TaskPublication


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 0, copy.deepcopy(self.state)


def waiting():
    """A Task at development that gave up its seat thirty idle minutes into waiting for its start."""
    state = dict(project="o/r", epoch=1, owner=dict(machine="m", terminal="t0"), actions={}, stages={}, issueTeams={},
                 migrationInventory={}, landedTasks={},
                 tasks={"7": dict(stage="development", approvedPlan="p", active=None, launchAdmission=dict(requiresStart=True))})
    return state


def yielded(state, at):
    record = state["tasks"]["7"]
    record.update(slotWait=at, slotYielded=at,
                  seatYields=[dict(at=at, kind="held", step="await-task-start", mark=seat_yield.mark(state, 7), lead="l")])
    return state


class StartKeepsNoSeat(unittest.TestCase):
    def test_a_seat_given_up_during_the_start_does_not_undo_it_and_real_changes_still_do(self):
        read = waiting()
        store = Store(copy.deepcopy(read))
        fence = TaskPublication(dict(witness="/nonexistent/head"), store, lambda: True)._fence(read, "7", read["tasks"]["7"])
        yielded(store.state, 100)
        store.state["tasks"]["7"]["dispatchWait"] = dict(kind="gate", reason="awaiting the start", since=100, at="dispatch")
        self.assertEqual(fence()[1]["tasks"]["7"]["slotWait"], 100)
        store.state["tasks"]["7"]["approvedPlan"] = "q"
        with self.assertRaisesRegex(Refused, "Task record moved") as moved:
            fence()
        self.assertIsInstance(moved.exception, RecordMoved)
        # A Task that is gone, or a broker that no longer owns the project, is a loss and not a move.
        store.state["owner"] = dict(machine="other", terminal="t9")
        with self.assertRaisesRegex(Refused, "lost its current task or owner") as lost:
            fence()
        self.assertNotIsInstance(lost.exception, RecordMoved)

    def test_a_recorded_start_ends_the_rest_of_a_task_that_yielded_to_wait_for_it(self):
        import time
        from kit.runtime import places
        state = yielded(waiting(), int(time.time()) - 60)
        self.assertEqual(places.line_up(state), [])                 # it rests: the queue does not hold it
        state["tasks"]["7"]["started"] = dict(plan="p", head="h")
        self.assertEqual(places.line_up(state), [7])


if __name__ == "__main__":
    unittest.main()
