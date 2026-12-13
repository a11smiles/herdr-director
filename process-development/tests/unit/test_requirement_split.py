from copy import deepcopy
from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.authority import canonical
from kit.runtime.analyst import assess,task_review
from kit.runtime.dispatch import Refused
from kit.runtime.feature_filing import open_planned_requirement
from kit.runtime.plans import save_bytes
from kit.runtime.requirement_split import file_siblings,signed_siblings
from kit.runtime.requirement_context import written_scope
from kit.runtime.sibling_hierarchy import transfer
from test_effects import MemoryStore


class SiblingFilingTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg=dict(machine="m",witness=str(Path(tmp.name)/"head"))
        self.store=MemoryStore()
        self.binding=dict(slug="o/r")
        criteria=["Release the runner.","Keep the first signal.","Keep the first signal after restart."]
        outcomes=["Release the runner","Keep the first signal"]
        self.context=dict(repository="o/r",digest="c"*64,feature=dict(number=1),
            requirement=dict(number=2,criteria=criteria),tasks=[dict(number=3,criteria=criteria[:1]),
            dict(number=4,criteria=criteria[1:])],size=dict(ready=True,proposedCount=2,otherIteration=[]),
            questions=[],filing=dict(labels=["tooling"],milestone="M"))
        self.report=dict(digest=self.context["digest"],questions=[],gaps=[],
            outcomes=[dict(issue=2,results=outcomes),dict(issue=3,results=outcomes[:1]),dict(issue=4,results=outcomes[1:])],
            requirementSplit=[dict(outcome=outcomes[0],criteria=[1],tasks=[3]),dict(outcome=outcomes[1],criteria=[2,3],tasks=[4])],
            criteria=[])
        for i,(n,j) in enumerate([(3,1),(4,1),(4,2)],1):
            ref=[dict(task=n,criterion=j)]
            self.report["criteria"].append(dict(criterion=i,expected=criteria[i-1],implementation=ref,verification=ref,
                                               existing=dict(implementation=[],verification=[])))
        archive=Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        action=dict(issue=2,stage="requirement-review",status="settled",disposition="approved",
                    inputHead="a"*40,contextDigest=self.context["digest"])
        action["evidence"]=save_bytes(archive,canonical(dict(context=self.context,head=action["inputHead"])))
        action["assessment"]=save_bytes(archive,canonical(self.report))
        self.store.state.update(project="o/r",owner=dict(machine="m"),actions=dict(signed=action),
                                stages={"2/requirement-review":["signed"]})
        self.observe=lambda *_:self.context
        self.native=[]

    def reserve(self,proposal):
        def send(binding,feature,fields,body,kind):
            self.native.append(dict(number=9,title=proposal["title"],user=dict(id=5),body=body,
                                    labels=[dict(name=s) for s in proposal["labels"]]))
        return open_planned_requirement(self.cfg,self.store,self.binding,"signed",proposal,lambda:True,
                observe_requirement=self.observe,placement=lambda *_:"future",children=lambda *_:self.native,
                prepare=lambda *a,**kw:(5,{}),send=send)

    def proposal(self):
        _,rows,_=signed_siblings(self.cfg,self.store,self.binding,"signed",lambda:True,self.observe)
        return dict(title=rows[1]["title"],body=rows[1]["body"],feature=1,labels=["tooling"],milestone="M",tasks=1,iteration="future")

    def test_current_signed_split_creates_one_multi_criterion_sibling_on_retry(self):
        proposal=self.proposal()
        self.assertEqual(self.reserve(proposal)["number"],9)
        self.assertEqual(self.reserve(proposal)["number"],9)
        self.assertEqual(len(self.native),1)
        self.native[0]["body"]=self.native[0]["body"].replace("after restart.","when recording.")
        with self.assertRaisesRegex(Refused,"changed"):
            self.reserve(proposal)

    def test_signed_debt_split_requires_the_parent_classification_before_sibling_creation(self):
        self.context["filing"]["labels"].append("debt")
        archive=Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        action=self.store.state["actions"]["signed"]
        action["evidence"]=save_bytes(archive,canonical(dict(context=self.context,head=action["inputHead"])))
        proposal=self.proposal()
        with self.assertRaisesRegex(Refused,"specification"):
            self.reserve(proposal)
        self.assertFalse(self.native)
        proposal["labels"]=["debt","tooling"]
        with self.assertRaisesRegex(Refused,"placement"):
            self.reserve(dict(proposal,iteration="current"))
        self.assertEqual(self.reserve(proposal)["number"],9)
        self.assertEqual(self.reserve(proposal)["number"],9)
        self.assertEqual(len(self.native),1)
        self.native[0]["labels"]=[]
        with self.assertRaisesRegex(Refused,"classification"):
            self.reserve(proposal)
        with patch("kit.runtime.train_source.git",return_value="a"*40),self.assertRaisesRegex(Refused,"classification"):
            file_siblings(self.cfg,self.store,self.binding,2,"signed",lambda:True,observe=self.observe,
                          checkout=lambda _:nullcontext(dict(root="fixture")),children=lambda *_:self.native,
                          write=self.fail,ownership=self.fail)

    def test_placement_stale_scope_and_unsigned_extra_work_are_refused(self):
        proposal=self.proposal()
        with self.assertRaisesRegex(Refused,"placement"):
            self.reserve(dict(proposal,iteration="current"))
        with self.assertRaisesRegex(Refused,"outside"):
            self.reserve(dict(proposal,body=proposal["body"]+"Extra work"))
        self.observe=lambda *_:dict(deepcopy(self.context),digest="other")
        with self.assertRaisesRegex(Refused,"changed"):
            self.reserve(proposal)
        self.assertFalse(self.native)

    def test_native_hierarchy_recovers_after_each_mutation_without_repeating_it(self):
        context,scopes,_=signed_siblings(self.cfg,self.store,self.binding,"signed",lambda:True,self.observe)
        source=dict(number=2,kind="Requirement",parent=1,title="Release runner and keep first signal",iteration="current",
                    state="open",body="### Outcome\nOld aggregate.\n\n### Acceptance criteria\n"+
                    "\n".join(f"- [ ] {i}. {s}" for i,s in enumerate(context["requirement"]["criteria"],1))+
                    "\n\n### Context\nKeep this owner note.\n")
        context["requirement"].update(written_scope(source))
        native={2:source,9:dict(source,number=9,title=scopes[1]["title"],body=scopes[1]["body"],iteration="future")}
        groups=[]
        for n,scope in zip((2,9),scopes):
            child,=scope["tasks"]
            native[child]=dict(source,number=child,kind="Task",parent=2,body=scope["body"])
            groups.append(dict(requirement=n,tasks=[child],originalCriteria=scope["originalCriteria"]))
        def size(_,n):
            members=[t for t,r in native.items() if r["parent"]==n and r["kind"]=="Task"]
            return dict(tasks=members,overLimit=False,otherIteration=[t for t in members if native[t]["iteration"]!=native[n]["iteration"]])
        calls=[]
        def write(_,verb,n,value):
            calls.append((verb,n))
            if verb=="scope":
                native[n].update(value["after"])
            elif verb=="iteration":
                native[n]["iteration"]=value
            else:
                native[value]["parent"]=n
            raise OSError("lost write acknowledgement")
        self.store.state["requirementSplits"]={"2":dict(receipt="signed",status="siblings-filed",tasks=[3,4],numbers=[9])}
        def run():
            return transfer(self.cfg,self.store,self.binding,2,"signed",lambda:True,file=lambda *_:groups,
                decision=lambda *_:(context,scopes,None),inspect=lambda _,n:deepcopy(native[n]),size=size,
                checkout=lambda _:nullcontext(dict(root="fixture")),write=write,dependencies=lambda *_:dict(relationships=[]))
        with patch("kit.runtime.sibling_hierarchy.git",return_value="a"*40):
            with self.assertRaises(OSError):
                run()
            native[4]["body"]+="\n### Acceptance criteria\n- [ ] 3. Unrelated change."
            with self.assertRaisesRegex(Refused,"changed outside"):
                run()
            native[4]["body"]=scopes[1]["body"]
            for _ in range(2):
                with self.assertRaises(OSError):
                    run()
            self.assertEqual(run(),groups)
            self.assertEqual(run(),groups)
        self.assertEqual(calls,[("iteration",4),("sub-issue",9),("scope",2)])
        self.assertEqual(written_scope(native[2])["criteria"],["Release the runner."])
        self.assertEqual(written_scope(native[9])["criteria"],context["requirement"]["criteria"][1:])
        self.assertIn("Keep this owner note.",native[2]["body"])
        self.assertEqual(self.store.state["requirementSplits"]["2"]["status"],"complete")

    def test_a_changed_original_sibling_or_task_refuses_the_transfer_before_anything_is_recorded(self):
        context,scopes,_=signed_siblings(self.cfg,self.store,self.binding,"signed",lambda:True,self.observe)
        source=dict(number=2,kind="Requirement",parent=1,title="Release runner and keep first signal",iteration="current",
                    state="open",body="### Outcome\nOld aggregate.\n\n### Acceptance criteria\n"+
                    "\n".join(f"- [ ] {i}. {s}" for i,s in enumerate(context["requirement"]["criteria"],1))+"\n")
        context["requirement"].update(written_scope(source))
        groups=[]
        base={2:source,9:dict(source,number=9,title=scopes[1]["title"],body=scopes[1]["body"],iteration="future")}
        for n,scope in zip((2,9),scopes):
            child,=scope["tasks"]
            base[child]=dict(source,number=child,kind="Task",parent=2,body=scope["body"])
            groups.append(dict(requirement=n,tasks=[child],originalCriteria=scope["originalCriteria"]))
        write=lambda *_:self.fail("a refused transfer must not write")
        def attempt(native,groups=groups,scopes=scopes):
            return transfer(self.cfg,self.store,self.binding,2,"signed",lambda:True,file=lambda *_:groups,
                decision=lambda *_:(context,scopes,None),inspect=lambda _,n:deepcopy(native[n]),
                size=lambda *_:self.fail("no sizing before the checks"),checkout=lambda _:nullcontext(dict(root="fixture")),
                write=write,dependencies=lambda *_:dict(relationships=[]))
        def mutated(**edits):
            native=deepcopy(base)
            for n,change in edits.items():
                native[int(n[1:])].update(change)
            return native
        cases=(("original kind",dict(n2=dict(kind="Task")),"original Requirement changed"),
               ("original parent",dict(n2=dict(parent=7)),"original Requirement changed"),
               ("sibling parent",dict(n9=dict(parent=7)),"lost its Feature parent"),
               ("sibling outcome",dict(n9=dict(title="Renamed")),"changed its outcome or acceptance criteria"),
               ("task kind",dict(n3=dict(kind="Requirement")),"existing Task identity or written criteria changed"),
               ("task parent",dict(n4=dict(parent=9)),"existing Task identity or written criteria changed"),
               ("task criteria",dict(n4=dict(body="### Acceptance criteria\n- [ ] 1. Different.\n")),"existing Task identity"))
        with patch("kit.runtime.sibling_hierarchy.git",return_value="a"*40):
            for name,edits,text in cases:
                with self.subTest(name),self.assertRaisesRegex(Refused,text):
                    attempt(mutated(**edits))
            with self.assertRaisesRegex(Refused,"inventory differs from its signed assignments"):
                attempt(base,groups=groups[:1])
            with self.assertRaisesRegex(Refused,"changed its signed Task or criterion owners"):
                attempt(base,groups=[dict(groups[0],tasks=[4]),groups[1]])
            self.store.state["actions"]["signed"]["disposition"]="revision-required"
            with self.assertRaisesRegex(Refused,"lost its signed scope"):
                attempt(base)
        self.assertEqual(self.store.state.get("requirementSplits",{}),{})

    def test_sibling_filing_recovers_a_lost_reply_and_a_later_oversized_sibling_fails_the_shared_checks(self):
        with self.subTest(case="lost hosted reply"):
            sends=[]
            def write(source,receipt,spec,kind,feature,row,*,check_only=False,planning):
                if check_only:
                    return
                proposal=dict(title=row["title"],body=row["body"],feature=feature,labels=spec["labels"],
                              milestone=spec["milestone"],tasks=len(spec["tasks"]),iteration="future")
                n=self.reserve(proposal)["number"]
                sends.append(n)
                if len(sends)==1:
                    raise OSError("lost hosted reply")
                return n
            def run():
                return file_siblings(self.cfg,self.store,self.binding,2,"signed",lambda:True,observe=self.observe,
                    checkout=lambda _:nullcontext(dict(root="fixture")),children=lambda *_:self.native,
                    write=write,ownership=lambda *_:None)
            with patch("kit.runtime.train_source.git",return_value="a"*40):
                with self.assertRaisesRegex(OSError,"lost hosted"):
                    run()
                self.assertEqual([r["requirement"] for r in run()],[2,9])
                self.assertEqual([r["tasks"] for r in run()],[[3],[4]])
            self.assertEqual(len(self.native),1)
            self.assertEqual(sends,[9,9])
            self.assertEqual(self.store.state["requirementSplits"]["2"]["status"],"siblings-filed")
            binding=dict(self.binding,project=dict(tracker={}))
            self.assertEqual(task_review(self.cfg,self.store,binding,4,lambda:True,None)["next"],"reconcile-sibling-hierarchy")
            self.assertTrue(task_review(self.cfg,self.store,binding,12,lambda:True,None)["ready"])
        self.setUp()
        with self.subTest(case="oversized sibling"):
            binding=dict(self.binding,root="fixture",project=dict(tracker=dict(requirementCoverage=True)))
            self.store.state["requirementSplitGroups"]={"first":[2,9]}
            self.store.state["requirementSplits"]={"9":dict(status="complete",numbers=[12],tasks=[32],receipt="second")}
            rows={2:dict(self.context,size=dict(ready=True,proposedCount=10,otherIteration=[])),
                  9:dict(size=dict(ready=True,proposedCount=2,otherIteration=[])),
                  12:dict(size=dict(ready=False,proposedCount=11,otherIteration=[]))}
            def review(cfg,store,b,n,enabled,capacity):
                return assess(cfg,store,b,n,enabled,capacity,observe=lambda _,i:rows[i])
            result=review(self.cfg,self.store,binding,2,lambda:True,0)
            self.assertEqual([r["issue"] for r in result["gaps"]],[12])
            result=task_review(self.cfg,self.store,binding,3,lambda:True,0,review=review,
                               ready=lambda *_:dict(ready=True,size=dict(requirement=2)))
            self.assertEqual(result["next"],"resize-sibling-requirement")
            from kit.runtime.sibling_hierarchy import sizing_gaps
            rows[12]["size"]["proposedCount"]=10
            self.assertEqual(sizing_gaps(self.store.state,binding,2,rows[2],lambda _,n:rows[n]),[])
