"""A repeated gate stop whose resume was already tried on the head, while the plan can still be returned for it, is put to the Governor once more."""
import unittest

from kit.runtime.stop_rulings import HOLD, PRODUCT, RESUME_TURNS
from test_plan_operation_identity import reworded, stop_again
from test_plan_operation_return import HEAD, ISSUE, RETURN, stop, world
from test_stop_rulings import ruled

AGAIN = ["G12 — the filtered test command still exits 1 on coverage."]


def resumed_and_found_again(self):
    cfg, store = world(self)
    stop(cfg, store)
    ruled(cfg, store, RESUME_TURNS, closure="Correct the operation within the code.")
    reworded(cfg, store, AGAIN)
    return cfg, store, stop_again(cfg, store, HEAD)


class ReaskTests(unittest.TestCase):
    def test_the_bound_puts_the_remaining_choices_to_the_governor_once_while_the_plan_can_be_returned(self):
        cfg, store, task = resumed_and_found_again(self)
        self.assertFalse(task["ownerDecision"].get("defect"))
        seen = ruled(cfg, store, RETURN, closure="Operation O2 cannot exit 0 under the global threshold; correct it.")
        self.assertEqual(seen[0]["options"], [RETURN, PRODUCT, HOLD])
        self.assertIn("already", seen[0]["question"])
        self.assertEqual(store.read()[1]["tasks"][str(ISSUE)]["stage"], "plan")

    def test_after_that_one_case_the_same_stop_rests_as_a_process_defect(self):
        cfg, store, _ = resumed_and_found_again(self)
        ruled(cfg, store, HOLD, closure="The process cannot pass this operation.")
        reworded(cfg, store, ["G12 / the filtered test command exits 1 at this head."])
        task = stop_again(cfg, store, HEAD)
        self.assertEqual((task["ownerDecision"]["defect"], ruled(cfg, store, HOLD)), (True, []))


if __name__ == "__main__":
    unittest.main()
