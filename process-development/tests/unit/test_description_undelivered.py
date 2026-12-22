"""A Task description rewrite no worker delivered is sent again after a growing wait and is never one of the rewrites that file the Task.

Live shape: the business analyst's worker stopped (idle_worker.end_turn) before it said anything about the description. Nobody
rewrote it, so the Task is not filed for the architect on the strength of rewrites that never happened; the next turn follows the
shared wait (at once, 60, 120, 240 ... seconds) and a fault names the Task from the third turn in a row."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import time
import unittest
from unittest.mock import Mock, patch

from kit.runtime import description_rewrite as dr, idle_worker, lingering_sessions, wait_faults
from kit.runtime.dispatch import Refused
from test_description_rewrite import GOOD, ISSUES, RewriteCase

HOURS = 3


class StoppedCase(RewriteCase):
    def setUp(self):
        super().setUp()
        self.now = 1_000_000
        patcher = patch("kit.runtime.prior_work.clock", lambda: self.now, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ask = Mock()

    def pass_(self):
        try:
            self.step(ask=self.ask)
        except Refused as error:
            return str(error)

    def stop(self, how="idle"):
        state = self.store.state
        row = state["actions"][state["stages"]["480/requirement-review"][-1]]
        if row["status"] == "settled":
            return False
        row.update(status="acknowledged", terminal="t9")
        if how == "idle":
            idle_worker.end_turn(state, row, self.now, False)
        else:
            lingering_sessions.end_turn(state, row, self.now, "its receipt was refused 3 times")
        return True

    def faults(self):
        return [f for f in wait_faults.faults(self.store.state, [], self.now) if f["issue"] == 480 and "delivering" in f["text"]]


class StoppedWorkerTests(StoppedCase):
    def test_one_stopped_worker_files_nothing_for_the_architect_and_the_next_pass_sends_a_fresh_turn(self):
        self.pass_()
        self.stop()
        self.now += 5
        self.assertIn("is rewriting its description", self.pass_())
        self.assertEqual((len(self.sent), self.ask.call_count), (2, 0))

    def test_three_hours_of_a_worker_that_stops_at_once_follow_the_shared_backoff_file_nothing_and_fault_from_the_third(self):
        start, launches, stops = self.now, [], 0
        while self.now - start < HOURS * 3600:
            sent = len(self.sent)
            self.pass_()
            if len(self.sent) != sent:
                launches.append(self.now - start)
            if self.stop():
                stops += 1
            found = self.faults()
            self.assertEqual(len(found), 1 if stops >= 3 else 0, f"after {stops} stopped turns")
            if stops >= 3:
                self.assertIn(f"{stops} turns", found[0]["text"])
                self.assertIn("#480", found[0]["text"])
            self.now += 10
        self.assertEqual(launches, [0, 10, 70, 190, 430, 910, 1870, 3670, 5470, 7270, 9070])
        self.assertEqual(self.ask.call_count, 0)

    def test_only_delivered_rewrites_count_toward_the_two_that_file_the_task_and_a_delivered_one_ends_the_fault(self):
        for _ in range(4):
            self.pass_()
            self.stop()
            self.now += 1000
        self.assertEqual(len(self.faults()), 1)
        for number in (1, 2):
            self.pass_()
            self.settle(dict(task=480, body=GOOD))
            # the editor wrote, but the Task that comes back still fails the same condition
            ISSUES["repos/o/r/issues/480"] = dict(ISSUES["repos/o/r/issues/480"], body="Still no criteria %d." % number)
            self.addCleanup(ISSUES.__setitem__, "repos/o/r/issues/480", dict(ISSUES["repos/o/r/issues/480"], body="Do the export."))
            self.assertEqual((self.faults(), self.ask.call_count), ([], 0), f"after {number} delivered rewrites")
        self.assertIn("2 analyst rewrites did not correct it", self.pass_())
        self.assertEqual(self.ask.call_count, 1)


if __name__ == "__main__":
    unittest.main()
