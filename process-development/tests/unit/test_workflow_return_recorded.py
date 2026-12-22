import unittest

from kit.runtime.dispatch import new_state
from kit.runtime.workflow import authorize_draft, begin_task, owed_draft_cause


class RegisteredBeforeTheRecordTests(unittest.TestCase):
    """A Task registered again before the kit kept what a return took away: its row has no record of the return, only its history."""

    def setUp(self):
        self.state = new_state("project")
        self.state["epoch"] = 1
        begin_task(self.state, 31, ["AC-1"])
        self.task = self.state["tasks"]["31"]

    def turn(self, stage, name, **fields):
        row = dict(id=name, issue=31, stage=stage, cause="initial", ordinal=1, epoch=1, status="settled", disposition="approved")
        row.update(fields)
        self.state["actions"][name] = row
        self.state["stages"].setdefault(f"31/{stage}", []).append(name)

    def cause(self):
        return owed_draft_cause(self.state, 31)

    def draft(self):
        return authorize_draft(self.state, 31, 1)

    def test_a_row_with_a_delivered_draft_but_no_plan_is_owed_a_new_draft_not_refused(self):
        self.turn("refinement", "d1", plan="p1")
        self.turn("plan", "r1", plan="p1")
        self.assertEqual(self.cause(), "reregistered/1")
        self.assertEqual(self.draft()["cause"], "reregistered/1")

    def test_a_first_draft_that_was_not_delivered_is_still_retried_as_the_same_draft(self):
        self.turn("refinement", "d1", disposition="not-delivered", status="settled")
        self.assertEqual(self.cause(), "initial")
        self.assertEqual(self.draft()["cause"], "transport-retry/d1")


if __name__ == "__main__":
    unittest.main()
