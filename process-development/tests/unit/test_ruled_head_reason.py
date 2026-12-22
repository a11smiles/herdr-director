"""A refusal record that lost its reason does not abort the refused hand-off sweep."""
import unittest

from kit.runtime import refused_handoff
from test_refused_handoff import amended, sweep


class AbsentReasonTests(unittest.TestCase):
    def test_a_refusal_with_no_reason_is_neither_stopped_as_uncorrectable_nor_raised_on(self):
        state = amended("x", stage="development")
        state["actions"]["r3"]["receiptRefusal"].pop("reason")
        self.assertEqual(refused_handoff.refused(state)[0]["id"], "r3")
        self.assertFalse(refused_handoff.mistaken(state, state["actions"]["r3"]))
        self.assertFalse(refused_handoff.uncorrectable(dict(worktree="/w"), state["actions"]["r3"]))
        self.assertFalse(sweep(state))


if __name__ == "__main__":
    unittest.main()
