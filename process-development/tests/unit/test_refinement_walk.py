"""Every state a Task's refinement turns can reach: the draft the process names is a draft its dispatch admits."""
import copy
import unittest
from unittest.mock import patch

from kit.runtime import stop_rulings

from kit.runtime import workflow
from kit.runtime.dispatch import Refused, acknowledge, new_state

ENDS = ("approved", "revision-required", "interrupted-question", "interrupted", "not-delivered",
        "referred-owner-resumed", "referred-owner-held", "exhausted-owner-resumed", "exhausted-owner-held")


class Walking(unittest.TestCase):
    refused = turn = cause = what = None

    def named(self, state):
        self.cause = workflow.draft_cause(state, 123)

    def examine(self, state, task, now):
        self.what = stop_rulings.reexamine(state, 123, task, now)

    def dispatch(self, state):
        self.turn = self.refused = None
        try:
            self.turn = workflow.authorize_draft(state, 123, 1)
        except Refused as error:
            self.refused = str(error)

    def end(self, state, how, count):
        """Dispatch the owed draft and end its turn the way `how` says."""
        self.dispatch(state)
        self.assertIsNone(self.refused, f"{how}: the process named a draft and refused it: {self.refused}")
        turn = self.turn
        task = state["tasks"]["123"]
        task["active"] = None
        acknowledge(state, turn["id"], 1, f"t{count}")
        disposition = how.split("-")[0] if how.startswith(("referred", "exhausted")) else how
        if how == "interrupted-question":
            disposition = "interrupted"
            turn["idleClosed"] = dict(terminal="t", reminders=0, at=1, toolOutage=False, question=True)
        if how == "referred-owner-resumed":
            disposition = "referred-to-owner"
            task["ownerReopened"] = [*task.get("ownerReopened", []), turn["id"]]
            task["ownerTurns"] = dict(refinement=count + 5)
        if how == "referred-owner-held":
            disposition = "referred-to-owner"
        if how == "exhausted-owner-resumed":
            disposition = "exhausted"
            task["ownerReopened"] = [*task.get("ownerReopened", []), turn["id"]]
            task["ownerTurns"] = dict(refinement=count + 5)
        if how == "exhausted-owner-held":
            disposition = "exhausted"
        turn.update(status="settled", disposition=disposition)
        if how == "approved":
            task["candidatePlan"] = f"plan{count}"
            task.pop("planReturn", None)

    def walk(self, state, depth, trail):
        cause = workflow.draft_cause(state, 123)
        if not cause or state["tasks"]["123"].get("active"):
            return 0
        # the two sites that name and admit the step read the same rule
        self.assertIsNone(workflow.stage_refusal(state, 123, "refinement"), f"{trail}: named {cause}, refused")
        probe = copy.deepcopy(state)
        self.dispatch(probe)
        self.assertIsNone(self.refused, f"{trail}: named {cause}, refused: {self.refused}")
        seen = 1
        if depth:
            for how in ENDS:
                child = copy.deepcopy(state)
                self.end(child, how, len(trail) + 1)
                seen += self.walk(child, depth - 1, trail + [how])
        return seen

    def start(self, *, returned):
        state = new_state("project")
        state["epoch"] = 1
        workflow.begin_task(state, 123, ["AC-1"])
        if returned:
            state["tasks"]["123"]["planReturn"] = dict(kind="release", kit="k1", receipt="r1")
        return state


class RefinementWalkTests(Walking):
    def test_a_draft_the_process_names_is_never_refused_in_any_state_its_turns_can_reach(self):
        seen = sum(self.walk(self.start(returned=returned), 3, []) for returned in (False, True))
        self.assertGreater(seen, 400, "the walk reached the states it is meant to")

    def test_a_draft_that_ended_a_turn_without_a_plan_is_resumed_not_called_supplied(self):
        state = self.start(returned=True)
        self.end(state, "revision-required", 1)
        self.named(state)
        self.assertEqual(self.cause, "return/r1")
        self.dispatch(state)
        self.assertEqual(self.turn["cause"], "resume-interruption/" + state["stages"]["123/refinement"][0])

    def test_a_draft_whose_return_was_consumed_is_resumed_not_called_supplied(self):
        state = self.start(returned=False)
        self.end(state, "interrupted", 1)
        state["tasks"]["123"]["planReturn"] = dict(kind="release", kit="k1", receipt="r1")
        self.end(state, "revision-required", 2)
        self.end(state, "revision-required", 3)
        state["tasks"]["123"].pop("planReturn")
        self.named(state)
        self.assertEqual(self.cause, "initial")
        self.dispatch(state)
        self.assertIsNone(self.refused)
        self.assertEqual(self.turn["cause"], "resume-interruption/" + state["stages"]["123/refinement"][2])

    def test_a_hold_written_for_a_draft_called_supplied_is_lifted_with_no_governor_turn(self):
        state = self.start(returned=True)
        self.end(state, "revision-required", 1)
        task = state["tasks"]["123"]
        said = ("the process named dispatching refinement as the lead's step and refused that dispatch (the architect "
                "already supplied this draft); no step is left to the team, which is a defect in the process")
        task.update(stage="owner-decision", active=None, ownerDecision=dict(
            governor="stop", defect=True, stage="refinement", resume="plan", stopped=said, reason=said, receipt="s" * 64,
            asked="a" * 64, noticed=True, examined=dict(kit="kit1", mark="m1")))
        self.assertTrue(stop_rulings.admitted_again(state, 123, task, "refinement"))
        with patch("kit.runtime.kit_refresh.manifest", return_value=("kit2", {})):
            self.examine(state, task, 9100)
        self.assertIn("no Governor turn is spent", self.what)
        self.assertEqual((task["stage"], task.get("ownerDecision"), task.get("governorRulings", [])), ("plan", None, []))
        self.dispatch(state)
        self.assertIsNone(self.refused)


if __name__ == "__main__":
    unittest.main()
