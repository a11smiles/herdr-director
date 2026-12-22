"""Two refusals compare equal only when they say the same thing: the full text, with only whole git shas, digests and times
left out; and the refusals are the ones the worker receipts really keep."""
import unittest

from kit.runtime import worker_receipts
from kit.runtime.stop_rulings import RESUME_TURNS
from test_repeated_refusal import OMITS, refused_task
from test_stop_rulings import harness, ruled


def told(cfg_store, *texts):
    """Each turn's refusals as the broker's receipt handling records them (worker_receipts.remember_refusal)."""
    store = cfg_store[1]
    for number, group in enumerate(texts, 1):
        for text in (group if isinstance(group, (list, tuple)) else [group]):
            worker_receipts.remember_refusal(store, f"rf{number}", text)


def verdict(test, *texts):
    """The ruling on a stop after refinement turns refused for these texts (a list is every refusal of one turn)."""
    cfg, store = harness(test, refused_task(*[""] * len(texts)))
    told((cfg, store), *texts)
    seen = ruled(cfg, store, RESUME_TURNS)
    return len(seen), store.state["tasks"]["7"]["ownerDecision"].get("defect", False) if store.state["tasks"]["7"]["stage"] == "owner-decision" else False


class ComparisonTests(unittest.TestCase):
    def test_the_same_refusal_recorded_by_the_worker_receipts_on_two_turns_holds_the_stop(self):
        self.assertEqual(verdict(self, OMITS, OMITS), (0, True))

    def test_file_names_that_differ_only_by_a_long_hex_name_are_different_refusals(self):
        self.assertEqual(verdict(self, "draft adds migrations/0123456789abcdef.sql", "draft adds migrations/fedcba9876543210.sql"), (1, False))

    def test_ids_that_differ_only_by_a_long_number_are_different_refusals(self):
        self.assertEqual(verdict(self, "probe 202612210001 is missing", "probe 202612210002 is missing"), (1, False))

    def test_refusals_that_differ_only_after_the_six_hundredth_character_are_different(self):
        self.assertEqual(verdict(self, OMITS + " " + "x" * 700 + " first", OMITS + " " + "x" * 700 + " second"), (1, False))


if __name__ == "__main__":
    unittest.main()
