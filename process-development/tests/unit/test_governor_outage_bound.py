"""A Governor that cannot be reached is asked again with a growing wait, never for ever and never one journal row a try.

A provider outage is retried every 600 seconds, the wait doubling to 3600, and recovers by itself when the provider is
back. After six failures running the process says once, as a process defect, which finding is waiting and how the last
try failed, and keeps asking at the longest wait. A command that exits, a timeout and a failure of the operating system are
outages, asked again for ever. An answer that is the same unreadable text each time will not change by being asked again: three of them
running hold the gate as a settled non-ruling is held. A spent budget is held at once. However many tries, the journal
holds the last try and its count, not a settled action for each."""
import runtime_loaded  # noqa: F401
import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj
from kit.runtime.dispatch import BudgetExhausted
from test_comment_rounds import BINDING
from test_standing_hold import SETTLED, StandingHoldFixture

DOWN = dict(route="owner", reason="governor invocation failed", diagnostic=dict(kind="timeout", seconds=120))
UNREADABLE = dict(route="owner", reason="governor invocation failed", diagnostic=dict(kind="invalid-response", boundary="evaluate"))
RULED = dict(route="implement", choice="answer-with-reason", criterion="AC1", closure="RULING")


class OutageFixture(StandingHoldFixture):
    def start(self):
        standing = self.rows("F")
        self.prior(standing)
        self.prior(self.rows("Q"), times=2, key="q")
        self.task.update(stage="adjudicate-delivery-gate", gateDecision=self.decide(standing)["gateDecision"])

    def run_for(self, outcomes, passes, step):
        """`passes` passes `step` seconds apart; the Governor answers each ask with the next of `outcomes` (the last repeats)."""
        self.start()
        asked, log, rulings = [], io.StringIO(), iter(outcomes)
        last = [None]

        def governor(*arguments, **keywords):
            asked.append(1)
            last[0] = next(rulings, last[0])
            if isinstance(last[0], Exception):
                raise last[0]
            return last[0]

        with patch.object(adj, "decide_case", side_effect=governor), patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)), \
                redirect_stderr(log):
            for turn in range(passes):
                _, state = self.store.read()
                if "gateDecision" not in state["tasks"]["1"] or state["tasks"]["1"]["stage"] != "adjudicate-delivery-gate":
                    break
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda turn=turn: 10 ** 6 + step * turn,
                                    binding=lambda cfg: BINDING)
        return len(asked), log.getvalue()


class OutageWaitTests(OutageFixture):
    def test_forty_passes_a_minute_apart_ask_the_governor_a_bounded_number_of_times(self):
        asked, _ = self.run_for([DOWN], 40, 60)
        self.assertGreaterEqual(asked, 3)
        self.assertLessEqual(asked, 3)
        self.assertEqual(self.task["stage"], "adjudicate-delivery-gate")

    def test_the_wait_doubles_from_ten_minutes_to_an_hour_and_stays_there_while_the_provider_is_down(self):
        asked, _ = self.run_for([DOWN], 400, 60)   # 400 minutes: asks at 0, 10, 30, 70, 130, 190, 250, 310, 370
        self.assertEqual(asked, 9)

    def test_a_provider_that_comes_back_after_an_outage_rules_and_the_gate_moves_on(self):
        asked, log = self.run_for([DOWN, DOWN, DOWN, RULED], 400, 60)
        self.assertEqual(asked, 4)
        self.assertNotEqual(self.task["stage"], "adjudicate-delivery-gate")
        self.assertNotIn("process defect", log)


class OutageDefectTests(OutageFixture):
    def test_six_failures_running_say_once_which_finding_waits_and_how_the_last_try_failed_and_the_asking_goes_on(self):
        asked, log = self.run_for([DOWN], 400, 60)
        self.assertEqual(log.count("process defect"), 1, log)
        self.assertIn("F.yml", log)
        self.assertIn("timeout", log)
        self.assertEqual(self.task["stage"], "adjudicate-delivery-gate")
        self.assertGreater(asked, adj.OUTAGE_DEFECT)

    def test_five_failures_say_nothing_yet(self):
        _, log = self.run_for([DOWN, DOWN, DOWN, DOWN, DOWN, RULED], 400, 60)
        self.assertNotIn("process defect", log)


class DeterministicFailureTests(OutageFixture):
    def test_the_same_unreadable_answer_three_times_running_holds_the_gate_said_once(self):
        asked, log = self.run_for([UNREADABLE], 40, 10 ** 5)
        self.assertEqual(asked, 3)
        self.assertNotEqual(self.task["stage"], "adjudicate-delivery-gate")
        self.assertEqual(log.count(adj.GATE_HELD[0]) + log.count("one correction turn"), 1, log)

    def test_a_timeout_is_a_transport_fault_and_is_never_held_for_being_the_same(self):
        asked, _ = self.run_for([DOWN], 40, 10 ** 5)
        self.assertEqual(asked, 40)

    def test_failures_that_differ_are_not_the_same_failure(self):
        other = dict(UNREADABLE, diagnostic=dict(kind="invalid-response", boundary="other"))
        asked, _ = self.run_for([UNREADABLE, other, UNREADABLE, other, UNREADABLE, other, SETTLED], 40, 10 ** 5)
        self.assertEqual(asked, 7)


class SpentBudgetTests(OutageFixture):
    def test_a_spent_budget_holds_a_standing_finding_on_the_first_ask_without_waiting(self):
        asked, log = self.run_for([BudgetExhausted("governor")], 5, 1)
        self.assertEqual(asked, 1)
        self.assertNotEqual(self.task["stage"], "adjudicate-delivery-gate")
        self.assertEqual(log.count(adj.GATE_HELD[0]) + log.count("one correction turn"), 1, log)


class OutageJournalTests(OutageFixture):
    """The real Governor case, its provider failing every try: one settled action, counted, not one for each try."""

    def test_many_failed_tries_leave_one_governor_action_with_its_count_and_last_failure(self):
        self.start()

        def down(packet):
            raise subprocess.TimeoutExpired(["governor"], 120)

        with patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)), redirect_stderr(io.StringIO()):
            for turn in range(30):
                _, state = self.store.read()
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), down, clock=lambda turn=turn: 10 ** 6 + 4000 * turn,
                                    binding=lambda cfg: BINDING)
        governor = [row for row in self.state["actions"].values() if row.get("stage") == "governor"]
        self.assertLessEqual(len(governor), adj.GATE_CASES + 1)
        last = max(governor, key=lambda row: row.get("attempts", 1))
        self.assertGreaterEqual(last.get("attempts", 1), 20)
        self.assertEqual(last["diagnostic"], dict(kind="timeout", seconds=120))
        self.assertEqual(self.task["stage"], "adjudicate-delivery-gate")


if __name__ == "__main__":
    unittest.main()
