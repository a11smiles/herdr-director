import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import unittest
import tempfile
from unittest.mock import Mock,patch
from kit.runtime.monitor import observe,observe_missing_verdict,reconcile_ack,Refused
from kit.runtime.dispatch import reserve,acknowledge
from kit.runtime.context import current_review_assignments, open_action_rows, stalled_worker_rows
from test_effects import MemoryStore


class MonitorTests(unittest.TestCase):
    def test_stall_chain_counts_measured_inactivity_and_repairs_one_missed_deadline(self):
        from kit.runtime.stall_watch import tick
        store = MemoryStore()
        store.state["owner"] = {"machine":"m","terminal":"t1"}
        receipt = reserve(store.state,8,"development","work",1)["id"]
        cfg = {"project":store.state["project"],"machine":"m"}
        observation = Mock(return_value={"terminal":"t2","screenSha256":"a"*64})
        def run(now, **kwargs):
            return tick(cfg,store,1,now,900,1800,observe=observation,**kwargs)
        self.assertEqual(run(60)["dueAt"],120)
        run(119)
        observation.assert_not_called()
        self.assertEqual(run(120)["workers"][receipt]["since"],120)
        run(1020)
        stale = run(1920)["stalls"]
        self.assertEqual([row["receipt"] for row in stale],[receipt])
        self.assertEqual(stalled_worker_rows(store.state,5),stale)
        observation.side_effect = OSError("terminal unavailable")
        self.assertEqual(run(2820)["workers"][receipt]["status"],"unverified")
        observation.side_effect = None
        slot = cfg["project"]+"/stall-watchdog/example"
        repaired = run(4681,watchdog_slot=slot)
        self.assertEqual((repaired["result"],repaired["nextCheck"]),("restored",4740))
        self.assertEqual(run(4682,watchdog_slot=slot),repaired)
        self.assertEqual(run(4740)["stalls"],[])
        self.assertEqual(len(store.state["actions"]),1)
        store.state["owner"]["machine"] = "other"
        with self.assertRaisesRegex(Refused,"owning project"):
            run(5640)

    def test_advancing_qa_test_keeps_its_owner_and_exited_test_hands_off_once(self):
        from kit.runtime.worker_receipts import action_area
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(machine="m",project="r",worktree=tmp,checkoutRoot=tmp,witness=tmp+"/head",acknowledgmentDeadlineSeconds=10)
            store=MemoryStore()
            store.state["owner"]=dict(machine="m",terminal="director")
            task=reserve(store.state,1852,"qa","review",1)
            receipt=task["id"]
            acknowledge(store.state,receipt,1,"qa-worker")
            store.state["tasks"]={"1852":dict(active=receipt,stage="qa",criteria=["Verify the delivered Task."])}
            area=action_area(cfg,receipt)
            (area/"grant").mkdir(parents=True)
            (area/"outbox").mkdir()
            subject=dict(container="c"*64,run="run",pid=12)
            seen=Mock()
            live=Mock(return_value=dict(address="qa-worker",state="live"))
            def tick(t):
                return observe_missing_verdict(cfg,store,receipt,lambda:True,read=live,probe=seen,clock=lambda:t)
            with patch("kit.runtime.monitor.subprocess.run") as send:
                seen.return_value=dict(state="running",**subject)
                tick(10)
                tick(20)
                self.assertEqual(store.state["tasks"]["1852"]["active"],receipt)
                seen.return_value=dict(state="exited",**subject)
                tick(30)
                tick(30)
                send.assert_called_once()
                self.assertEqual(store.state["actions"][receipt]["qaProgress"]["checkAt"],40)
                self.assertEqual(tick(40)["owner"],"director")
                self.assertIsNone(tick(40))
                self.assertEqual(list(store.state["reviewAssignments"]),[receipt])
                self.assertIsNone(store.state["tasks"]["1852"]["active"])

    def test_finished_reviewer_without_verdict_assigns_one_decision_without_another_turn(self):
        from kit.runtime.adjudication import overdue_review
        from kit.runtime.reviews import accept_scope_review
        from kit.runtime.worker_receipts import action_area
        from kit.runtime.dispatch import record_launch
        from pathlib import Path
        for stage in ("plan","conformance","qa"):
            with self.subTest(stage=stage),tempfile.TemporaryDirectory() as tmp:
                cfg=dict(machine="m",project="r",worktree=tmp,checkoutRoot=tmp,witness=str(Path(tmp)/"head"))
                store=MemoryStore()
                owner=dict(machine="m",terminal="director")
                store.state["owner"]=owner
                row=reserve(store.state,7,stage,"one",1)
                receipt=row["id"]
                row.update(plan="a"*64,inputHead="b"*40)
                store.state["workerLaunchParents"]={receipt:"t9"}
                record_launch(store.state,receipt,1,"worker")
                if stage=="plan":
                    acknowledge(store.state,receipt,1,"worker")
                store.state["tasks"]={"7":dict(active=receipt,stage=stage,criteria=["AC1"])}
                area=action_area(cfg,receipt)
                (area/"grant").mkdir(parents=True)
                (area/"outbox").mkdir()
                read=Mock()
                def tick():
                    return observe_missing_verdict(cfg,store,receipt,lambda:True,read=read,clock=lambda:100)
                for observation in (None,dict(address="worker",state="live"),dict(address="foreign",state="finished")):
                    read.return_value=observation
                    self.assertIsNone(tick())
                    read.assert_called_with(receipt,"t9",tmp)
                read.return_value=dict(address="worker",state="finished",exit_code=1)
                message=area/"outbox/settle.json"
                message.touch()
                self.assertIsNone(tick())
                message.unlink()
                self.assertEqual(tick()["receipt"],receipt)
                self.assertIsNone(tick())
                assignment=accept_scope_review(store,owner,1,receipt)
                self.assertEqual(accept_scope_review(store,owner,1,receipt),assignment)
                self.assertEqual(current_review_assignments(store.state,5),[assignment])
                self.assertEqual(store.state["actions"][receipt]["missingVerdict"]["exitCode"],1)
                self.assertIsNone(overdue_review(cfg,store,receipt,clock=lambda:1900))
                self.assertEqual((store.state["reviewAssignments"][receipt]["redeliveries"],store.state.get("questions",{})),(1,{}))
                with self.assertRaises(Refused):
                    reserve(store.state,7,stage,"different handoff",1)
                self.assertEqual(store.state["stages"]["7/"+stage],[receipt])

    def test_ack_deadline_reconciles_only_a_provably_unsent_assignment(self):
        cfg=dict(project="r",machine="m",worktree="/fixture",acknowledgmentDeadlineSeconds=10)
        from kit.runtime.worker_receipts import action_area
        with tempfile.TemporaryDirectory() as tmp:
            settings=dict(cfg,checkoutRoot=tmp)
            store=MemoryStore()
            store.state["owner"]=dict(machine="m",terminal="director")
            row=reserve(store.state,7,"refinement","draft",1)
            key=row["id"]
            row.update(reservedAt=100,transport="send-claimed",architectRequest=dict(lead="lead",selfStage="refinement"))
            store.state["actions"]["lead"]=dict(id="lead",epoch=1,issue=7,status="acknowledged",terminal="architect")
            locate=Mock(return_value="architect")
            def observe_lead():
                reconcile_ack(settings,store,key,lambda:True,{},now=lambda:112,find=locate)
                return store.state["actions"][key]["status"]
            self.assertEqual(observe_lead(),"reserved")
            locate.assert_not_called()
            area=action_area(settings,key)
            area.mkdir()
            (area/"attached-in-lead").touch()
            self.assertEqual(observe_lead(),"launched")
            locate.assert_called_once_with("lead","director","/fixture")
        for initial in ("not-sent","send-claimed","legacy"):
            with self.subTest(transport=initial):
                store=MemoryStore()
                store.state["owner"]=dict(machine="m",terminal="director")
                action=reserve(store.state,7,"plan","one",1)
                key=action["id"]
                action.update(reservedAt=100)
                if initial!="legacy":
                    action["transport"]=initial
                else:
                    del action["reservedAt"]
                store.state["tasks"]={"7":dict(active=key,stage="plan")}
                send=Mock(return_value="worker")
                find=Mock(return_value=None)
                def tick(when):
                    return reconcile_ack(cfg,store,key,lambda:True,dict(plan=send),now=lambda:when,find=find)
                tick(100)
                tick(109)
                self.assertFalse(find.called)
                if initial=="send-claimed":
                    store.state["workerLaunchParents"]={key:"t9"}
                tick(110)
                find.assert_called_with(key,"t9" if initial=="send-claimed" else "director","/fixture")
                if initial=="not-sent":
                    send.assert_called_once()
                    find.return_value="worker"
                else:
                    send.assert_not_called()
                tick(120)
                tip=store.tip
                tick(121)
                self.assertEqual(store.tip,tip)
                self.assertIn("unconfirmed",open_action_rows(store.state)[0][2])
                find.return_value="worker"
                tick(122)
                self.assertEqual(store.state["actions"][key]["status"],"launched")
                acknowledge(store.state,key,1,"worker")
                tick(123)
                self.assertNotIn("unconfirmed",open_action_rows(store.state)[0][2])
                self.assertEqual(len(store.state["stages"]["7/plan"]),1)
    def test_event_once_until_evidence_changes(self):
        import json
        from pathlib import Path
        cases = json.loads((Path(__file__).resolve().parents[1]/"fixtures/events.json").read_bytes())
        observed = {}
        for event in cases:
            rec, changed = observe(observed, **event)
            self.assertTrue(changed)
            observed[rec["id"]] = rec
            self.assertFalse(observe(observed, **event)[1])
            self.assertTrue(observe(observed, **dict(event,evidence="new observation"))[1])
        self.assertEqual(len(observed),len(cases))

    def test_incomplete_incident_is_refused(self):
        with self.assertRaises(Refused):
            observe(
                {},
                project="r",
                task=1,
                kind="stall",
                evidence="a",
                owner="",
                wake="callback",
            )
