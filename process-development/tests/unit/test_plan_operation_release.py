"""A repeated-delivery-gate stop held as a process defect is examined again when a new kit release runs."""
import unittest
from unittest.mock import patch

from kit.runtime import kit_refresh
from kit.runtime.stop_rulings import RESUME_TURNS
from test_plan_operation_hold import returned_already
from test_plan_operation_identity import reworded, stop_again
from test_plan_operation_return import HEAD, ISSUE, stop, world
from test_stop_rulings import ruled


class ReleaseTests(unittest.TestCase):
    def test_a_new_kit_release_puts_the_held_repeated_stop_to_the_governor_again_and_the_same_release_does_not(self):
        cfg, store = world(self)
        returned_already(store)
        with patch.object(kit_refresh, "manifest", return_value=("kit1", {})):
            stop(cfg, store)
            ruled(cfg, store, RESUME_TURNS, closure="Correct the operation within the code.")
            reworded(cfg, store, ["G12 — the filtered test command still exits 1 on coverage."])
            self.assertTrue(stop_again(cfg, store, HEAD)["ownerDecision"]["defect"])
            self.assertEqual(ruled(cfg, store, RESUME_TURNS, now=30), [])
        with patch.object(kit_refresh, "manifest", return_value=("kit2", {})):
            seen = ruled(cfg, store, RESUME_TURNS, now=40)
        self.assertEqual(len(seen), 1, "the release re-examined the stop and the Governor was asked afresh")
        self.assertEqual(store.read()[1]["tasks"][str(ISSUE)]["stage"], "development")


if __name__ == "__main__":
    unittest.main()
