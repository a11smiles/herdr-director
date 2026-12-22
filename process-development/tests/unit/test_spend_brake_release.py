"""A Task the kit release lifts out of a process stop gets a further half bound under that release before the spend brake can park it."""
import json
import unittest
from unittest.mock import patch

from kit.runtime import kit_refresh, spend_brake, stop_rulings
from test_stop_rulings import harness, held_ruling, stopped_task


def rulings(task, count, start):
    task["governorRulings"] = [*task.get("governorRulings", []), *[dict(at=start + n, choice="hold") for n in range(count)]]


def lifted_by(case, release):
    """Task 7 with 24 Governor rulings, never braked, held as a refused start; `release` examines it and lifts the stop."""
    cfg, store = harness(case, stopped_task())
    with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
        held_ruling(cfg, store)
    state = store.state
    task = state["tasks"]["7"]
    said = stop_rulings.START_REFUSED + " for 10 minutes (project start command refused Task 7 (exit 3, log aaaa)); no step is left"
    task["ownerDecision"].update(stopped=said, reason=said, stage="development", resume="development")
    task["publicationError"] = dict(stage="development", error="Refused", detail="d", since=5)
    task["governorRulings"] = []
    rulings(task, 24, 100000)
    store.state = state
    with patch.object(kit_refresh, "manifest", return_value=(release, {})):
        probe = json.loads(json.dumps(store.state))
        what = stop_rulings.reexamine(probe, 7, probe["tasks"]["7"], 200000)
    return probe, what


class ReleaseAllowanceTests(unittest.TestCase):
    def test_a_release_that_lifts_the_stop_gives_the_task_a_further_half_bound_before_it_is_braked(self):
        probe, what = lifted_by(self, "kit2")
        self.assertIn("kit release changed", what)
        task = probe["tasks"]["7"]
        self.assertNotEqual(task["stage"], "owner-decision")
        with patch.object(spend_brake, "kit_release", return_value="kit2", create=True):
            self.assertFalse(spend_brake.holds(probe, "7", task), "24 rulings were spent before this release: it gets its attempt")
            rulings(task, 5, 300000)
            self.assertFalse(spend_brake.holds(probe, "7", task), "five more rulings are within the half bound")
            rulings(task, 1, 400000)
            self.assertTrue(spend_brake.holds(probe, "7", task), "the half bound spent under the release brakes it")

    def test_a_second_lift_under_the_same_release_does_not_move_the_baseline_and_a_task_with_no_lift_is_braked_as_before(self):
        probe, _ = lifted_by(self, "kit2")
        task = probe["tasks"]["7"]
        first = dict(task["spendBrake"])
        rulings(task, 3, 300000)
        with patch.object(spend_brake, "kit_release", return_value="kit2", create=True):
            spend_brake.grant(probe, "7", 500000)
        self.assertEqual(task["spendBrake"], first)
        probe2, _ = lifted_by(self, "kit1")
        self.assertNotIn("spendBrake", probe2["tasks"]["7"])
