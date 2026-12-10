import unittest
from unittest.mock import Mock, patch

from kit.runtime import broker as broker_module
from kit.runtime.broker import Broker, Refused, SettlementShape
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Conflict
from test_effects import MemoryStore


def settle_effect(state, action_id, epoch, target):
    state["actions"][action_id].update(status="settled", disposition=target)


class SettleCase(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.tip = 2
        self.state.update(project="r", owner=dict(machine="m", terminal="t"))
        self.state.setdefault("tasks", {})["1"] = dict(stage="plan", active="a1", candidatePlan="p0", criteria=["AC1"])
        self.broker = Broker("r", self.store, Mock(), {}, lambda: 100, machine="m", review_deadline=60)
        self.patches = [patch.object(broker_module, "settle", side_effect=settle_effect),
                        patch.object(broker_module, "finish_stage",
                                     side_effect=lambda state, issue, action_id, epoch, target: settle_effect(state, action_id, epoch, target))]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    @property
    def state(self):
        return self.store.state  # the store replaces its state on every append

    def action(self, **over):
        action = dict(id="a1", issue=1, stage="plan", status="acknowledged", terminal="plan", disposition=None)
        action.update(over)
        self.state["actions"]["a1"] = action
        return action

    def request(self, operation="settle", stage="plan", target="approved", **extra):
        request = dict(schema=1, operation=operation, project="r", issue=1, stage=stage, cause="a1", epoch=1, expires=500,
                       target=target)
        request.update(extra)
        return request

    def shape(self, request, state):
        return SettlementShape(request, state, self.broker.verify_coaching)

    def apply(self, **kwargs):
        """Settles or acknowledges the action as the broker does once the request is admitted."""
        request = self.request(**kwargs)
        tip, state = self.store.read()
        return self.broker._settle(request, tip, state, self.shape(request, state))

    def admissible(self, **kwargs):
        request = self.request(**kwargs)
        tip, state = self.store.read()
        return self.broker._check_admissible(request, tip, state, self.shape(request, state))


class SettleRefusalTests(SettleCase):
    def test_settlement_refuses_a_foreign_project_stale_state_or_mismatched_target_action(self):
        self.action()
        with patch.object(self.store, "read", return_value=(0, self.state)), self.assertRaisesRegex(Refused, "no verified project state"):
            self.admissible(target="revision-required")
        self.state["owner"] = dict(machine="other", terminal="t")
        with self.assertRaisesRegex(Refused, "only the active project broker"):
            self.admissible(target="revision-required")
        self.state["owner"] = dict(machine="m", terminal="t")
        for name, edit in (("issue", dict(issue=2)), ("stage", dict(stage="conformance", target="revision-required"))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "target action mismatch"):
                self.apply(**edit)
        # an acknowledgement must name the launch receipt's terminal
        with self.assertRaisesRegex(Refused, "lacks matching launch receipt"):
            self.apply(operation="ack", target="other")

    def test_each_settlement_kind_requires_its_authenticated_evidence_and_replays_only_identically(self):
        action = self.action()
        for name, kwargs, message in (
                ("review evidence", dict(stage="plan", target="revision-required", finding="f"), "authenticated review evidence required"),
                ("developer proof", dict(stage="development", target="approved", head="h1"),
                 "developer must supply the assigned red and green proof"),
                ("developer artifact", dict(stage="development", target="approved", head="h1"), "verified developer artifact required"),
                ("delivery assessment", dict(stage="security", target="approved", assessment="x"),
                 "authenticated delivery assessment required"),
                ("revised plan", dict(stage="plan", target="approved"), "revised plan approval requires a resolution")):
            with self.subTest(name):
                self.action(stage=kwargs["stage"], **(dict(plan="p9") if name == "review evidence" else
                                                      dict(proofAssignment={"p": 1}) if name == "developer proof" else
                                                      dict(priorPlanReviews=["r1"]) if name == "revised plan" else {}))
                self.state["tasks"]["1"]["stage"] = kwargs["stage"]
                with patch("kit.runtime.case_evidence.require_decision", return_value=[]), self.assertRaisesRegex(Refused, message):
                    self.apply(**kwargs)
                self.assertEqual(self.store.tip, 2)
        # the gate correction cannot be satisfied by the head it was raised against
        self.action(stage="development", inputHead="h1", gateEvidence="g")
        self.state["tasks"]["1"]["stage"] = "development"
        self.broker.verify_head = Mock()
        with self.assertRaisesRegex(Refused, "requires a new commit"):
            self.apply(stage="development", head="h1")
        self.broker.verify_head.assert_not_called()
        # a developer head is verified (with attribution) and becomes the task artifact
        self.action(stage="development", inputHead="h0")
        self.apply(stage="development", head="h1", attribution="who")
        self.broker.verify_head.assert_called_once()
        self.assertEqual(self.broker.verify_head.call_args.args[2:], ("h1", "who"))
        stored = self.state["actions"]["a1"]
        self.assertEqual((stored["head"], stored["attribution"], self.state["tasks"]["1"]["artifact"]), ("h1", "who", "a1"))
        self.assertEqual(stored["status"], "settled")
        # replaying the settled action succeeds only with the identical head, finding and assessment
        for name, kwargs, message in (("head", dict(stage="development", head="h2"), "developer head changed"),
                                      ("attribution", dict(stage="development", head="h1"), "developer head changed")):
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                self.apply(**kwargs)
        self.assertEqual(self.apply(stage="development", head="h1", attribution="who")["head"], "h1")
        self.action(stage="plan", status="settled", disposition="revision-required", finding="f1")
        self.state["tasks"]["1"]["stage"] = "plan"
        with self.assertRaisesRegex(Refused, "review finding changed"):
            self.apply(stage="plan", target="revision-required", finding="f2")
        self.action(stage="security", status="settled", disposition="approved", assessment="a1")
        with self.assertRaisesRegex(Refused, "delivery assessment changed"):
            self.apply(stage="security", assessment="a2")
        self.assertEqual(self.apply(stage="security", assessment="a1")["assessment"], "a1")

    def test_coaching_evidence_is_pinned_to_the_first_settlement_and_a_busy_journal_is_retried_then_refused(self):
        self.broker.verify_coaching = Mock(return_value="coach-role")
        self.action(stage="coaching", coachingSnapshots={"settle": {"s": 1}})
        with self.assertRaisesRegex(Refused, "coaching evidence changed on replay"):
            self.apply(stage="coaching", coaching={"s": 2}, assessment="x")
        self.broker.verify_assessment = Mock(return_value={})
        self.state["jobs"] = {"slot": dict(action="another", evidence="e")}
        for role in ("coach-role", None):
            self.broker.verify_coaching.return_value = role
            self.action(stage="coaching", cause="slot", evidence="e")
            with self.assertRaisesRegex(Refused, "lost its scheduled window"):  # refused only after the evidence was verified
                self.apply(stage="coaching", coaching={"s": 1}, assessment="x")
        self.assertEqual(self.broker.verify_coaching.call_count, 2)
        # conflicting appends re-read the journal; eight conflicts exhaust the retry budget
        self.action(stage="security")
        self.broker.verify_assessment = Mock(return_value={})
        append = Mock(side_effect=Conflict())
        with patch.object(self.store, "append", append), self.assertRaisesRegex(Conflict, "project journal busy"):
            self.apply(stage="security", assessment="a")
        self.assertEqual(append.call_count, 8)


class SettleStageTests(SettleCase):
    def task(self):
        return self.state["tasks"]["1"]

    def apply(self, **kwargs):
        """Settles the acknowledged action in place, as the broker does before it appends the new state."""
        request = self.request(**kwargs)
        state = self.state
        action = state["actions"]["a1"]
        shape = self.shape(request, state)
        shape.bind(action)
        return self.broker._settle_action(state, action, request, shape)

    def settle(self, stage, **kwargs):
        self.broker.verify_assessment = Mock(return_value=kwargs.pop("verified", {}))
        if kwargs.get("target", "approved") != "approved" and stage == "refinement":
            return self.apply(stage=stage, **kwargs)
        return self.apply(stage=stage, assessment="digest", **kwargs)

    def test_coaching_windows_move_through_review_qa_and_adjudication_by_their_verified_report(self):
        for delivery, expected in ((False, "assessed"), (True, "awaiting-qa")):
            with self.subTest(delivery=delivery):
                self.action(stage="coaching", cause="slot", evidence="ev")
                self.state["actions"]["a1"]["cause"] = "slot"
                self.state["jobs"] = {"slot": dict(action="a1", evidence="ev", deliveryRequired=delivery, state="running")}
                verified = dict(coachingOnly=True, lane="fast", tree="t1")
                self.settle("coaching", verified=verified)
                job = self.state["jobs"]["slot"]
                self.assertEqual((job["state"], job["assessment"]), (expected, "digest"))
                self.assertEqual(job.get("reviewedTree"), "t1" if delivery else None)
        self.action(stage="coaching", cause="slot", evidence="ev", expectedTree="t1")
        self.state["jobs"]["slot"] = dict(action="a1", evidence="ev", deliveryRequired=True, state="running", qaDisposition="approved")
        self.settle("coaching", verified=dict(coachingOnly=True, lane="fast", tree="t1"))
        self.assertEqual(self.state["jobs"]["slot"]["state"], "reviewed")
        self.state["jobs"]["slot"].update(state="running", qaDisposition="rejected")
        self.action(stage="coaching", cause="slot", evidence="ev", expectedTree="t1")
        with self.assertRaisesRegex(Refused, "one-pass coaching correction requires"):
            self.settle("coaching", verified=dict(coachingOnly=True, lane="fast", tree="t1"))
        self.action(stage="coaching", cause="slot", evidence="other")
        with self.assertRaisesRegex(Refused, "lost its scheduled window"):
            self.settle("coaching", verified=dict(coachingOnly=True, lane="fast", tree="t1"))
        # coaching QA marks findings for correction and escalates after five attempts or exhaustion
        for findings, attempts, target, expected in ((False, 1, "approved", "reviewed"), (True, 1, "approved", "correction-required"),
                                                     (True, 5, "approved", "adjudicate-coaching"),
                                                     (True, 1, "exhausted", "adjudicate-coaching")):
            with self.subTest(findings=findings, attempts=attempts, target=target):
                self.action(stage="coaching-qa", cause="slot")
                self.state["jobs"]["slot"] = dict(qaAction="a1", state="awaiting-qa", correctionEvidence="x")
                self.state["stages"]["slot"] = ["s"] * attempts
                self.settle("coaching-qa", target=target, verified=dict(hasFindings=findings, correctedTree="ct"))
                job = self.state["jobs"]["slot"]
                self.assertEqual((job["state"], job["qaDisposition"], job["correctedTree"]), (expected, target, "ct"))
                self.assertNotIn("correctionEvidence", job)
        self.action(stage="coaching-qa", cause="slot")
        self.state["jobs"]["slot"] = dict(qaAction="other", state="awaiting-qa")
        with self.assertRaisesRegex(Refused, "coaching QA lost its assigned patch"):
            self.settle("coaching-qa", verified=dict(hasFindings=False))

    def test_architect_drafts_repairs_and_filings_settle_into_the_task_or_backlog_record(self):
        self.action(stage="backlog-filing", cause="finding1")
        self.state["incidentalFindings"] = {"finding1": dict(status="drafting")}
        self.settle("backlog-filing")
        self.assertEqual(self.state["incidentalFindings"]["finding1"], dict(status="ready-to-file", assessment="digest", architect="a1"))
        self.task().update(stage="plan", active="a1", candidatePlan="p0")
        for target, verified, expected in (
                ("approved", dict(plan="p1", resources=dict(files=["a.py"]), reviewContract="rc", probeContracts=["pc"]), "p1"),
                ("approved", dict(plan="p2", resources=None), "p2"),
                ("exhausted", dict(), None), ("referred-to-owner", dict(), None)):
            with self.subTest(target=target, plan=verified.get("plan")):
                self.task().update(stage="plan", active="a1", candidatePlan="p0")
                for field in ("reviewContract", "probeContracts", "resources", "resourceAssessment"):
                    self.task().pop(field, None)
                self.action(stage="refinement", previousPlan="p0")
                self.settle("refinement", target=target, verified=verified)
                task = self.task()
                self.assertIsNone(task["active"])
                if target == "approved":
                    self.assertEqual(task["candidatePlan"], expected)
                    self.assertEqual(task.get("reviewContract"), verified.get("reviewContract"))
                    self.assertEqual(task.get("probeContracts"), verified.get("probeContracts"))
                    self.assertEqual("resources" in task, verified.get("resources") is not None)
                else:
                    self.assertEqual(task["stage"], "owner-decision")
        for name, edit in (("active", dict(active="other")), ("stage", dict(stage="development")), ("plan", dict(candidatePlan="p7"))):
            self.task().update(stage="plan", active="a1", candidatePlan="p0")
            self.task().update(edit)
            self.action(stage="refinement", previousPlan="p0")
            with self.subTest(name), self.assertRaisesRegex(Refused, "does not belong to the current plan request"):
                self.settle("refinement")
        self.action(stage="qa", repairPr=4)
        self.task().update(stage="qa", active="a1")
        with patch("kit.runtime.review_repair.reconcile_repair_outcome") as outcome:
            self.settle("qa", target="approved")
        self.assertEqual(self.state["actions"]["a1"]["repairPublication"], "pending")
        outcome.assert_called_once()
        self.assertEqual(outcome.call_args.args[1]["id"], "a1")
        self.action(stage="qa", repairPr=4)
        with patch("kit.runtime.review_repair.reconcile_repair_outcome"):
            self.apply(stage="qa", target="exhausted")
        self.assertNotIn("repairPublication", self.state["actions"]["a1"])


class SettlementShapeTests(unittest.TestCase):
    BASE = {"schema", "operation", "project", "issue", "stage", "cause", "epoch", "expires", "target"}

    def request(self, **over):
        request = dict(schema=1, operation="settle", project="r", issue=1, stage="plan", cause="a1", epoch=1, expires=500,
                       target="approved")
        request.update(over)
        return request

    def test_the_fields_a_request_may_carry_follow_from_its_operation_stage_and_target(self):
        state = dict(actions={"a1": dict(existingPr=4), "a2": {}})
        for name, request, verify, extra, flags in (
                ("dispatch", self.request(operation="dispatch"), None, set(), ()),
                ("developer result", self.request(stage="development", head="h", attribution="a", assessment="x"), None,
                 {"head", "assessment", "attribution"}, ("dev_result",)),
                ("developer bare", self.request(stage="development", head="h"), None, {"head"}, ("dev_result",)),
                ("assessed stage", self.request(stage="security"), None, {"assessment"}, ("assessing",)),
                ("handoff", self.request(stage="refinement"), None, {"assessment"}, ("handoff",)),
                ("plan approval", self.request(), None, set(), ("plan_approval",)),
                ("plan approval with resolution", self.request(assessment="x"), None, {"assessment"}, ("plan_approval",)),
                ("review", self.request(target="revision-required", finding="f"), None, {"finding"}, ("reviewing",)),
                ("unverifiable review", self.request(target="revision-required"), None, set(), ("reviewing",)),
                ("coaching evidence", self.request(operation="ack", coaching={"s": 1}), lambda *_: None, {"coaching"}, ()),
                ("coaching unverified", self.request(operation="ack", coaching={"s": 1}), None, set(), ())):
            with self.subTest(name):
                shape = broker_module.SettlementShape(request, state, verify)
                self.assertEqual(shape.fields, self.BASE | extra)
                for flag in ("dev_result", "assessing", "handoff", "plan_approval", "reviewing"):
                    self.assertEqual(bool(getattr(shape, flag)), flag in flags, flag)
        shape = broker_module.SettlementShape(self.request(stage="qa", cause="a1"), state, None)
        self.assertEqual((bool(shape.existing_qa), bool(shape.assessing), shape.fields - self.BASE), (True, True, {"assessment"}))
        shape = broker_module.SettlementShape(self.request(stage="qa", cause="a2"), state, None)
        self.assertEqual((bool(shape.existing_qa), bool(shape.assessing)), (False, False))

    def test_binding_an_action_decides_whether_a_resolution_or_assigned_proof_must_be_assessed(self):
        for request, action, revised, proof, required in (
                (self.request(), {"priorPlanReviews": ["r"]}, True, False, True),
                (self.request(), {}, False, False, False),
                (self.request(stage="development", head="h"), {"proofAssignment": {"p": 1}}, False, True, True),
                (self.request(stage="development", head="h"), {"proofAssignment": {}}, False, False, False),
                (self.request(stage="security"), {}, False, False, True)):
            with self.subTest(request["stage"], action=action):
                shape = broker_module.SettlementShape(request, {}, None)
                shape.bind(action)
                self.assertEqual((shape.revised_approval, shape.assigned_proof, shape.assessment_required),
                                 (revised, proof, required))


if __name__ == "__main__":
    unittest.main()
