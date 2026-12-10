import unittest

from kit.runtime.dispatch import BudgetExhausted, new_state, reserve


class ExistingQaHeadBudgetTests(unittest.TestCase):
    def test_changed_head_of_the_same_adopted_pr_gets_qa_within_the_original_five_turn_limit(self):
        state = new_state("example/project")
        state.update(epoch=1, migrationInventory={"413": {"pr": 440}})
        observed = state["migrationInventory"]["413"]
        for turn in range(1, 6):
            head = f"{turn:040x}"
            observed["head"] = head
            cause = "existing-pr-qa/" + str(turn)
            action = reserve(state, 413, "qa", cause, 1, existing_qa=head)
            action.update(existingPr=440, inputHead=head, status="settled", disposition="approved")
            self.assertEqual(action["ordinal"], turn)
            self.assertEqual(reserve(state, 413, "qa", cause, 1, existing_qa=head)["id"], action["id"])
        observed["head"] = "f" * 40
        with self.assertRaises(BudgetExhausted):
            reserve(state, 413, "qa", "existing-pr-qa/six", 1, existing_qa=observed["head"])
