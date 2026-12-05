"""Replay the two #2732 prerequisite failures at the normal plan submission and signed verdict boundaries."""
import fcntl
import hashlib
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from kit.runtime.authority import Authority
from kit.runtime.broker import Broker,admitted_stage
from kit.runtime.dispatch import record_launch
from kit.runtime.plans import save_plan
from kit.runtime.reviews import Refused,retain_finding
from kit.runtime.worker_receipts import action_area,issue_grant,receive
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class PlanPrerequisiteTests(unittest.TestCase):
    def test_2804_signed_revision_retains_expected_entries_and_checks_each_representation_before_dispatch(self):
        criterion="Change the ready rule without losing the recorded status entries."
        original=json.loads((Path(__file__).resolve().parents[1]/"fixtures/reviewer/rule-contract.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            key=root/"scope-key"
            subprocess.run(["ssh-keygen","-qt","ed25519","-N","","-f",key],check=True)
            signers=root/"signers"
            signers.write_text("process-scope "+key.with_suffix(".pub").read_text())
            trust=Authority(signers)
            store=MemoryStore()
            store.state["owner"]=dict(machine="host",terminal="director")
            begin_task(store.state,2804,[criterion])
            broker=Broker("r",store,trust,{},clock=lambda:1,machine="host",archive_plan=lambda t,c:save_plan(root/"plans",t,c))
            def submit(contract,previous):
                body=f"## Criterion 1\n> {criterion}\nCompare each status entry.\n"
                if contract is not None:
                    body+="```process-review-contract\n"+json.dumps(contract)+"\n```\n"
                body+="## Scope\n- `rules.py`"
                request=dict(schema=1,operation="submit-plan",project="r",issue=2804,previous=previous,text=body,expires=10,epoch=1)
                return broker.apply(request,trust.sign(request,key))["plan"]
            baseline=submit(original,None)
            changed=copy.deepcopy(original)
            for role in ("producer","rendered","consumer"):
                changed[role]["ready"]="daily"
            for stale_role in ("producer","rendered","consumer"):
                bad=copy.deepcopy(changed)
                bad[stale_role]["ready"]="hourly"
                with self.subTest(stale_role=stale_role),self.assertRaises(Refused):
                    submit(bad,baseline)
            omitted=copy.deepcopy(changed)
            omitted["expected"].remove("complete")
            for role in ("producer","rendered","consumer"):
                del omitted[role]["complete"]
            for bad in (omitted,None):
                with self.assertRaises(Refused):
                    submit(bad,baseline)
            self.assertEqual(store.state["tasks"]["2804"]["candidatePlan"],baseline)
            self.assertEqual(store.state["actions"],{})
            accepted=submit(changed,baseline)
            self.assertEqual(admitted_stage(store.state,2804,"plan","review",1,require_plan=True)["plan"],accepted)

    def test_worker_and_broker_require_a_scoped_origin_for_each_revised_blocker(self):
        criterion="Return the recorded decision."
        gap=dict(kind="criterion-gap",criterion=criterion,expected="Use the recorded decision.",observed="Section 1 rereads the current default.")
        evidence=dict(kind="plan-findings",findings=[gap])
        text=f"## Criterion 1\n> {criterion}\nTest a changed default.\n## Scope\n- `reader.py`"
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(project="p",machine="host",checkoutRoot=tmp,workerImage="test-image")
            action=dict(issue=2793,id="a"*64,epoch=1,stage="plan")
            area=action_area(cfg,action["id"])
            area.mkdir(parents=True)
            extra=dict(kind="extra-step",step="Add a dashboard.",expected="Keep only the required operation.",observed="Unrelated dashboard.")
            history=[dict(receipt="original",references=["original/1","original/2"],
                          finding=dict(kind="plan-findings",findings=[gap,extra]))]
            issue_grant(cfg,action,["docker","test-image"],criteria=[criterion],plan=text.encode(),review_history=history)
            env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="worker")
            for origins,new_gap,accepted in ((None,False,False),([],False,False),(["foreign/1"],False,False),
                                            (["missed"],False,False),(["introduced"],True,True),(["missed"],True,True),
                                            (["original/1"],False,True)):
                with self.subTest(origins=origins):
                    data=dict(evidence)
                    if new_gap:
                        data["findings"]=[dict(gap,observed="Section 1 discards the stored decision on restart.")]
                    if origins is not None:
                        data["origins"]=origins
                    if origins==["original/1"]:
                        data["resolutions"]=[dict(reference="original/2",evidence="The prior extra check was removed from the actual test plan.")]
                    raw=json.dumps(data).encode()
                    digest=hashlib.sha256(raw).hexdigest()
                    file=area/"report.json"
                    file.write_bytes(raw)
                    # Use a fresh delivery directory for each independent rehearsal.
                    out=area/("out-"+digest)
                    out.mkdir()
                    worker=subprocess.run([area/"grant/process-worker","settle","revision-required",file],
                                          env=dict(env,PROCESS_WORKER_OUTBOX=str(out)),capture_output=True)
                    self.assertEqual(worker.returncode==0,accepted,worker.stderr)
                    (area/"outbox"/(digest+".finding")).write_bytes(raw)
                    def receive_raw():
                        retain_finding(area,digest,[criterion],text,stage="plan",prior_findings={"original/1":gap,"original/2":extra})
                    if accepted:
                        receive_raw()
                    else:
                        with self.assertRaises(Refused):
                            receive_raw()

    def test_2732_review_reports_both_failures_and_accepts_the_measured_admission_and_layouts(self):
        criteria=["Run the stream at its admitted entry point.","Resolve the project guide's link in both supported layouts.",
                  "Run the shared tool without project-specific delegates.","Preserve the evidence hash and its live reference."]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            key=root/"scope-key"
            subprocess.run(["ssh-keygen","-qt","ed25519","-N","","-f",key],check=True)
            signers=root/"signers"
            signers.write_text("process-scope "+key.with_suffix(".pub").read_text())
            trust=Authority(signers)
            store=MemoryStore()
            store.state["owner"]=dict(machine="host",terminal="director")
            cfg=dict(project="r",machine="host",witness=str(root/"head"),checkoutRoot=str(root/"agents"),workerImage="image")
            broker=Broker("r",store,trust,None,clock=lambda:1,machine="host",archive_plan=lambda text,c:save_plan(root/"head.plans",text,c))
            gate=root/"stream.py"
            gate.write_text("import fcntl,sys\nwith open(sys.argv[1],'a') as f:\n"
                            " try: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"
                            " except BlockingIOError: print('accepted tools stream'); sys.exit(0)\n"
                            " print('missing admission'); sys.exit(75)\n")
            layouts=[root/"authoring",root/"installed"]
            for layout in layouts:
                (layout/"guide").mkdir(parents=True)
                (layout/"config").write_text("project-owned")
                (layout/"guide/config").write_text("wrong source")
            (layouts[0]/"guide/old-link").symlink_to(layouts[0]/"config")
            (layouts[1]/"guide/old-link").symlink_to(layouts[1]/"guide/config")
            (layouts[0]/"project_tool.py").write_text('print("inventory complete")')
            evidence=b"guide/active-config\n"
            digest=hashlib.sha256(evidence).hexdigest()
            for layout in layouts:
                (layout/"wrapper.py").write_text("import project_tool")
                (layout/"portable.py").write_text('print("inventory complete")')
                (layout/"receipt").write_bytes(evidence)
            def observe(grant):
                index=json.loads((grant/"review-input.json").read_text())
                lines=(grant/"plan.md").read_text().splitlines()
                self.assertEqual(index["scope"]["pathCount"],180)
                self.assertEqual([row["criterion"] for row in index["criteria"]],criteria)
                work=["\n".join(lines[r["firstLine"]-1:r["lastLine"]]) for r in index["criteria"]]
                findings=[]
                with (root/"admission").open("a") as lock:
                    def invoke():
                        return subprocess.run([sys.executable,gate,lock.name],capture_output=True,text=True)
                    self.assertEqual(invoke().returncode,75)
                    if "Acquire the lock" in work[0]:
                        fcntl.flock(lock,fcntl.LOCK_EX)
                    trial=invoke()
                    if trial.returncode or trial.stdout.strip()!="accepted tools stream":
                        findings.append(dict(kind="criterion-gap",criterion=criteria[0],expected="Criterion 1: the admitted stream succeeds.",
                                             observed="Criterion 1: unlocked execution returns 75 before the stream runs."))
                target=work[1].partition("Link target: ")[2].splitlines()[0]
                actual=[(layout/"guide"/target).read_text() for layout in layouts]
                if actual!=["project-owned","project-owned"]:
                    findings.append(dict(kind="criterion-gap",criterion=criteria[1],expected="Criterion 2: resolve both project config sources.",
                                         observed="Criterion 2: the installed link selects the same-named wrong source."))
                runner=work[2].partition("Run: ")[2].splitlines()[0]
                for layout in layouts:
                    run=subprocess.run([sys.executable,runner],cwd=layout,text=True,capture_output=True)
                    if run.returncode or run.stdout.strip()!="inventory complete":
                        findings.append(dict(kind="criterion-gap",criterion=criteria[2],expected="The shared command runs in both layouts.",
                                             observed=f"The command fails in {layout.name} without its project-only delegate."))
                        break
                for layout in layouts:
                    receipt=layout/"receipt"
                    self.assertEqual(hashlib.sha256(receipt.read_bytes()).hexdigest(),digest)
                    target=layout/receipt.read_text().strip()
                    if "Restore the live reference" in work[3]:
                        target.symlink_to("../config")
                    if not target.is_file() or target.read_text()!="project-owned":
                        findings.append(dict(kind="criterion-gap",criterion=criteria[3],expected="The unchanged receipt resolves the live input.",
                                             observed="The digest matches while the live input named by the receipt is missing."))
                        break
                return findings
            for n,admission,target in ((2732,"Invoke without admission.","old-link"),(2794,"Acquire the lock before invoking.","../config")):
                begin_task(store.state,n,criteria)
                text=(f"## Criterion 1\n> {criteria[0]}\n{admission} Verify the admitted and refused results.\n"
                      f"## Criterion 2\n> {criteria[1]}\nLink target: {target}\nCheck both layouts.\n"
                      f"## Criterion 3\n> {criteria[2]}\nRun: {'wrapper.py' if n==2732 else 'portable.py'}\n"
                      f"## Criterion 4\n> {criteria[3]}\n{'Verify the digest only.' if n==2732 else 'Restore the live reference and check the digest.'}\n## Scope\n"+
                      "\n".join(f"- `path-{i}`" for i in range(180)))
                request=dict(schema=1,operation="submit-plan",project="r",issue=n,previous=None,text=text,expires=10,epoch=1)
                broker.apply(request,trust.sign(request,key))
                tip,state=store.read()
                action=admitted_stage(state,n,"plan","review",1,require_plan=True)
                record_launch(state,action["id"],1,"worker")
                store.append(tip,state)
                area=action_area(cfg,action["id"])
                area.mkdir(parents=True)
                issue_grant(cfg,action,["docker","run","image"],criteria=criteria,plan=text.encode())
                grant=area/"grant"
                findings=observe(grant)
                self.assertEqual([r["criterion"] for r in findings],criteria if n==2732 else [])
                env=dict(os.environ,PROCESS_WORKER_GRANT=str(grant),PROCESS_WORKER_OUTBOX=str(area/"outbox"),HC_TERMINAL_ID="worker")
                def relay(*args):
                    subprocess.run([grant/"process-worker",*args],env=env,check=True,capture_output=True)
                relay("ack")
                if findings:
                    file=root/"finding.json"
                    file.write_text(json.dumps(dict(kind="plan-findings",findings=findings)))
                    relay("settle","revision-required",file)
                else:
                    relay("settle","approved")
                self.assertEqual(receive(cfg,store,action["id"])["disposition"],"revision-required" if findings else "approved")
