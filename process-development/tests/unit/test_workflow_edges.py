import unittest

from kit.runtime.dispatch import Refused, acknowledge, new_state, reserve
from kit.runtime.reviews import Correction
from kit.runtime.workflow import (authorize_correction, authorize_draft, authorize_stage, begin_task, current, draft_cause,
                                  finish_stage)


class WorkflowEdgeTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("project")
        self.state["epoch"] = 1
        begin_task(self.state, 31, ["AC-1"])
        self.task = self.state["tasks"]["31"]

    def action(self, stage, name, **fields):
        row = dict(id=name, issue=31, stage=stage, cause="x", ordinal=1, epoch=1, status="settled", disposition="revision-required")
        row.update(fields)
        self.state["actions"][name] = row
        self.state["stages"].setdefault(f"31/{stage}", []).append(name)
        return row

    def test_registration_refuses_malformed_unknown_changed_and_paused_tasks(self):
        for issue, criteria in [(0, ["a"]), ("31", ["a"]), (32, []), (32, "a"), (32, [" "]), (32, [3])]:
            with self.subTest(issue=issue, criteria=criteria), self.assertRaisesRegex(Refused, "written criteria required"):
                begin_task(self.state, issue, criteria)
        with self.assertRaisesRegex(Refused, "unregistered task"):
            current(self.state, 99)
        with self.assertRaisesRegex(Refused, "criteria changed"):
            begin_task(self.state, 31, ["different"])
        self.state["taskIntakePaused"] = True
        with self.assertRaisesRegex(Refused, "paused"):
            begin_task(self.state, 32, ["new"])
        begin_task(self.state, 31, ["AC-1"])
        self.state["splitReviewStops"] = {"33": dict(stage="plan", receipt="r" * 64)}
        self.state["taskIntakePaused"] = False
        begin_task(self.state, 33, ["inherits the stop"])
        self.assertEqual(self.state["tasks"]["33"]["reviewStop"]["receipt"], "r" * 64)
        self.state["landedTasks"] = {"34": {}}
        with self.assertRaisesRegex(Refused, "already landed"):
            begin_task(self.state, 34, ["x"])

    def test_a_plan_draft_is_authorized_only_for_its_recorded_cause_and_resumes_after_transport_loss(self):
        self.assertEqual(draft_cause(self.state, 31), "initial")
        self.task["scopeDecision"] = "d1"
        self.assertEqual(draft_cause(self.state, 31), "successor/d1")
        del self.task["scopeDecision"]
        self.task["candidatePlan"] = "p1"
        self.assertIsNone(draft_cause(self.state, 31))
        with self.assertRaisesRegex(Refused, "does not need a new plan draft"):
            authorize_draft(self.state, 31, 1)
        review = self.action("plan", "r1", plan="p1", finding="f")
        self.assertEqual(draft_cause(self.state, 31), "after/r1")
        review.update(plan="other")
        self.assertIsNone(draft_cause(self.state, 31))
        self.task.update(reviewRoute="return-for-correction", adjudicatedCandidate="p1", reviewStop=dict(stage="plan", receipt="r1"))
        self.assertEqual(draft_cause(self.state, 31), "governor/p1")
        self.task["reviewStop"] = dict(stage="plan", sourceIssue=9, receipt="r1")
        self.assertEqual(draft_cause(self.state, 31), "governor/p1")
        self.task.update(reviewRoute=None, adjudicatedCandidate=None)
        review.update(plan="p1")
        self.assertEqual(draft_cause(self.state, 31), "governor/p1")
        self.task["reviewStop"] = dict(stage="plan", receipt="r1")
        draft = authorize_draft(self.state, 31, 1)
        self.assertEqual((draft["cause"], draft["previousPlan"], draft["plan"], draft["reviewReceipt"]), ("after/r1", "p1", "p1", "r1"))
        self.assertEqual(self.task["active"], draft["id"])
        with self.assertRaisesRegex(Refused, "does not need a new plan draft"):
            authorize_draft(self.state, 31, 1)
        self.task["active"] = None
        draft.update(status="settled", disposition="not-delivered")
        retry = authorize_draft(self.state, 31, 1)
        self.assertEqual(retry["cause"], "transport-retry/" + draft["id"])

    def test_a_supplied_initial_draft_and_a_stop_without_history_are_not_redrafted(self):
        first = authorize_draft(self.state, 31, 1)
        self.assertEqual((first["cause"], first["previousPlan"]), ("initial", None))
        self.task["active"] = None
        acknowledge(self.state, first["id"], 1, "t1")
        first.update(status="settled", disposition="approved")
        with self.assertRaisesRegex(Refused, "architect already supplied"):
            authorize_draft(self.state, 31, 1)
        state = new_state("project")
        state["epoch"] = 1
        begin_task(state, 31, ["AC-1"])
        task = state["tasks"]["31"]
        stop = dict(stage="plan", sourceIssue=9, receipt="s1")
        state["actions"]["s1"] = dict(id="s1", plan="p2")
        task.update(candidatePlan="p2", reviewStop=stop)
        draft = authorize_draft(state, 31, 1)
        self.assertEqual((draft["cause"], draft["reviewReceipt"]), ("governor/p2", "s1"))

    def test_stage_authorization_refuses_foreign_gate_corrections_and_changed_failed_work_and_carries_recovery(self):
        for stage in ("plan",):
            self.task["stage"] = stage
        self.task.update(stage="development", artifact="art", correction="dg", gateCorrection=dict(head="h2", digest="dg"))
        self.state["actions"]["art"] = dict(id="art", head="h1")
        with self.assertRaisesRegex(Refused, "another task head"):
            authorize_stage(self.state, 31, "development", 1)
        self.task["gateCorrection"]["head"] = "h1"
        gated = authorize_stage(self.state, 31, "development", 1)
        self.assertEqual((gated["cause"], gated["gateEvidence"]), ("correction/dg", "dg"))
        # A failed delivery for a different head or plan cannot be resumed after plan.
        self.setUp()
        self.task.update(stage="development", approvedPlan="plan-a", artifact="art")
        self.state["actions"]["art"] = dict(id="art", head="h1")
        self.action("development", "d1", disposition="not-delivered", plan="plan-b", inputHead="h1")
        with self.assertRaisesRegex(Refused, "new scope decision"):
            authorize_stage(self.state, 31, "development", 1)
        # The same failed work resumes and keeps its review evidence and correction receipt mapping.
        self.state["actions"]["d1"].update(plan="plan-a", reviewReceipt="rv", measurement="ms", inputHead="h1")
        self.task["correctionReceipts"] = {"ms": "d1"}
        resumed = authorize_stage(self.state, 31, "development", 1)
        self.assertEqual((resumed["cause"], resumed["measurement"], resumed["plan"]), ("transport-retry/d1", "ms", "plan-a"))
        self.assertEqual(self.task["correctionReceipts"]["ms"], resumed["id"])
        # A different receipt owner is left alone and a changed plan draft simply starts a fresh attempt.
        self.setUp()
        self.task.update(stage="plan", candidatePlan="plan-new")
        self.action("plan", "p1", disposition="not-delivered", plan="plan-old", inputHead=None, reviewReceipt="rv")
        fresh = authorize_stage(self.state, 31, "plan", 1)
        self.assertTrue(fresh["cause"].startswith("after/"))
        self.assertNotIn("reviewReceipt", fresh)
        self.setUp()
        self.task.update(stage="development", approvedPlan="plan-a", artifact="art", correctionReceipts={"rv": "someone-else"})
        self.state["actions"]["art"] = dict(id="art", head="h1")
        self.action("development", "d2", disposition="interrupted", plan="plan-a", inputHead="h1", reviewReceipt="rv")
        self.task["interruptedWorker"] = "d2"
        resumed = authorize_stage(self.state, 31, "development", 1)
        self.assertEqual(resumed["cause"], "resume-interruption/d2")
        self.assertEqual(self.task["correctionReceipts"]["rv"], "someone-else")

    def test_completion_metadata_correction_must_match_the_published_handoff_and_corrections_finish_the_active_review(self):
        self.task.update(stage="completion", artifact="art", rechecks={"completion": "chk"},
                         publication=dict(head="h1", pr=7),
                         metadataCorrection=dict(digest="chk", head="h1", pr=7, finding="f", actor="arch"))
        self.state["actions"]["art"] = dict(id="art", head="h1")
        self.task["metadataCorrection"]["pr"] = 8
        with self.assertRaisesRegex(Refused, "differs from the published handoff"):
            authorize_stage(self.state, 31, "completion", 1)
        self.task["metadataCorrection"]["pr"] = 7
        action = authorize_stage(self.state, 31, "completion", 1)
        self.assertEqual((action["metadataFinding"], action["metadataArchitect"]), ("f", "arch"))
        self.assertNotIn("metadataCorrection", self.task)
        with self.assertRaisesRegex(Refused, "not the current stage"):
            finish_stage(self.state, 31, "other", 1, "approved")
        correction = Correction("AC-1", "a" * 40, "f" * 64, "expected", "observed")
        with self.assertRaisesRegex(Refused, "finish the active review"):
            authorize_correction(self.state, 31, correction, correction.head, {correction.identity()}, 1)
        acknowledge(self.state, action["id"], 1, "t1")
        finish_stage(self.state, 31, action["id"], 1, "approved")
        self.task["stage"] = "plan"
        with self.assertRaisesRegex(Refused, "finish the active review"):
            authorize_correction(self.state, 31, correction, correction.head, {correction.identity()}, 1)
        self.task["stage"] = "qa"
        fix = authorize_correction(self.state, 31, correction, correction.head, {correction.identity()}, 1)
        self.assertEqual(authorize_correction(self.state, 31, correction, correction.head, {correction.identity()}, 1), fix)
