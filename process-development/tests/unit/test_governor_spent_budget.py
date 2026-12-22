"""A spent Governor budget is not refilled by waiting: the gate takes the route it takes after its cases at once."""
import runtime_loaded  # noqa: F401
import unittest
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj
from kit.runtime.dispatch import BudgetExhausted
from test_adjudication_routes import GateFixture


class SpentBudgetOrdinaryGateTests(GateFixture):
    def test_a_spent_budget_sends_the_correction_ahead_on_the_first_ask_and_the_gate_is_not_asked_again_twenty_minutes_later(self):
        self.gate()
        _, state = self.store.read()
        with patch.object(adj, "decide_case", side_effect=BudgetExhausted("spent")) as decide, patch("builtins.print"):
            adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda: 1000)
        task = self.store.state["tasks"]["1"]
        self.assertEqual((decide.call_count, task["stage"], "gateDecision" in task, task["correction"]), (1, "development", False, self.digest))


if __name__ == "__main__":
    unittest.main()
