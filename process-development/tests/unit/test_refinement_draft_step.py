"""A refinement draft the process names as owed is a draft its dispatch admits: one rule decides both, a turn that
ended undelivered (for a Question, an outage or an idle worker) supplied nothing, and a hold written for a step that
was named and then refused is lifted when the step is admitted."""
import copy
import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from kit.runtime import issue_team, stop_rulings
from kit.runtime.dispatch import Refused, acknowledge, new_state, reserve
from kit.runtime import workflow
from kit.runtime.workflow import begin_task, draft_cause, draft_turn, stage_refusal

NAMED = ("the process named dispatching refinement as the lead's step and refused that dispatch (the architect already "
         "supplied this draft); no step is left to the team, which is a defect in the process")


def question_ended(state, issue, cause, **fields):
    """The first refinement turn of a Task, ended by the Question hold before it delivered a draft."""
    turn = reserve(state, issue, "refinement", cause, 1)
    acknowledge(state, turn["id"], 1, "t1")
    turn.update(status="settled", disposition="interrupted", settledAt=50,
                idleClosed=dict(terminal="t1", reminders=0, at=50, toolOutage=False, question=True), **fields)
    return turn


class Dispatching(unittest.TestCase):
    """Runs a dispatch and keeps what it answered (`turn`) or why it refused (`refused`), so that a test asserts on the
    journal state the dispatch left and on that answer, never on the call itself."""
    turn = refused = None

    def draft(self, state, issue):
        self.turn = self.refused = None
        try:
            self.turn = workflow.authorize_draft(state, issue, 1)
        except Refused as error:
            self.refused = str(error)

    def stage(self, state, issue, stage):
        self.turn = self.refused = None
        try:
            self.turn = workflow.authorize_stage(state, issue, stage, 1)
        except Refused as error:
            self.refused = str(error)

    def examine(self, state, issue, task, now):
        self.what = stop_rulings.reexamine(state, issue, task, now)


class DraftTurnTests(Dispatching):
    def setUp(self):
        self.state = new_state("project")
        self.state["epoch"] = 1
        begin_task(self.state, 123, ["AC-1"])
        self.task = self.state["tasks"]["123"]

    def test_a_first_turn_ended_for_a_question_is_resumed_by_a_turn_of_its_own_and_counted_once(self):
        first = question_ended(self.state, 123, "initial")
        self.assertEqual(draft_turn(self.state, 123), ("initial", "resume-interruption/" + first["id"]))
        self.assertIsNone(stage_refusal(self.state, 123, "refinement"), "the step the process names is admitted")
        self.draft(self.state, 123)
        second = self.turn
        self.assertEqual((second["cause"], second["draftCause"], second["status"], second["ordinal"]),
                         ("resume-interruption/" + first["id"], "initial", "reserved", 2))
        self.assertEqual(self.task["active"], second["id"])
        self.assertEqual(self.state["stages"]["123/refinement"], [first["id"], second["id"]])
        # the same dispatch again is answered with the turn in flight, not with a second turn
        self.task["active"] = None
        self.draft(self.state, 123)
        self.assertEqual(self.turn["id"], second["id"])
        self.assertEqual(len(self.state["stages"]["123/refinement"]), 2)

    def test_a_second_interruption_is_resumed_in_turn_and_a_delivered_draft_is_owed_no_more(self):
        first = question_ended(self.state, 123, "initial")
        self.draft(self.state, 123)
        second = self.turn
        self.task["active"] = None
        acknowledge(self.state, second["id"], 1, "t2")
        second.update(status="settled", disposition="interrupted")
        self.assertEqual(draft_turn(self.state, 123), ("initial", "resume-interruption/" + second["id"]))
        self.draft(self.state, 123)
        third = self.turn
        self.assertNotIn(third["id"], (first["id"], second["id"]))
        self.task["active"] = None
        acknowledge(self.state, third["id"], 1, "t3")
        third.update(status="settled", disposition="approved")
        self.assertIsNone(draft_cause(self.state, 123), "the lead is not told to dispatch a draft that was delivered")
        self.draft(self.state, 123)
        self.assertRegex(self.refused, "architect already supplied")

    def test_a_planning_return_ended_for_a_question_keeps_its_return_for_the_resumed_turn(self):
        self.task["planReturn"] = dict(kind="release", kit="k1", receipt="r1")
        first = question_ended(self.state, 123, "return/r1")
        self.draft(self.state, 123)
        resumed = self.turn
        self.assertEqual((resumed["cause"], resumed["draftCause"], resumed["planReturn"]),
                         ("resume-interruption/" + first["id"], "return/r1", self.task["planReturn"]))

    def test_the_step_and_its_admission_agree_for_every_state_a_first_turn_can_end_in(self):
        for disposition in ("interrupted", "not-delivered", "approved", "referred-to-owner"):
            with self.subTest(disposition):
                state = copy.deepcopy(self.state)
                turn = reserve(state, 123, "refinement", "initial", 1)
                acknowledge(state, turn["id"], 1, "t1")
                turn.update(status="settled", disposition=disposition)
                state["tasks"]["123"]["active"] = None
                if disposition == "referred-to-owner":
                    # its owner resumed the Task past the turn that stopped it
                    state["tasks"]["123"]["ownerReopened"] = [turn["id"]]
                named = draft_cause(state, 123) is not None
                self.draft(copy.deepcopy(state), 123)
                admitted = self.refused is None
                self.assertEqual(named, admitted, "a draft is named exactly when its dispatch is admitted")

    def test_a_turn_ended_for_a_question_of_a_later_stage_is_followed_by_a_turn_of_its_own(self):
        for stage, cause in (("completion", "recheck/d1"), ("development", "correction/dg")):
            with self.subTest(stage):
                state = new_state("project")
                state["epoch"] = 1
                begin_task(state, 456, ["AC-1"])
                task = state["tasks"]["456"]
                task.update(stage=stage, approvedPlan="p1", candidatePlan="p1", artifact="art")
                state["actions"]["art"] = dict(id="art", head="h1", disposition="approved", status="settled", issue=456,
                                               stage="development")
                if stage == "completion":
                    task["rechecks"] = {stage: "d1"}
                else:
                    task.update(correction="dg", gateCorrection=dict(head="h1", digest="dg"))
                ended = reserve(state, 456, stage, cause, 1, approved_correction=True)
                acknowledge(state, ended["id"], 1, "t1")
                ended.update(status="settled", disposition="interrupted", inputHead="h1", plan="p1",
                             idleClosed=dict(terminal="t1", reminders=0, at=1, toolOutage=False, question=True))
                self.stage(state, 456, stage)
                again = self.turn
                self.assertEqual((again["status"], again["cause"]), ("reserved", cause))
                self.assertNotEqual(again["id"], ended["id"])


