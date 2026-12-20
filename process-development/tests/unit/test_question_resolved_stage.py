"""A Task released after the owner answered its Question takes the next turn of the stage its referred turn stopped:
the turn the process names is the turn it admits, and a hold written for a "stage is closed" refusal lifts."""
import unittest
from unittest.mock import patch

from kit.runtime import question_hold, stop_rulings, workflow
from kit.runtime.dispatch import Refused, acknowledge, new_state, reserve

CLOSED = ("the process named dispatching development as the lead's step and refused that dispatch (stage is closed); "
          "no step is left to the team, which is a defect in the process")


class Dispatching(unittest.TestCase):
    turn = refused = what = None

    def stage(self, state, issue, stage):
        self.turn = self.refused = None
        try:
            self.turn = workflow.authorize_stage(state, issue, stage, 1)
        except Refused as error:
            self.refused = str(error)

    def examine(self, state, issue, task, now):
        self.what = stop_rulings.reexamine(state, issue, task, now)


class QuestionResolvedTests(Dispatching):
    def world(self):
        """Task #123: delivered work, a gate correction its developer referred for a Question, now held for the answer."""
        state = new_state("project")
        state["epoch"] = 1
        workflow.begin_task(state, 123, ["AC-1"])
        task = state["tasks"]["123"]
        task.update(stage="owner-decision", approvedPlan="p1", candidatePlan="p1", artifact="art", correction="dg",
                    gateCorrection=dict(head="h1", digest="dg"), active=None)
        state["actions"]["art"] = dict(id="art", head="h1", disposition="approved", status="settled", issue=123, stage="development")
        referred = reserve(state, 123, "development", "correction/dg", 1, approved_correction=True)
        acknowledge(state, referred["id"], 1, "t1")
        referred.update(status="settled", disposition="referred-to-owner", inputHead="h1", plan="p1", settledAt=50,
                        idleClosed=dict(terminal="t1", reminders=0, at=50, toolOutage=False, question=True))
        task["ownerDecision"] = dict(stage="development", resume="development", receipt="r" * 64, ask=False, at=60,
                                     waitsOn=[777], questions=[dict(number=777, title="t", url="u")])
        return state, task, referred

    def test_the_answered_task_is_given_a_new_turn_for_the_stage_its_referred_turn_stopped(self):
        state, task, referred = self.world()
        question_hold.release(state, 123, task, 100)
        self.assertEqual((task["stage"], task["ownerReopened"]), ("development", [referred["id"]]))
        self.stage(state, 123, "development")
        self.assertIsNone(self.refused, "the stage is not closed to the Task its owner answered")
        self.assertEqual((self.turn["status"], self.turn["cause"]), ("reserved", "correction/dg"))
        self.assertNotEqual(self.turn["id"], referred["id"])

    def test_a_task_released_from_the_wait_for_its_blocking_tasks_is_reopened_the_same_way(self):
        state, task, referred = self.world()
        task.pop("ownerDecision")
        question_hold.rejoin(state, 123, task, "development", 100)
        self.assertEqual(task["ownerReopened"], [referred["id"]])
        self.stage(state, 123, "development")
        self.assertIsNone(self.refused)

    def test_a_hold_for_a_stage_that_was_closed_to_its_answered_task_is_lifted_with_no_governor_turn(self):
        state, task, referred = self.world()
        task["ownerDecision"] = dict(governor="stop", defect=True, stage="development", resume="development", stopped=CLOSED,
                                     reason=CLOSED, receipt="s" * 64, asked="a" * 64, noticed=True,
                                     examined=dict(kit="kit1", mark="m1"))
        self.stage(state, 123, "development")
        with patch("kit.runtime.kit_refresh.manifest", return_value=("kit2", {})):
            self.examine(state, 123, task, 9100)
        self.assertIn("the development dispatch the process named is admitted", self.what)
        self.assertEqual((task["stage"], task.get("ownerDecision"), task.get("governorRulings", [])), ("development", None, []))
        self.stage(state, 123, "development")
        self.assertIsNone(self.refused)


if __name__ == "__main__":
    unittest.main()
