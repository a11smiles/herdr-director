"""The risk recheck the process asks for is admitted, its lead is told the step, and a review waits for the repair."""
import io
from pathlib import Path
import tempfile
import unittest

from kit.runtime import broker, issue_team
from kit.runtime import task_publication as tp
from kit.runtime.delivery_review import repair_owed
from kit.runtime.dispatch import acknowledge, new_state
from kit.runtime.workflow import authorize_stage, begin_task, finish_stage, reviewed_head, stage_admitted, stage_refusal

HEAD = "a" * 40
CLOSED = "this head and plan already have a review receipt"


def published():
    """A finished, published Task whose conformance and QA approved its head."""
    state = new_state("project"); state["epoch"] = 1
    begin_task(state, 31, ["AC-1"])
    def turn(stage, **fields):
        action = authorize_stage(state, 31, stage, 1)
        acknowledge(state, action["id"], 1, "t1")
        action.update(fields)
        finish_stage(state, 31, action["id"], 1, "approved")
        return action
    turn("plan"); development = turn("development", head=HEAD)
    task = state["tasks"]["31"]
    task.update(approvedPlan="plan1")
    turn("conformance", inputHead=HEAD, plan="plan1"); turn("qa", inputHead=HEAD, plan="plan1")
    task.update(stage="complete", artifact=development["id"], publication=dict(pr=12, head=HEAD))
    return state, task


def asked(state, task):
    with tempfile.TemporaryDirectory() as tmp:
        task.update(tp.risk_recheck(task, dict(pr=12, head=HEAD, named=["migration 005"]), Path(tmp) / "pr-evidence"))
    return task["riskRecheck"]["digest"]


class AdmissionTests(unittest.TestCase):
    def test_a_judged_head_is_closed_to_its_stage_until_the_process_asks_for_the_risk_verdict_again(self):
        state, task = published()
        # A recheck some other step recorded opens the stage, and the head it already judged still closes it.
        task.update(stage="conformance", rechecks=dict(conformance="other"))
        self.assertEqual(reviewed_head(state, 31, "conformance", task), CLOSED)
        self.assertEqual(stage_refusal(state, 31, "conformance"), CLOSED)
        self.assertFalse(stage_admitted(state, 31, "conformance"))
        self.assertIs(broker.reviewed_head, reviewed_head)
        digest = asked(state, task)
        self.assertIsNone(stage_refusal(state, 31, "conformance"))
        self.assertIsNone(reviewed_head(state, 31, "conformance", task))
        self.assertEqual(task["rechecks"], dict(conformance=digest))
        # The verdict is asked for one head only, and QA's verdict on that head stays closed.
        other, moved = published()
        asked(other, moved)
        moved.update(stage="conformance", riskRecheck=dict(moved["riskRecheck"], head="b" * 40))
        self.assertEqual(reviewed_head(other, 31, "conformance", moved), CLOSED)
        self.assertEqual(reviewed_head(other, 31, "qa", moved), CLOSED)

    def test_the_lead_is_given_the_recheck_as_a_step_it_can_take(self):
        state, task = published()
        asked(state, task)
        step = issue_team.risk_step(state, task, 31, "codex-plan-reviewer")
        self.assertEqual((step["next"], step["role"], step["head"]), ("dispatch-role", "codex-plan-reviewer", HEAD))
        self.assertTrue(step["reason"].startswith("the published risk rationale named migration 005, which the pull request "
                                                  "does not change. Dispatch conformance now for a fresh risk verdict on "
                                                  "the same head " + HEAD[:12]), step["reason"])
        self.assertIn("admitted although the head already has an approved review", step["reason"])
        task["active"] = "a1"
        self.assertIsNone(issue_team.risk_step(state, task, 31, "codex-plan-reviewer"))
        unasked, other = published()
        self.assertIsNone(issue_team.risk_step(unasked, other, 31, "codex-plan-reviewer"))

    def test_a_task_with_no_step_its_lead_could_take_is_said_once_after_five_minutes(self):
        now = [0]
        out = io.StringIO()
        say = lambda: issue_team.no_admissible_step(77, "conformance", CLOSED, clock=lambda: now[0], out=out)
        self.addCleanup(issue_team.STUCK.clear)
        self.assertFalse(say())
        now[0] = 299
        self.assertFalse(say())
        now[0] = 301
        self.assertTrue(say())
        now[0] = 4000
        self.assertFalse(say())
        self.assertEqual(out.getvalue(), "Task #77 has no admissible next step at conformance: dispatching conformance is "
                         "refused (" + CLOSED + "); every other stage is refused because conformance is the registered "
                         "next stage\n")

    def test_a_task_under_repair_after_its_last_review_is_not_reviewed_again(self):
        state, task = published()
        self.assertFalse(repair_owed(state, 31))
        self.assertFalse(repair_owed(state, 99))
        verdict = dict(action="review1", status="Not Ready", pr=12, head=HEAD)
        state["issueTeams"] = {"31": "lead"}
        state["actions"]["lead"] = dict(reviewVerdict=verdict)
        self.assertTrue(repair_owed(state, 31))
        task["gateRechecked"] = "review1"
        self.assertFalse(repair_owed(state, 31))
        asked(state, task)
        self.assertTrue(repair_owed(state, 31))
        task.update(stage="verify-task-completion", riskRecheck=None, rechecks={})
        self.assertTrue(repair_owed(state, 31))
        # A Task in an ordinary stage, an unpublished one and a landed one are reviewed as before.
        task["stage"] = "completion"
        self.assertFalse(repair_owed(state, 31))
        task.update(stage="verify-task-completion", publication=None)
        self.assertFalse(repair_owed(state, 31))
        task["publication"] = dict(pr=12, head=HEAD)
        state["landedTasks"] = {"31": {}}
        self.assertFalse(repair_owed(state, 31))


if __name__ == "__main__":
    unittest.main()
