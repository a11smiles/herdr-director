import unittest

from kit.runtime.dispatch import Refused, acknowledge, new_state, reserve
from kit.runtime.reviews import Correction
from kit.runtime.workflow import (authorize_correction, authorize_draft, authorize_stage, begin_task, carry_failed_turn,
                                  consume_metadata_correction, current, draft_cause, failed_turn, finish_stage, stage_cause)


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
        with self.assertRaisesRegex(Refused, "assignments are paused"):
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
        # A completion turn consumes the published-handoff metadata correction exactly once.
        self.setUp()
        self.task.update(stage="completion", artifact="art", rechecks={"completion": "chk"}, publication=dict(head="h1", pr=7),
                         metadataCorrection=dict(digest="chk", head="h1", pr=7, finding="f", actor="arch"))
        self.state["actions"]["art"] = dict(id="art", head="h1")
        action = authorize_stage(self.state, 31, "completion", 1)
        self.assertEqual((action["metadataFinding"], action["cause"]), ("f", "recheck/chk"))
        self.assertNotIn("metadataCorrection", self.task)
        self.assertEqual(self.task["rechecks"], {})
        # An invalid worker submission returns to its architect without publishing and is authorized as a fresh turn.
        from kit.runtime.metadata_correction import return_invalid_submission
        from test_effects import MemoryStore
        s = MemoryStore().state
        head = "a" * 40
        attempt = dict(id="attempt", issue=7, stage="completion", status="acknowledged", epoch=1,
                       ordinal=2, metadataEvidence="e" * 64, metadataFinding="f" * 64, metadataArchitect={"id": "architect"})
        task = dict(stage="completion", active="attempt", artifact="dev", prReceipt="original",
                    publication=dict(pr=42, head=head), completionCheck=dict(head=head, pr=42, digest="e" * 64, finding="f" * 64))
        s.update(tasks={"7": task}, actions={"attempt": attempt, "dev": dict(head=head)}, stages={"7/completion": ["attempt"]})
        return_invalid_submission(s, attempt, "d" * 64, "Preserve assessments.confidence.level")
        self.assertEqual((task["prReceipt"], attempt["disposition"]), ("original", "revision-required"))
        next_action = authorize_stage(s, 7, "completion", 1)
        self.assertNotEqual(next_action["id"], "attempt")
        self.assertEqual(next_action["metadataEvidence"], attempt["metadataEvidence"])
        self.assertEqual(next_action["metadataRefusal"], "Preserve assessments.confidence.level")

    def test_stage_cause_prefers_gate_then_recheck_then_successor_then_repetition(self):
        self.task.update(artifact="art", correction="dg")
        self.state["actions"]["art"] = dict(id="art", head="h1")
        self.action("development", "d1", disposition="approved")
        history = ["d1"]
        gate = dict(head="h1", digest="dg")
        for label, kwargs, expected in (
                ("first turn", dict(history=[]), "initial"),
                ("repeated turn", dict(), "after/d1"),
                ("successor of an approved turn", dict(scope="s1"), "successor/s1"),
                ("recheck", dict(recheck="r1", scope="s1"), "recheck/r1"),
                ("gate correction", dict(recheck="r1", gate=gate), "correction/dg")):
            with self.subTest(label):
                self.task.pop("scopeDecision", None)
                if "scope" in kwargs:
                    self.task["scopeDecision"] = kwargs["scope"]
                self.assertEqual(stage_cause(self.state, self.task, "development", kwargs.get("history", history),
                                             kwargs.get("recheck"), kwargs.get("gate")), expected)
        for label, bad in (("another head", dict(head="h2", digest="dg")), ("another digest", dict(head="h1", digest="x"))):
            with self.subTest(label), self.assertRaisesRegex(Refused, "another task head"):
                stage_cause(self.state, self.task, "development", history, None, bad)

    def test_failed_turn_resumes_only_unchanged_work_and_carries_its_evidence(self):
        self.task.update(approvedPlan="plan-a", candidatePlan="plan-b", artifact="art", interruptedWorker="d1")
        self.state["actions"]["art"] = dict(id="art", head="h1")
        self.assertEqual(failed_turn(self.state, self.task, "plan", [], "initial"), (None, "initial"))
        self.action("development", "d1", disposition="revision-required", plan="plan-a", inputHead="h1")
        self.assertEqual(failed_turn(self.state, self.task, "development", ["d1"], "after/d1"), (None, "after/d1"))
        for label, disposition, stage, history, plan, head, expected in (
                ("transport failure", "not-delivered", "development", ["d1"], "plan-a", "h1", "transport-retry/d1"),
                ("interruption", "interrupted", "development", ["d1"], "plan-a", "h1", "resume-interruption/d1"),
                ("failed plan draft", "not-delivered", "plan", ["d1"], "plan-b", "h1", "transport-retry/d1")):
            with self.subTest(label):
                self.state["actions"]["d1"].update(disposition=disposition, plan=plan, inputHead=head)
                failed, cause = failed_turn(self.state, self.task, stage, history, "after/d1")
                self.assertEqual((failed["id"], cause), ("d1", expected))
        self.state["actions"]["d1"].update(disposition="not-delivered", plan="plan-old", inputHead="h1")
        self.assertEqual(failed_turn(self.state, self.task, "plan", ["d1"], "after/d1"), (None, "after/d1"))
        self.state["actions"]["d1"].update(disposition="not-delivered", plan="plan-a", inputHead="h0")
        with self.assertRaisesRegex(Refused, "new scope decision"):
            failed_turn(self.state, self.task, "development", ["d1"], "after/d1")
        self.state["actions"]["d1"].update(disposition="interrupted", plan="plan-a", inputHead="h1")
        self.task["interruptedWorker"] = "other"
        self.assertEqual(failed_turn(self.state, self.task, "development", ["d1"], "after/d1"), (None, "after/d1"))

    def test_carry_failed_turn_copies_evidence_and_repoints_only_its_own_correction_receipt(self):
        failed = dict(id="d1", reviewReceipt="rv", measurement="ms", plan="p", unrelated="x")
        for label, receipts, expected in (("its own receipt", {"ms": "d1"}, "d2"),
                                          ("someone else's receipt", {"ms": "other"}, "other"),
                                          ("no receipts", {}, None)):
            with self.subTest(label):
                action = dict(id="d2")
                self.task["correctionReceipts"] = receipts
                carry_failed_turn(self.task, failed, action)
                self.assertEqual((action["measurement"], action["plan"], "unrelated" in action), ("ms", "p", False))
                self.assertEqual(receipts.get("ms"), expected)
        action = dict(id="d3")
        carry_failed_turn(self.task, dict(id="d1", plan="p"), action)
        self.assertEqual(action, dict(id="d3", plan="p"))

    def test_completion_metadata_correction_must_match_the_published_handoff_and_corrections_finish_the_active_review(self):
        self.task.update(stage="completion", artifact="art", rechecks={"completion": "chk"},
                         publication=dict(head="h1", pr=7),
                         metadataCorrection=dict(digest="chk", head="h1", pr=7, finding="f", actor="arch"))
        self.state["actions"]["art"] = dict(id="art", head="h1")
        action = dict(id="new")
        for label, change in (("another pr", dict(pr=8)), ("another head", dict(head="h2")), ("another digest", dict(digest="x"))):
            with self.subTest(label):
                saved = dict(self.task["metadataCorrection"])
                self.task["metadataCorrection"].update(change)
                with self.assertRaisesRegex(Refused, "differs from the published handoff"):
                    consume_metadata_correction(self.state, self.task, action, "chk")
                self.task["metadataCorrection"] = saved
        consume_metadata_correction(self.state, self.task, action, "chk")
        self.assertEqual((action["metadataFinding"], action["metadataArchitect"], action["metadataEvidence"]), ("f", "arch", "chk"))
        self.assertNotIn("metadataCorrection", self.task)
        action = reserve(self.state, 31, "completion", "recheck/chk", 1, approved_correction=True)
        self.task["active"] = action["id"]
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
