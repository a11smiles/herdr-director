"""A third-party outage (GitHub not starting hosted jobs) is lifted from what it was charged to, and a stale failed
rollup after it ends waits instead of becoming a correction."""
import json
import tempfile
import unittest
from pathlib import Path

from kit.runtime import dispatch, gate_findings, host_refusal
from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore

REFUSED="The job was not started because recent account payments have failed or your spending limit needs to be increased."


def read(args):
    if "annotations" in args[-1]:
        return [dict(annotation_level="failure",message=REFUSED)]
    return dict(conclusion="failure",status="completed",steps=[])


class Outage(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.storage=Path(temp.name)/"head.pr-evidence"
        self.store=MemoryStore()
        self.store.state.update(project="a/b",owner=dict(machine="m"))
        for name in ("tasks","actions","stages","landedTasks"):
            self.store.state.setdefault(name,{})
        self.cfg=dict(project="a/b",machine="m")
        self.binding=dict(slug="a/b")

    def packet(self,**fields):
        return save_bytes(self.storage,canonical(fields))

    def action(self,key,stage,cause,**fields):
        self.store.state["actions"][key]=dict(id=key,issue=9,stage=stage,cause=cause,status="settled",disposition="approved",**fields)
        self.store.state["stages"].setdefault(f"9/{stage}",[]).append(key)

    def lift(self):
        host_refusal._said.clear()
        host_refusal.return_stranded(self.cfg,self.store,self.binding,self.storage,read=read,out=lambda text:None)

    def task(self,**fields):
        self.store.state["tasks"]["9"]=dict(dict(publication=dict(pr=5,head="h"*40,merged=False),stage="verify-task-completion"),**fields)
        return self.store.state["tasks"]["9"]

    def test_a_parked_hold_on_a_gate_finding_with_no_check_to_correct_is_lifted_and_its_turns_credited_and_earlier_outage_findings_are_uncounted_while_real_ones_stay(self):
        # The live #349 shape: delivery-gates failed=['checks'] with an empty list of checks, refused handoffs, Governor holds.
        digest=self.packet(gate="delivery-gates",failed=["checks"],checks=[],head="h"*40)
        self.action("d1","development","correction/"+digest[:7])
        self.action("d2","development","correction/zzzzzzz")
        self.task(stage="owner-decision",gateCorrection=dict(head="h"*40,digest=digest),correction=digest,gateFindings=[digest],
                  ownerDecision=dict(governor="stop",defect=True,asked="asked-1",receipt="r",stage="development"),
                  governorRulings=[dict(stage="stop",case="stop/task/asked-1/0",choice=dispatch.PROCESS_REPAIR,at=1)])
        before=dispatch.refunded_turns(self.store.state,9,"development")
        self.lift()
        task=self.store.state["tasks"]["9"]
        self.assertEqual(task["stage"],"verify-task-completion")
        self.assertNotIn("ownerDecision",task)
        self.assertNotIn("gateCorrection",task)
        self.assertEqual(task["gateFindings"],[])
        self.assertEqual(task["completionCheck"]["next"],"await-task-checks")
        self.assertEqual(dispatch.refunded_turns(self.store.state,9,"development"),before+1)
        self.assertGreater(dispatch.refunded_turns(self.store.state,9,"governor"),0)
        tip=self.store.tip
        self.lift()
        self.assertEqual(self.store.tip,tip,"an idle pass writes nothing")
        # then the live #793 shape on a fresh record
        for name in ("tasks","actions","stages","landedTasks"):
            self.store.state[name]={}
        # The live #793 shape: two check findings with empty logs of refused jobs, then a real review-thread finding.
        rows=[dict(name=name,url=f"https://x/y/job/{number}",excerpt="",failing=[]) for name,number in (("validate",11),("verify",12))]
        first=self.packet(gate="checks",checks=rows,threads=[],head="a"*40)
        second=self.packet(gate="checks",checks=rows,threads=[],head="b"*40)
        real=self.packet(gate="threads",checks=[],threads=[dict(thread="t",path="f",body="fix it")],head="b"*40)
        self.action("d1","development","correction/"+first[:7])
        self.action("d2","development","correction/"+second[:7])
        self.action("d3","development","correction/"+real[:7])
        self.task(stage="development",gateFindings=[first,second,real],resolved=[first,second],gateCorrection=dict(head="b"*40,digest=real),
                  correction=real)
        before=dispatch.refunded_turns(self.store.state,9,"development")
        self.lift()
        task=self.store.state["tasks"]["9"]
        self.assertEqual(task["gateFindings"],[real])
        self.assertEqual(task["resolved"],[])
        self.assertEqual(task["correction"],real)
        self.assertEqual(task["stage"],"development")
        self.assertEqual(dispatch.refunded_turns(self.store.state,9,"development"),before+2)

    def test_a_check_that_really_failed_is_not_lifted(self):
        rows=[dict(name="validate",url="https://x/y/job/13",excerpt="AssertionError",failing=["t.py"])]
        digest=self.packet(gate="checks",checks=rows,threads=[],head="a"*40)
        self.task(stage="development",gateFindings=[digest],correction=digest,gateCorrection=dict(head="a"*40,digest=digest))
        self.lift()
        self.assertEqual(self.store.state["tasks"]["9"]["gateFindings"],[digest])

    def test_a_stale_failed_rollup_after_the_outage_waits_for_the_next_measurement(self):
        task=self.task(stage="verify-task-completion",completionCheck=dict(next="resolve-task-gates"),artifact="art")
        self.store.state["actions"]["art"]=dict(head="h"*40)
        result=dict(next="resolve-task-gates",failed=["checks"],head="h"*40,evidence=None)
        changes=gate_findings.route(self.binding,self.store.state,9,self.storage,result,measure=lambda binding,head:[])
        self.assertEqual(changes["completionCheck"]["next"],"await-task-checks")
        self.assertNotIn("stage",changes)
        self.assertNotIn("correction",changes)

    def test_an_outage_for_many_passes_then_recovery_spends_nothing_and_asks_nobody(self):
        task=self.task(stage="verify-task-completion",artifact="art",ownerTurns={})
        self.store.state["actions"]["art"]=dict(head="h"*40)
        result=dict(next="resolve-task-gates",failed=["checks"],head="h"*40,evidence=None)
        refused=[dict(name="validate",conclusion="failure",url="https://x/y/job/21",run=7,attempt=1,step=None,failing=[],
                      excerpt="",outside=False,real=False,hostRefused=REFUSED,completedAt=1)]
        before=json.dumps(self.store.state,sort_keys=True)
        for passes in range(5):
            changes=gate_findings.route(self.binding,self.store.state,9,self.storage,result,measure=lambda binding,head:refused)
            self.assertEqual(changes["completionCheck"]["next"],"await-task-checks")
            self.assertEqual(changes["completionCheck"]["hostRefused"],REFUSED)
            self.assertNotIn("stage",changes)
            self.assertNotIn("ownerTurns",changes)
        # recovery: the newest run of each check is green
        changes=gate_findings.route(self.binding,self.store.state,9,self.storage,result,measure=lambda binding,head:[])
        self.assertEqual(changes["completionCheck"]["next"],"await-task-checks")
        self.assertEqual(json.dumps(self.store.state,sort_keys=True),before,"nothing was recorded, charged or asked")
        self.assertEqual(self.store.state.get("questions",{}),{})


if __name__=="__main__":
    unittest.main()
