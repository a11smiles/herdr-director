import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from kit.runtime.director_channel import DirectorChannel,mailbox,mount_mailbox

from kit.runtime.adjudication import adjudicate_one,overdue_review
from kit.runtime.broker import admitted_stage
from kit.runtime.dispatch import acknowledge
from kit.runtime.directions import record_direction
from kit.runtime.plans import save_plan,save_bytes
from kit.runtime.reviews import record_stop,stopped_review_case
from kit.runtime.worker_receipts import action_area
from kit.runtime.workflow import begin_task, finish_stage
from test_effects import MemoryStore


class AdjudicationTests(unittest.TestCase):
    def test_unavailable_revised_verdict_preserves_the_authoritative_rejection_after_restart(self):
        from kit.runtime.broker import Broker
        from kit.runtime.dispatch import Refused
        from kit.runtime.plans import read_plan
        from kit.runtime.worker_receipts import load_review
        from kit.runtime.reviews import last_authoritative_review
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="r",machine="m",checkoutRoot=tmp,witness=str(Path(tmp)/"head"))
            plans=Path(tmp)/"head.plans"
            store=MemoryStore()
            store.state["owner"]=dict(machine="m",terminal="director")
            begin_task(store.state,12,["Use the public gate."])
            send=Mock(return_value="reviewer")
            def client():
                return Broker("r",store,Mock(),dict(plan=send),machine="m",clock=lambda:10,
                              archive_plan=lambda text,criteria:save_plan(plans,text,criteria),
                              read_plan_text=lambda digest:read_plan(plans,digest).decode(),
                              load_finding=lambda row:load_review(cfg,row),verify_finding=lambda *_:None)
            base=dict(schema=1,epoch=1,issue=12,project="r",expires=20)
            def event(op,actor,**values):
                return client().apply(dict(base,operation=op,**values),actor)
            old=None
            for v,work in enumerate(("Call a helper.","Call the public gate."),1):
                plan=f"## Criterion 1\nUse the public gate.\n{work}\n## Scope\n- `gate`\n"
                digest=event("submit-plan","scope",previous=old,text=plan)["plan"]
                action=event("dispatch","director",stage="plan",target="plan",cause=f"review-{v}")
                worker=dict(stage="plan",cause=action["id"])
                event("ack","worker",target="reviewer",**worker)
                if v==1:
                    prior=action["id"]
                    raw=json.dumps(dict(kind="criterion-gap",criterion="Use the public gate.",
                                        expected="gate invoked",observed="helper invoked")).encode()
                    checksum=hashlib.sha256(raw).hexdigest()
                    area=action_area(cfg,prior)
                    area.mkdir()
                    (area/("finding-"+checksum)).write_bytes(raw)
                    event("settle","worker",target="revision-required",finding=checksum,**worker)
                else:
                    event("settle","worker",target="referred-to-owner",**worker)
                old=digest
            for _ in range(2):
                stored=store.state["actions"][action["id"]]
                last=last_authoritative_review(store.state,stored,lambda row:load_review(cfg,row))
                self.assertEqual((last["receipt"],last["finding"]["observed"]),(prior,"helper invoked"))
                self.assertEqual(event("dispatch","director",stage="plan",target="plan",cause="review-2")["id"],action["id"])
                with self.assertRaises(Refused):
                    event("dispatch","director",stage="plan",target="plan",cause="replacement")
                self.assertFalse(store.state["tasks"]["12"].get("approvedPlan"))
            self.assertEqual(send.call_count,2)

    def test_formatting_only_revision_queues_original_receipt_across_restart(self):
        from kit.runtime.broker import Broker
        from kit.runtime.dispatch import Refused
        from kit.runtime.plans import read_plan
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=MemoryStore()
            store.state["owner"]=dict(machine="m",terminal="t1")
            begin_task(store.state,7,["AC1"])
            send=Mock(return_value="t2")
            finding=dict(kind="criterion-gap",criterion="AC1",expected="pass",observed="failed")
            def restart():
                return Broker("r",store,Mock(),dict(plan=send),clock=lambda:1,machine="m",
                              archive_plan=lambda text,criteria:save_plan(root,text,criteria),
                              read_plan_text=lambda digest:read_plan(root,digest).decode(),
                              verify_finding=lambda *_:None,load_finding=lambda _:finding)
            broker=restart()
            base=dict(schema=1,project="r",issue=7,epoch=1,expires=10)
            original="## Criterion 1\nAC1\nRun probe.\n## Scope\n- `x`\n"
            digest=broker.apply(dict(base,operation="submit-plan",previous=None,text=original),"scope")["plan"]
            event=dict(base,operation="dispatch",stage="plan",target="plan")
            first=broker.apply(dict(event,cause="first"),"director")
            worker=dict(base,stage="plan",cause=first["id"])
            broker.apply(dict(worker,operation="ack",target="t2"),"worker")
            broker.apply(dict(worker,operation="settle",target="revision-required",finding="a"*64),"worker")
            broker.apply(dict(base,operation="submit-plan",previous=digest,text=original.replace("Run probe","Run   probe")),"scope")
            for caller in ("second-worker","renamed-branch"):
                with self.assertRaisesRegex(Refused,"No substantive correction"):
                    restart().apply(dict(event,cause=caller),"director")
            self.assertEqual(list(store.state["reviewAssignments"]),[first["id"]])
            self.assertEqual(send.call_count,1)
            self.assertEqual(restart().apply(dict(event,cause="first"),"director")["id"],first["id"])

    def test_director_cli_accepts_governed_rejection_once_and_preserves_the_last_plan(self):
        from kit.runtime.broker import Broker
        from kit.runtime.reviews import apply_review_ruling,Refused
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=MemoryStore()
            owner=dict(machine="m",terminal="t1")
            director="e"*64
            cfg=dict(project="r",machine="m",worktree=tmp,witness=str(root/"head"),checkoutRoot=tmp,workerImage="fixture")
            store.state.update(owner=owner,directorLaunch=dict(owner,id=director,state="launched"))
            begin_task(store.state,2868,["AC1"])
            def archive(text,criteria):
                return save_plan(root/"head.plans",text,criteria)
            transport=Mock(return_value="t2")
            broker=Broker("r",store,Mock(),{"plan":transport},machine="m",clock=lambda:1,archive_plan=archive,
                          verify_finding=lambda *_:None,review_deadline=3)
            base=dict(schema=1,project="r",issue=2868,epoch=1,expires=10)
            plan=None
            for version in (5,6,7):
                new=broker.apply(dict(base,operation="submit-plan",previous=plan,
                    text=f"## Criterion 1\nAC1\nMeasure version {version}.\n## Scope\n- `x`\n"),"scope")
                plan=new["plan"]
                event=dict(base,operation="dispatch",stage="plan",target="plan",cause=f"worker-v{version}")
                if version==7:
                    with self.assertRaises(Refused):
                        broker.apply(event,"director")
                    task=store.state["tasks"]["2868"]
                    operation=f"review/plan/{task['reviewStop']['receipt']}/{plan}"
                    apply_review_ruling(store,"m",1,dict(project="r",issue=2868,action=operation),
                                        dict(action=operation,route="implement",choice="review-corrected-candidate",criterion="AC1"))
                action=broker.apply(event,"director")
                worker=dict(base,stage="plan",cause=action["id"])
                broker.apply(dict(worker,operation="ack",target="t2"),"worker")
                data=json.dumps(dict(kind="criterion-gap",criterion="AC1",expected="fixture passes",observed=f"failed v{version}")).encode()
                digest=hashlib.sha256(data).hexdigest()
                area=action_area(cfg,action["id"])
                area.mkdir()
                (area/("finding-"+digest)).write_bytes(data)
                broker.apply(dict(worker,operation="settle",target="revision-required",finding=digest),"worker")
                if version==6:
                    receipt=action["id"]
                    self.assertEqual(store.state["reviewAssignments"][receipt]["due"],4)
                    self.assertIsNone(overdue_review(cfg,store,receipt,clock=lambda:3))
                    fallback=overdue_review(cfg,store,receipt,clock=lambda:4)
                    self.assertEqual(list(store.state["questions"]),[fallback])
                    tip=store.tip
                    self.assertIsNone(overdue_review(cfg,store,receipt,clock=lambda:5))
                    self.assertEqual(store.tip,tip)
                    question=store.state["questions"][fallback]
                    from kit.runtime.plans import read_plan
                    details=json.loads(read_plan(root/"head.alerts",question["details"]))
                    evidence=json.loads(details["evidence"])
                    self.assertEqual((evidence["receipt"],evidence["candidate"],evidence["finding"]["observed"]),
                                     (receipt,plan,"failed v6"))
            for caller in ("branch-rename","different-worker"):
                with self.assertRaises(Refused):
                    broker.apply(dict(event,cause=caller),"director")
            self.assertEqual(transport.call_count,3)
            mount_mailbox(cfg,director,["docker","run","fixture"])
            box=mailbox(cfg,director)
            channel=DirectorChannel(cfg,store,broker,Mock())
            env=dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(box/"requests"),PROCESS_DIRECTOR_REPLIES=str(box/"replies"))
            program=Path(__file__).resolve().parents[2]/"kit/bin/process-director"
            def cli(*args):
                with patch("kit.runtime.director_channel.find_director",return_value="t1"), subprocess.Popen(
                        [program,*args],env=env,stdout=subprocess.PIPE,text=True) as child:
                    try:
                        for _ in range(100):
                            channel.process(box)
                            if child.poll() is not None:
                                break
                            time.sleep(.01)
                        return json.loads(child.communicate(timeout=2)[0])
                    finally:
                        if child.poll() is None:
                            child.kill()
            try:
                scope=cli("accept-review",action["id"])
                tip=store.tip
                self.assertEqual(cli("accept-review",action["id"]),scope)
                evidence=json.loads(cli("review-evidence","2868")["evidence"])
                self.assertEqual([row["finding"]["observed"] for row in evidence["sequence"]],
                                 ["failed v5","failed v6","failed v7"])
                self.assertEqual(store.tip,tip)
                self.assertEqual(transport.call_count,3)
            finally:
                channel.close()

    def test_conformance_ruling_receives_both_original_findings_and_refuses_a_hash_only_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            repo=root/"source"
            subprocess.run(["git","init","-q",repo],check=True)
            def commit(value):
                (repo/"value.txt").write_text(value)
                subprocess.run(["git","-C",repo,"add","value.txt"],check=True)
                subprocess.run(["git","-C",repo,"-c","user.name=Fixture","-c","user.email=test@example.invalid",
                    "commit","--allow-empty","-qm","case"],check=True)
                return subprocess.check_output(["git","-C",repo,"rev-parse","HEAD"],text=True).strip()
            first,second,empty=[commit(v) for v in ("first attempt","second attempt","second attempt")]
            issue=2804
            cfg=dict(project="r",machine="m",witness=str(root/"head"),worktree=tmp,checkoutRoot=str(root/"workers"),
                     workerImage="fixture",governorEvidence=str(root/"governor"),taskSources={str(issue):{"implementationRisk":"low"}})
            store=MemoryStore()
            owner=dict(machine="m",terminal="t1")
            director="e"*64
            store.state.update(owner=owner,directorLaunch=dict(owner,id=director,state="launched"))
            begin_task(store.state,issue,["Return the fixture value."])
            task=store.state["tasks"][str(issue)]
            plan,_=save_plan(root/"head.plans","## Criterion 1\nReturn the fixture value.\nUpdate value.txt.\n## Scope\n- `value.txt`\n",task["criteria"])
            dev="d"*64
            task.update(stage="conformance",approvedPlan=plan,artifact=dev)
            actions=store.state["actions"]
            key=str(issue)+"/conformance"
            store.state["stages"][key]=[]
            reviewer=Mock(return_value="t9")
            for index,head in enumerate((first,second)):
                actions[dev]=dict(head=head,issue=issue,stage="development",disposition="approved")
                action=admitted_stage(store.state,issue,"conformance",f"review-{index}",1,require_plan=True)
                acknowledge(store.state,action["id"],1,reviewer(action))
                raw=json.dumps(dict(kind="criterion-gap",criterion=task["criteria"][0],expected="fixed",
                                    observed=f"observed value {index}")).encode()
                finding=save_bytes(root/"findings",raw)
                action["finding"]=finding
                area=action_area(cfg,action["id"])
                area.mkdir(parents=True)
                (area/("finding-"+finding)).write_bytes(raw)
                finish_stage(store.state,issue,action["id"],1,"revision-required")
                record_stop(store.state,task,action)
            def case(head):
                actions[dev]=dict(head=head,issue=issue,stage="development",disposition="approved")
                area=action_area(cfg,dev)
                area.mkdir(parents=True,exist_ok=True)
                (area/("verified-"+head+".git")).symlink_to(repo/".git")
                return stopped_review_case(cfg,store.state,issue,lambda a:root/"findings"/a["finding"],
                                           lambda *_:dict(repository=str(repo)))
            unchanged=case(empty)
            self.assertEqual(unchanged["options"],["return-for-correction"])
            model=Mock()
            adjudicate_one(cfg,store,Mock(),model)
            model.assert_not_called()
            self.assertEqual(store.state["tasks"][str(issue)]["reviewRoute"],"return-for-correction")
            actions=store.state["actions"]
            fixed=case(commit("fixed"))
            self.assertIn("review-corrected-candidate",fixed["options"])
            evidence=json.loads(fixed["evidence"])
            self.assertEqual([r["finding"]["observed"] for r in evidence["sequence"]],["observed value 0","observed value 1"])
            self.assertIn("+second attempt",evidence["sequence"][1]["attemptedCorrection"])
            self.assertIn("+fixed",evidence["correctiveDiff"])
            mount_mailbox(cfg,director,["docker","run","fixture"])
            box=mailbox(cfg,director)
            channel=DirectorChannel(cfg,store,Mock(),Mock())
            env=dict(os.environ,PROCESS_DIRECTOR_REQUESTS=str(box/"requests"),PROCESS_DIRECTOR_REPLIES=str(box/"replies"))
            program=Path(__file__).resolve().parents[2]/"kit/bin/process-director"
            try:
                with patch("kit.runtime.director_channel.find_director",return_value="t1"), \
                        subprocess.Popen([program,"review-evidence",str(issue)],env=env,stdout=subprocess.PIPE,text=True) as cli:
                    try:
                        for _ in range(100):
                            channel.process(box)
                            if cli.poll() is not None:
                                break
                            time.sleep(.02)
                        self.assertEqual(json.loads(cli.communicate(timeout=2)[0]),fixed)
                    finally:
                        if cli.poll() is None:
                            cli.kill()
            finally:
                channel.close()
            def assess(packet):
                self.assertIn("+fixed",packet["evidence"])
                return dict(ruling=dict(packet,actor="codex-governor",model="gpt-6.2-astra",indeterminate=False,
                    choice="review-corrected-candidate",criterion=task["criteria"][0],nextActor="reviewer",
                    closure="Confirm the corrected fixture result."),signature="fixture")
            model.side_effect=assess
            for _ in range(2):
                adjudicate_one(cfg,store,Mock(),model)
            model.assert_called_once()
            current=store.state["tasks"][str(issue)]
            self.assertEqual(current["stage"],"conformance")
            from kit.runtime.broker import Broker
            from kit.runtime.dispatch import Refused
            rejected=MemoryStore()
            rejected.tip,rejected.state=store.read()
            def make_broker():
                return Broker("r",rejected,Mock(),{"conformance":reviewer},machine="m",clock=lambda:1,
                              verify_finding=lambda *_:None)
            broker=make_broker()
            request=dict(schema=1,project="r",issue=issue,epoch=1,stage="conformance",expires=10)
            sent=broker.apply(dict(request,operation="dispatch",target="conformance",cause="directed"),"director")
            broker.apply(dict(request,operation="ack",cause=sent["id"],target="t9"),"worker")
            third=json.dumps(dict(kind="criterion-gap",criterion=task["criteria"][0],expected="fixed",
                                  observed="third distinct measured discrepancy")).encode()
            digest=save_bytes(root/"findings",third)
            verdict=dict(request,operation="settle",cause=sent["id"],target="revision-required",finding=digest)
            broker.apply(verdict,"worker")
            original=rejected.tip
            restarted=make_broker()
            restarted.apply(verdict,"worker")
            self.assertEqual(rejected.tip,original)
            self.assertEqual(rejected.state["tasks"][str(issue)]["stage"],"adjudicate-review-scope")
            for caller in ("renamed finding","next worker"):
                with self.assertRaises(Refused):
                    restarted.apply(dict(request,operation="dispatch",target="conformance",cause=caller),"director")
            from kit.runtime.reviews import accept_scope_review
            assignment=accept_scope_review(rejected,owner,1,sent["id"])
            original=rejected.tip
            self.assertEqual(accept_scope_review(rejected,owner,1,sent["id"]),assignment)
            self.assertEqual(rejected.tip,original)
            packet=stopped_review_case(cfg,rejected.state,issue,lambda a:root/"findings"/a["finding"],
                                       lambda *_:dict(repository=str(repo)),inspect=True)
            self.assertEqual([e["finding"]["observed"] for e in json.loads(packet["evidence"])["sequence"]],
                             ["observed value 0","observed value 1","third distinct measured discrepancy"])
            self.assertEqual(len(rejected.state["stages"][key]),3)
            self.assertEqual(reviewer.call_count,3)
            final=admitted_stage(store.state,issue,"conformance","verify measured correction",1,require_plan=True)
            self.assertEqual(final["inputHead"],actions[dev]["head"])
            self.assertNotIn("reviewPermit",current)
            self.assertEqual(current["stage"],"conformance")
            acknowledge(store.state,final["id"],1,"independent-reviewer")
            finish_stage(store.state,issue,final["id"],1,"approved")
            self.assertEqual(current["stage"],"qa")
    def test_gate_route_uses_governor_once_and_never_spends_an_exhausted_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cfg=dict(machine="m",project="r",witness=str(root/"head"),governorEvidence=str(root/"governor"))
            digest=save_bytes(root/"head.pr-evidence",b"Evidence: correction only changes an approved file.")
            def setup(exhausted):
                store=MemoryStore()
                store.state["owner"]=dict(machine="m",terminal="t1")
                begin_task(store.state,1,["AC1"])
                store.state["tasks"]["1"].update(stage="adjudicate-delivery-gate",publication=dict(head="a"*40),
                    gateDecision=dict(head="a"*40,digest=digest,reason="stage limit" if exhausted else "outside scope",
                                      exhausted=["security"] if exhausted else []))
                return store
            def evaluate(case):
                return dict(ruling=dict(case,actor="codex-governor",model="gpt-6.2-astra",impact="low",
                            impactEvidence="only changes an approved file",choice="correct-within-approved-scope",
                            criterion="AC1",nextActor="developer",closure="Run the original check",indeterminate=False),
                            signature="fixture")
            model=Mock(side_effect=evaluate)
            for spent in (True,False):
                store=setup(spent)
                for _ in range(2):
                    adjudicate_one(cfg,store,Mock(),model)
                task=store.state["tasks"]["1"]
                if spent:
                    self.assertEqual(task["stage"],"owner-decision")
                    self.assertEqual(len(store.state["questions"]),1)
                    model.assert_not_called()
                else:
                    self.assertEqual(task["stage"],"development")
                    self.assertEqual(task["gateCorrection"]["digest"],digest)
                    model.assert_called_once()

    def test_corrected_plan_is_governed_once_and_receives_one_permit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = MemoryStore()
            store.state["owner"] = {"machine":"m","terminal":"t1"}
            begin_task(store.state,1,["AC1"])
            cfg = dict(machine="m",project="r",witness=str(root/"head"),checkoutRoot=tmp,
                       taskSources={"1":{"implementationRisk":"low"}}, governorEvidence=str(root/"governor"))
            for n in range(3):
                task = store.state["tasks"]["1"]
                text = f"## Criterion 1\nAC1\nImplement revision {n}.\n## Scope\n- `a`\n"
                task["candidatePlan"],_ = save_plan(root/"head.plans",text,task["criteria"])
                if n == 2:
                    break
                action = admitted_stage(store.state,1,"plan",str(n),1,require_plan=True)
                acknowledge(store.state,action["id"],1,"t1")
                data = json.dumps(dict(kind="criterion-gap",criterion="AC1",expected="yes",observed=f"failure {n}")).encode()
                action["finding"] = hashlib.sha256(data).hexdigest()
                area = action_area(cfg,action["id"])
                area.mkdir()
                (area/("finding-"+action["finding"])).write_bytes(data)
                finish_stage(store.state,1,action["id"],1,"revision-required")
                record_stop(store.state,task,action)
            def evaluate(case):
                self.assertIn("Implement revision 2.",case["evidence"])
                sequence=json.loads(case["evidence"])["sequence"]
                self.assertEqual([r["finding"]["observed"] for r in sequence],["failure 0","failure 1"])
                for index,entry in enumerate(sequence):
                    self.assertIn(f"Implement revision {index}.",entry["reviewedPlan"])
                    self.assertIn(entry["receipt"],store.state["actions"])
                return {"ruling":dict(case,actor="codex-governor",model="gpt-6.2-astra",
                    choice="review-corrected-candidate",criterion="AC1",nextActor="reviewer",
                    closure="The reviewer verifies AC1.", indeterminate=False), "signature":"fixture"}
            model = Mock(side_effect=evaluate)
            authority = Mock()
            exhausted = MemoryStore()
            exhausted.tip, exhausted.state = store.read()
            exhausted.state["tasks"]["1"]["historyBaseline"] = {"remaining":{"governor":0}}
            adjudicate_one(cfg,exhausted,authority,model)
            tip = exhausted.tip
            adjudicate_one(cfg,exhausted,authority,model)
            model.assert_not_called()
            self.assertEqual(exhausted.tip,tip)
            self.assertEqual(exhausted.state["tasks"]["1"]["reviewRouteReason"],"governor-stage-exhausted")
            adjudicate_one(cfg,store,authority,model)
            adjudicate_one(cfg,store,authority,model)
            model.assert_called_once()
            task = store.state["tasks"]["1"]
            self.assertEqual(task["reviewPermit"]["candidate"],task["candidatePlan"])
            operation=f"review/plan/{task['reviewStop']['receipt']}/{task['candidatePlan']}"
            entry=dict(source="owner decision",instruction="Verify the named criterion with the updated fixture.",
                       scope=dict(issue=1,action=operation),supersedes=None)
            record_direction(cfg,store,entry)
            self.assertNotIn("reviewPermit",store.state["tasks"]["1"])
            self.assertEqual(len(store.state["stages"]["1/plan"]),2)
            adjudicate_one(cfg,store,authority,model)
            self.assertIn(entry["instruction"],model.call_args.args[0]["evidence"])
            self.assertEqual(model.call_count,2)
            adjudicate_one(cfg,store,authority,model)
            self.assertEqual(model.call_count,2)
            task=store.state["tasks"]["1"]
            reviewed = admitted_stage(store.state,1,"plan","corrected",1,require_plan=True)
            self.assertEqual(reviewed["ordinal"],3)
            self.assertNotIn("reviewPermit",task)
