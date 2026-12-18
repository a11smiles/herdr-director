"""A review stage that approved an earlier head is open again for the head now delivered, and a lead is only ever told
to dispatch what the broker admits."""
import copy
import unittest
from types import SimpleNamespace

from kit.runtime import issue_team
from kit.runtime.dispatch import Refused, acknowledge, new_state
from kit.runtime.reviews import Correction
from kit.runtime.workflow import (authorize_correction, authorize_stage, begin_task, finish_stage, owed_recheck,
                                  stage_admitted)

STAGES = ("plan", "development", "conformance", "qa", "completion")
ROLES = dict(plan="plan-reviewer", development="developer", conformance="conformance-reviewer", qa="qa-analyst",
             completion="architect")


class Delivery(unittest.TestCase):
    """One Task walked through its stages the way the broker records them: every turn names the head it was given."""

    def setUp(self):
        self.s = new_state("project")
        self.s["epoch"] = 1
        begin_task(self.s, 31, ["AC-1"])
        self.task = self.s["tasks"]["31"]
        self.heads = iter(format(n, "040x") for n in range(1, 99))
        self.lead = dict(id="lead", issue=31, stage="issue-team", status="acknowledged", epoch=1, terminal="t2")
        self.s["actions"]["lead"] = self.lead
        self.channel = SimpleNamespace(cfg=dict(worktree="/w", machine="m", targets={k: dict(role=v) for k, v in ROLES.items()}))
        self.told = []

    def head(self):
        return (self.s["actions"].get(self.task.get("artifact")) or {}).get("head")

    def check_guidance(self):
        """Whatever the idle lead would be told to dispatch right now is admitted."""
        step = issue_team.owed_step(self.channel, self.s, self.lead)
        if step and step.startswith("dispatch "):
            stage = step.split()[1]
            self.told.append(stage)
            self.assertTrue(step.startswith(f"dispatch {stage} with process-director dispatch-role 31 {ROLES[stage]}"), step)
            authorize_stage(copy.deepcopy(self.s), 31, stage, 1)  # raises Refused when guidance and admission disagree
        return step

    def finish(self, action, result="approved"):
        if self.head():
            action.setdefault("inputHead", self.head())
        acknowledge(self.s, action["id"], 1, "t1")
        if action["stage"] == "development" and result == "approved":
            action["head"] = next(self.heads)
            self.task["artifact"] = action["id"]
        finish_stage(self.s, 31, action["id"], 1, result)
        return action

    def admit(self, stage):
        return authorize_stage(self.s, 31, stage, 1)

    def stage(self, stage, result="approved"):
        self.check_guidance()
        return self.finish(self.admit(stage), result)

    def correct(self):
        finding = Correction("AC-1", self.head(), format(len(self.task["resolved"]) + 10, "064x"), "expected", "observed")
        return self.finish(authorize_correction(self.s, 31, finding, finding.head, {finding.identity()}, 1))

    def base_moved(self):
        digest = "b" * 64
        self.task.update(stage="development", correction=digest, gateCorrection=dict(head=self.head(), digest=digest))
        return self.stage("development")

    def deliver_then_correct_after_completion(self):
        """Completion approves a head; the base moves, and the QA recheck of that merge is rejected and corrected."""
        for stage in STAGES:
            self.stage(stage)
        self.task["stage"] = "completion"  # publication is held: the Task still sits at completion
        self.base_moved()
        self.stage("conformance")
        self.stage("qa", "revision-required")
        fix = self.correct()
        self.stage("conformance")
        self.stage("qa")
        return fix


class StageReopensTests(Delivery):
    def test_completion_that_approved_an_earlier_head_is_admitted_once_for_the_corrected_head(self):
        fix = self.deliver_then_correct_after_completion()
        self.assertEqual((self.task["stage"], self.task["rechecks"]), ("completion", {}))
        first = self.s["actions"][self.s["stages"]["31/completion"][0]]
        self.assertNotEqual(first["inputHead"], self.head())
        again = self.admit("completion")
        self.assertEqual((again["cause"], again["ordinal"]), ("recheck/" + fix["id"], 2))
        self.finish(again)
        self.assertEqual(self.task["stage"], "publish-task-pr")
        self.task["stage"] = "completion"
        with self.assertRaisesRegex(Refused, "stage is closed"):
            self.admit("completion")

    def test_a_stage_is_owed_for_a_recorded_correction_or_a_head_its_last_approval_never_saw(self):
        fix = self.deliver_then_correct_after_completion()
        owed = lambda stage: owed_recheck(self.s, 31, self.task, stage)
        self.assertEqual(owed("completion"), fix["id"])
        self.assertIsNone(owed("qa"))  # QA approved this very head
        self.assertIsNone(owed("development"))
        self.task["rechecks"] = dict(qa="recorded", completion="recorded")
        self.assertEqual((owed("qa"), owed("completion")), ("recorded", "recorded"))
        self.task["rechecks"] = {}
        last = self.s["actions"][self.s["stages"]["31/completion"][-1]]
        for change in (dict(disposition="revision-required"), dict(status="acknowledged"), dict(inputHead=self.head())):
            with self.subTest(change=change):
                kept = dict(last)
                last.update(change)
                self.assertIsNone(owed("completion"))
                last.clear()
                last.update(kept)
        fix["disposition"] = "referred-to-owner"
        self.assertIsNone(owed("completion"))

    def test_every_dispatch_a_lead_is_told_is_admitted_and_a_closed_stage_is_never_asked_for(self):
        self.deliver_then_correct_after_completion()
        self.assertEqual(self.check_guidance(), "dispatch completion with process-director dispatch-role 31 architect (completion "
                         f"is open for the corrected head {self.head()[:12]}; an earlier refusal no longer holds)")
        self.assertTrue(stage_admitted(self.s, 31, "completion"))
        self.assertEqual(self.task["active"], None)  # asking changed nothing
        self.assertEqual(len(self.s["stages"]["31/completion"]), 1)
        self.assertEqual(set(self.told), set(STAGES) - {"plan"})  # a plan is drafted by the lead itself
        self.stage("completion")
        self.task["stage"] = "completion"  # the same head, already approved: nothing more to dispatch
        self.assertFalse(stage_admitted(self.s, 31, "completion"))
        self.assertIsNone(self.check_guidance())
        self.assertTrue(stage_admitted(self.s, 31, "qa"))  # not the Task's stage: not this rule's question


if __name__ == "__main__":
    unittest.main()
