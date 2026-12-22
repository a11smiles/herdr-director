"""The plan goes back to its architect once for a head: the same stop again on that head cannot reach the architect a second time."""
import unittest

from kit.runtime.stop_rulings import HOLD, PRODUCT, RESUME_TURNS
from test_plan_operation_bounds import review_again
from test_plan_operation_return import ISSUE, RETURN, stop, world
from test_stop_rulings import ruled


class OnceTests(unittest.TestCase):
    def test_after_the_plan_was_corrected_the_same_stop_on_the_same_head_is_not_offered_the_return_again(self):
        cfg, store = world(self)
        stop(cfg, store)
        ruled(cfg, store, RETURN, closure="Correct operation O2.")
        _, state = store.read()
        task = state["tasks"][str(ISSUE)]
        task.pop("planReturn")
        task.update(approvedPlan="n" * 64, candidatePlan="n" * 64)
        store.append(store.read()[0], state)
        review_again(cfg, store)
        stop(cfg, store, review="rev-2")
        seen = ruled(cfg, store, RETURN)
        self.assertEqual(seen[0]["options"], [RESUME_TURNS, PRODUCT, HOLD])
        self.assertNotEqual(store.read()[1]["tasks"][str(ISSUE)]["stage"], "plan")

    def test_a_return_ruled_where_none_is_offered_for_the_head_is_the_ordinary_ruling(self):
        cfg, store = world(self)
        stop(cfg, store)
        _, state = store.read()
        state["tasks"][str(ISSUE)]["planOperation"] = dict(head="a" * 40)
        store.append(store.read()[0], state)
        self.assertEqual(ruled(cfg, store, RESUME_TURNS)[0]["options"], [RESUME_TURNS, PRODUCT, HOLD])


if __name__ == "__main__":
    unittest.main()
