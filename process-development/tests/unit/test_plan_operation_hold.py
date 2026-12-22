"""A Governor hold on a repeated-delivery-gate stop is forwarded as more turns and is counted as those turns for the same stop."""
import unittest

from kit.runtime.stop_rulings import HOLD
from test_plan_operation_identity import reworded, stop_again
from test_plan_operation_return import HEAD, ISSUE, stop, world
from test_stop_rulings import ruled


def returned_already(store):
    """The plan was already returned for this head, so the only way on for the stop is more turns."""
    _, state = store.read()
    state["tasks"][str(ISSUE)]["planOperation"] = dict(head=HEAD)
    store.append(store.read()[0], state)


class HoldTests(unittest.TestCase):
    def test_a_hold_forwarded_as_more_turns_makes_the_same_stop_again_a_defect_rather_than_a_second_case(self):
        cfg, store = world(self)
        returned_already(store)
        stop(cfg, store)
        ruled(cfg, store, HOLD, closure="The process cannot pass this operation.")
        row = store.read()[1]["tasks"][str(ISSUE)]["governorRulings"][-1]
        self.assertEqual((row["heldAsDefect"] is not None, row.get("repeatedGate", {}).get("head")), (True, HEAD))
        reworded(cfg, store, ["G12 — the filtered test command still exits 1 on coverage."])
        task = stop_again(cfg, store, HEAD)
        self.assertEqual((task["ownerDecision"]["defect"], ruled(cfg, store, HOLD)), (True, []))


if __name__ == "__main__":
    unittest.main()
