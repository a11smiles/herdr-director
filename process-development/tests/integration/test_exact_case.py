import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.broker_cli import destination
from kit.runtime.dispatch import new_state,reserve,record_launch
from kit.runtime.plans import save_plan
from kit.runtime.worker_receipts import action_area,receive


class CaseDecisionTests(unittest.TestCase):
    def setUp(self):
        # The process reads the issues a Task names before it dispatches; this world has no tracker.
        reading=patch("kit.runtime.issue_text.read_issue",return_value=dict(title="Task",state="open",type="Task",body=""))
        reading.start()
        self.addCleanup(reading.stop)

    def test_2141_reindex_pair_and_2804_runner_require_the_measured_case_before_qa_approval(self):
        for issue in (2141,2804):
            for correct in (False,True):
                with self.subTest(issue=issue,correct=correct),tempfile.TemporaryDirectory() as tmp:
                    self.replay(Path(tmp),issue,correct)

    def replay(self,root,issue,correct):
        from kit.runtime.journal import Journal
        repo=root/"project"
        subprocess.run(["git","init","-qb","main",repo],check=True)
        def git(*args):
            return subprocess.check_output(["git","-C",repo,*args],text=True,stderr=subprocess.PIPE).strip()
        criterion=("A completed reindex preserves the other reindex fixture's checkpoint." if issue==2141
                   else "The registered runner invokes the intended generator.")
        if issue==2141:
            expected=dict(first="reindex-a",second="reindex-b",checkpoint="present")
            script="""const {DatabaseSync}=require('node:sqlite');
const databases={};
for(const name of ['reindex-a','reindex-b','ordinary']) {
  const db=new DatabaseSync('/tmp/'+name+'.db');
  db.exec('create table checkpoints (value integer)');
  databases[name]=db;
}
const first=FIRST, second='reindex-b';
databases[first].exec('insert into checkpoints values (1)');
databases[second].exec('delete from checkpoints');
const found=databases[first].prepare('select value from checkpoints').get();
console.log(JSON.stringify({first,second,checkpoint:found?.value===1?'present':'absent'}));
"""
            (repo/"check.js").write_text(script.replace("FIRST",repr("reindex-a" if correct else "ordinary")))
            verification="Run the checkpoint test with reindex-a followed by reindex-b."
        else:
            expected=dict(runner="intended/run.js",generator="move-map")
            for folder in ("intended","decoy"):
                (repo/folder).mkdir()
                (repo/folder/"run.js").write_text("console.log(JSON.stringify({runner:require('node:path').relative(process.cwd(),__filename),generator:'move-map'}));\n")
            script="require("+repr("./"+("intended" if correct else "decoy")+"/run.js")+");\n"
            (repo/"check.js").write_text(script)
            verification="Run the registered entry and capture the full path of the generator runner."
        git("add",".")
        git("-c","user.name=test","-c","user.email=test@localhost","commit","-qm","Register case fixture")
        head=git("rev-parse","HEAD")
        image=subprocess.check_output(["docker","image","inspect","--format","{{.Id}}","process-vetting-harnesses:disposable"],text=True).strip()
        cfg=dict(project="test/cases",machine="m",worktree=str(repo),checkoutRoot=str(root/"work"),witness=str(root/"witness"),
                 workerImage=image,targets={"qa":dict(role="qa-analyst",harness="codex",brief="Verify the written criterion.")})
        (root/"work").mkdir(mode=0o700)
        remote=root/"journal.git"
        subprocess.run(["git","init","--bare","-q",remote],check=True)
        store=Journal(root/"cache",str(remote))
        state=new_state(cfg["project"])
        state.update(epoch=1,owner=dict(machine="m",terminal="t1"))
        spec=dict(id="case",criterion=criterion,entry="check.js",target="registered case",postcondition="verified",
                  windows=["finish"],environments=["local"],actions=[],teardownActions=[],prerequisites=[],redRequired=False,
                  caseCheck=dict(command=["node","--disable-warning=ExperimentalWarning","check.js"],expected=expected,verification=verification))
        if issue==2804:
            spec["caseCheck"]["decisions"]=["dispatch","approve","resume","completion"]
        text="## Criterion 1\n"+criterion+"\nVerify the registered case.\n\n```process-probes\n"+json.dumps([spec])+"\n```\n## Scope\n- `check.js`\n"
        plan,_=save_plan(root/"witness.plans",text,[criterion])
        action=reserve(state,issue,"qa","decision",1)
        previous="a"*64
        state["actions"][previous]=dict(issue=issue,stage="development",disposition="approved",status="settled",head=head)
        state["tasks"]={str(issue):dict(approvedPlan=plan,artifact=previous,criteria=[criterion],stage="qa",
                                        correction=None,active=action["id"],probeContracts=[spec])}
        action.update(plan=plan,inputHead=head)
        store.append(None,state)
        area=action_area(cfg,previous)
        area.mkdir(parents=True)
        subprocess.run(["git","clone","--bare","-q",repo,area/("verified-"+head+".git")],check=True)
        if issue==2804:
            self.verify_decisions(cfg,store,issue,correct,head)
        with patch("kit.runtime.broker_cli.send_herdr",return_value="t2"):
            self.assertEqual(destination(cfg,store,"qa")(action),"t2")
        tip,state=store.read()
        record_launch(state,action["id"],1,"t2")
        store.append(tip,state)
        area=action_area(cfg,action["id"])
        grant=area/"grant"
        row=dict(phase="green",head=head,fixture=hashlib.sha256(b"test").hexdigest(),environment="local",window="finish",
                 entry="check.js",target="registered case",postcondition="verified",ownedTarget="fixture",observedTarget="fixture",
                 actions=[],teardownActions=[],prerequisites=[],beforeTeardown=True,windowObserved=True,holds=True,observation="passed")
        report=dict(issue=issue,head=head,plan=plan,criteria=[dict(criterion=criterion,evidence="The public check passed.")],
                    report="Observed success",probes={"case":[row]},confidence=dict(level="C3"))
        case_file=grant/"case-evidence.json"
        if case_file.exists():
            report["caseEvidence"]=json.loads(case_file.read_bytes())
        path=root/"report.json"
        path.write_text(json.dumps(report))
        env=dict(os.environ,PROCESS_WORKER_GRANT=str(grant),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t2")
        def worker(*args):
            return subprocess.run([grant/"process-worker",*args],env=env,capture_output=True,text=True)
        ack=worker("ack")
        self.assertEqual(ack.returncode,0,ack.stderr)
        settled=worker("settle","approved",path)
        if not correct:
            if settled.returncode==0:
                self.fail("QA accepted the neighboring case: "+receive(cfg,store,action["id"])["disposition"])
            unknown=json.loads(settled.stderr)
            self.assertEqual((unknown["status"],unknown["owner"],unknown["verification"]),("unknown","qa",verification))
            self.assertEqual(unknown["observed"],dict(expected,first="ordinary") if issue==2141 else dict(expected,runner="decoy/run.js"))
            self.assertFalse((area/"outbox/settle.json").exists())
        else:
            self.assertEqual(settled.returncode,0,settled.stderr)
            self.assertEqual(receive(cfg,store,action["id"])["disposition"],"approved")
            self.assertEqual(report["caseEvidence"]["case"]["observed"],expected)

    def verify_decisions(self,cfg,store,issue,correct,head):
        from kit.runtime.broker import admitted_stage
        from kit.runtime.dispatch import Refused
        from kit.runtime.resume_sources import registered_readback
        from kit.runtime.task_completion import completion_evidence
        _,state=store.read()
        task=state["tasks"][str(issue)]
        task.update(stage="plan",active=None,candidatePlan=task["approvedPlan"],publication=dict(pr=7,head=head))
        binding=dict(slug=cfg["project"])
        with patch("kit.runtime.resume_sources.project_binding",return_value=binding):
            rows,_=registered_readback(cfg,store,state,lambda:True)
        resume=rows[str(issue)]
        self.assertEqual(resume["next"],"resume-verified-task" if correct else "verify-premise")
        pull=dict(checkRollup="SUCCESS",pendingChecks=[],unresolved=[])
        report=completion_evidence(binding,state,issue,cfg=cfg,inspect=lambda *_:pull,status=lambda *_:"Complete")
        self.assertEqual(report["checksVerified"],correct)
        self.verify_plan_approval(cfg,state,issue,correct)
        if correct:
            admitted=admitted_stage(state,issue,"plan","review-premise",1,premise_config=cfg)
            self.assertEqual(admitted["dispatchEvidence"]["case"]["head"],head)
        else:
            with self.assertRaises(Refused) as caught:
                admitted_stage(state,issue,"plan","review-premise",1,premise_config=cfg)
            missing=json.loads(str(caught.exception))
            self.assertEqual((missing["status"],missing["owner"]),("unknown","qa"))
            self.assertEqual(missing["verification"],report["verification"])
            self.assertNotIn(f"{issue}/plan",state["stages"])
            from kit.runtime.workflow import begin_task
            begin_task(state,11,["Verify an independent task."])
            state["tasks"]["11"]["candidatePlan"]="a"*64
            independent=admitted_stage(state,11,"plan","independent",1,premise_config=cfg)
            self.assertEqual(independent["issue"],11)

    def verify_plan_approval(self,cfg,state,issue,correct):
        from copy import deepcopy
        from kit.runtime.broker import admitted_stage
        from kit.runtime.journal import Journal
        state=deepcopy(state)
        task=state["tasks"][str(issue)]
        task["probeContracts"][0]["caseCheck"]["decisions"]=["approve"]
        cfg=dict(cfg,targets=dict(cfg["targets"],plan=dict(role="reviewer",harness="codex",brief="Review the assigned plan.")))
        root=Path(cfg["worktree"]).parent
        remote=root/"plan-journal.git"
        subprocess.run(["git","init","--bare","-q",remote],check=True)
        store=Journal(root/"plan-cache",str(remote))
        action=admitted_stage(state,issue,"plan","verify-approval",1,premise_config=cfg)
        store.append(None,state)
        with patch("kit.runtime.broker_cli.send_herdr",return_value="t3"):
            self.assertEqual(destination(cfg,store,"plan")(action),"t3")
        tip,state=store.read()
        record_launch(state,action["id"],1,"t3")
        store.append(tip,state)
        area=action_area(cfg,action["id"])
        env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="t3")
        worker=area/"grant/process-worker"
        subprocess.run([worker,"ack"],env=env,capture_output=True,check=True)
        settled=subprocess.run([worker,"settle","approved"],env=env,capture_output=True,text=True)
        if correct:
            self.assertEqual(settled.returncode,0,settled.stderr)
            result=receive(cfg,store,action["id"])
            self.assertEqual(result["approvalEvidence"]["case"]["status"],"verified")
        else:
            self.assertNotEqual(settled.returncode,0)
            missing=json.loads(settled.stderr)
            self.assertEqual((missing["status"],missing["case"]),("unknown","case"))
            self.assertFalse((area/"outbox/settle.json").exists())
