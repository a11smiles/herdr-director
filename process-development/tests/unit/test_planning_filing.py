from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import io
import subprocess
import tempfile
import unittest

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.planning_filing import atomic_item,file_missing_tasks,file_proposed,verify_current_task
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
        self.gaps=[]

    def run_batch(self,file=None):
        def write(source,receipt,spec,kind,parent,p,*,planning,check_only=False,recover=False,gap=None):
            self.assertTrue(planning)
            self.calls.append((p["title"],check_only))
            if check_only:
                return
            self.gaps.append(gap)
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
        adapters=dict(observe=lambda *_:self.live,find=lambda b,n,body:self.created.get(body),
                      checkout=lambda b:nullcontext(b),write=write,ownership=lambda *_:None)
        if file:
            return file(adapters)
        return file_missing_tasks(self.cfg,self.store,self.binding,2,"proof",lambda:True,**adapters)

    def test_tasks_proposed_for_unowned_criteria_are_filed_as_coverage_gaps_in_the_requirements_iteration_despite_a_full_iteration(self):
        # the review also found the iteration full and said so as a gap: before, nothing was filed at all
        self.ctx["capacity"]=dict(additionalTasks=[],assigned=187,availableSlots=0,durationDays=14,fits=True,iteration="i",limit=150)
        self.report["gaps"]=[dict(issue=2,reason="The missing Tasks do not fit the iteration: 187 assigned against a limit of 150.")]
        archive=Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        self.store.state["actions"]["proof"].update(evidence=save_bytes(archive,canonical(dict(context=self.ctx))),
                                                    assessment=save_bytes(archive,canonical(self.report)))
        self.live=deepcopy(self.ctx)
        # Filed through the plain (capacity-measured) batch the iteration's room refuses; the placed filing is the owner's exception.
        with self.assertRaisesRegex(Refused,"proposed Tasks exceed the measured family or iteration capacity"):
            self.run_batch()
        out=io.StringIO()
        from kit.runtime import planning_filing
        planning_filing.UNFILED.clear()  # what an earlier run could not file is remembered for two minutes
        clock=[1000]
        def file(adapters,verdict=dict(receipt="proof",proposedTasks=3)):
            return file_proposed(self.cfg,self.store,self.binding,2,verdict,lambda:True,out=out,clock=lambda:clock[0],**adapters)
        self.assertEqual(self.run_batch(file),[10,11,12])
        self.assertEqual(self.gaps,[dict(identity="proof",criterion=1),dict(identity="proof",criterion=1),dict(identity="proof",criterion=2)])
        said=out.getvalue().splitlines()
        self.assertEqual(said[0],"Requirement #2: criterion 1 has no owning Task; Task #10 filed in its Requirement's iteration")
        self.assertEqual(len(said),3)
        calls=list(self.calls)
        self.assertEqual(self.run_batch(file),[10,11,12])
        self.assertEqual((self.calls,len(out.getvalue().splitlines())),(calls,3))
        # a filing that is refused is said once and tried again later, never every pass
        self.store.state["plannedTaskBatches"].clear()
        self.live["questions"].append(dict(number=5))
        self.assertIsNone(self.run_batch(file))
        self.assertIsNone(self.run_batch(file))
        self.assertEqual(out.getvalue().count("are not filed yet: Requirement or its owner decisions changed before Task filing"),1)
        self.assertIsNone(file({},dict(receipt="proof")))

    def test_a_requirement_at_the_task_limit_still_gets_the_tasks_for_its_unowned_criteria(self):
        """Requirement #134 holds nine Tasks and needs three more: the owner's exception files all three, none is left unfiled."""
        tasks=[dict(number=100+i,criteria=[f"Existing result {i}."],state="open") for i in range(9)]
        self.ctx["tasks"]=tasks
        self.report["outcomes"]+=[dict(issue=t["number"],results=["One result."]) for t in tasks]
        archive=Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        self.store.state["actions"]["proof"].update(evidence=save_bytes(archive,canonical(dict(context=self.ctx))),
                                                    assessment=save_bytes(archive,canonical(self.report)))
        self.live=deepcopy(self.ctx)
        from kit.runtime import planning_filing
        planning_filing.UNFILED.clear()
        out=io.StringIO()
        def file(adapters):
            return file_proposed(self.cfg,self.store,self.binding,2,dict(receipt="proof",proposedTasks=3),lambda:True,
                                 out=out,clock=lambda:1000,**adapters)
        self.assertEqual(self.run_batch(file),[10,11,12])
        self.assertEqual(self.store.state.get("incidentalFindings",{}),{})
        self.assertNotIn("not filed, an agent",out.getvalue())

    def test_changes_the_review_does_not_count_do_not_refuse_the_filing_but_a_changed_criterion_does(self):
        """Live #479: a process comment, a budget line or a delivered Task changed since the signed review; 41 refusals."""
        tasks=[dict(number=100,criteria=["Existing result."],state="open",budget=None,ownerComments=[],dependencies=[])]
        self.ctx["tasks"]=tasks
        self.report["outcomes"]+=[dict(issue=100,results=["One result."])]
        archive=Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        self.store.state["actions"]["proof"].update(evidence=save_bytes(archive,canonical(dict(context=self.ctx))),
                                                    assessment=save_bytes(archive,canonical(self.report)))
        from kit.runtime import planning_filing
        planning_filing.UNFILED.clear()
        self.live=deepcopy(self.ctx)
        self.live["tasks"][0]["ownerComments"]=[dict(id=1,body="<!-- process-advisory -->",created="a",updated="a")]
        self.assertEqual(self.run_batch(),[10,11,12])
        self.store.state["plannedTaskBatches"].clear()
        self.created.clear()
        self.live=deepcopy(self.ctx)
        self.live["tasks"][0]["criteria"]=["Existing result, changed."]
        with self.assertRaisesRegex(Refused,"native Task ownership changed outside the signed batch"):
            self.run_batch()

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
