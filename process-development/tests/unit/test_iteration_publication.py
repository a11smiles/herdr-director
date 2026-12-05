from contextlib import nullcontext
from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.iteration_publication import owner_signoff,publication_plan,publish_iteration,recheck_scope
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
        return publish_iteration(self.cfg,self.store,self.binding,self.scope(),self.report,self.packets,lambda:True,
                                 observe=self.scope,status=lambda b,n:self.values[n],write=write,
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

    def test_delivered_work_stays_out_of_publication_while_other_tasks_move_forward(self):
        self.report.update(excludedDelivered=[3],conflicts=dict(ready=True,gaps=[]))
        self.report["priorWork"][0]["next"]="verify-task-closure"
        self.report["taskReadiness"][0]["ready"]=False
        self.assertEqual(self.publish()["planned"],[4,2,1])
        self.assertEqual(self.values[3],"Todo")

    def test_a_new_requirement_observation_or_changed_native_dependency_prevents_every_transition(self):
        state=self.store.state
        self.binding["root"]="repo"
        for n,stage,r,d in [(1,"requirement-review","feature","f"),(2,"requirement-review","requirement","r"),
                            (3,"prior-work-review","prior3","p"),(4,"prior-work-review","prior4","p"),
                            (2,"iteration-conflict-review","conflicts","order")]:
            state["actions"][r].update(issue=n,stage=stage,contextDigest=d)
        state["actions"]["feature"]["planningSubject"]="feature"
        with patch("kit.runtime.preparation.open_work",return_value=("head",[])), \
                patch("kit.runtime.feature_review.feature_packet",return_value=dict(digest="f")), \
                patch("kit.runtime.requirement_context.requirement_context",return_value=dict(digest="new question")) as requirement, \
                patch("kit.runtime.preparation.preparation_task",return_value=dict(digest="p")), \
                patch("kit.runtime.tracker.task_readiness",side_effect=lambda _,n:dict(issue=n,ready=True)), \
                patch("kit.runtime.iteration_conflicts.iteration_packet",return_value=dict(digest="new edge")):
            with self.assertRaisesRegex(Refused,"signed requirement-review for #2"):
                self.publish(confirm=recheck_scope)
            requirement.return_value=dict(digest="r")
            with self.assertRaisesRegex(Refused,"dependencies changed"):
                self.publish(confirm=recheck_scope)
        self.assertFalse(self.writes)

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
        self.store.state["stages"]["3/prior-work-review"].append("different")
        with self.assertRaisesRegex(Refused,"evidence changed"):
            self.publish()
        self.assertEqual(self.writes,[])

    def test_backlog_decision_survives_clear_then_disappears_after_verified_coverage(self):
        from kit.runtime.context import recovery_brief
        from kit.runtime.planning_questions import record_routes
        role=dict(issue=71,parent=2,criteria=[1],role="product-owner",owner="owner",next="record-answer-on-backlog-question")
        # The simulated actions represent settled coverage. Recovery also displays other active stages.
        for action in self.store.state["actions"].values():
            action.setdefault("status","settled")
        record_routes(self.cfg,self.store,self.binding,lambda:True,2,"requirement",[role])
        before=self.store.tip
        record_routes(self.cfg,self.store,self.binding,lambda:True,2,"requirement",[role])
        self.assertEqual(before,self.store.tip)
        row,=recovery_brief(self.store.read()[1])["backlog_decisions"]
        self.assertEqual((row["issue"],row["owner"],row["subjects"]),(71,"owner",[2]))
        updated=dict(role,role="business-analyst",next="reconcile-owner-response",comments=[82])
        del updated["owner"]
        self.store.state["stages"]["2/requirement-review"].append("answered")
        self.store.state["actions"]["answered"]=dict(status="settled",disposition="approved",assessment="verified")
        record_routes(self.cfg,self.store,self.binding,lambda:True,2,"answered",[updated])
        self.assertEqual(recovery_brief(self.store.read()[1])["backlog_decisions"][0]["role"],"business-analyst")
        self.store.state["stages"]["2/requirement-review"].append("rechecked")
        self.store.state["actions"]["rechecked"]=dict(status="settled",disposition="approved",assessment="incorporated")
        record_routes(self.cfg,self.store,self.binding,lambda:True,2,"rechecked",[])
        self.assertEqual(recovery_brief(self.store.read()[1])["backlog_decision_count"],0)
