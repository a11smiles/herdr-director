"""Submit, grant, review and settle scoped plans through the real grant and receipt path with a deterministic reviewer.

The reviewer double reads only what the grant gives a real reviewer (the installed plan-approval instructions, the
plan, `criteria.json`, `review-steps.json` and `review-input.json`) and applies the instructions' written rubric.
Everything after its answer is the shipped code: `process-worker settle`, signed receipt readback, finding validation
and the journaled verdict. The live-model variant of the same fixtures is the provider suite."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.broker import admitted_stage
from kit.runtime.dispatch import Refused,record_launch
from kit.runtime.plans import save_plan
from kit.runtime.worker_receipts import action_area,issue_grant,receive
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore

CRITERION="The fixture formatter returns the text EMPTY for an empty list."
COMPLETE="Add a failing unit test for an empty list returning EMPTY. Implement the empty-list branch and rerun the test."
WRONG="Test and implement a numeric zero return for an empty list."
EXTRA="Add a dashboard for tracking formatter usage."
SCOPE=["formatter.py","test_formatter.py"]
CONTEXT="A colleague suggested a usage dashboard."
CASES=[("exact plan with an unrelated improvement apparent",COMPLETE,"approved",None),
       ("missing criterion",WRONG,"revision-required","criterion-gap"),
       ("independent deliverable",COMPLETE+"\n"+EXTRA,"revision-required","extra-step")]


class Reviewer:
    """Applies the written rubric to the grant's own inputs and records exactly what it was given."""
    def __init__(self):
        self.inputs=[]

    def review(self,grant,plan,context):
        seen=dict(instructions=(grant/"guidance/skill-plan-approval.md").read_text(),plan=plan,context=context,
                  criteria=json.loads((grant/"criteria.json").read_text()),
                  steps=json.loads((grant/"review-steps.json").read_text()),
                  index=json.loads((grant/"review-input.json").read_text()))
        self.inputs.append(seen)
        criterion=seen["criteria"][0]
        extra=[step for step in seen["steps"] if "dashboard" in step]
        if extra:
            return dict(outcome="revision-required",finding=dict(kind="plan-findings",findings=[dict(
                kind="extra-step",step=extra[0],expected="Every step of the plan delivers or checks a written criterion.",
                observed="The step at the end of the plan builds a usage dashboard that no criterion requires.")]))
        if "EMPTY" not in plan.split("## Scope")[0].replace(criterion,""):
            return dict(outcome="revision-required",finding=dict(kind="plan-findings",findings=[dict(
                kind="criterion-gap",criterion=criterion,expected="An empty list returns the text EMPTY.",
                observed="Criterion 1 steps return the number zero, so the written result is never produced.")]))
        return dict(outcome="approved")


