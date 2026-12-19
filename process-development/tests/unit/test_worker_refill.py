import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock,patch
from kit.runtime.broker import admitted_stage,CapacityFull
from kit.runtime.context import stop_guidance
from kit.runtime.dispatch import acknowledge,Refused
from kit.runtime.handoff import action_evidence_members, task_evidence_members
from kit.runtime.interrupted_work import deliver,verify
from kit.runtime.plans import save_plan
from kit.runtime.refill import observe_release,legacy_signal,recover_evidence
from kit.runtime.worker_receipts import action_area
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore
from kit.runtime.worker_receipts import issue_grant
import os
from kit.runtime.plans import read_plan
from kit.runtime.worker_receipts import receive
from kit.runtime.dispatch import record_launch
import subprocess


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
            self.assertEqual((dep["due"],dep["leaves"]),(20,[]))
            self.assertRegex(dep["unknown"],r"^OSError at refill\.py:\d+ in refresh_dependencies$")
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

    def test_worker_release_holds_corrupt_evidence_and_preserves_interrupted_work(self):
        with self.subTest('an interrupted worker preserves scoped work holds a missing source and'):
            with self.subTest('a finished receipt preserves scoped work and a resume rechecks capacity'):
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
                self.assertIn("interrupted-work/"+digest,action_evidence_members(state))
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
            with self.subTest('a missing source holds the transfer until the original files are recovered'):
                self.setUp()
                saved=self.area.with_name("missing")
                self.area.rename(saved)
                self.assertEqual(self.observe()["evidenceState"],"await-source-readback")
                with self.assertRaisesRegex(Refused,"before transferring"):
                    task_evidence_members(self.store.state)
                saved.rename(self.area)
                recover_evidence(self.cfg,self.store,self.receipt,"t1",lambda:True)
                self.assertEqual(self.store.state["workerRefills"][self.receipt]["evidenceState"],"captured")
                self.assertIn("interrupted-work/"+self.store.state["actions"][self.receipt]["interruptedEvidence"],
                              action_evidence_members(self.store.state))
            with self.subTest('a final interruption closes the stage and preserves the original files'):
                self.setUp()
                self.store.state["actions"][self.receipt]["ordinal"]=5
                self.observe()
                state=self.store.state
                self.assertEqual(stop_guidance(state,7)["next"],"route-owner-decision")
                self.assertEqual(state["actions"][self.receipt]["disposition"],"exhausted")
                self.assertIn("interruptedEvidence",state["actions"][self.receipt])
                with self.assertRaises(Refused):
                    admitted_stage(state,7,"development","resume",1)
        with self.subTest('corrupt evidence cannot reserve a second development turn'):
            self.setUp()
            self.observe()
            _,state=self.store.read()
            digest=state["actions"][self.receipt]["interruptedEvidence"]
            (self.root/"head.interrupted-work"/digest).write_bytes(b"incomplete")
            with self.assertRaisesRegex(Refused,"differs"):
                admitted_stage(state,7,"development","resume",1,check_interrupted=lambda _,issue,source,plan:
                               verify(self.cfg,source,plan,"a"*40))
            self.assertEqual(state["stages"]["7/development"],[self.receipt])
        with self.subTest('proof deadline and architect draft review gates before dispatch'):
            with self.subTest('2808 pipe proof preserves the temporary deadline or delivers the requi'):
                import sys
                from kit.runtime.broker import Broker
                from kit.runtime.plans import save_plan
                from kit.runtime.probe_evidence import probe_contracts,verify_proof
                from kit.runtime.train_source import git
                for retained in (False,True):
                    with self.subTest(retained=retained),tempfile.TemporaryDirectory() as tmp:
                        root=Path(tmp)
                        repo=root/"delivery"
                        repo.mkdir()
                        git(repo,"init","--template=","-qb","main")
                        git(repo,"config","user.name","Fixture")
                        git(repo,"config","user.email","fixture@localhost")
                        criterion="Release the pipe writer." if not retained else "Maintain a regression for releasing the pipe writer."
                        def commit(message):
                            git(repo,"add",".")
                            git(repo,"commit","-qm",message)
                            return git(repo,"rev-parse","HEAD")
                        program=repo/"driver.py"
                        program.write_text("def finish(fd): pass\n")
                        red_head=commit("Leave the pipe writer open")
                        # Only the outer runner sets a deadline. The delivered regression checks EOF.
                        check="import os\nfrom driver import finish\nr,w=os.pipe()\nfinish(w)\nassert os.read(r,1)==b''\nprint('observed EOF')\n"
                        def observe(head):
                            try:
                                run=subprocess.run([sys.executable,"-B","-c",check],cwd=repo,capture_output=True,text=True,timeout=1)
                                return dict(head=head,exit=run.returncode,observation=(run.stdout or run.stderr).strip())
                            except subprocess.TimeoutExpired:
                                return dict(head=head,exit=124,observation="The owned read pipe stayed open at the probe deadline.")
                        red=observe(red_head)
                        self.assertEqual(red["exit"],124)
                        program.write_text("import os\ndef finish(fd): os.close(fd)\n")
                        base=commit("Release the pipe writer")
                        cfg=dict(project="r",machine="host",checkoutRoot=tmp,witness=tmp+"/head",workerImage="image")
                        store=MemoryStore()
                        prior="a"*64
                        review="b"*64
                        area=action_area(cfg,prior)
                        area.mkdir()
                        subprocess.run(["git","clone","--bare","-q",repo,area/("verified-"+base+".git")],check=True)
                        probe=dict(id="pipe",criterion=criterion,entry="driver.finish",target="owned pipe",postcondition="reader observes EOF",
                                   windows=["shutdown"],environments=["python"],prerequisites=[],actions=[],teardownActions=[],redRequired=True)
                        if retained:
                            probe["retainedTest"]=dict(path="test_pipe.py",requirementQuote=criterion)
                        text=f"## Criterion 1\n{criterion}\nObserve EOF on the owned reader.\n```process-probes\n{json.dumps([probe])}\n```\n## Scope\n- `driver.py`\n- `test_pipe.py`\n"
                        plan,_=save_plan(root/"head.plans",text,[criterion])
                        finding=dict(kind="criterion-gap",criterion=criterion,expected="EOF",observed="missing observation",proof="pipe")
                        state=store.state
                        state.update(owner=dict(machine="host"),tasks={"2808":dict(stage="conformance",active=None,artifact=prior,
                                     approvedPlan=plan,criteria=[criterion],resolved=[],correction=None,probeContracts=probe_contracts(text,[criterion]))})
                        state["actions"][prior]=dict(id=prior,issue=2808,stage="development",head=base,status="settled",disposition="approved")
                        state["actions"][review]=dict(id=review,issue=2808,stage="conformance",inputHead=base,status="settled",
                                                      disposition="revision-required",plan=plan,finding="f"*64)
                        state["stages"].update({"2808/conformance":[review],"2808/development":[prior]})
                        broker=Broker("r",store,Mock(),{"development":lambda _: "t2"},machine="host",load_finding=lambda _:finding)
                        action=broker.apply(dict(operation="correct-finding",project="r",issue=2808,schema=1,expires=4102444800,
                                                 epoch=1,receipt=review),"signature")
                        assigned=action["proofAssignment"]
                        self.assertEqual(assigned["purpose"],"retained" if retained else "disposable")
                        area=action_area(cfg,action["id"])
                        area.mkdir()
                        issue_grant(cfg,action,["docker","run","image","harness"],base=base,plan=text.encode(),criteria=[criterion])
                        green_head=base
                        if retained:
                            (repo/"test_pipe.py").write_text(check)
                            green_head=commit("Maintain the EOF regression")
                        report=dict(assignment=assigned,command="exercise driver.finish with an owned pipe",red=red,green=observe(green_head))
                        self.assertEqual(report["green"]["exit"],0)
                        if not retained:
                            (repo/"test_pipe.py").write_text(check)
                            extra=commit("Attempt to ship the disposable probe")
                            with self.assertRaisesRegex(Refused,"must leave the delivery head at"):
                                verify_proof(assigned,dict(report,green=observe(extra)),base,extra,repo)
                            git(repo,"switch","--detach",base)
                        file=root/"probe.json"
                        file.write_text(json.dumps(report))
                        env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t2")
                        for args in (["ack"],["settle","approved",file]):
                            subprocess.run([area/"grant/process-worker",*args],cwd=repo,env=env,capture_output=True,check=True)
                        receipt=receive(cfg,store,action["id"])
                        self.assertEqual(json.loads(read_plan(root/"head.review-evidence",receipt["assessment"])),report)
                        next_review=admitted_stage(store.state,2808,"conformance","check recorded proof",1,require_plan=True)
                        self.assertEqual((next_review["inputHead"],next_review["proofEvidence"]),(green_head,receipt["assessment"]))
            with self.subTest('signed architect draft requires a separate codex review before develop'):
                store=MemoryStore()
                state=store.state
                state.update(owner=dict(machine="host",terminal="t1"),tasks={"7":dict(stage="plan",active=None,criteria=["one"],
                                                                                     resourceAssessment="await-draft")})
                action=admitted_stage(state,7,"refinement","director/draft",1,require_plan=True)
                record_launch(state,action["id"],1,"t2")
                store.append(0,state)
                with tempfile.TemporaryDirectory() as tmp:
                    cfg=dict(project="r",machine="host",checkoutRoot=tmp,workerImage="image",witness=tmp+"/witness")
                    area=action_area(cfg,action["id"])
                    area.mkdir()
                    issue_grant(cfg,action,["docker","run","image","harness"],criteria=["one"])
                    env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t2")
                    text="## Criterion 1\n> one\nVerify the result.\n## Scope\n- `a.py`\n"
                    file=area/"draft"
                    file.write_text(json.dumps(dict(issue=7,previous=None,text=text,resources=dict(sql=False,heavy=True))))
                    for args in (["ack"],["settle","approved",file]):
                        subprocess.run([area/"grant/process-worker",*args],env=env,capture_output=True,check=True)
                    receive(cfg,store,action["id"])
                    state=store.state
                    task=state["tasks"]["7"]
                    self.assertEqual(task["stage"],"plan")
                    self.assertNotIn("approvedPlan",task)
                    self.assertEqual(task["resources"],dict(files=["a.py"],sql=False,heavy=True))
                    self.assertTrue(task["recheckClaims"])
                    self.assertEqual(read_plan(Path(tmp)/"witness.plans",task["candidatePlan"]).decode(),text)
                    for stage in ("development","refinement"):
                        with self.assertRaises(Refused):
                            admitted_stage(state,7,stage,"extra",1,require_plan=True)
                    review=admitted_stage(state,7,"plan","independent",1,require_plan=True)
                    self.assertEqual((review["ordinal"],review["plan"]),(1,task["candidatePlan"]))



    def test_completed_outbox_or_unconfirmed_terminal_can_never_release_the_original_slot(self):
        before=self.store.tip
        self.status.write_text("WAITING: fixture")
        self.observe("unknown")
        (self.area/"outbox/settle.json").write_text("{}")
        self.observe()
        self.assertEqual(self.store.tip,before)
        self.assertFalse(self.store.state.get("workerRefills"))
