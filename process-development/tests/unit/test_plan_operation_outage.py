"""The one bounded re-ask of a repeated gate stop is spent only by a decision: a Governor outage or a refused answer leaves it to be asked again."""
import unittest
from unittest.mock import Mock, patch

from kit.runtime import stop_rulings
from kit.runtime.stop_rulings import HOLD, PRODUCT, RESUME_TURNS
from test_plan_operation_reask import AGAIN, resumed_and_found_again
from test_plan_operation_identity import reworded, stop_again
from test_plan_operation_return import HEAD, ISSUE, RETURN
from test_stop_rulings import ruled

OPTIONS = [RETURN, PRODUCT, HOLD]


def own(store):
    return store.read()[1]["tasks"][str(ISSUE)]


class OutageTests(unittest.TestCase):
    def test_a_governor_outage_on_the_reask_leaves_it_to_be_asked_again(self):
        cfg, store, _ = resumed_and_found_again(self)

        def down(case):
            raise OSError("provider unreachable")

        with patch("builtins.print"):
            stop_rulings.rule(cfg, store, Mock(), evaluate=down, clock=lambda: 20 + stop_rulings.RETRY)
        self.assertFalse(own(store)["ownerDecision"].get("defect"))
        seen = ruled(cfg, store, RETURN, closure="Operation O2 cannot exit 0; correct it.", now=20 + 3 * stop_rulings.RETRY)
        self.assertEqual(seen[0]["options"], OPTIONS)
        self.assertEqual(own(store)["stage"], "plan")

    def test_an_answer_that_was_not_offered_leaves_the_reask_to_be_asked_again(self):
        cfg, store, _ = resumed_and_found_again(self)
        ruled(cfg, store, RESUME_TURNS, closure="Fix the code.")
        self.assertFalse(own(store)["ownerDecision"].get("defect"))
        seen = ruled(cfg, store, RETURN, closure="Operation O2 cannot exit 0; correct it.", now=20 + 3 * stop_rulings.RETRY)
        self.assertEqual(seen[0]["options"], OPTIONS)
        self.assertEqual(own(store)["stage"], "plan")

    def test_a_decision_on_the_reask_spends_it(self):
        cfg, store, _ = resumed_and_found_again(self)
        ruled(cfg, store, HOLD, closure="The process cannot pass this operation.")
        reworded(cfg, store, ["G12 / the filtered test command exits 1 at this head."])
        task = stop_again(cfg, store, HEAD)
        self.assertEqual((task["ownerDecision"]["defect"], ruled(cfg, store, HOLD)), (True, []))


if __name__ == "__main__":
    unittest.main()
