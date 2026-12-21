import copy
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.requirement_review import INDEPENDENT,evaluate,question_routes,scope_conflicts,verify_source


class RequirementReviewTests(unittest.TestCase):
    def setUp(self):
        self.ctx=dict(digest="a"*64,feature=dict(number=1),requirement=dict(number=2,criteria=["Return the recorded value."]),
                      tasks=[dict(number=3,criteria=["Implement and test the result."])],
                      size=dict(ready=True,proposedCount=1,otherIteration=[]),
                      questions=[dict(number=5,parent=2,resolved=True,ownerComments=[dict(id=10,body="Use the recorded value.")]),
                                 dict(number=6,parent=1,resolved=False,ownerComments=[])])
        self.report=dict(digest=self.ctx["digest"],outcomes=[dict(issue=i,results=["Return a value."]) for i in (2,3)],
                         criteria=[dict(criterion=1,expected="The value is returned.",implementation=[dict(task=3,criterion=1)],
                                        verification=[dict(task=3,criterion=1)],existing=dict(implementation=[],verification=[]))],
                         questions=[dict(issue=5,criteria=[1],reason="Supplies the expected value.",answer=dict(comment=10,quote="Use the recorded value.",
                                         incorporated=[dict(criterion=1,quote="Return the recorded value.")])),
                                    dict(issue=6,criteria=[],reason="Only concerns a separate feature outcome.",answer=None)],gaps=[])

    def test_one_behavior_with_positive_and_negative_cases_passes_and_an_applicable_unanswered_question_is_named(self):
        self.assertTrue(evaluate(self.ctx,self.report,Mock())["ready"])
        self.report["questions"][1]["criteria"]=[1]
        self.assertEqual([g["issue"] for g in evaluate(self.ctx,self.report,Mock())["gaps"]],[6])
        self.report["questions"][0]["answer"]=22
        self.assertEqual([g["issue"] for g in evaluate(self.ctx,self.report,Mock())["gaps"]],[5,6])

    def test_peer_prerequisite_requires_both_written_outcomes_and_observable_source(self):
        from kit.runtime.requirement_review import verify_prerequisites
        producer=dict(number=7,criteria=["Write paths.json."])
        consumer=self.ctx["tasks"][0]
        consumer["dependencies"]=[dict(repository="o/r",number=7,rule="same-parent-peer")]
        tasks={3:consumer,7:producer}
        proof=dict(consumer=3,producer=7,needs=consumer["criteria"][0],delivers=producer["criteria"][0],
                   input="paths.json",source=dict(path="read.py",blob="b"*40,quote='load("paths.json")'))
        verify=Mock()
        verify_prerequisites([proof], tasks, "o/r", verify)
        verify.assert_called_once_with(proof["source"])
        for key,value in [("needs","Another result"),("delivers","Another output"),("input","missing.json")]:
            with self.subTest(key=key):
                with self.assertRaisesRegex(Refused,"native edge"):
                    verify_prerequisites([dict(proof,**{key:value})], tasks, "o/r", verify)
        consumer["dependencies"]=[]
        with self.assertRaisesRegex(Refused,"native edge"):
            verify_prerequisites([proof], tasks, "o/r", verify)

    def test_owner_answer_requires_a_current_written_criterion_for_each_affected_outcome(self):
        def assess():
            return question_routes(self.ctx["questions"],self.report["questions"],self.ctx["requirement"]["criteria"],1,None)
        question=self.report["questions"][0]
        self.ctx["requirement"]["criteria"][0]="Return a value."
        with self.assertRaisesRegex(Refused,r"Question #5 lists criteria 1 .*criteria 1 .*no verbatim quote.*for example"):
            assess()
        self.ctx["requirement"]["criteria"][0]="Return the recorded value."
        self.assertEqual(assess(),([],[]))
        del question["answer"]["incorporated"]
        self.assertTrue(assess()[1])
        self.ctx["requirement"]["criteria"].append("Archive an expired record.")
        question["criteria"]=[1,2]
        both=[dict(criterion=1,quote="Return the recorded value."),dict(criterion=2,quote="Archive an expired record.")]
        for name,citations,outcome in (("each affected criterion cited",both,"reconciled"),
                                       ("one affected criterion missing",both[:1],"refused"),
                                       ("the same quote cited twice",both+[dict(both[0])],"refused"),
                                       ("two distinct quotes of one criterion (live #131 Question #802)",both+[dict(both[0],quote="Return")],"reconciled"),
                                       ("a criterion cited twice for another",[both[0],dict(both[0])],"refused"),
                                       ("an unaffected criterion cited",[both[0],dict(criterion=3,quote="Return")],"refused"),
                                       ("a quote the criterion does not hold",[both[0],dict(both[1],quote="Delete it")],"refused")):
            with self.subTest(name):
                question["answer"]["incorporated"]=citations
                if outcome=="refused":
                    with self.assertRaises(Refused):
                        assess()
                else:
                    self.assertEqual(assess()==([],[]),outcome=="reconciled")

    def test_a_partial_citation_is_refused_with_the_question_the_missing_criteria_and_an_example(self):
        """The live shape of #134: Question 819 lists criteria 2,6,7 and cites only 2."""
        self.ctx["requirement"]["criteria"]=["Features: x.","Every page matches.","Home matches."]
        question=self.report["questions"][0]
        question["criteria"]=[1,2,3]
        question["answer"]["incorporated"]=[dict(criterion=1,quote="Features")]
        with self.assertRaises(Refused) as caught:
            question_routes(self.ctx["questions"],self.report["questions"],self.ctx["requirement"]["criteria"],1,None,
                            dict(number=134))
        said=str(caught.exception)
        for part in ("Question #5","criteria 2, 3 of its criteria list have no verbatim quote","#134","remove that criterion"):
            self.assertIn(part,said)
        question["answer"]["incorporated"]=[]
        self.assertTrue(question_routes(self.ctx["questions"],self.report["questions"],self.ctx["requirement"]["criteria"],1,None)[1])

    def test_a_clerical_citation_failure_does_not_stop_the_review_from_proposing_the_tasks_missing_coverage(self):
        """Live #134: five answered Questions without citations kept every proposed Task from being filed."""
        self.ctx["filing"]=dict(labels=["l"],milestone="M")
        self.ctx["size"]=dict(ready=False,proposedCount=1,otherIteration=[],iteration="i")
        row=self.report["criteria"][0]
        row["verification"]=[]
        self.report["newTasks"]=[dict(title="Verify the value",covers=[dict(criterion=1,role="verification")],
                                      body="### Outcome\nVerify the value.\n\n### Acceptance criteria\n- [ ] 1. Verify the value.")]
        del self.report["questions"][0]["answer"]["incorporated"]
        result=evaluate(self.ctx,self.report,Mock())
        self.assertEqual([g.get("clerical") for g in result["gaps"] if g["issue"]==5],[True])
        self.assertFalse(result["ready"])
        self.assertEqual((result["proposedTasks"],result["taskProposals"]),(1,1))
        self.assertEqual([g["reason"] for g in result["gaps"] if g["issue"]==2],["missing verification coverage"])

    def test_requirement_split_preserves_closed_tasks_criteria_and_native_prerequisites(self):
        self.ctx["repository"]="o/r"
        self.ctx["requirement"]["criteria"].append("Archive an expired record.")
        self.ctx["tasks"].extend([dict(number=7,state="closed",criteria=["Verify the returned value."]),
                                  dict(number=8,state="open",criteria=["Archive an expired record."])])
        self.ctx["tasks"][0]["dependencies"]=[dict(repository="o/r",number=7,rule="same-parent-peer")]
        self.report["outcomes"][0]["results"]=["Return a value.","Archive an expired record."]
        self.report["outcomes"].extend([dict(issue=7,results=["Verify the returned value."]),
                                        dict(issue=8,results=["Archive an expired record."])])
        self.report["criteria"].append(dict(criterion=2,expected="The record is archived.",
            implementation=[dict(task=8,criterion=1)],verification=[dict(task=8,criterion=1)],
            existing=dict(implementation=[],verification=[])))
        groups=[dict(outcome="Return a value.",criteria=[1],tasks=[3,7]),
                dict(outcome="Archive an expired record.",criteria=[2],tasks=[8])]
        self.report["requirementSplit"]=groups
        result=evaluate(self.ctx,self.report,Mock())
        self.assertEqual([note["issue"] for note in result["notes"]],[2])
        self.assertEqual(result["requirementSplit"]["groups"],groups)
        self.assertEqual(result["requirementSplit"]["feature"],1)
        from kit.runtime.requirement_split import sibling_scopes
        scopes=sibling_scopes(self.ctx,result["requirementSplit"])
        self.assertEqual([(s["existing"],s["tasks"]) for s in scopes],[(2,[3,7]),(None,[8])])
        self.assertIn("- [ ] 1. Archive an expired record.",scopes[1]["body"])
        self.assertNotIn("Return the recorded value",scopes[1]["body"])
        groups.reverse()
        self.assertEqual(sibling_scopes(self.ctx,result["requirementSplit"]),scopes)
        groups.reverse()
        groups[0]["tasks"].remove(7)
        with self.assertRaisesRegex(Refused,"every direct Task"):
            evaluate(self.ctx,self.report,Mock())
        groups[1]["tasks"].append(7)
        with self.assertRaisesRegex(Refused,"prerequisite"):
            evaluate(self.ctx,self.report,Mock())
        groups[1]["tasks"].remove(7)
        groups[0]["tasks"].append(7)
        groups[0]["criteria"].append(2)
        with self.assertRaisesRegex(Refused,"criterion"):
            evaluate(self.ctx,self.report,Mock())

    def test_suggested_split_cannot_leave_the_retained_requirement_over_its_measured_duration(self):
        from kit.runtime.requirement_split import check_partition
        task=dict(number=3,state="open",dependencies=[],budget=dict(minutes=1500))
        self.ctx.update(repository="o/r",tasks=[task],capacity=dict(durationDays=1))
        self.ctx["requirement"]["criteria"].append("Archive an expired record.")
        assignments={1:dict(implementation=[dict(task=3)],verification=[]),2:dict(implementation=[],verification=[])}
        groups=[dict(outcome="Return a value",criteria=[1],tasks=[3]),dict(outcome="Archive",criteria=[2],tasks=[])]
        with self.assertRaisesRegex(Refused,"duration"):
            check_partition(self.ctx,dict(requirementSplit=groups),assignments,[],True)

    def test_eleven_tasks_under_one_criterion_split_using_only_existing_supporting_scope(self):
        self.ctx["repository"]="o/r"
        self.ctx["size"].update(ready=False,proposedCount=11)
        for n in range(4,14):
            text=f"Read the recorded value from format {n}."
            self.ctx["tasks"].append(dict(number=n,criteria=[text],state="closed" if n==13 else "open"))
            self.report["outcomes"].append(dict(issue=n,results=[text]))
            self.report["criteria"][0]["implementation"].append(dict(task=n,criterion=1))
        groups=[dict(outcome="Return the recorded value",criteria=[1],tasks=list(range(3,13))),
                dict(outcome="Read format 13",criteria=[],tasks=[13],supports=[dict(original=1,task=13,criterion=1)])]
        self.report["requirementSplit"]=groups
        # A report written before the brief asked for notes names the count as a gap: it is advice all the same.
        self.report["gaps"]=[dict(issue=2,reason="The size result reports overLimit:true with 11 direct Tasks.")]
        result=evaluate(self.ctx,self.report,Mock())
        # Eleven existing Tasks hold nothing back: their number is said to the program manager.
        self.assertTrue(result["ready"])
        self.assertEqual([note["owner"] for note in result["notes"]],["program-manager"]*2)
        self.assertNotIn("findings",result)
        retained,support=result["requirementSplit"]["siblings"]
        self.assertEqual(retained["originalCriteria"],[1])
        self.assertEqual(len(retained["tasks"]),10)
        self.assertIn("- [ ] 1. Read the recorded value from format 13.",support["body"])
        groups[1]["supports"][0]["criterion"]=2
        with self.assertRaisesRegex(Refused,"unowned"):
            evaluate(self.ctx,self.report,Mock())

    def test_filing_only_covers_missing_work_after_applicable_questions_are_resolved(self):
        self.ctx["filing"]=dict(labels=["tooling"],milestone="MVP1")
        self.report["criteria"][0]["verification"]=[]
        proposal=dict(title="Verify the recorded value",body="### Outcome\nVerify the recorded value.\n\n"
                      "### Acceptance criteria\n- [ ] 1. Given a record, when read, then its stored value is returned.",
                      covers=[dict(criterion=1,role="verification")])
        self.report["newTasks"]=[proposal]
        self.assertEqual(evaluate(self.ctx,self.report,Mock())["taskProposals"],1)
        self.ctx["questions"][0]["resolved"]=False
        self.assertNotIn("taskProposals",evaluate(self.ctx,self.report,Mock()))
        proposal["covers"][0]["role"]="implementation"
        with self.assertRaisesRegex(Refused,"unowned"):
            evaluate(self.ctx,self.report,Mock())
        proposal["body"]=proposal["body"].replace("is returned.","is returned and an email is sent.")
        with self.assertRaisesRegex(Refused,"independent"):
            evaluate(self.ctx,self.report,Mock())

    def test_unanswered_product_decision_stays_on_its_issue_and_an_existing_reply_goes_back_to_the_analyst(self):
        def route_for_question():
            routes, _ = question_routes(self.ctx["questions"],self.report["questions"],self.ctx["requirement"]["criteria"],1,"owner")
            route, = routes
            return route
        q=self.ctx["questions"][0]
        q["resolved"]=False
        original=q["ownerComments"]
        q["ownerComments"]=[]
        self.report["questions"][0]["answer"]=None
        route=route_for_question()
        self.assertEqual((route["issue"],route["owner"],route["next"]),(5,"owner","record-answer-on-backlog-question"))
        q["ownerComments"]=original
        route=route_for_question()
        self.assertEqual((route["role"],route["comments"],route["next"]),("business-analyst",[10],"reconcile-owner-response"))
        # the closing line is no owner reply, whether typed or posted by the process behind its hidden marker
        q["ownerComments"]=[*original,dict(id=11,body="Closed 2026-12-18."),
                            dict(id=12,body="<!-- process-question-review:"+"f"*64+" -->\nClosed 2026-12-18.")]
        self.assertEqual(route_for_question()["comments"],[10])

    def test_conflicts_require_distinct_current_citations_and_identify_every_affected_issue(self):
        self.ctx["checkConflicts"]=True
        with self.assertRaisesRegex(Refused,"assessment fields"):
            evaluate(self.ctx,self.report,Mock())
        self.ctx["tasks"][0]["criteria"][0]="Return the latest value."
        conflict=dict(kind="contradiction",reason="The stored and latest values can differ.",citations=[
                      dict(issue=2,criterion=1,quote="recorded value"),dict(issue=3,criterion=1,quote="latest value")])
        self.report["conflicts"]=[conflict]
        actual=evaluate(self.ctx,self.report,Mock())
        self.assertFalse(actual["ready"])
        self.assertEqual([(g["issue"],g["affected"]) for g in actual["gaps"]],[(2,[2,3]),(3,[2,3])])
        conflict["kind"]="duplicate-owner"
        with self.assertRaisesRegex(Refused,"two distinct delivery Tasks"):
            evaluate(self.ctx,self.report,Mock())
        conflict["kind"]="contradiction"
        first,second=conflict["citations"]
        for name,citations,message in (("one criterion only",[first],"both affected criteria"),
                                       ("the same criterion twice",[first,dict(first)],"citation differs")):
            with self.subTest(name),self.assertRaisesRegex(Refused,message):
                self.report["conflicts"]=[dict(conflict,citations=citations)]
                evaluate(self.ctx,self.report,Mock())
        self.report["conflicts"]=[conflict]
        self.ctx["tasks"][0]["criteria"][0]="Return the recorded value."
        with self.assertRaisesRegex(Refused,"citation differs"):
            evaluate(self.ctx,self.report,Mock())
        self.report["conflicts"]=[]
        self.assertTrue(evaluate(self.ctx,self.report,Mock())["ready"])

    def test_invalid_conflict_kind_is_returned_as_an_assessment_refusal(self):
        invalid = dict(kind=["contradiction"], reason="The outcomes disagree", citations=[])
        with self.assertRaisesRegex(Refused, "scope conflict"):
            scope_conflicts({}, [invalid], {})

    def test_independent_outcomes_are_noted_by_their_count_not_their_wording_and_never_block_a_requirement_or_a_task(self):
        both=["Release the interrupted slow-driver runner.","Record the first stop signal."]
        one=["Reject empty input and accept valid input with the same parser."]
        wordings=[("original title with and","[tooling] Fix slow-runner cleanup and back-to-back stops",both),
                  ("paraphrase without and","Correct interruption behavior.",both),
                  ("comma","Release the runner, record the first signal.",both),
                  ("plus","Runner release plus first-signal record.",both),
                  ("bullet","- Release the runner\n- Record the first signal",both),
                  ("separate criteria","Interruption behavior","separate"),
                  ("one behavior, positive and negative cases","Reject empty input and accept valid input.",one)]
        for position,issue in ((0,2),(1,3)):
            for name,title,results in wordings:
                with self.subTest(issue=issue,wording=name):
                    ctx=copy.deepcopy(self.ctx)
                    report=copy.deepcopy(self.report)
                    ctx["requirement"]["title"]=ctx["tasks"][0]["title"]=title
                    if results=="separate":
                        results=both
                        ctx["requirement"]["criteria"]=ctx["requirement"]["criteria"]+["Release the runner."]
                        report["criteria"].append(dict(report["criteria"][0],criterion=2))
                    report["outcomes"][position]["results"]=results
                    verdict=evaluate(ctx,report,Mock())
                    if results is one:
                        self.assertTrue(verdict["ready"])
                    else:
                        # an issue that exists is never split: its outcomes are noted and hold nothing back
                        self.assertEqual(verdict["notes"],[dict(issue=issue,reason=INDEPENDENT,outcomes=both)])
                        self.assertEqual(verdict["gaps"],[])
                        self.assertTrue(verdict["ready"])

    def test_compound_results_missing_task_coverage_and_oversize_each_name_the_affected_issue(self):
        self.report["outcomes"][1]["results"]=["Release the interrupted slow-driver runner.","Honor the first signal."]
        self.report["criteria"][0]["verification"]=[]
        self.ctx["size"]["ready"]=False
        self.ctx["size"]["proposedCount"]=11
        result=evaluate(self.ctx,self.report,Mock())
        self.assertFalse(result["ready"])
        # The missing coverage holds. The size of what already exists is advice to the program manager.
        self.assertEqual([(gap["issue"],gap["reason"]) for gap in result["gaps"]],[(2,"missing verification coverage")])
        self.assertEqual(result["notes"],[dict(issue=3,reason=INDEPENDENT,outcomes=self.report["outcomes"][1]["results"]),
                                          dict(issue=2,reason="Requirement sizing failed (11 Tasks, other iteration [])",owner="program-manager")])
        self.report["criteria"][0]["implementation"]=[dict(task=999,criterion=1)]
        with self.assertRaisesRegex(Refused,"direct Task"):
            evaluate(self.ctx,self.report,Mock())

    def test_missing_expected_result_or_unrecorded_ruling_identifies_the_affected_issue(self):
        self.report["criteria"][0]["expected"]=""
        self.report["questions"][0]["answer"]["quote"]="Use a different value."
        gaps=evaluate(self.ctx,self.report,Mock())["gaps"]
        self.assertEqual([(gap["issue"],gap.get("criterion")) for gap in gaps],[(2,1),(5,None)])
        self.report["criteria"][0]["expected"]="The recorded value is returned."
        self.report["questions"][0]["answer"]["quote"]="Use the recorded value."
        self.assertTrue(evaluate(self.ctx,self.report,Mock())["ready"])

    def test_fit_checks_capacity_native_cycles_and_sequential_work_without_inventing_available_hours(self):
        from kit.runtime.requirement_review import iteration_gaps
        self.ctx["capacity"]=dict(durationDays=1,availableSlots=0,additionalTasks=[3],fits=False)
        self.ctx["workload"]=dict(cycle=[],longestKnownMinutes=1500,longestKnownChain=[3,4])
        gaps=iteration_gaps(self.ctx)
        self.assertIn("#3 -> #4",gaps[0]["reason"])
        self.assertIn("0 available Task slots",gaps[1]["reason"])
        self.ctx["capacity"].update(fits=True,additionalTasks=[])
        self.ctx["workload"].update(cycle=[3,4,3],longestKnownMinutes=None,longestKnownChain=[])
        self.assertIn("#3 -> #4 -> #3",iteration_gaps(self.ctx)[0]["reason"])
        self.ctx["workload"]["cycle"]=[]
        self.assertEqual(iteration_gaps(self.ctx),[])

    def test_stale_context_is_rejected_and_already_delivered_work_needs_current_code_and_verification(self):
        self.report["digest"]="b"*64
        with self.assertRaisesRegex(Refused,"stale"):
            evaluate(self.ctx,self.report,Mock())
        self.report["digest"]=self.ctx["digest"]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-C",root,*args],text=True).strip()
            git("init","-q")
            (root/"result.txt").write_text("Released the original runner.\n")
            (root/"verify.py").write_text("from pathlib import Path\nassert Path('result.txt').read_text() == 'Released the original runner.\\n'\n")
            git("add","result.txt","verify.py")
            git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture")
            head=git("rev-parse","HEAD")
            ref=dict(path="result.txt",blob=git("rev-parse","HEAD:result.txt"),quote="original runner")
            coverage=self.report["criteria"][0]
            coverage.update(implementation=[],verification=[])
            coverage["existing"]["implementation"]=[ref]
            verify=lambda r:verify_source(root,head,r)
            self.assertFalse(evaluate(self.ctx,self.report,verify)["ready"])
            coverage["existing"]["verification"]=[dict(ref,quote="missing assertion")]
            with self.assertRaisesRegex(Refused,"quoted"):
                evaluate(self.ctx,self.report,verify)
            coverage["existing"]["verification"]=[dict(ref,blob="0"*40)]
            with self.assertRaisesRegex(Refused,"changed"):
                evaluate(self.ctx,self.report,verify)
            coverage["existing"]["verification"]=[dict(path="verify.py",blob=git("rev-parse","HEAD:verify.py"),
                                                        quote="assert Path('result.txt').read_text() ==")]
            subprocess.run(["python3","-IB","verify.py"],cwd=root,check=True)
            self.assertTrue(evaluate(self.ctx,self.report,verify)["ready"])
