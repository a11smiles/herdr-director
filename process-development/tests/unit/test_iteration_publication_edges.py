from copy import deepcopy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.dispatch import Refused
from kit.runtime.iteration_publication import (native_planned,owner_signoff,publication_plan,recover_observations,
                                               signed_plans)
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


def scope(**status):
    rows=[(1,None,"later","Feature"),(2,1,"s1","Requirement"),(3,2,"s1","Task"),(4,2,"s1","Task")]
    return dict(repository="r",project="board",iteration="s1",tasks=[3,4],requirements=[2],features=[1],gaps=[],
                items=[dict(issue=n,parent=p,iteration=it,kind=k,item=f"i{n}",state="OPEN",status=status.get(str(n),"Todo"))
                       for n,p,it,k in rows])


def report():
    return dict(scopeGaps=[],evidenceGaps=[],awaitingCapacity=[],finishedTasks=[],
                requirements=[dict(requirement=2,ready=True,receipt="requirement")],
                features=[dict(feature=1,receipt="feature",coverage=[dict(missing=None)])],
                taskReadiness=[dict(issue=n,ready=True) for n in (3,4)],
                priorWork=[dict(task=n,next="check-task-readiness",receipt=f"prior{n}") for n in (3,4)],
                conflicts=dict(ready=True,receipt="conflicts"))


PACKETS=[dict(task=n,criteria=[dict(text=f"Return {n}.")]) for n in (3,4)]


class PublicationPlanTests(unittest.TestCase):
    def test_every_unresolved_evidence_kind_becomes_a_named_gap_and_blocks_targets(self):
        def gaps(change,packets=PACKETS,**status):
            r=report()
            change(r)
            return publication_plan(scope(**status),r,packets)["gaps"]
        self.assertEqual(gaps(lambda r:None),[])
        cases=(
            ("scope gap",lambda r:r["scopeGaps"].append(dict(issue=7,reason="unclear")),dict(issue=7,reason="unclear")),
            ("evidence gap",lambda r:r["evidenceGaps"].append(dict(issue=8,stage="scope-review")),dict(issue=8,reason="await scope-review")),
            ("capacity",lambda r:r["awaitingCapacity"].append(dict(issue=9,stage="plan")),dict(issue=9,reason="await plan")),
            ("requirement",lambda r:r["requirements"][0].update(ready=False,next="answer"),dict(issue=2,reason="answer")),
            ("requirement default",lambda r:r["requirements"][0].update(ready=False),dict(issue=2,reason="resolve Requirement coverage")),
            ("feature missing coverage",lambda r:r["features"][0].update(coverage=[dict(missing="x")]),
             dict(issue=1,reason="resolve Feature coverage or decisions")),
            ("feature questions",lambda r:r["features"][0].update(questionRoutes=[1]),dict(issue=1,reason="resolve Feature coverage or decisions")),
            ("prior work",lambda r:r["priorWork"][0].update(next="verify-closure"),dict(issue=3,reason="verify-closure")),
            ("prior work default",lambda r:(r["priorWork"][0].pop("next"),None),dict(issue=3,reason="resolve prior-work review")),
            ("conflict affected",lambda r:r.update(conflicts=dict(ready=False,gaps=[dict(affected=[3,4],reason="order")])),dict(issue=3,reason="order")),
            ("conflict issue",lambda r:r.update(conflicts=dict(ready=False,gaps=[dict(issue=4,reason="order")])),dict(issue=4,reason="order")),
            ("conflict absent",lambda r:r.update(conflicts=dict(ready=False,next="wait")),dict(issue=None,reason="wait")),
            ("conflict default",lambda r:r.update(conflicts=dict(ready=False)),dict(issue=None,reason="await iteration conflict review")),
            ("missing signed receipt",lambda r:r["priorWork"][1].pop("receipt"),dict(issue=4,reason="missing signed prior-work-review receipt")),
            ("missing evidence",lambda r:r["taskReadiness"].pop(),dict(issue=4,reason="missing taskReadiness evidence")),
            ("missing conflict receipt",lambda r:r["conflicts"].pop("receipt"),dict(issue=None,reason="missing signed iteration conflict receipt")),
        )
        for label,change,expected in cases:
            with self.subTest(label):
                self.assertIn(expected,gaps(change))
        self.assertIn(dict(issue=3,reason="missing measured Task criteria"),gaps(lambda r:None,packets=[PACKETS[1]]))
        self.assertIn(dict(issue=4,reason="missing native project status"),gaps(lambda r:None,**{"4":None}))
        self.assertEqual(publication_plan(scope(**{"1":"Planned","2":"Planned","3":"Planned","4":"Planned"}),report(),PACKETS),
                         dict(targets=[],gaps=[]))
        self.assertEqual(gaps(lambda r:r.update(excludedDelivered=[3],finishedTasks=[4],
                                                taskReadiness=[dict(issue=3,ready=False),dict(issue=4,ready=True)])),[])


class PublicationEdgeTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.cfg=dict(witness=str(self.root/"head"),machine="m",project="r")

    def test_signed_plans_report_every_eligible_issue_without_a_current_approved_plan(self):
        digest=save_bytes(self.root/"head.plans",b"## Criterion 1\nReturn 3. Implement.\n## Scope\n- `src/x`")
        def state():
            return dict(tasks={"3":dict(approvedPlan=digest,criteria=["Return 3."])},stages={"3/plan":["p"]},
                        actions=dict(p=dict(plan=digest,issue=3,stage="plan",status="settled",disposition="approved")))
        plan=dict(criteria={3:["Return 3."],4:["Return 4."]})
        self.assertEqual(signed_plans(self.cfg,state(),plan,{3,4}),[4])
        for label,change in (("changed criteria",lambda s:s["tasks"]["3"].update(criteria=["old"])),
                             ("other plan",lambda s:s["actions"]["p"].update(plan="other")),
                             ("not settled",lambda s:s["actions"]["p"].update(status="reserved")),
                             ("not approved",lambda s:s["actions"]["p"].update(disposition="revision-required")),
                             ("unreadable plan",lambda s:(s["tasks"]["3"].update(approvedPlan="0"*64),s["actions"]["p"].update(plan="0"*64)))):
            with self.subTest(label):
                s=state()
                change(s)
                self.assertEqual(signed_plans(self.cfg,s,plan,{3}),[3])

    def test_owner_signoff_prefers_recorded_instruction_then_requires_a_registered_owner(self):
        plan=dict(anchor=1,iterationKey="k",digest="d"*8)
        scope_key=dict(issue=1,action="iteration-plan/k/"+plan["digest"])
        def effective(text):
            return Mock(return_value=[dict(scope=scope_key,instruction=text)])
        with patch("kit.runtime.iteration_publication.effective",effective(" Approved ")):
            self.assertTrue(owner_signoff(self.cfg,{},dict(slug="r",project={}),plan))
        with patch("kit.runtime.iteration_publication.effective",effective("Approve iteration plan "+plan["digest"])):
            self.assertTrue(owner_signoff(self.cfg,{},dict(slug="r",project={}),plan))
        with patch("kit.runtime.iteration_publication.effective",effective("later")):
            self.assertFalse(owner_signoff(self.cfg,{},dict(slug="r",project={}),plan))
        with patch("kit.runtime.iteration_publication.effective",Mock(return_value=[])):
            read=Mock()
            self.assertFalse(owner_signoff(self.cfg,{},dict(slug="r",project={}),plan,read))
            read.assert_not_called()

    def test_conditional_status_writer_refuses_a_nonzero_exit_and_runs_in_the_trusted_root(self):
        writer=self.root/"set-status"
        writer.write_text("#!/bin/sh\necho \"$@ $PROCESS_PROJECT_ROOT\" > \"$0.out\"\nexit ${FAKE_EXIT:-0}\n")
        writer.chmod(0o755)
        source=dict(root=str(self.root),project=dict(scripts=dict(setStatus="set-status")))
        native_planned(source,5)
        self.assertEqual(Path(str(writer)+".out").read_text().split(),["--plan-if-todo","5",str(self.root.resolve())])
        with patch.dict(os.environ,FAKE_EXIT="3"), self.assertRaisesRegex(Refused,"#5 \\(exit 3\\)"):
            native_planned(source,5)

    def test_pending_readbacks_are_recovered_and_a_changing_journal_is_reported(self):
        store=MemoryStore()
        store.state.update(owner=dict(machine="m"),iterationPublications={"k":{"d":{"3":"pending","2":"Planned","4":"pending"}}})
        binding=dict(slug="r",project={})
        values={3:"Planned",4:"Todo"}
        recover_observations(self.cfg,store,binding,"k",lambda:True,lambda b,n:values[n])
        self.assertEqual(store.state["iterationPublications"]["k"]["d"],{"3":"Planned","2":"Planned","4":"pending"})
        tip=store.tip
        recover_observations(self.cfg,store,binding,"k",lambda:True,lambda b,n:values[n])
        self.assertEqual(store.tip,tip)
        values[4]="Planned"
        real=store.append
        calls=[]
        def flaky(base,state):
            calls.append(base)
            if len(calls)==1:
                raise Conflict()
            return real(base,state)
        store.append=flaky
        recover_observations(self.cfg,store,binding,"k",lambda:True,lambda b,n:values[n])
        self.assertEqual(len(calls),2)
        store.state["iterationPublications"]["k"]["d"]["4"]="pending"
        store.append=Mock(side_effect=Conflict())
        with self.assertRaisesRegex(Conflict,"changed during recovery"):
            recover_observations(self.cfg,store,binding,"k",lambda:True,lambda b,n:values[n])


if __name__ == "__main__":
    unittest.main()
