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

    def test_a_resting_task_is_refused_with_the_time_the_rest_ends_not_a_full_project(self):
        said = self.refusal(resting_state(100))
        self.assertNotIn("cap reached", said)
        self.assertRegex(said, r"^Task #5 is resting until \d\d:\d\d:\d\dZ after giving up an idle seat; the queue and selection have the seat first$")
        self.assertNotIn("seats free", said)

    def test_two_refusals_a_minute_apart_say_the_identical_words_and_the_second_is_no_new_hold(self):
        from unittest.mock import patch
        from kit.runtime import dispatch_wait
        state = resting_state(100)
        first_at = time.time()
        with patch("time.time", lambda: first_at):
            first = self.refusal(state)
        with patch("time.time", lambda: first_at + 60):
            second = self.refusal(state)
        self.assertEqual(first, second)
        self.assertTrue(dispatch_wait.note(state, 5, "refused", first, first_at))
        self.assertFalse(dispatch_wait.note(state, 5, "refused", second, first_at + 60))
        self.assertEqual(state["tasks"]["5"]["dispatchWait"]["since"], first_at)


class StaleBlockerTests(unittest.TestCase):
    def place(self, landed):
        from kit.runtime import places
        from kit.runtime.question_hold import blocker_reason
        own = dict(process=True, waitsOnTasks=[3, 4], reason=blocker_reason([3, 4]), at=1)
        state = dict(project="p", epoch=3, owner={}, landedTasks={str(n): dict(status="merged") for n in landed}, stages={}, slotLent={},
                     issueTeams={}, actions={}, tasks={"7": dict(stage="owner-decision", ownerDecision=own, active=None),
                                                       "3": dict(stage="development"), "4": dict(stage="development")})
        return places.task_place(state, 7, seated=set())[1]

    def test_a_wait_report_names_only_the_blockers_not_yet_delivered(self):
        said = self.place([3])
        self.assertNotIn("#3", said)
        self.assertIn("Task #4 blocks it", said)
