"""A spent Governor budget over many passes: the gate is not asked, the Task is corrected, and nothing closes unread."""
import runtime_loaded  # noqa: F401
import unittest
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj
from kit.runtime.dispatch import BudgetExhausted, acknowledge, reserve, settle
from test_adjudication_routes import GateFixture
from test_comment_rounds import BINDING
from test_standing_chain import ChainFixture


class SpentBudgetManyPassesTests(GateFixture):
    def test_twenty_passes_with_a_spent_budget_never_ask_the_governor_and_the_task_goes_to_a_developer_correction_turn(self):
        for index in range(5):
            other = reserve(self.store.state, 1, "governor", "pre%d" % index, 1, new_governor_measurement=True)
            acknowledge(self.store.state, other["id"], 1, "g")
            settle(self.store.state, other["id"], 1, "approved")
        self.gate()
        evaluate = Mock()
        for turn in range(20):
            _, state = self.store.read()
            if state["tasks"]["1"]["stage"] == "adjudicate-delivery-gate":
                with patch("builtins.print"):
                    adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), evaluate, clock=lambda turn=turn: 10 ** 6 + 60 * turn)
        task = self.store.state["tasks"]["1"]
        self.assertFalse(evaluate.called)
        self.assertEqual((task["stage"], task["correction"], "gateDecision" in task), ("development", self.digest, False))
        self.assertNotIn(task["stage"], ("ready", "done", "closed", "delivered"))


class SpentBudgetCommentRoundTests(ChainFixture):
    def passes(self, rows, earlier=0, standing=0, count=10):
        """`earlier` rounds of other findings, `standing` answers of `rows`, then a round of `rows`; the budget is spent at every pass.
        What happened: (times the Governor was asked, comments closed, the decision's round)."""
        for index in range(earlier):
            self.prior(self.rows("ABCDEFGH"[index]), times=1, key="p%d" % index)
        if standing:
            self.prior(rows, times=standing)
        decision = self.decide(rows)["gateDecision"]
        self.task.update(stage="adjudicate-delivery-gate", gateDecision=decision)
        asked = []

        def spent(*arguments, **keywords):
            asked.append(1)
            raise BudgetExhausted("governor")

        with patch.object(adj, "decide_case", side_effect=spent), patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)) as closed, \
                patch("builtins.print"):
            for turn in range(count):
                _, state = self.store.read()
                if "gateDecision" not in state["tasks"]["1"] or state["tasks"]["1"]["stage"] != "adjudicate-delivery-gate":
                    break
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda turn=turn: 10 ** 6 * (turn + 1),
                                    binding=lambda cfg: BINDING)
        return len(asked), closed.call_count, decision["round"]

    def test_an_ordinary_round_the_kit_puts_to_the_governor_goes_to_the_developer_after_one_ask_with_no_comment_closed(self):
        self.assertEqual(self.passes(self.rows("Z"), earlier=3), (1, 0, 4))
        self.assertEqual(self.task["stage"], "development")
        self.assertEqual([(row.get("unruled"), row.get("bound")) for row in self.task["commentCases"]], [(True, None)])

    def test_an_automated_round_past_the_round_limit_is_closed_by_the_limit_without_asking_the_governor_whatever_its_budget(self):
        self.assertEqual(self.passes(self.rows("Z"), earlier=6), (0, 1, 7))
        self.assertEqual(self.task["stage"], "verify-task-completion")
        self.assertTrue(self.task["commentCases"][-1]["bound"])

    def test_a_standing_finding_at_or_under_the_round_limit_goes_to_the_developer_after_one_ask_and_is_never_held(self):
        for earlier, round_number in ((0, 4), (1, 5)):
            with self.subTest(round=round_number):
                self.assertEqual(self.passes(self.rows("F"), earlier=earlier, standing=3), (1, 0, round_number))
                self.assertEqual(self.task["stage"], "development")
                self.assertFalse((self.task.get("gateDecision") or {}).get("held"))
                self.setUp()


if __name__ == "__main__":
    unittest.main()