class NamedThenRefusedTests(Dispatching):
    def held(self, said=NAMED):
        state = new_state("project")
        state["epoch"] = 1
        begin_task(state, 789, ["AC-1"])
        task = state["tasks"]["789"]
        first = question_ended(state, 789, "initial")
        task.update(stage="owner-decision", active=None)
        task["ownerDecision"] = dict(governor="stop", defect=True, stage="refinement", resume="plan", stopped=said,
                                     reason=said, receipt="r" * 64, asked="a" * 64, noticed=True,
                                     examined=dict(kit="kit1", mark="m1"))
        return state, task, first

    def test_a_hold_for_a_dispatch_that_is_admitted_now_is_lifted_with_no_governor_turn(self):
        state, task, first = self.held()
        with patch("kit.runtime.kit_refresh.manifest", return_value=("kit2", {})):
            self.examine(state, 789, task, 9100)
        self.assertEqual(self.what, "the kit release changed: the refinement dispatch the process named is admitted by the rule "
                               "as it reads now, and no Governor turn is spent on it")
        self.assertEqual((task["stage"], task.get("ownerDecision"), task["slotWait"], task.get("active")), ("plan", None, 9100, None))
        self.assertEqual(task.get("governorRulings", []), [])
        self.draft(state, 789)
        self.assertEqual(self.turn["cause"], "resume-interruption/" + first["id"])

    def test_a_hold_whose_dispatch_is_still_refused_is_not_lifted_and_a_hold_of_other_words_is_left_alone(self):
        state, task, first = self.held()
        task["candidatePlan"] = "p1"
        self.assertFalse(stop_rulings.admitted_again(state, 789, task, "refinement"), "no draft is owed")
        self.assertIsNone(stop_rulings.named_refused(dict(stopped="the qa turn budget is used up")))
        self.assertEqual(stop_rulings.named_refused(dict(stopped=NAMED)), "refinement")

    def test_a_step_named_and_refused_is_logged_once_with_both_sites(self):
        out = io.StringIO()
        issue_team.DISAGREED.clear()
        self.assertTrue(issue_team.step_disagreement(123, "refinement", "the architect already supplied this draft", out=out))
        self.assertFalse(issue_team.step_disagreement(123, "refinement", "the architect already supplied this draft", out=out))
        line = out.getvalue()
        self.assertEqual(line.count("Step disagreement on Task #123"), 1)
        for site in ("issue_team.owed_step", "director_channel.dispatch_error", "workflow.draft_turn", "workflow.authorize_draft"):
            self.assertIn(site, line)


if __name__ == "__main__":
    unittest.main()
