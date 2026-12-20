import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from unittest.mock import Mock
import unittest
from kit.runtime.broker import Broker, Refused, SettlementShape, admitted_stage
from test_effects import MemoryStore
from kit.runtime.workflow import begin_task
from kit.runtime.context import stop_guidance
from kit.runtime.plans import save_bytes, read_plan
from pathlib import Path
import json
import tempfile
from unittest.mock import patch


class BrokerTests(unittest.TestCase):
    def handle(self, broker, request):
        """Runs the handler for the request's operation, after the signature check that apply performs."""
        return getattr(broker, Broker.OPERATIONS[request["operation"]])(request)

    def settle(self, request):
        tip, state = self.store.read()
        return self.broker._settle(request, tip, state, SettlementShape(request, state, self.broker.verify_coaching))

    def test_coaching_handoff_survives_lost_director_reply_without_another_worker(self):
        from kit.runtime.coaching import admit_coach, director_report, prepare_window, verify_report
        from kit.runtime.authority import canonical
        from kit.runtime.dispatch import record_launch
        from kit.runtime.context import assessed_coaching_reports
        with tempfile.TemporaryDirectory() as tmp:
            owner = {"machine":"mine","terminal":"director"}
            cfg = {"project":"r","machine":"mine","witness":str(Path(tmp)/"head")}
            self.store.state["owner"] = owner
            slot = "r/coaching/2026-12-04T14:43:00+00:00"
            window = prepare_window(cfg,self.store,1,slot)
            tip,state = self.store.read()
            action = admit_coach(state,None,"coaching",slot,1,slot=slot,evidence=window["evidence"],
                                 head="b"*40,capacity=None)
            receipt = action["id"]
            record_launch(state,receipt,1,"coach")
            self.store.append(tip,state)
            event = dict(self.r,operation="ack",stage="coaching",issue=None,cause=receipt,target="coach")
            self.settle(event)
            folder = Path(tmp)/"head.coaching-evidence"
            packet = json.loads(read_plan(folder,window["evidence"]))
            result = dict(slot=slot,evidence=window["evidence"],sources=[],findings=[],summary="No worker receipts.")
            assessment = save_bytes(folder,canonical(result))
            self.broker.verify_assessment = lambda assigned,digest,outcome:verify_report(packet,assigned,
                json.loads(read_plan(folder,digest)),outcome)
            event.update(operation="settle",target="approved",assessment=assessment)
            self.settle(event)
            for _ in range(2):
                self.assertEqual(director_report(cfg,self.store,owner,receipt),result)
                self.assertEqual(assessed_coaching_reports(self.store.state,5)[0]["action"],receipt)
            with self.assertRaisesRegex(Refused,"owning Director"):
                director_report(cfg,self.store,dict(owner,terminal="foreign"),receipt,acknowledge=True)
            published = dict(pr=12, head="b"*40, branch="performance-review-123")
            self.store.state["jobs"][slot]["published"] = published
            self.assertEqual(director_report(cfg,self.store,owner,receipt),dict(result,published=published))
            for _ in range(2):
                self.assertEqual(director_report(cfg,self.store,owner,receipt,acknowledge=True),
                                 {"state":"complete","receipt":assessment})
            self.assertEqual(assessed_coaching_reports(self.store.state,5),[])
            self.assertEqual(list(self.store.state["actions"]),[receipt])
    def test_scope_authority_can_replace_only_materially_changed_scope_and_retains_the_fifth_turn_limit(self):
        from kit.runtime.plans import save_plan
        from kit.runtime.workflow import authorize_stage
        self.broker.machine="m"
        self.store.state["owner"]=dict(machine="m",terminal="t1")
        prior="## Criterion 1\nAC1\nExercise the generator.\n## Scope\n- `gen.py`\n"
        self.broker.read_plan_text=lambda _:prior
        self.broker.check_registration=Mock()
        with tempfile.TemporaryDirectory() as directory:
            self.broker.archive_plan=lambda text,criteria:save_plan(Path(directory)/"plans",text,criteria)
            old,_=self.broker.archive_plan(prior,["AC1"])
            task=self.store.state["tasks"]["1"]
            task.update(stage="development",approvedPlan=old,candidatePlan=old)
            ids=["a","b","c","d"]
            self.store.state["stages"]["1/plan"]=ids
            self.store.state["actions"].update({key:dict(status="settled",disposition="approved",plan=old) for key in ids})
            base=dict(schema=1,project="r",issue=1,epoch=1,expires=101)
            resources=dict(files=["gen.py"],sql=False,heavy=False)
            decision=dict(base,operation="authorize-successor",approved=old,criteria=["AC1"],resources=resources,
                          source="Accepted project decision 42",reason="The written outcome now includes the second generator.")
            with self.assertRaisesRegex(Refused,"clarification"):
                self.handle(self.broker,decision)
            decision["resources"]=dict(resources,files=["gen.py","second.py"])
            receipt=self.handle(self.broker,decision)
            self.assertEqual(self.handle(self.broker,decision),receipt)
            self.broker.check_registration.assert_called_once_with(1,{},["AC1"])
            submit=dict(base,operation="submit-plan",previous=None,text=prior)
            with self.assertRaisesRegex(Refused,"recorded scope"):
                self.handle(self.broker,dict(submit,text=prior+"- `second.py`\n- `third.py`\n"))
            submitted=self.handle(self.broker,dict(submit,text=prior+"- `second.py`\n"))
            state=self.store.state
            fifth=authorize_stage(state,1,"plan",1)
            self.assertEqual(fifth["ordinal"],5)
            self.assertEqual(state["tasks"]["1"]["candidatePlan"],submitted["plan"])
            self.assertNotIn("approvedPlan",state["tasks"]["1"])
            from kit.runtime.dispatch import acknowledge
            from kit.runtime.workflow import finish_stage
            acknowledge(state,fifth["id"],1,"t1")
            finish_stage(state,1,fifth["id"],1,"revision-required")
            self.assertNotIn("approvedPlan",state["tasks"]["1"])
            self.assertEqual(state["tasks"]["1"]["stage"],"owner-decision")

    def test_governor_return_needs_independent_current_evidence_before_one_new_correction(self):
        state = self.store.state
        state["owner"] = dict(machine="m",terminal="t1")
        old, head, review_id = "a"*40, "b"*40, "c"*64
        review = dict(id=review_id,stage="conformance",issue=1,disposition="revision-required",
                      inputHead=old,plan="approved-plan",finding="f"*64)
        state["actions"].update({review_id:review,"artifact":dict(head=head)})
        state["stages"]["1/conformance"] = [review_id]
        state["tasks"]["1"].update(stage="conformance",artifact="artifact",approvedPlan=review["plan"],
            adjudicatedCandidate=head,reviewRoute="return-for-correction",
            reviewStop=dict(stage="conformance",receipt=review_id,finding=review["finding"]))
        finding = dict(kind="criterion-gap",criterion="AC1",expected="two results",observed="zero results")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/"measurements"
            broker = Broker("r",self.store,self.signer,{"development":self.destination},lambda:100,machine="m",
                load_finding=lambda action:finding,archive_measurement=lambda data:save_bytes(root,data),
                load_measurement=lambda digest:json.loads(read_plan(root,digest)))
            event = dict(schema=1,operation="remeasure-finding",project="r",issue=1,epoch=1,expires=101,
                         receipt=review_id,head=head,criterion="AC1",check="count results",observed="one result")
            for changed in [dict(head=old),dict(criterion="new criterion"),dict(observed="two results")]:
                with self.assertRaises(Refused):
                    self.handle(broker,dict(event,**changed))
            record = self.handle(broker,event)
            self.assertEqual(self.handle(broker,event),record)
            self.assertEqual(stop_guidance(self.store.state,1)["next"],"dispatch-verified-correction")
            correction = dict(schema=1,operation="correct-finding",project="r",issue=1,epoch=1,
                              expires=101,receipt=record["digest"])
            from kit.runtime.effects import NotDelivered
            self.destination.side_effect=[NotDelivered("exec refused"),"t1"]
            with self.assertRaises(NotDelivered):
                self.handle(broker,correction)
            action = self.handle(broker,correction)
            # the launch that never started was not a turn
            self.assertEqual((action["ordinal"],action["status"]),(1,"launched"))
            self.assertEqual((action["inputHead"], action["measurement"]), (head, record["digest"]))
            self.assertEqual(self.handle(broker,correction)["id"], action["id"])
            self.assertEqual(self.destination.call_count,2)

    def test_failed_plan_exec_is_replayable_counts_no_turn_and_is_tried_again_after_a_growing_wait(self):
        from kit.runtime import dispatch
        from kit.runtime.effects import send_herdr,NotDelivered
        self.store.state["tasks"]["1"]["candidatePlan"]="approved-scope"
        self.broker.archive_plan=Mock()
        self.destination.side_effect=lambda row:send_herdr(["/nonexistent-herdr-vetting-fixture/hc"])
        clock=[1000.0]
        with patch.object(dispatch.time,"time",lambda:clock[0]), patch("kit.runtime.effects.time.time",lambda:clock[0]):
            for attempt in range(1,8):
                request=dict(self.r,cause=str(attempt))
                with self.assertRaises(NotDelivered):
                    self.broker._dispatch(request)
                replay=self.broker._dispatch(request)
                # a launch that never started is not a turn: the stage stays at its first
                self.assertEqual((replay["ordinal"],replay["disposition"]),(1,"not-delivered"))
                self.assertIn("could not start the Herdr launch executable",replay["launchError"])
                wait=dispatch.LAUNCH_WAITS[min(attempt,len(dispatch.LAUNCH_WAITS))-1]
                if wait:
                    clock[0]+=wait-1
                    with self.assertRaisesRegex(dispatch.LaunchWaits,f"last {attempt} launches.*process defect.*in 1 seconds") if attempt>=5 \
                            else self.assertRaisesRegex(dispatch.LaunchWaits,f"last {attempt} launches.*None is counted as a turn"):
                        self.broker._dispatch(dict(self.r,cause="early"))
                    clock[0]+=1
        self.assertNotEqual(self.store.state["tasks"]["1"]["stage"],"owner-decision")
        self.assertEqual(self.destination.call_count,7)

    def test_failed_review_launch_restores_only_the_permit_for_its_approved_candidate(self):
        from kit.runtime.effects import NotDelivered
        task=self.store.state["tasks"]["1"]
        task.update(candidatePlan="p",reviewStop=dict(stage="plan",receipt="r"),
                    reviewPermit=dict(receipt="r",candidate="p"))
        self.destination.side_effect=[NotDelivered("exec refused"),"t1"]
        with self.assertRaises(NotDelivered):
            self.broker._dispatch(self.r)
        current=self.store.state["tasks"]["1"]
        current["candidatePlan"]="changed"
        with self.assertRaisesRegex(Refused,"adjudication"):
            self.broker._dispatch(dict(self.r,cause="changed"))
        current["candidatePlan"]="p"
        # the launch that never started was not a turn
        self.assertEqual(self.broker._dispatch(dict(self.r,cause="retry"))["ordinal"],1)
        self.assertNotIn("reviewPermit",self.store.state["tasks"]["1"])

    def setUp(self):
        self.store = MemoryStore()
        self.store.tip = 1
        begin_task(self.store.state, 1, ["AC1"])
        self.signer = Mock()
        self.destination = Mock(return_value="t1")
        self.broker = Broker(
            "r", self.store, self.signer, {"plan": self.destination}, lambda: 100
        )
        self.r = dict(
            schema=1,
            operation="dispatch",
            project="r",
            issue=1,
            stage="plan",
            cause="c",
            epoch=1,
            expires=101,
            target="plan",
        )

    def test_signed_intent_delivered_once_and_settled_only_at_right_target(self):
        a = self.broker.apply(self.r, "sig")
        self.broker.apply(self.r, "sig")
        self.destination.assert_called_once()
        s = dict(self.r, operation="settle", cause=a["id"], target="approved")
        self.assertEqual(a["status"], "launched")
        with self.assertRaises(Refused):
            self.broker.apply(s, "sig")
        ack = dict(self.r, operation="ack", cause=a["id"], target="t1")
        self.assertEqual(self.broker.apply(ack, "worker-sig")["status"], "acknowledged")
        self.signer.verify.assert_called_with(ack, "worker-sig", "worker-" + a["id"])
        with self.assertRaises(Refused):
            self.broker.apply(dict(s, issue=4), "sig")
        self.assertEqual(self.broker.apply(s, "sig")["disposition"], "approved")
        self.assertEqual(self.broker.apply(s, "sig")["disposition"], "approved")

    def test_invalid_project_expiry_target_and_shape(self):
        for bad in [
            dict(self.r, project="other"),
            dict(self.r, expires=100),
            dict(self.r, target="/bin/sh"),
            dict(self.r, unknown=True),
        ]:
            with self.assertRaises(Refused):
                self.broker.admit(bad)
        self.destination.assert_not_called()

    def test_a_forged_signature_is_refused_before_anything_is_routed_and_each_operation_names_its_principal(self):
        self.signer.verify.side_effect = ValueError("bad signature")
        with patch.object(Broker, "admit") as admit, self.assertRaises(ValueError):
            self.broker.apply(self.r, "forged")
        admit.assert_not_called()
        self.signer.verify.side_effect = None
        base = dict(schema=1, project="r", expires=101)
        for request, principal in (
                (dict(base, operation="issue-review-permit", epoch=1, subject="s", source="x", reason="y"), "process-owner"),
                (dict(base, operation="remeasure-finding", issue=1, epoch=1, receipt="r", head="h", criterion="c",
                      check="k", observed="o"), "process-evidence"),
                (dict(base, operation="authorize-successor", issue=1, epoch=1, approved="a", criteria=["AC1"],
                      resources=dict(files=[], sql=False, heavy=False), source="s", reason="r"), "process-scope")):
            with self.subTest(request["operation"]), patch.object(Broker, "admit", return_value="routed") as admit:
                self.assertEqual(self.broker.apply(request, "sig"), "routed")
                self.signer.verify.assert_called_with(request, "sig", principal)
                admit.assert_called_once_with(request)
        release = dict(base, operation="release-claims", issue=1, epoch=1, scope="a" * 64, evidence="b" * 64, files=["two"],
                       reason="reassigned")
        with patch.object(Broker, "admit", return_value="routed"):
            self.broker.apply(release, "sig")
        self.signer.verify.assert_called_with(release, "sig", "process-scope")
        start = dict(base, operation="start", revision=4, machine="m", terminal="t2", successor="s")
        for operation in ("register-task", "submit-plan"):
            with self.subTest(operation), self.assertRaisesRegex(Refused, "invalid event shape"):
                self.broker.apply(dict(base, operation=operation, issue=1, epoch=1, extra=1), "sig")
        with self.assertRaisesRegex(Refused, "invalid event shape"):
            self.broker.apply(start, "sig")
        self.destination.assert_not_called()

    def test_live_settled_worker_consumes_capacity_until_its_terminal_exits(self):
        observed = set()
        self.broker.capacity = lambda: (1, observed)
        begin_task(self.store.state, 2, ["AC2"])
        request = dict(self.r, issue=2, cause="next")
        first = self.broker.admit(self.r)
        observed.add("t1")
        # Replaying the existing dispatch works even at the cap.
        self.assertEqual(self.broker.admit(self.r), first)
        acknowledged = dict(self.r, operation="ack", target="t1", cause=first["id"])
        self.broker.admit(acknowledged)
        self.broker.admit(dict(acknowledged, operation="settle", target="approved"))
        before = self.store.tip
        with self.assertRaisesRegex(Refused, "project issue cap"):
            self.broker.admit(request)
        self.assertEqual(self.store.tip, before)
        self.destination.assert_called_once()
        observed.clear()
        self.assertEqual(self.broker.admit(request)["ordinal"], 1)

    def test_existing_project_worker_occupies_the_last_project_slot(self):
        self.broker.capacity = lambda: (1, {"t9"})
        before = self.store.tip
        with self.assertRaisesRegex(Refused, "project issue cap"):
            self.broker._group_admission(self.r)(self.store.state, 1, "plan", "c", 1)
        self.assertEqual(self.store.tip, before)
        self.destination.assert_not_called()


    def test_restarted_admission_counts_unknown_once_and_releases_only_proven_failure(self):
        from kit.runtime.effects import reconcile_launch,send_herdr,NotDelivered
        state=self.store.state
        state["owner"]=dict(machine="m",terminal="director")
        for issue in (2,3):
            begin_task(state,issue,["AC1"])
        live=set()
        self.broker.capacity=lambda:(1,live)
        self.destination.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):
            self.broker.admit(self.r)
        first,=self.store.state["actions"]
        restarted=Broker("r",self.store,self.signer,{"plan":self.destination},lambda:100,
                         machine="m",capacity=lambda:(1,live))
        second=dict(self.r,issue=2,cause="second")
        reconcile_launch(self.store,first,"m",lambda *_:None)
        with self.assertRaisesRegex(Refused,"cap"):
            restarted.admit(second)
        live.add("t1")
        reconcile_launch(self.store,first,"m",lambda *_:"t1")
        ack=dict(self.r,operation="ack",cause=first,target="wrong")
        with self.assertRaises(Refused):
            restarted.admit(ack)
        restarted.admit(dict(ack,target="t1"))
        with self.assertRaisesRegex(Refused,"cap"):
            restarted.admit(second)
        restarted.capacity=lambda:(2,live)
        self.destination.side_effect=lambda _:send_herdr(["/nonexistent-herdr-vetting-fixture/hc"])
        with self.assertRaises(NotDelivered):
            restarted.admit(second)
        self.destination.side_effect=None
        self.destination.return_value="t2"
        self.assertEqual(restarted.admit(dict(self.r,issue=3,cause="third"))["terminal"],"t2")

    def test_project_launch_hold_spends_no_turn_and_retry_uses_one_admission(self):
        before = self.store.tip
        grant = dict(hotFiles=["src/shared.py"])
        self.broker.project_admission = Mock(side_effect=[Refused("launch held"),grant])
        with self.assertRaisesRegex(Refused,"launch held"):
            self.broker._dispatch(self.r)
        self.assertEqual(self.store.tip,before)
        self.destination.assert_not_called()
        first = self.broker._dispatch(self.r)
        self.assertEqual(self.broker._dispatch(self.r),first)
        self.assertEqual(self.broker.project_admission.call_count,2)
        self.assertEqual(self.store.state["tasks"]["1"]["launchAdmission"],grant)
        self.assertEqual(first["ordinal"],1)

    def test_claim_release_is_scoped_idempotent_and_refuses_an_active_worker(self):
        self.broker.machine = "m"
        self.store.state["owner"] = dict(machine="m",terminal="t1")
        task = self.store.state["tasks"]["1"]
        scope, evidence = "a"*64, "b"*64
        task.update(scope_evidence=scope,launchAdmission=dict(hotFiles=["one","two"]))
        req = dict(schema=1,operation="release-claims",issue=1,project="r",epoch=1,expires=101,
                   scope=scope,evidence=evidence,files=["two"],reason="reassigned")
        for change in [dict(files=["other"]),dict(scope=evidence),dict(issue=2),dict(reason="merged")]:
            with self.subTest(change=change), self.assertRaises(Refused):
                self.handle(self.broker,dict(req,**change))
        task["active"] = "live"
        with self.assertRaisesRegex(Refused,"idle"):
            self.handle(self.broker,req)
        task["active"] = None
        result = self.handle(self.broker,req)
        self.assertEqual(result["hotFiles"],["one"])
        self.assertEqual(self.handle(self.broker,req),result)
