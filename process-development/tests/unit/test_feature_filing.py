from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from kit.runtime.authority import canonical
from kit.runtime.debt_filing import criterion_of
from kit.runtime.dispatch import Refused
from kit.runtime.feature_filing import file_feature_scope,open_planned_requirement
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class FeatureFilingTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.cfg=dict(machine="m",witness=str(root/"head"))
        self.binding=dict(slug="r")
        def body(text,parent):
            return f"### Outcome\n{text}.\n\n### Acceptance criteria\n- [ ] 1. {text}.\n\n### Context\nParent: #{parent}"
        self.row=dict(title="Record the owner",body=body("Record the owner",1),statements=[1],tasks=[
            dict(title="Store the owner",body=body("Store the owner","{{requirement}}")),
            dict(title="Verify ownership",body=body("Verify ownership","{{requirement}}"))])
        self.packet=dict(repository="r",feature=1,scope=dict(number=1),digest="e"*64,revision="a"*40,requirements=[],
                         statements=[dict(number=1,text="Record the owner.")],filing=dict(milestone="M",labels=["tooling"]))
        report=dict(feature=1,digest=self.packet["digest"],newRequirements=[self.row],
                    mappings=[dict(number=1,text="Record the owner.",owners=[],missing="The owner has no storage.")])
        archive=root/"head.requirement-evidence"
        self.store=MemoryStore()
        self.store.state.update(owner=dict(machine="m"),stages={"1/requirement-review":["signed"]},
                                actions={"signed":dict(issue=1,status="settled",disposition="approved",planningSubject="feature",
                                inputHead=self.packet["revision"],contextDigest=self.packet["digest"],
                                evidence=save_bytes(archive,canonical(self.packet)),assessment=save_bytes(archive,canonical(report)))})
        self.fresh=deepcopy(self.packet)
        self.native=[]
        self.tasks={}
        self.calls=[]
        self.interrupt=False

    def reserve(self,proposal):
        def send(binding,feature,fields,body,kind):
            self.assertEqual((feature,kind),(1,"Requirement"))
            self.native.append(dict(number=20,user=dict(id=5),body=body))
            self.fresh["requirements"].append(dict(number=20,criteria=[criterion_of(body)]))
        return open_planned_requirement(self.cfg,self.store,self.binding,"signed",proposal,lambda:True,
                observe=lambda *_:self.fresh,placement=lambda *_:"future",children=lambda *_:self.native,
                prepare=lambda *a,**kw:(5,{}),send=send)

    def run_batch(self):
        def write(source,receipt,spec,kind,parent,row,*,planning,check_only=False,recover=False):
            self.assertTrue(planning)
            if check_only:
                return
            self.calls.append((kind,parent))
            if kind=="Requirement":
                p=dict(feature=parent,title=row["title"],body=row["body"],tasks=len(row["tasks"]),
                       labels=spec["labels"],milestone=spec["milestone"],iteration="future")
                record=self.reserve(p)
                if self.interrupt:
                    self.interrupt=False
                    raise OSError("lost reply")
                return record["number"]
            self.assertIn("Parent: #20",row["body"])
            self.assertNotIn("{{requirement}}",row["body"])
            n=len(self.tasks)+21
            self.tasks[row["body"]]=n
            return n
        return file_feature_scope(self.cfg,self.store,self.binding,"signed",lambda:True,observe=lambda *_:self.fresh,
                                  checkout=lambda *_:nullcontext(self.binding),write=write,child=lambda b,n,body:self.tasks.get(body),
                                  ownership=lambda *_:None)

    def test_new_requirement_uses_native_future_placement_and_recovers_without_a_second_creation_or_review(self):
        self.interrupt=True
        with self.assertRaises(OSError):
            self.run_batch()
        self.assertEqual(self.run_batch(),[dict(requirement=20,tasks=[21,22],reused=False)])
        self.assertEqual(len(self.native),1)
        self.assertEqual(self.calls,[("Requirement",1),("Requirement",1),("Task",20),("Task",20)])
        self.run_batch()
        self.assertEqual(len(self.calls),4)
        self.assertEqual(self.store.state["stages"]["1/requirement-review"],["signed"])

    def test_external_equivalent_is_reused_and_unrelated_new_scope_requires_reassessment(self):
        self.fresh["requirements"].append(dict(number=19,criteria=["Unrelated."]))
        with self.assertRaisesRegex(Refused,"ownership"):
            self.run_batch()
        self.fresh["requirements"][0]["criteria"]=["Record the owner."]
        self.assertEqual(self.run_batch(),[dict(requirement=19,tasks=[],reused=True)])
        self.assertEqual(self.calls,[])

    def test_forged_current_iteration_and_changed_scope_are_refused_before_creation(self):
        p=dict(feature=1,title=self.row["title"],body=self.row["body"],tasks=2,labels=["tooling"],milestone="M",iteration="current")
        with self.assertRaisesRegex(Refused,"placement"):
            self.reserve(p)
        p.update(iteration="future",body=p["body"]+" new scope")
        with self.assertRaisesRegex(Refused,"outside"):
            self.reserve(p)
        self.assertEqual(self.native,[])
