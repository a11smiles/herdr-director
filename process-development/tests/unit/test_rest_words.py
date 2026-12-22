"""A Task resting after an idle yield is refused in words that say so, and a wait report names only undelivered blockers."""
import time
import unittest

from kit.runtime import director, seat_yield
from kit.runtime.broker import CapacityFull


def resting_state(ago):
    now = time.time()
    state = dict(project="p", epoch=3, owner={}, landedTasks={}, stages={}, slotLent={}, issueTeams={}, actions={},
                 tasks={"5": dict(stage="development", slotEpoch=3, slotWait=int(now - ago), slotYielded=int(now - ago), active=None)})
    state["tasks"]["5"]["seatYields"] = [dict(kind="idle", mark=seat_yield.mark(state, 5))]
    return state


class RestWordsTests(unittest.TestCase):
    def refusal(self, state):
        with self.assertRaises(CapacityFull) as caught:
            director.require_slot(state, director.occupied_issues(state, set()), 3, 5)
        return str(caught.exception)

    def test_a_resting_task_is_refused_with_the_rest_and_the_free_seats_named_not_a_full_project(self):
        said = self.refusal(resting_state(100))
        self.assertNotIn("cap reached", said)
        self.assertRegex(said, r"Task #5 is resting (?:199|200) more seconds after giving up an idle seat; seats free 3 of 3")
