"""A refusal the worker corrected in the same turn (the turn was approved) is no repeated refusal and no kept defect."""
import unittest

from kit.runtime.stop_rulings import HOLD, RESUME_TURNS
from test_repeated_refusal import OMITS, refused_task
from test_stop_rulings import harness, ruled


class DeliveredTurnTests(unittest.TestCase):
    def test_a_turn_refused_once_corrected_and_approved_is_not_a_repeated_refusal(self):
        state = refused_task(OMITS, OMITS)
        state["actions"]["rf2"]["disposition"] = "approved"
        cfg, store = harness(self, state)
        seen = ruled(cfg, store, RESUME_TURNS)
        task = store.state["tasks"]["7"]
        self.assertEqual((len(seen), task["governorRulings"][-1]["choice"], task["stage"] != "owner-decision"), (1, RESUME_TURNS, True))

    def test_a_governor_hold_about_something_else_after_a_corrected_turn_goes_forward_as_installed(self):
        state = refused_task("the data the broker requires is missing from the grant")
        state["actions"]["rf1"]["disposition"] = "approved"
        cfg, store = harness(self, state)
        ruled(cfg, store, HOLD, closure="Something else entirely is broken.")
        task = store.state["tasks"]["7"]
        self.assertEqual((task["governorRulings"][-1]["choice"], task["stage"] != "owner-decision", len(store.state.get("incidentalFindings", {}))),
                         (RESUME_TURNS, True, 1))


if __name__ == "__main__":
    unittest.main()
