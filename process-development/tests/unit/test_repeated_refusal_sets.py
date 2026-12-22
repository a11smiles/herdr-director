"""Nothing new said and nothing cleared: the refusals of a turn are compared as a set with those of the turns before it."""
import unittest

from kit.runtime.stop_rulings import RESUME_TURNS
from test_repeated_refusal import refused_task
from test_repeated_refusal_compare import told, verdict
from test_stop_rulings import harness, ruled

A, B, C = "successor resources differ from the recorded scope decision", "the revision omits 1 required probe: ios-run", "the plan names no owner for the migration"


class RefusalSetTests(unittest.TestCase):
    def test_two_refusals_that_alternate_for_three_turns_hold_the_stop_at_the_third(self):
        self.assertEqual(verdict(self, A, B, A), (0, True))
        self.assertEqual(verdict(self, A, B, A, B, A, B), (0, True), "ten live turns alternated like this")

    def test_two_turns_are_held_only_when_they_ended_on_the_same_refusals(self):
        self.assertEqual(verdict(self, A, B), (1, False))
        self.assertEqual(verdict(self, [A, B], [B, A]), (0, True))
        self.assertEqual(verdict(self, [A, B], A), (1, False))

    def test_a_new_refusal_is_progress_and_a_delivered_turn_ends_the_run(self):
        self.assertEqual(verdict(self, A, B, C), (1, False))
        self.assertEqual(verdict(self, A, B, [A, C]), (1, False))
        cfg, store = harness(self, refused_task("", "", "", ""))
        told((cfg, store), A, B, A, A)
        store.state["actions"]["rf3"]["disposition"] = "approved"
        self.assertEqual((len(ruled(cfg, store, RESUME_TURNS)), store.state["tasks"]["7"]["stage"] != "owner-decision"), (1, True))


if __name__ == "__main__":
    unittest.main()
