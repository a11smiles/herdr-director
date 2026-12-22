"""A Requirement's correction turn that no worker delivered is sent again after a growing wait, never releases a gap, and says so.

Live shape: the business analyst's worker stopped (its session ended) or was ended for its refused receipt before any
correction was delivered. Nothing was said about the Requirement, so its Tasks stay held; the next attempt follows a wait
(at once, then 60, 120, 240 ... 1800 seconds), a fault naming the Requirement, the count and the next attempt is raised from
the third turn in a row and clears when a turn delivers. A turn that delivered and was refused is no such turn: it counts
against the bounds exactly as before."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import io
import time
import unittest
from unittest.mock import patch

from kit.runtime import idle_worker, lingering_sessions, requirement_correction as rc, requirement_drive as drive, wait_faults
from test_requirement_correction import CorrectionCase, verdict

WAITS = (0, 60, 120, 240, 480, 960, 1800)
HOURS = 3


class StoppedCase(CorrectionCase):
    def setUp(self):
        super().setUp()
        patcher = patch("kit.runtime.prior_work.clock", lambda: self.now, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def prime(self):
        """A second turn under the same text: the first was settled with nothing usable, then the Task's text changed."""
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.settle(None, disposition="interrupted")
        self.step()
        self.bodies[601] = self.bodies[601] + "\nNote.\n"
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.assertEqual(len(self.sent), 2)

    def row(self):
        return self.store.state["requirementCorrections"]["32"]

    def turn(self):
        state = self.store.state
        return state["actions"][self.row()["action"]]

    def stop(self):
        """The worker of the open turn stopped: the process ends the turn as idle_worker does."""
        row = self.turn()
        if row["status"] != "settled":
            row.update(status="acknowledged", terminal="t9")
            idle_worker.end_turn(self.store.state, row, self.now, False)
            return True
        return False

    def pass_(self):
        self.step()
        return self.step(verdict())

    def undelivered_faults(self):
        return [f for f in wait_faults.faults(self.store.state, [], self.now) if f["issue"] == 32 and "turn" in f["text"]
                and "delivering" in f["text"]]


class BackoffTests(StoppedCase):
    def test_a_single_stopped_worker_costs_no_wait_the_next_pass_sends_a_fresh_turn(self):
        self.prime()
        self.stop()
        self.pass_()
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.undelivered_faults(), [])

    def test_three_hours_of_a_worker_that_stops_at_once_follow_the_backoff_hold_the_tasks_and_say_the_fault_every_pass(self):
        self.prime()
        start, stops, launches, held = self.now, 0, [0], []
        said = []
        while self.now - start < HOURS * 3600:
            sent = len(self.sent)
            held.append(self.pass_())
            if len(self.sent) != sent:
                launches.append(self.now - start)
            if self.stop():
                stops += 1
            found = self.undelivered_faults()
            said.append((stops, len(found)))
            if stops >= 3:
                self.assertEqual(len(found), 1, f"after {stops} stopped turns at +{self.now - start}")
                text = found[0]["text"]
                last = self.turn()["settledAt"]
                for part in ("Requirement #32", f"{stops} turns", "its Tasks stay held",
                             time.strftime("%H:%M:%S", time.gmtime(last + WAITS[min(stops - 1, len(WAITS) - 1)]))):
                    self.assertIn(part, text)
            else:
                self.assertEqual(found, [])
            self.now += 10
        self.assertEqual(launches, [0, 10, 70, 190, 430, 910, 1870, 3670, 5470, 7270, 9070])
        self.assertEqual(set(held), {rc.CORRECTING})
        row = self.row()
        self.assertNotIn("faultIssues", row)
        self.assertEqual(self.store.state["tasks"], {"157": dict(stage="qa")})
        self.assertNotIn("could not be sent", self.out.getvalue())
        self.assertNotIn("Process defect", self.out.getvalue())
        self.assertGreaterEqual(row["undelivered"], 3)
        # every dispatch is kept: the stall reader measures from the first of the standing review
        self.assertEqual(len(row["dispatches"]), len(launches) + 1)
        self.assertEqual(row["dispatches"][0], 100)

    def test_a_requirement_whose_text_changes_after_every_stopped_turn_follows_the_same_backoff_and_fault(self):
        self.prime()
        start, stops, launches, said = self.now, 0, [0], []
        while self.now - start < HOURS * 3600:
            sent = len(self.sent)
            self.pass_()
            if len(self.sent) != sent:
                launches.append(self.now - start)
            if self.stop():
                stops += 1
                self.bodies[601] = self.bodies[601] + "\nNote %d.\n" % stops
            found = self.undelivered_faults()
            said.append(len(found))
            self.assertEqual(len(found), 1 if stops >= 3 else 0, f"after {stops} stopped turns at +{self.now - start}")
            self.now += 10
        self.assertEqual(launches, [0, 10, 70, 190, 430, 910, 1870, 3670, 5470, 7270, 9070])
        self.assertGreaterEqual(self.row()["undelivered"], 3)
        self.assertNotIn("Process defect", self.out.getvalue())

    def test_a_turn_that_delivers_clears_the_fault_and_restarts_the_count(self):
        self.prime()
        for _ in range(4):
            self.stop()
            self.now += 1000
            self.pass_()
        self.stop()
        self.assertEqual(len(self.undelivered_faults()), 1)
        self.now += 5000
        self.pass_()
        self.settle(None, disposition="revision-required")
        self.pass_()
        self.assertEqual(self.undelivered_faults(), [])
        self.assertEqual(self.row()["undelivered"], 0)


