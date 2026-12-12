from contextlib import nullcontext
from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.iteration_publication import (live_publication,membership,owner_signoff,publication_plan,publish_iteration,
                                               publish_target,recheck_requirements,recheck_scope,recheck_tasks,
                                               record_publication)
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class IterationPublicationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.cfg=dict(project="r",witness=str(self.root/"head"),machine="m")
        self.binding=dict(slug="r",project=dict(productOwnerLogin="owner"))
        self.store=MemoryStore()
        self.store.state.update(owner=dict(machine="m"),tasks={})
        self.key=hashlib.sha256(canonical(["r","board","s1"])).hexdigest()
        self.values={1:"Todo",2:"Todo",3:"Todo",4:"Todo"}
        self.rows=[dict(issue=n,parent=p,iteration=it,kind=k,item=f"item{n}",state="OPEN") for n,p,it,k in
                   [(1,None,"later","Feature"),(2,1,"s1","Requirement"),(3,2,"s1","Task"),(4,2,"s1","Task")]]
        self.packets=[dict(task=n,criteria=[dict(text=f"Return {n}.")]) for n in (3,4)]
        self.report=dict(scopeGaps=[],evidenceGaps=[],awaitingCapacity=[],finishedTasks=[],
                         requirements=[dict(requirement=2,ready=True,receipt="requirement")],
                         features=[dict(feature=1,receipt="feature",coverage=[dict(missing=None)])],
                         taskReadiness=[dict(issue=n,ready=True) for n in (3,4)],
                         priorWork=[dict(task=n,next="check-task-readiness",receipt=f"prior{n}") for n in (3,4)],
                         conflicts=dict(ready=True,receipt="conflicts"))
        for key,receipt in [("2/requirement-review","requirement"),("1/requirement-review","feature"),
                            ("3/prior-work-review","prior3"),("4/prior-work-review","prior4"),
                            (f"iteration/{self.key}/iteration-conflict-review","conflicts")]:
            self.store.state["stages"][key]=[receipt]
            self.store.state["actions"][receipt]=dict(status="settled",disposition="approved",assessment="signed")
        for n in (3,4):
            raw=f"## Criterion 1\nReturn {n}. Implement its response.\n## Scope\n- `src/value`".encode()
            digest=save_bytes(self.root/"head.plans",raw)
            self.store.state["tasks"][str(n)]=dict(approvedPlan=digest,criteria=[f"Return {n}."],active=None,stage="development")
            self.store.state["stages"][f"{n}/plan"]=[f"plan{n}"]
            self.store.state["actions"][f"plan{n}"]=dict(plan=digest,issue=n,stage="plan",status="settled",disposition="approved")
        self.writes=[]
        self.interrupt=None

    def scope(self,*_,**kwargs):
        return dict(repository="r",project="board",iteration="s1",tasks=[3,4],requirements=[2],features=[1],gaps=[],
                    items=[dict(r,status=self.values[r["issue"]]) for r in self.rows])

    def publish(self,**kwargs):
        def write(source,n):
            self.writes.append(n)
            self.values[n]="Planned"
            if n==self.interrupt:
                self.interrupt=None
                raise OSError("lost reply")
        kwargs.setdefault("confirm",lambda *_:None)
        kwargs.setdefault("observe",self.scope)
        return publish_iteration(self.cfg,self.store,self.binding,self.scope(),self.report,self.packets,lambda:True,
                                 status=lambda b,n:self.values[n],write=write,
                                 checkout=lambda _:nullcontext(self.binding),**kwargs)

    def test_full_signoff_publishes_tasks_then_shared_ancestors_once_and_recovers_the_last_lost_reply(self):
        self.values[4]="In Progress"
        self.interrupt=1
        with self.assertRaises(OSError):
            self.publish()
        self.assertEqual(self.writes,[3,2,1])
        self.assertEqual(self.values[4],"In Progress")
        self.assertEqual(self.publish()["next"],"no-pending-transitions")
        ledger,=self.store.state["iterationPublications"][self.key].values()
        self.assertEqual(ledger,{"1":"Planned","2":"Planned","3":"Planned"})
        self.assertEqual(self.writes,[3,2,1])

    def test_missing_approval_or_any_unresolved_issue_prevents_the_first_write(self):
        self.store.state["tasks"]["4"].clear()
        self.assertEqual(self.publish(signoff=lambda *_:False)["issues"],[4])
        self.report["taskReadiness"][0]["ready"]=False
        result=self.publish(signoff=Mock(side_effect=AssertionError))
        self.assertEqual(result["gaps"],[dict(issue=3,reason="resolve Task readiness")])
        self.assertFalse(self.writes)
        self.report["taskReadiness"][0]["ready"]=True
        moved=lambda *_,**__:dict(self.scope(),items=[dict(r,parent=9) if r["issue"]==3 else r for r in self.scope()["items"]])
        for label,observe in (("moved member",moved),("new gap",lambda *_,**__:dict(self.scope(),gaps=["x"]))):
            with self.subTest(label),self.assertRaisesRegex(Refused,"membership changed"):
                self.publish(observe=observe,signoff=lambda *_:True)
        self.assertFalse(self.writes)

    def test_delivered_work_stays_out_of_publication_while_other_tasks_move_forward(self):
        self.report.update(excludedDelivered=[3],conflicts=dict(ready=True,gaps=[]))
        self.report["priorWork"][0]["next"]="verify-task-closure"
        self.report["taskReadiness"][0]["ready"]=False
        self.assertEqual(self.publish()["planned"],[4,2,1])
        self.assertEqual(self.values[3],"Todo")

    def signed_context(self):
        state=self.store.state
        self.binding["root"]="repo"
        for n,stage,r,d in [(1,"requirement-review","feature","f"),(2,"requirement-review","requirement","r"),
                            (3,"prior-work-review","prior3","p"),(4,"prior-work-review","prior4","p"),
                            (2,"iteration-conflict-review","conflicts","order")]:
            state["actions"][r].update(issue=n,stage=stage,contextDigest=d)
        state["actions"]["feature"]["planningSubject"]="feature"
        return publication_plan(self.scope(),self.report,self.packets),state

    def test_a_new_requirement_observation_or_changed_native_dependency_prevents_every_transition(self):
        plan,state=self.signed_context()
        with patch("kit.runtime.preparation.open_work",return_value=("head",[])), \
                patch("kit.runtime.feature_review.feature_packet",return_value=dict(digest="f")), \
                patch("kit.runtime.requirement_context.requirement_context",return_value=dict(digest="new question")) as requirement, \
                patch("kit.runtime.preparation.preparation_task",return_value=dict(digest="p")), \
                patch("kit.runtime.tracker.task_readiness",side_effect=lambda _,n:dict(issue=n,ready=True)), \
                patch("kit.runtime.iteration_conflicts.iteration_packet",return_value=dict(digest="new edge")):
            with self.assertRaisesRegex(Refused,"signed requirement-review for #2"):
                recheck_scope(self.binding,self.scope(),plan,state,None)
            requirement.return_value=dict(digest="r")
            with self.assertRaisesRegex(Refused,"dependencies changed"):
                recheck_scope(self.binding,self.scope(),plan,state,None)
        self.assertFalse(self.writes)

    def test_recheck_requirements_and_tasks_compare_current_packets_with_the_signed_digests(self):
        plan,state=self.signed_context()
        work=("head",[])
        with patch("kit.runtime.feature_review.feature_packet",return_value=dict(digest="f")) as feature, \
                patch("kit.runtime.requirement_context.requirement_context",return_value=dict(digest="r")) as requirement:
            recheck_requirements(self.binding,plan,state,work,None)
            feature.assert_called_once_with(self.binding,1,"head",read=None)
            requirement.assert_called_once_with(self.binding,2,read=None)
            feature.return_value=dict(digest="changed")
            with self.assertRaisesRegex(Refused,"signed requirement-review for #1"):
                recheck_requirements(self.binding,plan,state,work,None)
        ready=lambda ok:(lambda _,n:dict(issue=n if ok!="other" else 0,ready=ok if ok!="other" else True))
        plan=dict(plan,observed=[3,4,5],tasks=[3,4])
        state["actions"]["prior5"]=dict(stage="prior-work-review",issue=5,contextDigest="p")
        plan["receipts"]["5/prior-work-review"]="prior5"
        packet=lambda *_,**kw:dict(digest="p",task=_[2])
        with patch("kit.runtime.preparation.preparation_task",side_effect=packet) as measure, \
                patch("kit.runtime.tracker.task_readiness",side_effect=ready(True)) as readiness:
            self.assertEqual([p["task"] for p in recheck_tasks(self.binding,self.scope(),plan,state,work,None)],[3,4])
            self.assertEqual([call.args[1] for call in readiness.call_args_list],[3,4])
            self.assertEqual(measure.call_count,3)
            measure.side_effect=lambda *a,**k:dict(digest="stale",task=a[2])
            with self.assertRaisesRegex(Refused,"signed prior-work-review for #3"):
                recheck_tasks(self.binding,self.scope(),plan,state,work,None)
        for label,mode in (("not ready",False),("another issue","other")):
            with self.subTest(label),patch("kit.runtime.tracker.task_readiness",side_effect=ready(mode)), \
                    self.assertRaisesRegex(Refused,"Definition of Ready failed for #3"):
                recheck_tasks(self.binding,self.scope(),plan,state,work,None)

    def test_existing_owner_identity_can_approve_measured_scope_and_revoke_it(self):
        plan=publication_plan(self.scope(),self.report,self.packets)
        def comment(login,word):
            return dict(user=dict(login=login),issue_url="https://api.github.com/repos/r/issues/1",body=word+" iteration plan "+plan["digest"])
        comments=[comment("worker","Approve")]
        def check():
            return owner_signoff(self.cfg,self.store.state,self.binding,plan,lambda *_:[deepcopy(comments)])
        self.assertFalse(check())
        comments.append(comment("owner","Approve"))
        self.assertTrue(check())
        comments.append(comment("owner","Revoke"))
        self.assertFalse(check())

    def test_live_publication_requires_the_same_owner_epoch_and_unchanged_signed_evidence(self):
        plan=publication_plan(self.scope(),self.report,self.packets)
        def live():
            return live_publication(self.cfg,self.store,self.binding,lambda:True,1,plan)
        tip,state=live()
        self.assertEqual((tip,state["epoch"]),(self.store.tip,1))
        original=deepcopy(self.store.state)
        for label,change,pattern in (
                ("handoff",lambda:self.store.state.update(epoch=2),"lost the owning Director"),
                ("retirement",lambda:self.store.state.update(retirement=dict(reason="x")),"lost the owning Director"),
                ("newer stage receipt",lambda:self.store.state["stages"]["3/prior-work-review"].append("different"),"evidence changed before publishing 3/prior-work-review"),
                ("unsettled",lambda:self.store.state["actions"]["feature"].update(status="running"),"evidence changed"),
                ("not approved",lambda:self.store.state["actions"]["feature"].update(disposition="revision-required"),"evidence changed"),
                ("unassessed",lambda:self.store.state["actions"]["feature"].pop("assessment"),"evidence changed"),
                ("missing receipt",lambda:self.store.state["actions"].pop("conflicts"),"evidence changed")):
            with self.subTest(label):
                self.store.state=deepcopy(original)
                change()
                with self.assertRaisesRegex(Refused,pattern):
                    live()

    def test_record_publication_journals_each_result_once_and_retries_a_busy_journal(self):
        plan=publication_plan(self.scope(),self.report,self.packets)
        live=lambda:live_publication(self.cfg,self.store,self.binding,lambda:True,1,plan)
        record=lambda n,result:record_publication(self.store,live,self.key,plan,n,result)
        record(3,"pending")
        record(3,"pending")
        self.assertEqual(self.store.tip,1)
        record(3,"Planned")
        self.assertEqual(self.store.state["iterationPublications"][self.key][plan["digest"]],{"3":"Planned"})
        real=self.store.append
        calls=[]
        def flaky(base,state):
            calls.append(base)
            if len(calls)==1:
                raise Conflict()
            return real(base,state)
        self.store.append=flaky
        record(4,"Planned")
        self.assertEqual(len(calls),2)
        self.store.append=Mock(side_effect=Conflict())
        with self.assertRaisesRegex(Conflict,"journal reconciliation"):
            record(2,"Planned")
        self.assertEqual(self.store.append.call_count,8)

    def test_publish_target_plans_only_todo_targets_and_preserves_other_statuses(self):
        plan=publication_plan(self.scope(),self.report,self.packets)
        live=lambda:live_publication(self.cfg,self.store,self.binding,lambda:True,1,plan)
        status=lambda b,n:self.values[n]
        def write(source,n):
            self.writes.append((source,n))
            self.values[n]=self.written
        def target(n,missing=(),signoff=lambda *_:True,write=write):
            return publish_target(self.cfg,self.store,self.binding,plan,self.key,n,missing,live,"src",None,status,write,signoff)
        ledger=lambda:self.store.state["iterationPublications"][self.key][plan["digest"]]
        self.written="Planned"
        self.assertEqual(target(3),"Planned")
        self.assertEqual((self.writes,ledger()),([("src",3)],{"3":"Planned"}))
        self.values[4]="In Progress"
        self.assertEqual(target(4),"In Progress")
        self.assertEqual((self.writes,ledger()["4"]),([("src",3)],"In Progress"))
        self.values[2]=None
        with self.assertRaisesRegex(Refused,"#2 is missing from its project"):
            target(2)
        self.values[2]="Todo"
        with self.assertRaisesRegex(Refused,"sign-off changed"):
            target(2,missing=[2],signoff=lambda *_:False)
        self.assertNotIn("2",ledger())
        self.assertEqual(target(2,missing=[2]),"Planned")
        for label,after in (("unchanged",   "Todo"),("vanished",None)):
            with self.subTest(label):
                self.values[1]="Todo"
                self.written=after
                with self.assertRaisesRegex(Refused,"missing Planned status readback for #1"):
                    target(1)
                self.assertEqual(ledger()["1"],"pending")

    def test_backlog_decision_survives_clear_then_disappears_after_verified_coverage(self):
        from kit.runtime.context import backlog_decision_summary
        from kit.runtime.planning_questions import record_routes
        role=dict(issue=71,parent=2,criteria=[1],role="product-owner",owner="owner",next="record-answer-on-backlog-question")
        # The simulated actions represent settled coverage. Recovery also displays other active stages.
        for action in self.store.state["actions"].values():
            action.setdefault("status","settled")
        record_routes(self.cfg,self.store,self.binding,lambda:True,2,"requirement",[role])
        before=self.store.tip
        record_routes(self.cfg,self.store,self.binding,lambda:True,2,"requirement",[role])
        self.assertEqual(before,self.store.tip)
        row,=backlog_decision_summary(self.store.read()[1],5)["backlog_decisions"]
        self.assertEqual((row["issue"],row["owner"],row["subjects"]),(71,"owner",[2]))
        updated=dict(role,role="business-analyst",next="reconcile-owner-response",comments=[82])
        del updated["owner"]
        self.store.state["stages"]["2/requirement-review"].append("answered")
        self.store.state["actions"]["answered"]=dict(status="settled",disposition="approved",assessment="verified")
        record_routes(self.cfg,self.store,self.binding,lambda:True,2,"answered",[updated])
        self.assertEqual(backlog_decision_summary(self.store.read()[1],5)["backlog_decisions"][0]["role"],"business-analyst")
        self.store.state["stages"]["2/requirement-review"].append("rechecked")
        self.store.state["actions"]["rechecked"]=dict(status="settled",disposition="approved",assessment="incorporated")
        record_routes(self.cfg,self.store,self.binding,lambda:True,2,"rechecked",[])
        self.assertEqual(backlog_decision_summary(self.store.read()[1],5)["backlog_decision_count"],0)
