"""An existing-PR entry whose development turns were refused in the same words still goes to the Governor: the process
hold for repeated refusals belongs to a Task only."""
import unittest
from unittest.mock import Mock

from kit.runtime import stop_rulings
from kit.runtime.stop_rulings import DISMISS
from test_stop_rulings import ruled, referred_pr

SAID = "gate evidence lacks the typecheck result"


class ExistingPrEntryTests(unittest.TestCase):
    def test_an_entry_refused_twice_in_the_same_words_is_put_to_the_governor_and_not_held_as_a_defect(self):
        cfg, store = referred_pr(self)
        turns = sorted([a for a in store.state["actions"].values() if a.get("issue") == 7 and a.get("stage") == "development"
                        and a.get("status") == "settled"], key=lambda a: (a.get("settledAt") or 0, a.get("ordinal") or 0))
        for turn in turns[-2:]:
            turn.update(lastRefusal=SAID, inputHead=turns[-1].get("inputHead"), previousPlan=turns[-1].get("previousPlan"),
                        disposition="referred-to-owner" if turn is turns[-1] else "interrupted")
        seen = ruled(cfg, store, DISMISS, closure="The description is corrected as its own work.", close=Mock(return_value=True))
        last = stop_rulings.rows(store.state["migrationInventory"]["7"])[-1]
        self.assertEqual((len(seen), bool(last.get("heldAsDefect")), last.get("ruledBy") == "process"), (1, False, False))


if __name__ == "__main__":
    unittest.main()