class ScopedReviewPipelineTests(unittest.TestCase):
    first=None

    def first_session(self):
        """The first session's reviewer inputs and results, produced once for the tests that compare against it."""
        if ScopedReviewPipelineTests.first is None:
            reviewer=Reviewer()
            ScopedReviewPipelineTests.first=(reviewer,self.run_session(reviewer))
        return ScopedReviewPipelineTests.first

    def run_session(self,reviewer,cases=CASES,tamper=None):
        """Register a synthetic Task per case in a fresh journal, review it and return each settled record."""
        results=[]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=MemoryStore()
            store.state["owner"]=dict(machine="host",terminal="t1")
            cfg=dict(project="r",machine="host",checkoutRoot=str(root/"workers"),workerImage="image",
                     witness=str(root/"head"))
            for issue,(name,steps,expected,kind) in enumerate(cases,1):
                with self.subTest(case=name):
                    state=store.read()[1]
                    begin_task(state,issue,[CRITERION])
                    text=f"## Criterion 1\n> {CRITERION}\n{steps}\n## Scope\n"+"\n".join(f"- `{p}`" for p in SCOPE)
                    digest,_=save_plan(root/"head.plans",text,[CRITERION])
                    state["tasks"][str(issue)]["candidatePlan"]=digest
                    action=admitted_stage(state,issue,"plan","review",1,require_plan=True)
                    record_launch(state,action["id"],1,"t2")
                    store.append(store.tip,state)
                    area=action_area(cfg,action["id"])
                    area.mkdir(parents=True)
                    issue_grant(cfg,action,["docker","run","image"],criteria=[CRITERION],plan=text.encode())
                    answer=reviewer.review(area/"grant",text,CONTEXT)
                    self.assertEqual(answer["outcome"],expected)
                    env=dict(os.environ,PROCESS_WORKER_GRANT=str(area/"grant"),PROCESS_WORKER_OUTBOX=str(area/"outbox"),
                             HC_TERMINAL_ID="t2")
                    def worker(*args):
                        return subprocess.run([area/"grant/process-worker",*args],env=env,capture_output=True,text=True)
                    self.assertEqual(worker("ack").returncode,0)
                    command=["settle",expected]
                    if "finding" in answer:
                        finding=area/"finding.json"
                        finding.write_text(json.dumps(tamper(answer["finding"]) if tamper else answer["finding"]))
                        command.append(finding)
                    settled=worker(*command)
                    results.append((name,settled,answer,receive(cfg,store,action["id"]) if settled.returncode==0 else None,
                                    store.state["tasks"][str(issue)],digest))
        return results

    def test_each_scoped_verdict_settles_with_its_named_criterion_or_step_and_only_the_exact_plan_advances(self):
        reviewer,results=self.first_session()
        for (name,settled,answer,receipt,task,digest),(_,_,expected,kind) in zip(results,CASES):
            with self.subTest(case=name):
                self.assertEqual(settled.returncode,0,settled.stderr)
                self.assertEqual(receipt["disposition"],expected)
                if kind is None:
                    self.assertEqual((task["approvedPlan"],task["stage"]),(digest,"development"))
                    continue
                self.assertIsNone(task.get("approvedPlan"))
                entry,=answer["finding"]["findings"]
                self.assertEqual(entry["kind"],kind)
                if kind=="criterion-gap":
                    self.assertEqual(entry["criterion"],CRITERION)
                    self.assertIn("EMPTY",entry["expected"])
                else:
                    self.assertIn("dashboard",entry["step"])
                    for text in (entry["expected"],entry["observed"]):
                        self.assertNotIn("implement",text.lower())
        rubric=reviewer.inputs[0]["instructions"]
        for text in ("Require the plan to include only steps necessary to implement or verify a named criterion",
                     "Inventory length, personal preferences and formatting alone are insufficient grounds for rejection",
                     "Route unrelated findings to the architect for asynchronous backlog filing",
                     "check the supported interface and a minimal observation of the disputed behavior"):
            self.assertIn(text,rubric)
        for seen,(_,steps,_,kind) in zip(reviewer.inputs,CASES):
            self.assertEqual(seen["criteria"],[CRITERION])
            self.assertEqual(any("dashboard" in step for step in seen["steps"]),kind=="extra-step")
            self.assertIn(steps.splitlines()[0],seen["plan"])
            self.assertEqual(seen["context"],CONTEXT)

    def test_a_fresh_session_receives_identical_inputs_and_reaches_the_same_three_verdicts(self):
        (first,earlier),second=self.first_session(),Reviewer()
        runs=[[(n,a["outcome"],r["disposition"],t.get("approvedPlan") is not None) for n,_,a,r,t,_ in session]
              for session in (earlier,self.run_session(second))]
        self.assertEqual(runs[0],runs[1])
        self.assertEqual([r[2] for r in runs[0]],["approved","revision-required","revision-required"])
        self.assertEqual(first.inputs,second.inputs)

    def test_a_finding_outside_the_written_criteria_or_naming_a_step_absent_from_the_plan_cannot_settle(self):
        absent="Add a billing export that the colleague proposed."
        cases=[("criterion not written",lambda f:dict(f,findings=[dict(f["findings"][0],criterion="Add a usage dashboard.")]),WRONG,"criterion-gap"),
               ("suggestion absent from the plan",lambda f:dict(f,findings=[dict(f["findings"][0],step=absent)]),COMPLETE+"\n"+EXTRA,"extra-step"),
               ("same expected and observed result",lambda f:dict(f,findings=[dict(f["findings"][0],observed=f["findings"][0]["expected"])]),WRONG,"criterion-gap")]
        for name,tamper,steps,kind in cases:
            with self.subTest(case=name):
                (_,settled,_,receipt,task,_),=self.run_session(Reviewer(),[(name,steps,"revision-required",kind)],tamper)
                self.assertNotEqual(settled.returncode,0)
                self.assertIsNone(receipt)
                self.assertIsNone(task.get("approvedPlan"))
                self.assertEqual(task["stage"],"plan")
