"""An idle lead's seat goes to the queue within a minute where nothing outside the process is waited for, and a rest ends when the
Task's own state changes.

A lead whose Task waits for the process (a stage it carries, a gate outside the team, files the process sends) has nothing to do:
the seat's bound is the minute its terminal must stand still (LEAD_STILL) and no longer. A yielded Task rests so the queue and
selection have the seat first; the rest ends when the Task's state changes, whatever kind of yield it was, and the Task is back in
the slot queue in the same pass."""
import unittest

from kit.runtime import director, seat_yield
from test_seat_yield import NOW, seated

STEP = "the process holds this step and a change of the Task's state ends the wait"


def yielded(kind, **task):
    state = seated(**task)
    record = state["tasks"]["7"]
    record.update(slotEpoch=1, slotWait=NOW - 400, slotYielded=NOW - 400, criteria=["AC1"], stage="development")
    record["seatYields"] = [dict(at=NOW - 400, kind=kind, mark=seat_yield.mark(state, 7), step=STEP, reason="yielded", blockers=[])]
    state["actions"].pop("lead")
    state["issueTeams"] = {}
    return state


def asked(state, now):
    return director.slot_queue(state, now)


class MinuteBoundTests(unittest.TestCase):
    def lead_still(self, bound, seconds):
        state = seated()
        lead = state["actions"]["lead"]
        return seat_yield.due(state, lead, "step", NOW - seconds, NOW, NOW - seconds, bound=bound, ends=[])

    def test_a_seat_the_process_holds_the_next_move_for_is_given_up_after_the_minute_its_lead_stood_still(self):
        for name in ("PROCESS_AFTER", "FINISHED_AFTER", "FILES_AFTER"):
            with self.subTest(name):
                bound = getattr(seat_yield, name)
                self.assertLessEqual(bound, seat_yield.LEAD_STILL)
                self.assertFalse(self.lead_still(bound, seat_yield.LEAD_STILL - 1))
                self.assertTrue(self.lead_still(bound, seat_yield.LEAD_STILL + 1))

    def test_the_yield_says_a_minute_and_not_zero_minutes(self):
        self.assertIn("1 idle minute:", seat_yield.reason("step", seat_yield.PROCESS_AFTER))
        self.assertIn("15 idle minutes:", seat_yield.reason("step"))


class RestEndsWithTheStateTests(unittest.TestCase):
    def test_a_task_rests_while_nothing_about_it_changed_and_is_queued_in_the_same_pass_the_wait_ends_whatever_the_yield(self):
        for kind in ("owed", "held", "process", "refused", "files"):
            with self.subTest(kind):
                state = yielded(kind)
                self.assertTrue(seat_yield.resting(state, 7, NOW - 399) or kind == "files", kind)
                state["tasks"]["7"]["correction"] = "c" * 64       # the Task's state changed
                self.assertFalse(seat_yield.resting(state, 7, NOW - 399), kind)
                self.assertIn(7, asked(state, NOW - 399), kind)

    def test_a_rest_by_the_clock_alone_still_ends_for_a_yield_with_no_change(self):
        state = yielded("owed")
        self.assertTrue(seat_yield.resting(state, 7, NOW - 400 + seat_yield.REST - 1))
        self.assertFalse(seat_yield.resting(state, 7, NOW - 400 + seat_yield.REST))


if __name__ == "__main__":
    unittest.main()
