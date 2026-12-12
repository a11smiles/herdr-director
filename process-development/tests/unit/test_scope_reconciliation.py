from pathlib import Path
import tempfile
import unittest

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.handoff import scope_reconciliation_members
from kit.runtime.plans import save_bytes
from kit.runtime.requirement_context import native
from kit.runtime.scope_reconciliation import reconcile_task,link_existing_owners
from kit.runtime.workflow import begin_task
from kit.runtime.analyst import task_review
from test_effects import MemoryStore


class ScopeReconciliationTests(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.cfg=dict(witness=root.name+"/head",machine="m")
        self.binding=dict(slug="o/r")
        self.store=MemoryStore()
        self.store.state.update(project="o/r",owner=dict(machine="m",terminal="t1"))
        self.body="### Outcome\r\n\r\nKeep the totals.\r\n\r\n### Acceptance criteria\r\n\r\n- [ ] 1. Add 3.\r\n- [ ] 2. Add 4.\r\n  A handwritten note.\r\n\r\n### Context\r\n\r\nOwner wording.\r\n"
        self.original=self.body
        self.packet=dict(task=3,repository="o/r",iteration="iteration",parent=2,revision="a"*40,digest="d"*64,
                         criteria=[dict(number=1,text="Add 3."),dict(number=2,text="Add 4.")],linkedPulls=[])
        self.receipt="f"*64
        row=dict(status="delivered",remaining=None,reason="The pinned code adds three.",implementation=[dict(path="add.py")],
                 verification=[dict(path="test.py")],inFlight=[])
        self.report=dict(criteria=[dict(row,criterion=1,text="Add 3."),dict(row,criterion=2,text="Add 4.",status="partial",
                         reason="Four is implemented and lacks verification.",remaining="Assert the result is four.")])
        archive=Path(self.cfg["witness"]).with_suffix(".prior-work-evidence")
        self.store.state["actions"][self.receipt]=dict(stage="prior-work-review",issue=3,status="settled",disposition="approved",
                evidence=save_bytes(archive,canonical(self.packet)),assessment=save_bytes(archive,canonical(self.report)))
        self.store.state["stages"]["3/prior-work-review"]=[self.receipt]
        self.writes=[]

    def reconcile(self,write=None,observe=None):
        def send(binding,n,body,head,fence):
            fence()
            self.writes.append(n)
            self.body=body
        return reconcile_task(self.cfg,self.store,self.binding,3,self.receipt,lambda:True,
                              read=lambda _:dict(number=3,state="open",type=dict(name="Task"),body=self.body),
                              write=write or send,observe=observe or (lambda _:self.packet))

    def test_narrowing_preserves_manual_wording_original_criteria_and_pinned_evidence(self):
        self.reconcile()
        self.assertEqual(native("criteria.py")["parse"](self.body),[dict(number=1,text="Assert the result is four.",ticked=False)])
        self.assertIn("### Previous acceptance criteria\r\n\r\n- [ ] 1. Add 3.\r\n- [ ] 2. Add 4.\r\n  A handwritten note.",self.body)
        self.assertIn("### Context\r\n\r\nOwner wording.",self.body)
        self.assertIn("/blob/"+self.packet["revision"]+"/test.py",self.body)
        self.reconcile()
        self.assertEqual(self.writes,[3])
        record=self.store.state["scopeReconciliations"][self.receipt]
        self.assertTrue({"prior-work-evidence/"+record[k] for k in ("before","after")}<=scope_reconciliation_members(self.store.state))

    def test_native_write_before_interruption_is_recovered_without_a_second_edit(self):
        def lost_reply(binding,n,body,head,fence):
            fence()
            self.body=body
            raise OSError("writer reply lost")
        with self.assertRaises(OSError):
            self.reconcile(lost_reply)
        self.assertEqual(self.store.state["scopeReconciliations"][self.receipt]["status"],"pending")
        with self.assertRaisesRegex(Refused,"pending Task scope amendment"):
            begin_task(self.store.state,3,["Old scope"])
        self.assertEqual(task_review(self.cfg,self.store,dict(self.binding,project={}),3,lambda:True,None)["next"],
                         "reconcile-task-scope")
        begin_task(self.store.state,4,["Independent work"])
        self.reconcile()
        self.assertEqual(self.store.state["scopeReconciliations"][self.receipt]["status"],"published")
        self.assertEqual(self.writes,[])

    def test_open_work_changed_criteria_and_recorded_qa_are_preserved(self):
        with self.assertRaisesRegex(Refused,"PR ownership changed"):
            self.reconcile(observe=lambda p:dict(p,linkedPulls=[dict(state="OPEN")]))
        self.body=self.body.replace("Add 4.","Add 5.")
        with self.assertRaisesRegex(Refused,"criteria changed"):
            self.reconcile()
        self.body=self.original.replace("[ ]","[x]",1)
        with self.assertRaisesRegex(Refused,"QA evidence"):
            self.reconcile()
        self.assertEqual(self.writes,[])
        self.store.state.setdefault("tasks",{})["3"]=dict(stage="development")
        with self.assertRaisesRegex(Refused,"registered delivery scope"):
            self.reconcile()

    def test_verified_open_task_owner_is_linked_once_without_closure_or_a_dependency_even_after_lost_reply(self):
        self.report["criteria"][1]["inFlight"]=[dict(pr=51,head="b"*40,source=dict(path="value.py"))]
        archive=Path(self.cfg["witness"]).with_suffix(".prior-work-evidence")
        self.store.state["actions"][self.receipt]["assessment"]=save_bytes(archive,canonical(self.report))
        owner=17
        def read(args):
            if args[:2]==["api","graphql"]:
                row=dict(id="node",number=owner,repository=dict(nameWithOwner="o/r"),issueType=dict(name="Task"))
                pr=dict(number=51,state="OPEN",headRefOid="b"*40,closingIssuesReferences=dict(totalCount=1,
                        nodes=[row],pageInfo=dict(hasNextPage=False,endCursor=None)))
                return dict(data=dict(repository=dict(nameWithOwner="o/r",pullRequest=pr)))
            self.assertEqual(args,["api","repos/o/r/issues/3"])
            return dict(number=3,state="open",type=dict(name="Task"),body=self.body)
        def lost(binding,verb,n,body,head,fence):
            self.assertEqual((verb,n),("body",3))
            fence()
            self.writes.append(n)
            self.body=body
            if len(self.writes)==1:
                raise OSError("native receipt lost")
        def link():
            return link_existing_owners(self.cfg,self.store,self.binding,3,self.receipt,lambda:True,read=read,write=lost,
                                        history=lambda:[])
        with self.assertRaises(OSError):
            link()
        result=link()
        self.assertEqual(result["owners"],{"51":[17]})
        self.assertIn("PR #51 (#17).",self.body)
        self.assertEqual(link(),result)
        self.assertEqual(self.writes,[3])
        self.assertEqual(native("criteria.py")["parse"](self.body),native("criteria.py")["parse"](self.original))
        owner=3
        self.assertEqual(link()["owners"],{"51":[3]})
        self.assertEqual(self.writes,[3,3])
        self.assertNotIn("PR #51 (#17).",self.body)
        self.assertIn("PR #51 (#3).",self.body)
