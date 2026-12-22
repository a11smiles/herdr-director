"""A release's allowance only ever gives a Task more room: a Task that had spent little is braked no sooner than without it."""
import unittest
from unittest.mock import patch

from kit.runtime import spend_brake


def state(turns, rulings):
    acts = {str(n): dict(issue=7, stage="development", reservedAt=100 + n) for n in range(turns)}
    return dict(project="p", actions=acts,
                tasks={"7": dict(stage="development", governorRulings=[dict(at=100 + n, choice="x") for n in range(rulings)])})


class GrantFloor(unittest.TestCase):
    def test_a_task_granted_early_is_braked_at_the_full_bound_and_not_at_half_of_it(self):
        with patch.object(spend_brake, "kit_release", return_value="kit2"):
            world = state(3, 1)
            task = world["tasks"]["7"]
            self.assertTrue(spend_brake.grant(world, 7, 1000, task))
            task["governorRulings"] += [dict(at=2000 + n, choice="x") for n in range(6)]
            self.assertIsNone(spend_brake.cause(world, "7"), "7 rulings are within the bound of 12")
            world["actions"].update({"t%d" % n: dict(issue=7, stage="development", reservedAt=3000 + n) for n in range(20)})
            self.assertIsNone(spend_brake.cause(world, "7"), "23 turns are within the bound of 40")
            task["governorRulings"] += [dict(at=4000 + n, choice="x") for n in range(5)]
            self.assertIn("12 Governor rulings", spend_brake.cause(world, "7"))
