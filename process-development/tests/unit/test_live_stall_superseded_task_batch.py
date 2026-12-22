"""A Task batch interrupted after its first Task, whose signed review is then replaced by a new review, does not stay pending.

Live shape: Requirement #101's review proposed a Task for an unowned criterion. The Task was filed on the tracker, which
changed the Requirement, so the process reserved a new review (the old signed assessment stopped being the current one)
before the batch recorded itself complete. From then on every retry said "missing Task filing requires the current signed
Requirement assessment", the batch stayed `pending` for ever, and the filing never stood down for the new review."""
import unittest

import runtime_loaded  # noqa: F401
from kit.runtime import planning_filing
from kit.runtime.dispatch import Refused
import test_planning_filing as base


class SupersededBatchTests(unittest.TestCase):
    setUp = base.PlanningFilingTests.setUp
    run_batch = base.PlanningFilingTests.run_batch

    def test_an_interrupted_batch_whose_review_was_replaced_is_closed_for_the_new_review(self):
        planning_filing.UNFILED.clear()
        self.interrupt = True
        with self.assertRaises(OSError):
            self.run_batch()                       # Task 10 is on the tracker; the batch is recorded pending
        self.assertEqual(self.store.state["plannedTaskBatches"]["2"]["status"], "pending")
        # the Requirement changed (the new Task), so the process reserves its next review: it is the stage's latest turn
        self.store.state["actions"]["newer"] = dict(id="newer", issue=2, status="acknowledged", stage="requirement-review")
        self.store.state["stages"]["2/requirement-review"].append("newer")
        try:
            self.run_batch()
        except Refused as refused:
            self.fail(f"the superseded batch is refused again and again: {refused}")
        self.assertNotEqual(self.store.state["plannedTaskBatches"]["2"]["status"], "pending")


if __name__ == "__main__":
    unittest.main()
