"""A Requirement's correction (or review) turn whose worker stopped is ended after the reminders, like every other review turn.

Live shape: Requirement #101's correction turn (stage requirement-review, a business-analyst worker) was refused twice at
settle, reminded twice, and then stayed `acknowledged` for hours: idle_worker.attend ends only the stages in ENDED and
development, so the Requirement's correction stayed `dispatched`, its Tasks waited, and nobody owned the next step."""
import unittest

import runtime_loaded  # noqa: F401
from kit.runtime import idle_worker
import test_idle_worker as base


STAGE = "requirement-review"


class CorrectionTurnTests(unittest.TestCase):
    def setUp(self):
        base.IdleWorkerTests.setUp(self)

    launch = base.IdleWorkerTests.launch
    attend = base.IdleWorkerTests.attend
    action = base.IdleWorkerTests.action

    def test_an_idle_requirement_correction_turn_is_ended_after_its_two_reminders(self):
        row = self.action()
        row.update(stage=STAGE, issue=101, planningSubject="correction",
                   idleReminders=dict(count=idle_worker.ATTEMPTS, at=9_000),
                   lastRefusal="criteria correction differs from its measured Requirement or assignment")
        self.store.state["stages"] = {"101/requirement-review": [self.receipt]}
        self.now = 9_000 + idle_worker.REMIND_AFTER + 1
        self.assertEqual(self.attend(), "ended")
        self.assertEqual(self.action()["status"], "settled")
        self.assertIn(self.action()["disposition"], ("interrupted", "exhausted"))


if __name__ == "__main__":
    unittest.main()
