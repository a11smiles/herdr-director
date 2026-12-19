import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import unittest

from unittest.mock import Mock,patch

from kit.runtime.preparation import iteration_scope,preparation_task,preparation_reviews
from kit.runtime.dispatch import Refused
from kit.runtime.broker import CapacityFull
from test_effects import MemoryStore


class PreparationInventoryTests(unittest.TestCase):
    def setUp(self):
        self.binding=dict(slug="o/r",project=dict(tracker=dict(kind="github-project",owner="o",number=1,
                                                               statusField="Status",iterationField="Sprint")))
        self.rows=[]
        def add(n,kind,parent,iteration,status="Todo"):
            content=dict(__typename="Issue",number=n,repository=dict(nameWithOwner="o/r"),state="OPEN",
                         issueType=dict(name=kind),parent=dict(number=parent,repository=dict(nameWithOwner="o/r")) if parent else None)
            self.rows.append(dict(id=str(n),isArchived=False,content=content,status=dict(name=status),
                                  iteration=dict(iterationId=iteration) if iteration else None))
        add(1,"Feature",None,"later","In Progress")
        add(2,"Requirement",1,"now")
        add(3,"Task",2,"now","Planned")
        add(4,"Requirement",1,"later")
        add(5,"Task",4,"later")
        add(6,"Task",2,None)
        add(7,"Bug",None,"now")
        add(8,"Task",7,"now")
        add(9,"Question",1,"later","Asked")
    def read(self,args):
        if args[0]=="project":
            return dict(id="P")
        pos=5 if "cursor=next" in args else 0
        field=dict(configuration=dict(iterations=[dict(id="now",title="MVP1"),dict(id="later",title="MVP3")],
                                      completedIterations=[]))
        return dict(data=dict(node=dict(iterationField=field,items=dict(totalCount=len(self.rows),nodes=self.rows[pos:pos+5],
                         pageInfo=dict(hasNextPage=not pos,endCursor=None if pos else "next")))))

    def test_selected_scope_includes_shared_ancestors_and_reports_unplaced_children_with_no_iteration_expansion(self):
        result=iteration_scope(self.binding,"MVP1",read=self.read)
        self.assertEqual(result["iteration"],"now")
        self.assertEqual(result["features"],[1])
        self.assertEqual(result["requirements"],[2])
        self.assertEqual(result["bugs"],[7])
        self.assertEqual(result["tasks"],[3,8])
        self.assertEqual(result["gaps"],[dict(issue=6,parent=2,reason="Task iteration differs from its parent")])
        self.assertNotIn(5,result["tasks"])
        self.assertEqual(result,iteration_scope(self.binding,"now",read=self.read))

    def test_invalid_native_parent_and_duplicate_iteration_identity_cannot_authorize_preparation(self):
        self.rows[2]["content"]["parent"]["number"]=8
        result=iteration_scope(self.binding,"now",read=self.read)
        self.assertIn(dict(issue=3,parent=8,reason="Task requires a native Requirement or Bug parent"),result["gaps"])
        def ambiguous(args):
            reply=self.read(args)
            if "data" in reply:
                reply["data"]["node"]["iterationField"]["configuration"]["iterations"][1]["title"]="MVP1"
            return reply
        with self.assertRaisesRegex(Refused,"ambiguous"):
            iteration_scope(self.binding,"MVP1",read=ambiguous)

    def test_task_evidence_pins_native_pr_heads_and_tracks_written_criteria(self):
        scope=iteration_scope(self.binding,"now",read=self.read)
        self.binding["branch"]="main"
        pr=dict(number=10,state="OPEN",isDraft=True,headRefOid="b"*40,headRefName="work",baseRefName="main",
                headRepository=dict(nameWithOwner="o/r"),baseRepository=dict(nameWithOwner="o/r"),mergeCommit=None)
        task=dict(id="I3",number=3,state="OPEN",issueType=dict(name="Task"),closedByPullRequestsReferences=dict(
            totalCount=1,nodes=[pr],pageInfo=dict(hasNextPage=False,endCursor=None)))
        history=dict(data=dict(repository=dict(nameWithOwner="o/r",defaultBranchRef=dict(name="main"),issue=task)))
        issue=dict(node_id="I3",number=3,state="open",body="### Acceptance criteria\n\n- [ ] 1. Return the result.\n")
        def page(n,more):
            row=dict(number=n,title="Change",headRefOid="b"*40,baseRefOid="a"*40,baseRefName="main",isDraft=True)
            return dict(data=dict(repository=dict(nameWithOwner="o/r",defaultBranchRef=dict(name="main",target=dict(oid="a"*40)),
                       pullRequests=dict(totalCount=2,nodes=[row],pageInfo=dict(hasNextPage=more,endCursor="second" if more else None)))))
        read=Mock(side_effect=[history,issue,page(10,True),page(11,False)])
        result=preparation_task(self.binding,scope,3,read=read)
        self.assertEqual((result["revision"],result["linkedPulls"][0]["head"]),("a"*40,"b"*40))
        self.assertEqual(result["criteria"],[dict(number=1,text="Return the result.")])
        self.assertEqual([r["number"] for r in result["openPulls"]],[10,11])
        self.assertIn("cursor=second",read.call_args.args[0])
        with self.assertRaisesRegex(Refused,"outside"):
            preparation_task(self.binding,scope,5,read=read)
        with self.assertRaisesRegex(Refused,"identity changed"):
            preparation_task(self.binding,scope,3,read=Mock(side_effect=[history,dict(issue,node_id="other")]))
        with self.assertRaisesRegex(Refused,"linked PR changed"):
            preparation_task(self.binding,scope,3,read=Mock(side_effect=[history,issue,page(11,True),page(12,False)]))

    def test_finished_history_does_not_reopen_work_and_an_untracked_native_parent_is_reported_accurately(self):
        self.rows[5]["content"]["state"]="CLOSED"
        self.rows[2]["content"]["parent"].update(number=99,issueType=dict(name="Requirement"))
        result=iteration_scope(self.binding,"now",read=self.read)
        self.assertEqual(result["gaps"],[dict(issue=3,parent=99,reason="native parent is absent from the registered project")])
        self.assertEqual([g["issue"] for g in result["historicalObservations"]],[6])

    def test_refused_family_or_unmeasurable_tasks_do_not_hide_independent_task_evidence_or_capacity(self):
        db=MemoryStore()
        db.state.update(project="o/r",owner=dict(machine="m",terminal="t1"))
        self.binding["root"]="checkout"
        ready=Mock(side_effect=lambda _,n:dict(issue=n,ready=n==8,gaps=[] if n==8 else [dict(issue=n,reason="Missing criterion")]))
        assess=Mock(side_effect=Refused("changed Requirement"))
        review=Mock(side_effect=[CapacityFull("busy"),dict(task=8,next="reviewed",receipt="receipt",criteria=[
                    dict(criterion=1,status="outstanding",remaining="Implement the specified result.",inFlight=[dict(pr=11)],
                         searches=["full evidence"])])])
        with patch("kit.runtime.preparation.open_work",return_value=("revision",[])), \
                patch("kit.runtime.feature_review.feature_packet",return_value=dict(feature=1)), \
                patch("kit.runtime.preparation.preparation_task",side_effect=lambda b,s,n,**kw:dict(task=n)):
            result=preparation_reviews(dict(machine="m"),db,self.binding,"MVP1",lambda:True,Mock(),
                                       read=self.read,assess=assess,review=review,ready=ready,
                                       feature_review=Mock(return_value=dict(feature=1,next="await-feature-coverage-review")),
                                       ownership=Mock(return_value=dict(task=8,owners={"11":[17]})))
        self.assertEqual(result["evidenceGaps"],[dict(issue=2,stage="requirement-review",reason="changed Requirement")])
        self.assertEqual(result["awaitingCapacity"],[dict(issue=3,stage="prior-work-review")])
        self.assertEqual(result["priorWork"][0]["task"],8)
        self.assertNotIn("searches",result["priorWork"][0]["criteria"][0])
        self.assertEqual(result["priorWork"][0]["criteria"][0]["next"],"continue-existing-pr")
        self.assertEqual(db.state["actions"],{})
        self.assertEqual([r["ready"] for r in result["taskReadiness"]],[False,True])
        self.assertEqual(result["existingOwners"],[dict(task=8,owners={"11":[17]})])
        # Unmeasurable tasks are reported without hiding the rest of the iteration.
        db = MemoryStore()
        db.state.update(project="o/r", owner=dict(machine="m"))
        with self.assertRaisesRegex(Refused, "outside the selected iteration"):
            preparation_reviews(dict(machine="m"), db, self.binding, "MVP1", lambda: True, Mock(), task=99, read=self.read)
        ready = Mock(side_effect=lambda _, n: dict(issue=n + 1, ready=True, gaps=[]))
        with patch("kit.runtime.preparation.open_work", return_value=("revision", [])), \
                patch("kit.runtime.preparation.preparation_task", side_effect=lambda b, s, n, **kw: dict(task=n)):
            result = preparation_reviews(dict(machine="m"), db, self.binding, "MVP1", lambda: True, Mock(), task=3,
                                         read=self.read, assess=Mock(side_effect=Refused("held")), ready=ready,
                                         review=Mock(side_effect=Refused("evidence changed")))
        stages = {(row["issue"], row["stage"]) for row in result["evidenceGaps"]}
        self.assertLessEqual({(3, "readiness"), (3, "prior-work-review"), (2, "requirement-review")}, stages)
        self.assertEqual(result["taskReadiness"], [])
        self.assertEqual(result["conflicts"], dict(ready=False, next="run-full-iteration-before-publication"))

    def test_preparation_resumes_signed_filing_or_an_interrupted_native_hierarchy_before_another_review(self):
        self.binding["root"]="checkout"
        for scenario in ("signed filing","interrupted hierarchy"):
            with self.subTest(scenario):
                db=MemoryStore()
                assess=Mock()
                if scenario=="signed filing":
                    db.state.update(project="o/r",owner=dict(machine="m"),stages={"2/requirement-review":["signed"]},
                                    plannedTaskBatches={"2":dict(receipt="signed",status="pending")})
                    resumed=Mock(return_value=[20,21,22])
                    extra=dict(filing=resumed,ready=Mock(return_value=dict(issue=3,ready=True,gaps=[])))
                    expected=[dict(requirement=2,ready=False,next="verify-filed-coverage",filedTasks=[20,21,22])]
                else:
                    db.state.update(project="o/r",owner=dict(machine="m"),
                                    requirementSplits={"2":dict(receipt="signed",status="transferring",tasks=[3,8])})
                    groups=[dict(requirement=2,tasks=[3],originalCriteria=[1]),dict(requirement=20,tasks=[8],originalCriteria=[2])]
                    resumed=Mock(return_value=groups)
                    extra=dict(split_filing=resumed,ready=Mock(return_value=dict(issue=3,ready=False,gaps=[])))
                    expected=[dict(requirement=2,ready=False,next="verify-sibling-hierarchy",siblings=groups)]
                with patch("kit.runtime.preparation.open_work",side_effect=Refused("fixture")):
                    result=preparation_reviews(dict(machine="m"),db,self.binding,"MVP1",lambda:True,Mock(),
                                               task=3,read=self.read,assess=assess,**extra)
                assess.assert_not_called()
                resumed.assert_called_once()
                self.assertEqual(result["requirements"],expected)

    def test_prepare_routes_feature_coverage_to_native_filing_without_returning_full_proposals(self):
        db=MemoryStore()
        self.binding["root"]="checkout"
        db.state.update(project="o/r",owner=dict(machine="m"))
        filing=Mock(return_value=[dict(requirement=20,tasks=[21],reused=False)])
        row=dict(feature=1,receipt="signed",mappings=[dict(number=1,owners=[],missing="Record the owner")],
                 newRequirements=[dict(body="full proposal")])
        with patch("kit.runtime.preparation.open_work",return_value=("revision",[])), \
                patch("kit.runtime.feature_review.feature_packet",return_value={}), \
                patch("kit.runtime.preparation.preparation_task",return_value={}):
            result=preparation_reviews(dict(machine="m"),db,self.binding,"MVP1",lambda:True,Mock(),
                                       read=self.read,task=3,assess=Mock(return_value=dict(requirement=2,ready=False)),
                                       review=Mock(return_value=dict(receipt="pending")),ready=Mock(return_value=dict(issue=3,ready=True,gaps=[])),
                                       feature_review=Mock(return_value=row),feature_filing=filing)
        filing.assert_called_once()
        feature,=result["features"]
        self.assertEqual(feature["filedRequirements"],filing.return_value)
        self.assertEqual(feature["next"],"verify-filed-coverage")
        self.assertNotIn("newRequirements",feature)

    def test_full_preparation_names_cross_parent_conflicts_after_both_task_assessments(self):
        self.rows[5]["content"]["state"]="CLOSED"
        self.binding["root"]="checkout"
        db=MemoryStore()
        db.state.update(project="o/r",owner=dict(machine="m"))
        def evidence(cfg,store,binding,packet,enabled,capacity):
            return dict(task=packet["task"],receipt="signed",criteria=[dict(criterion=1,status="outstanding",
                        remaining="Implement the recorded result.",inFlight=[])])
        gaps=[dict(affected=[3,8],conflict="contradiction",issue=3,criterion=1,reason="Incompatible return values")]
        packet=Mock(return_value=dict(anchor=2))
        with patch("kit.runtime.preparation.open_work",return_value=("revision",[])), \
                patch("kit.runtime.preparation.preparation_task",side_effect=lambda b,s,n,**kw:dict(task=n)), \
                patch("kit.runtime.iteration_conflicts.iteration_packet",packet), \
                patch("kit.runtime.feature_review.feature_packet",return_value={}):
            result=preparation_reviews(dict(machine="m"),db,self.binding,"MVP1",lambda:True,Mock(),read=self.read,
                                       assess=Mock(return_value=dict(requirement=2,ready=True)),review=evidence,
                                       ready=lambda _,n:dict(issue=n,ready=True,gaps=[]),feature_review=Mock(return_value=dict(feature=1)),
                                       conflict_review=Mock(return_value=dict(ready=False,gaps=gaps)))
        self.assertEqual([t["task"] for t in packet.call_args.args[2]],[3,8])
        self.assertEqual(result["conflicts"],dict(ready=False,gaps=gaps))