class DeliveredTurnTests(StoppedCase):
    def test_a_turn_ended_for_its_refused_receipt_was_delivered_and_counts_against_the_bounds_as_before(self):
        self.prime()
        row = self.turn()
        row.update(status="acknowledged", terminal="t9", receiptRefusal=dict(reason="criteria differ", count=3, at=self.now))
        lingering_sessions.end_turn(self.store.state, row, self.now, "its receipt was refused 3 times")
        self.pass_()
        self.pass_()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("could not be sent to the business analyst", self.out.getvalue())
        self.assertIn("faultIssues", self.row())
        self.assertEqual(self.row().get("undelivered", 0), 0)
        self.assertEqual(self.undelivered_faults(), [])

    def test_an_idle_worker_that_stopped_after_a_refused_settle_was_delivered_and_counts_as_before(self):
        self.prime()
        row = self.turn()
        row.update(status="acknowledged", terminal="t9", receiptRefusal=dict(reason="criteria differ", count=1, at=self.now))
        idle_worker.end_turn(self.store.state, row, self.now, False)
        self.pass_()
        self.pass_()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("faultIssues", self.row())

    def test_an_answer_the_analyst_was_never_given_is_no_try_at_it(self):
        self.prime()
        for _ in range(4):
            self.stop()
            self.now += 1000
            self.pass_()
        self.assertEqual(self.row()["rulingTries"], {"518": 2})
        self.assertNotIn("Process defect", self.out.getvalue())


    def test_a_delivered_dispatch_in_the_same_second_as_a_lost_one_still_counts_as_the_last_delivered_one(self):
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.stop()                                   # the first turn is lost
        self.step()
        self.bodies[601] = self.bodies[601] + "\nNote.\n"
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.settle(None, disposition="revision-required")   # the second, sent in the same second, is delivered
        self.step()
        self.bodies[601] = self.bodies[601] + "\nNote again.\n"
        self.assertEqual(self.step(verdict()), rc.CORRECTING)
        self.stop()                                   # the third is lost
        self.step()
        row = self.row()
        self.assertEqual(row["dispatches"], [100, 100, 100])
        self.assertEqual(row["at"], 100, "the second dispatch was delivered; the first and third were lost")
        self.assertEqual(len(self.counted_now()), 1)

    def counted_now(self):
        from kit.runtime.undelivered import counted
        return counted(self.row(), self.now, 86400)


class DriverTests(StoppedCase):
    def test_the_backlog_drive_sends_each_fresh_turn_when_its_wait_is_up_at_every_bound_of_its_loop(self):
        self.prime()
        memory, start, launches = {}, self.now, []
        binding = dict(slug="o/r", root=".", project=dict(tracker=dict(requirementCoverage=True)))
        step = lambda cfg, store, binding, requirement, anchor, enabled, capacity: self.pass_()
        while self.now - start < HOURS * 3600:
            sent = len(self.sent)
            drive.drive(self.cfg, self.store, binding, lambda: True, None, memory=memory, review=lambda *a: dict(requirement=32),
                        clock=lambda: self.now, out=io.StringIO(), step=step)
            if len(self.sent) != sent:
                launches.append(self.now - start)
            self.stop()
            self.now += 15
        self.assertEqual(launches, [15, 75, 195, 435, 915, 1875, 3675, 5475, 7275, 9075])


if __name__ == "__main__":
    unittest.main()
