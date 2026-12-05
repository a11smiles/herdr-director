import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock,patch
from kit.runtime.broker import admitted_stage,CapacityFull
from kit.runtime.context import stop_guidance
from kit.runtime.dispatch import acknowledge,Refused
from kit.runtime.handoff import required_members
from kit.runtime.interrupted_work import deliver,verify
from kit.runtime.plans import save_plan
from kit.runtime.refill import observe_release,legacy_signal,recover_evidence
from kit.runtime.worker_receipts import action_area
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class WorkerReleaseTests(unittest.TestCase):
    def test_missing_worker_is_reconciled_without_authorizing_another_developer(self):
        self.assertTrue(observe_release(self.cfg,self.store,self.receipt,lambda:True,read=lambda *_:None)["missingWorker"])
        self.assertEqual(self.store.state["tasks"]["7"]["active"],self.receipt)
        from kit.runtime.refill import refresh_dependencies,dependency_delivery
        self.store.state["directorLaunch"]=dict(id="e"*64)
        channel=Mock(cfg=self.cfg,store=self.store)
        owner=self.store.state["owner"]
        with patch("kit.runtime.refill.project_binding",return_value={"slug":"r"}),patch("kit.runtime.herdr.find_director",return_value=None):
            dep=refresh_dependencies(channel,self.receipt,owner,1,clock=lambda:20,observe=Mock(side_effect=OSError))
            self.assertEqual((dep["due"],dep["unknown"],dep["leaves"]),(20,"OSError",[]))
            send=Mock()
            dependency_delivery(channel,self.receipt,owner,1,clock=lambda:20,run=send)
            send.assert_not_called()
            self.assertEqual(self.store.state["workerRefills"][self.receipt]["dependencies"]["delivery"]["state"],"delivery-failed")
        self.observe("live")
        row=self.store.state["workerRefills"][self.receipt]
        self.assertNotIn("missingWorker",row)
        self.assertEqual(row["next"],"worker-present")

    def test_deadline_survives_restart_and_acknowledgment_binds_the_observed_graph(self):
        from kit.runtime.refill import refresh_dependencies,dependency_delivery,acknowledge_dependencies
        channel=Mock(store=self.store,cfg=self.cfg)
        self.cfg["acknowledgmentDeadlineSeconds"]=5
        owner=self.store.state["owner"]
        self.store.state["directorLaunch"]=dict(id="e"*64)
        self.store.state["workerRefills"]={self.receipt:dict(issue=7,signal={"kind":"WAITING"})}
        graph=dict(repository="r",issue=7,relationships=[],edges={"7":[]},leaves=[7],cycles=[])
        send=Mock(return_value=Mock(returncode=0))
        with patch("kit.runtime.refill.project_binding",return_value={"slug":"r"}),patch("kit.runtime.herdr.find_director",return_value="t1"):
            def poll(t):
                refresh_dependencies(channel,self.receipt,owner,1,clock=lambda:t,observe=lambda *_:graph)
                dependency_delivery(channel,self.receipt,owner,1,clock=lambda:t,run=send)
            poll(20)
            poll(24)
            send.assert_not_called()
            poll(25)
            poll(31)
            send.assert_called_once()
            acknowledge_dependencies(self.store,owner,1,dict(graph,leaves=[8]))
            dep=self.store.state["workerRefills"][self.receipt]["dependencies"]
            self.assertEqual(dep["delivery"]["state"],"sent")
            acknowledge_dependencies(self.store,owner,1,graph,clock=lambda:32)
            poll(40)
            dep=self.store.state["workerRefills"][self.receipt]["dependencies"]
            self.assertEqual((dep["due"],dep["delivery"]["state"],dep["delivery"]["acknowledgedAt"]),(25,"acknowledged",32))
            self.assertEqual(send.call_count,1)

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.cfg=dict(machine="m",project="r",worktree=temp.name,witness=str(self.root/"head"),checkoutRoot=temp.name)
        self.store=MemoryStore()
        self.store.state["owner"]=dict(machine="m",terminal="t1")
        self.text="## Criterion 1\nWrite the result.\nInspect the output.\n## Scope\n- `content`\n- `removed`\n- `link`\n"
        criteria=["Write the result."]
        self.plan,_=save_plan(self.root/"head.plans",self.text,criteria)
        begin_task(self.store.state,7,criteria)
        self.task=self.store.state["tasks"]["7"]
        self.task.update(stage="development",approvedPlan=self.plan)
        self.worker=admitted_stage(self.store.state,7,"development","start",1)
        self.receipt=self.worker["id"]
        acknowledge(self.store.state,self.receipt,1,"t2")
        self.area=action_area(self.cfg,self.receipt)
        self.status=self.area/"checkout/.plans/director/status.md"
        self.status.parent.mkdir(parents=True)
        (self.area/"outbox").mkdir()
        (self.area/"grant").mkdir()
        (self.area/"grant/base").write_text("a"*40)
        (self.area/"checkout/content").write_bytes(b"partial work\n")
        (self.area/"checkout/private").write_bytes(b"outside the plan")
        (self.area/"checkout/link").symlink_to("../private")
        self.status.write_text("WAITING: inherited from the original Git tree")
        (self.area/"initial-status.json").write_text(json.dumps(legacy_signal(self.area)))

    def observe(self,terminal="finished"):
        read=Mock(return_value=dict(state=terminal,address="t2"))
        return observe_release(self.cfg,self.store,self.receipt,lambda:True,read=read)

    def test_finished_receipt_preserves_scoped_work_and_resume_rechecks_capacity_without_resetting_turns(self):
        original=self.store.read()[0]
        self.observe("live")
        self.assertEqual(self.store.read()[0],original)
        self.status.write_text("BLOCKED: #999 proposed by a reviewer")
        pending=self.observe("live")
        self.assertEqual((pending["signal"]["kind"],self.store.state["tasks"]["7"]["active"]),("BLOCKED",self.receipt))
        self.assertNotIn("999",json.dumps(pending))
        self.observe()
        tip,state=self.store.read()
        self.assertEqual(stop_guidance(state,7)["next"],"recover-development")
        digest=state["actions"][self.receipt]["interruptedEvidence"]
        self.assertIn("interrupted-work/"+digest,required_members(state))
        self.observe()
        self.assertEqual(self.store.tip,tip)
        with self.assertRaises(CapacityFull):
            admitted_stage(state,7,"development","resume",1,capacity=lambda:(1,["t1"]))
        admission=Mock(return_value=dict(hotFiles=[]))
        resumed=admitted_stage(state,7,"development","resume",1,capacity=lambda:(2,["t1"]),project_admission=admission)
        self.assertEqual((resumed["ordinal"],resumed["interruptedWork"]["receipt"]),(2,self.receipt))
        admission.assert_called_once()
        grant=self.root/"next"
        grant.mkdir()
        deliver(self.cfg,grant,resumed,"a"*40)
        with tarfile.open(grant/"interrupted-work.tar") as archive:
            self.assertEqual(archive.getnames(),["files/content","manifest.json"])
            self.assertEqual(archive.extractfile("files/content").read(),b"partial work\n")
            files=json.load(archive.extractfile("manifest.json"))["files"]
            self.assertEqual(files["removed"],dict(absent=True))
            self.assertEqual(files["link"],dict(link="../private"))
        (grant/"interrupted-work.tar").unlink()
        with self.assertRaisesRegex(Refused,"another receipt"):
            deliver(self.cfg,grant,resumed,"b"*40)
        self.assertFalse((grant/"interrupted-work.tar").exists())
        (self.root/"head.interrupted-work"/digest).write_bytes(b"damaged archive")
        with self.assertRaisesRegex(Refused,"differs"):
            deliver(self.cfg,grant,resumed,"a"*40)
        self.assertEqual(list(grant.iterdir()),[])

    def test_missing_source_holds_transfer_until_original_files_are_recovered(self):
        saved=self.area.with_name("missing")
        self.area.rename(saved)
        self.assertEqual(self.observe()["evidenceState"],"await-source-readback")
        with self.assertRaisesRegex(Refused,"before transferring"):
            required_members(self.store.state)
        saved.rename(self.area)
        recover_evidence(self.cfg,self.store,self.receipt,"t1",lambda:True)
        self.assertEqual(self.store.state["workerRefills"][self.receipt]["evidenceState"],"captured")
        self.assertIn("interrupted-work/"+self.store.state["actions"][self.receipt]["interruptedEvidence"],
                      required_members(self.store.state))

    def test_final_interruption_closes_stage_and_preserves_original_files(self):
        self.store.state["actions"][self.receipt]["ordinal"]=5
        self.observe()
        state=self.store.state
        self.assertEqual(stop_guidance(state,7)["next"],"route-owner-decision")
        self.assertEqual(state["actions"][self.receipt]["disposition"],"exhausted")
        self.assertIn("interruptedEvidence",state["actions"][self.receipt])
        with self.assertRaises(Refused):
            admitted_stage(state,7,"development","resume",1)

    def test_corrupt_evidence_cannot_reserve_a_second_development_turn(self):
        self.observe()
        _,state=self.store.read()
        digest=state["actions"][self.receipt]["interruptedEvidence"]
        (self.root/"head.interrupted-work"/digest).write_bytes(b"incomplete")
        with self.assertRaisesRegex(Refused,"differs"):
            admitted_stage(state,7,"development","resume",1,check_interrupted=lambda _,issue,source,plan:
                           verify(self.cfg,source,plan,"a"*40))
        self.assertEqual(state["stages"]["7/development"],[self.receipt])

    def test_completed_outbox_or_unconfirmed_terminal_can_never_release_the_original_slot(self):
        before=self.store.tip
        self.status.write_text("WAITING: fixture")
        self.observe("unknown")
        (self.area/"outbox/settle.json").write_text("{}")
        self.observe()
        self.assertEqual(self.store.tip,before)
        self.assertFalse(self.store.state.get("workerRefills"))
