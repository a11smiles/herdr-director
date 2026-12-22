"""How long a seat is kept for each kind of wait the process holds the next move for.

A wait on something outside the process or on another agent (hosted checks, the Governor, a review, a correction, the owner) keeps
the seat two minutes: the lead is told when it ends and a fresh lead session costs tokens. Only a step the process itself runs, where
the lead has nothing to do, gives the seat up after the minute the lead's terminal stood still."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import seat_yield
from test_seat_yield import seated

OUTSIDE = ("await-task-checks", "await-ci", "await-existing-pr-ci", "await-existing-pr-ci-correction", "await-governor-receipt",
           "await-dispute-ruling", "await-requirement-review", "await-requirement-correction", "await-delivery-review",
           "await-product-question", "await-task-blocker", "await-blocking-task", "await-split-delivery", "route-owner-decision")
THE_PROCESS_ITSELF = ("await-security-launch", "await-process-defect-repair", "await-evidence", "await-admission", "await-project-admission")
SHORT_STEPS = ("await-task-start", "await-task-scope", "await-publication-verification", "await-source-readback")


class KindsOfWait(unittest.TestCase):
    def setUp(self):
        self.state = seated()
        self.lead = self.state["actions"]["lead"]
        self.channel = SimpleNamespace(cfg=dict(worktree="/w", targets=dict(qa={}, development={})), enabled=lambda: True)

    def wait(self, named):
        with patch("kit.runtime.issue_team.team_status", return_value=dict(stage="plan", role="reviewer", nextAction=dict(next=named, reason="why"))):
            return seat_yield.process_wait(self.channel, self.state, self.lead)

    def test_a_wait_on_something_outside_the_process_or_on_another_agent_keeps_the_seat_two_minutes(self):
        self.assertEqual({name: self.wait(name)["bound"] for name in OUTSIDE}, {name: 120 for name in OUTSIDE})

    def test_a_step_the_process_itself_runs_gives_the_seat_up_after_the_minute_the_lead_stood_still(self):
        self.assertEqual({name: self.wait(name)["bound"] for name in THE_PROCESS_ITSELF},
                         {name: seat_yield.PROCESS_AFTER for name in THE_PROCESS_ITSELF})
        self.assertEqual(seat_yield.PROCESS_AFTER, 60)

    def test_a_step_the_process_runs_for_this_task_in_a_minute_or_two_keeps_the_seat_so_no_second_lead_is_launched(self):
        self.assertEqual({name: self.wait(name)["bound"] for name in SHORT_STEPS}, {name: seat_yield.EXTERNAL_AFTER for name in SHORT_STEPS})

    def test_a_launch_held_by_a_gate_outside_the_team_keeps_the_seat_two_minutes(self):
        from kit.runtime.admission import LaunchHeld
        self.channel.cfg["targets"]["plan"] = {}
        with patch("kit.runtime.issue_team.team_status", return_value=dict(stage="plan", role="reviewer", nextAction=None)), \
                patch("kit.runtime.director_channel.dispatch_error", return_value=LaunchHeld("the iteration has not started")), \
                patch("kit.runtime.seat_yield.file_wait", return_value=None):
            found = seat_yield.process_wait(self.channel, self.state, self.lead)
        self.assertEqual((found["kind"], found["bound"]), ("owed", 120))


if __name__ == "__main__":
    unittest.main()
