"""A standing finding past the round limit whose Governor case ends without a ruling is held, never put again for ever.

A provider that did not answer is asked again when it is back (the kit's uncounted retry). A budget that is spent, or a
case settled without a ruling for another reason, is held the way a gate whose stage spent its turns is held: said once,
and visible as the Task's own wait."""
import runtime_loaded  # noqa: F401
import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from kit.runtime import adjudication as adj
from kit.runtime.dispatch import BudgetExhausted
from test_comment_rounds import BINDING
from test_standing_chain import ChainFixture

SETTLED = dict(route="owner", reason="governor answer refused: no citation")
PASSES = 40


class StandingHoldFixture(ChainFixture):
    def run_passes(self, outcome):
        """40 passes over a standing finding past the limit, the Governor ending every case with `outcome`: (asked, log)."""
        standing = self.rows("F")
        self.prior(standing)
        self.prior(self.rows("Q"), times=2, key="q")
        decision = self.decide(standing)["gateDecision"]
        self.task.update(stage="adjudicate-delivery-gate", gateDecision=decision)
        asked, log = [], io.StringIO()

        def governor(*arguments, **keywords):
            asked.append(1)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with patch.object(adj, "decide_case", side_effect=governor), patch("kit.runtime.stop_rulings.close_comment", Mock(return_value=True)), \
                redirect_stderr(log):
            for turn in range(PASSES):
                _, state = self.store.read()
                if "gateDecision" not in state["tasks"]["1"] or state["tasks"]["1"]["stage"] != "adjudicate-delivery-gate":
                    break
                adj.adjudicate_gate(self.cfg, self.store, state, 1, Mock(), Mock(), clock=lambda turn=turn: 10 ** 6 * (turn + 1),
                                    binding=lambda cfg: BINDING)
        return len(asked), log.getvalue()

    def assert_held_once(self, asked, log):
        self.assertLessEqual(asked, adj.GATE_CASES)
        self.assertNotEqual(self.task["stage"], "adjudicate-delivery-gate")
        self.assertFalse([row for row in self.task.get("commentCases", []) if row.get("bound")])
        self.assertEqual(log.count(adj.GATE_HELD[0]) + log.count("one correction turn"), 1, log)


class StandingPastTheLimitIsHeldTests(StandingHoldFixture):
    def test_a_spent_governor_budget_holds_a_standing_finding_past_the_limit_after_the_kits_cases(self):
        self.assert_held_once(*self.run_passes(BudgetExhausted("governor")))

    def test_a_case_settled_without_a_ruling_holds_a_standing_finding_past_the_limit_after_the_kits_cases(self):
        self.assert_held_once(*self.run_passes(SETTLED))

    def test_a_provider_that_did_not_answer_is_asked_again_every_pass_and_nothing_is_held(self):
        asked, log = self.run_passes(dict(route="owner", reason="governor invocation failed"))
        self.assertEqual(asked, PASSES)
        self.assertEqual(self.task["stage"], "adjudicate-delivery-gate")


if __name__ == "__main__":
    unittest.main()
