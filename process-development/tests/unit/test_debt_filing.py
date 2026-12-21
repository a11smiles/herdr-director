import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock,patch

from kit.runtime.debt_filing import advance_filing,open_debt_requirement,verify_filing,DebtService
from kit.runtime.context import waiting_task_pairs
from kit.runtime.workflow import authorize_stage,begin_task
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class DebtFilingTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg=dict(machine="m",witness=tmp.name+"/head")
        self.storage=Path(tmp.name)/"head.incidental-evidence"
        self.store=MemoryStore()
        self.store.state.update(owner=dict(machine="m"),incidentalFindings={})
        self.binding=dict(slug="r")
        self.identity="a"*64
        def row(title):
            return dict(title=title,body="### Acceptance criteria\n- [ ] 1. "+title+" is visible.\n\nSource #7")
        self.spec=dict(finding=self.identity,feature=2,milestone="Later",labels=["debt"],requirement=row("Result"),
                       tasks=[row("First"),row("Second")])
        self.queue(self.identity,self.spec)

    def queue(self,identity,spec):
        digest=save_bytes(self.storage,json.dumps(spec).encode())
        self.store.state["incidentalFindings"][identity]=dict(issue=7,status="ready-to-file",assessment=digest)

    def test_reconcile_creation_and_repeated_finding_only_reference_the_original_requirement(self):
        rows=[]
        proposal=dict(self.spec["requirement"],labels=["debt"],milestone="Later",feature=2,tasks=2,iteration="Future")
        def send(binding,parent,fields,body,*,kind):
            self.assertEqual((parent,kind),(2,"Requirement"))
            rows.append(dict(number=12,user=dict(id=18),body=body))
            raise TimeoutError("reply lost")
        create=Mock(side_effect=send)
        def file(identity):
            return open_debt_requirement(self.cfg,self.store,self.binding,identity,proposal,lambda:True,
                        children=lambda *_:rows,prepare=lambda *args,**kwargs:(18,{}),send=create)
        with self.assertRaises(TimeoutError):
            file(self.identity)
        from kit.runtime.director import retire
        self.store.state["owner"]["terminal"]="fixture"
        with self.assertRaises(Refused):
            retire(self.store.state,"m","fixture","next")
        self.assertEqual(file(self.identity)["number"],12)
        other="b"*64
        self.queue(other,dict(self.spec,finding=other))
        self.assertTrue(file(other)["reuse"])
        create.assert_called_once()

    def test_only_missing_children_are_created_and_an_interrupted_native_writer_finishes_placement(self):
        children={self.spec["tasks"][0]["body"]:13}
        self.spec["tasks"][1]["after"]=[1]
        self.queue(self.identity,self.spec)
        calls,blocked=[],[]
        def write(binding,identity,spec,kind,parent,row):
            calls.append(row["title"])
            blocked.append(row.get("blockers"))
            if kind=="Requirement":
                return 12
            children[row["body"]]=14
            if calls.count("Second")==1:
                raise TimeoutError()
            return 14
        def advance():
            advance_filing(self.cfg,self.store,self.binding,self.identity,lambda:True,write=write,validate=Mock(),
                           child=lambda binding,parent,body:children.get(body),
                           measure=lambda *_:dict(overLimit=False,otherIteration=[],tasks=[13,14]))
        with self.assertRaises(TimeoutError):
            advance()
        advance()
        advance()
        item=self.store.state["incidentalFindings"][self.identity]
        self.assertEqual((item["status"],item["tasks"],calls),("filed",[13,14],["Result","Second","Second"]))
        self.assertEqual(blocked,[None,[13],[13]])  # the earlier Task of the filing blocks the one that names it
        self.assertFalse(self.store.state["actions"])
        # a finding the architect closed without a filing is recorded as such and writes nothing
        from kit.runtime.plans import save_bytes
        from kit.runtime.authority import canonical
        from pathlib import Path
        closed=save_bytes(Path(self.cfg["witness"]).with_suffix(".incidental-evidence"),
                          canonical(dict(finding=self.identity,notFiled="Already removed on main.")))
        self.store.state["incidentalFindings"][self.identity]=dict(issue=7,status="ready-to-file",assessment=closed)
        calls.clear()
        advance()
        item=self.store.state["incidentalFindings"][self.identity]
        self.assertEqual((item["status"],item["notFiled"],calls),("filed","Already removed on main.",[]))

    def test_architect_cannot_add_a_blocker_or_choose_an_iteration(self):
        packet=dict(finding=self.identity,context=dict(source=dict(number=7),features=[dict(number=2)],
                    labels=["debt"],milestones=["Later"]))
        action=dict(issue=7,cause=self.identity)
        verify_filing(packet,action,self.spec,"approved")
        for extra in (dict(blockers=[7]),dict(iteration="current"),dict(tasks=self.spec["tasks"]*6),dict(labels=[]),
                      dict(labels=["debt","unregistered"]),dict(feature=99),dict(milestone="Closed")):
            with self.assertRaises(Refused):
                verify_filing(packet,action,dict(self.spec,**extra),"approved")
        # nothing to file is a complete answer when it names the finding and gives a one-line reason
        verify_filing(packet,action,dict(finding=self.identity,notFiled="Already removed on main."),"approved")
        for bad in (dict(finding="other",notFiled="x"),dict(finding=self.identity,notFiled=" "),
                    dict(finding=self.identity,notFiled="two\nlines"),dict(finding=self.identity,notFiled=7)):
            with self.assertRaises(Refused):
                verify_filing(packet,action,bad,"approved")

    def test_a_filing_reported_on_a_question_cites_its_task_and_an_unknown_source_needs_no_citation(self):
        packet=dict(finding=self.identity,context=dict(source=dict(number=8,reportedOn=7),features=[dict(number=2)],
                    labels=["debt"],milestones=["Later"]))
        spec=dict(self.spec,requirement=dict(self.spec["requirement"],body=self.spec["requirement"]["body"].replace("#7","#8")))
        verify_filing(packet,dict(issue=7,cause=self.identity),spec,"approved")
        with self.assertRaises(Refused):
            verify_filing(packet,dict(issue=9,cause=self.identity),spec,"approved")
        packet["context"]["source"]=dict(number=7,unknown=True)
        verify_filing(packet,dict(issue=7,cause=self.identity),dict(spec,requirement=dict(spec["requirement"],body=spec["requirement"]["body"].replace("#8","none"))),"approved")

    def test_delayed_failed_backlog_filing_leaves_development_available_across_director_recovery(self):
        begin_task(self.store.state,7,["Display the result."])
        task=self.store.state["tasks"]["7"]
        task.update(stage="development",approvedPlan="b"*64)
        self.store.state["incidentalFindings"][self.identity]["status"]="awaiting-architect"
        self.cfg["worktree"]="/fixture"
        binding=dict(slug=self.store.state["project"],project=dict(scripts=dict(newIssue="new-issue")))
        started,release=Event(),Event()
        service=DebtService(self.cfg,self.store,lambda:True,None)
        def delayed(*args):
            started.set()
            self.assertTrue(release.wait(5))
            raise OSError("disposable tracker unavailable")
        with patch("kit.runtime.config.project_binding",return_value=binding),patch("kit.runtime.debt_filing.assign_filing",side_effect=delayed):
            try:
                service.poll()
                self.assertTrue(started.wait(5))
                self.assertEqual(waiting_task_pairs(self.store.read()[1]),[(7,"development")])
                receipt=authorize_stage(self.store.state,7,"development",1)
                release.set()
                service.future.result(timeout=5)
                self.assertEqual(self.store.state["tasks"]["7"]["active"],receipt["id"])
                self.assertEqual(self.store.state["incidentalFindings"][self.identity]["status"],"awaiting-architect")
            finally:
                release.set()
                service.close()


class LaneDefaultTests(unittest.TestCase):
    BODY = "### Context\n\n- Parent: #1\n%s- Budget: unmeasured\n\n### Acceptance criteria\n\n- [ ] 1. Given a, when b, then c.\n"

    def test_a_task_body_always_leaves_with_exactly_one_valid_lane_line(self):
        from kit.runtime.debt_filing import with_lane
        good = self.BODY % "- Lane: High\n"
        self.assertEqual(with_lane(good), good)
        for lanes, want in (("", "Standard"), ("- Lane: Medium\n", "Standard"), ("- Lane: High\n- Lane: Trivial\n", "Standard")):
            with self.subTest(lanes=lanes):
                out = with_lane(self.BODY % lanes)
                self.assertEqual([l for l in out.split("\n") if "Lane:" in l], ["- Lane: " + want])
                self.assertIn("- Parent: #1\n- Lane: " + want + "\n", out)
