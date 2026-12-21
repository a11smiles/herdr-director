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

    def run_batch(self,file=None):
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
        adapters=dict(observe=lambda *_:self.live,find=lambda b,n,body:self.created.get(body),
                      checkout=lambda b:nullcontext(b),write=write,ownership=lambda *_:None)
        if file:
            return file(adapters)
        return file_missing_tasks(self.cfg,self.store,self.binding,2,"proof",lambda:True,**adapters)

    def test_tasks_proposed_for_unowned_criteria_are_filed_despite_other_findings_and_go_to_the_backlog_when_the_iteration_is_full(self):
        # the review also found the iteration full and said so as a gap: before, nothing was filed at all
        self.ctx["capacity"]=dict(additionalTasks=[],assigned=187,availableSlots=0,durationDays=14,fits=True,iteration="i",limit=150)
        self.report["gaps"]=[dict(issue=2,reason="The missing Tasks do not fit the iteration: 187 assigned against a limit of 150.")]
        archive=Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        self.store.state["actions"]["proof"].update(evidence=save_bytes(archive,canonical(dict(context=self.ctx))),
                                                    assessment=save_bytes(archive,canonical(self.report)))
        self.live=deepcopy(self.ctx)
        # The reviewer's capacity finding is advice, so the batch is not refused for it; filing into the full
        # iteration is refused for its slots, and the placed filing below puts the Tasks in the backlog.
        with self.assertRaisesRegex(Refused,"proposed Tasks exceed the measured family or iteration capacity"):
            self.run_batch()
        moved,notes,out=[],[],io.StringIO()
        from kit.runtime import planning_filing
        planning_filing.UNFILED.clear()  # what an earlier run could not file is remembered for ten minutes
        def moving(number):
            moved.append(number)
            self.live["size"]["otherIteration"]=sorted(moved)  # a Task in the backlog is outside its Requirement's iteration
        clock=[1000]
        def file(adapters,verdict=dict(receipt="proof",proposedTasks=3)):
            return file_proposed(self.cfg,self.store,self.binding,2,verdict,lambda:True,move=moving,note=notes.append,out=out,
                                 clock=lambda:clock[0],**adapters)
        self.assertEqual(self.run_batch(file),[10,11,12])
        self.assertEqual(moved,[10,11,12])
        said=out.getvalue().splitlines()
        self.assertEqual(said[0],"Requirement #2: criterion 1 has no owning Task; Task #10 filed in the backlog (its Requirement's "
                                 "iteration has 0 free Task slots: 187 assigned against a limit of 150)")
        self.assertEqual((len(said),len(notes)),(3,1))
        self.assertIn("Program manager: criterion 1 has no owning Task; Task #10 filed in the backlog",notes[0])
        # said and filed once, however often the review is read again
        calls=list(self.calls)
        self.assertEqual(self.run_batch(file),[10,11,12])
        self.assertEqual((self.calls,len(out.getvalue().splitlines()),len(notes)),(calls,3,1))
        # a filing that is refused is said once and tried again later, never every pass
        self.store.state["plannedTaskBatches"].clear()
        self.live["questions"].append(dict(number=5))
        self.assertIsNone(self.run_batch(file))
        self.assertIsNone(self.run_batch(file))
        self.assertEqual(out.getvalue().count("are not filed yet: Requirement or its owner decisions changed before Task filing"),1)
        self.assertIsNone(file({},dict(receipt="proof")))

    def test_proposals_beyond_the_task_limit_are_left_unfiled_and_recorded_once_for_the_architect(self):
        """Requirement #134 holds nine Tasks and needs three more: one is filed, the rest is recorded once, nothing is split."""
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
                                 move=lambda n:None,note=lambda text:None,out=out,clock=lambda:1000,**adapters)
        self.assertEqual(self.run_batch(file),[10])
        said=out.getvalue().splitlines()
        self.assertIn("Requirement #2: 2 proposed Tasks are not filed, an agent files no more than 10: criterion 1 verification, criterion 2 implementation",said)
        findings=list(self.store.state["incidentalFindings"].values())
        self.assertEqual([(f["issue"],f["status"]) for f in findings],[(2,"awaiting-architect")])
        self.assertEqual(self.run_batch(file),[10])
        self.assertEqual((len(self.store.state["incidentalFindings"]),sum("not filed, an agent" in l for l in out.getvalue().splitlines())),(1,1))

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
