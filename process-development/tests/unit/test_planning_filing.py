from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.planning_filing import atomic_item,file_missing_tasks,verify_current_task
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class PlanningFilingTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        subprocess.run(["git","init","-q",root],check=True)
        subprocess.run(["git","-C",root,"-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
                        "commit","--allow-empty","-qm","fixture"],check=True)
        self.binding=dict(slug="r",root=str(root))
        self.cfg=dict(machine="m",witness=str(root/"head"))
        self.store=MemoryStore()
        self.ctx=dict(repository="r",digest="a"*64,requirement=dict(number=2,criteria=["Return the value.","Record its origin."]),
                      feature=dict(number=1),tasks=[],questions=[],size=dict(iteration="i",ready=False,proposedCount=0,otherIteration=[]),
                      filing=dict(labels=["stream:tools"],milestone="M1"))
        proposals=[]
        for i,role,title in [(1,"implementation","Return a value"),(1,"verification","Verify the value"),(2,"implementation","Record the origin")]:
            proposals.append(dict(title=title,body=f"### Outcome\n{title}.\n\n### Acceptance criteria\n- [ ] 1. {title}.",
                                  covers=[dict(criterion=i,role=role)]))
        self.report=dict(digest=self.ctx["digest"],outcomes=[dict(issue=2,results=["Provide a traceable value."])],questions=[],gaps=[],
                         criteria=[dict(criterion=i,expected="Value is observable.",implementation=[],verification=[],
                                        existing=dict(implementation=[],verification=[])) for i in (1,2)],newTasks=proposals)
        archive=root/"head.requirement-evidence"
        action=dict(id="proof",issue=2,status="settled",disposition="approved",
                    evidence=save_bytes(archive,canonical(dict(context=self.ctx))),
                    assessment=save_bytes(archive,canonical(self.report)))
        self.store.state.update(owner=dict(machine="m"),stages={"2/requirement-review":["proof"]},actions={"proof":action})
        self.live=deepcopy(self.ctx)
        self.created={}
        self.calls=[]
        self.interrupt=False

    def run_batch(self):
        def write(source,receipt,spec,kind,parent,p,*,planning,check_only=False,recover=False):
            self.assertTrue(planning)
            self.calls.append((p["title"],check_only))
            if check_only:
                return
            body=p["body"]
            self.assertEqual(recover,body in self.created)
            if body not in self.created:
                n=len(self.created)+10
                self.created[body]=n
                self.live["tasks"].append(dict(number=n,criteria=[atomic_item(p)]))
                if self.interrupt:
                    self.interrupt=False
                    self.live["size"]["otherIteration"]=[n]
                    raise OSError("lost writer after attachment")
            self.live["size"]["otherIteration"]=[]
            return self.created[body]
        return file_missing_tasks(self.cfg,self.store,self.binding,2,"proof",lambda:True,
                                  observe=lambda *_:self.live,find=lambda b,n,body:self.created.get(body),
                                  checkout=lambda b:nullcontext(b),write=write,ownership=lambda *_:None)

    def test_current_iteration_accepts_only_the_direct_parents_live_signed_task_scope(self):
        def assess(spec, parent=2, criteria=None):
            verify_current_task(self.cfg,self.store.state,"r",parent,spec,
                                self.ctx["requirement"]["criteria"] if criteria is None else criteria)
        proposed=self.report["newTasks"][1]
        assess(proposed)
        with self.assertRaisesRegex(Refused,"direct parent criterion"):
            assess(proposed, parent=3)
        with self.assertRaisesRegex(Refused,"direct parent criterion"):
            assess(proposed,criteria=["Export the roster."])
        with self.assertRaisesRegex(Refused,"direct parent criterion"):
            assess(dict(proposed,body=proposed["body"]+"\n\n### Context\nAlso export a roster."))
        literal=dict(title="Return the value",body="### Outcome\nReturn the value.\n\n### Acceptance criteria\n- [ ] 1. Return the value.")
        assess(literal)

    def test_one_settled_review_recovers_partial_placement_and_files_three_tasks_once(self):
        self.interrupt=True
        with self.assertRaises(OSError):
            self.run_batch()
        self.assertEqual(sum(check for _,check in self.calls),3)
        self.assertEqual(self.run_batch(),[10,11,12])
        calls=list(self.calls)
        self.assertEqual(self.run_batch(),[10,11,12])
        self.assertEqual(self.calls,calls)
        self.assertEqual(self.store.state["stages"]["2/requirement-review"],["proof"])

    def test_new_question_or_unrelated_child_prevents_any_filing(self):
        for key,row in (("questions",dict(number=5)),("tasks",dict(number=99,criteria=["Unrelated."]))):
            with self.subTest(key=key):
                self.live[key].append(row)
                with self.assertRaises(Refused):
                    self.run_batch()
                self.live[key].clear()
                self.assertEqual(self.calls,[])
