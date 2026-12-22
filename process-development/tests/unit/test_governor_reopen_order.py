"""A Governor case put again after an outage is the newest case of its Task, like one reserved just now.

Other cases of the Task settle while the provider is down. The case that is tried again goes to the end of the stage's
list and meets the check `reserve` makes (the one before it must be settled), so nothing else is reserved for the Task
while the try is under way and the context names the case that was ruled last."""
import runtime_loaded  # noqa: F401
import unittest
from unittest.mock import Mock

from kit.runtime import adjudication as adj
from kit.runtime.context import recovery_brief
from kit.runtime.dispatch import Refused, acknowledge, reopen, reserve, settle
from test_comment_rounds import BINDING
from test_governor_outage_epoch import ReopenedCaseFixture


class ReopenedCaseOrderTests(ReopenedCaseFixture):
    def outage_with_other_cases_settled(self):
        self.drive(99, 3, step=10 ** 5)  # three failed tries: the case's action is settled without a ruling
        row = [row for row in self.state["actions"].values() if row.get("stage") == "governor"][-1]
        for index in range(2):  # other Governor cases of the Task settle while the provider is down
            other = reserve(self.store.state, 1, "governor", "other%d" % index, 1, new_governor_measurement=True)
            acknowledge(self.store.state, other["id"], 1, "g")
            settle(self.store.state, other["id"], 1, "approved")
        return row

    def test_a_reserve_for_the_task_while_the_reopened_case_is_under_way_is_refused_as_after_any_reservation(self):
        row = self.outage_with_other_cases_settled()
        reopen(self.store.state, row["id"], 1)
        with self.assertRaisesRegex(Refused, "prior delivery needs reconciliation"):
            reserve(self.store.state, 1, "governor", "concurrent", 1, new_governor_measurement=True)

    def test_the_case_ruled_after_an_outage_is_the_one_the_context_names_for_the_task(self):
        row = self.outage_with_other_cases_settled()
        case = [key for key, value in self.store.state["governorCases"].items() if value == row["id"]][0]
        reopen(self.store.state, row["id"], 1)
        acknowledge(self.store.state, row["id"], 1, "governor-executor")
        settle(self.store.state, row["id"], 1, "approved")
        self.assertIn(case, [found["id"] for found in recovery_brief(self.store.state)["governor_cases"]])

    def test_a_try_again_is_refused_while_a_later_case_of_the_task_is_not_settled(self):
        row = self.outage_with_other_cases_settled()
        reserve(self.store.state, 1, "governor", "unsettled", 1, new_governor_measurement=True)
        with self.assertRaisesRegex(Refused, "prior delivery needs reconciliation"):
            reopen(self.store.state, row["id"], 1)


class TryAgainWhileAnotherCaseIsOpenTests(ReopenedCaseFixture):
    def test_a_pass_that_finds_another_case_of_the_task_unsettled_waits_for_it_and_neither_asks_nor_fails(self):
        self.drive(99, 4, step=10 ** 5)
        reserve(self.store.state, 1, "governor", "unsettled", 1, new_governor_measurement=True)
        evaluate = Mock()
        _, state = self.store.read()
        adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), evaluate, clock=lambda: 10 ** 9, binding=lambda cfg: BINDING)
        self.assertFalse(evaluate.called)
        self.assertEqual(self.task["stage"], "adjudicate-delivery-gate")


if __name__ == "__main__":
    unittest.main()
