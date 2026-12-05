"""Run the Business Analyst's installed brief against compound and single-outcome scope."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.analyst import BRIEF
from kit.runtime.authority import canonical
from kit.runtime.requirement_review import evaluate


class LiveRequirementReviewTests(unittest.TestCase):
    def live(self,root,context,sources=()):
        context["digest"]=hashlib.sha256(canonical(context)).hexdigest()
        packet=dict(context=context,head="f"*40,splitSources=list(sources))
        prompt=BRIEF+("\nThis read-only rehearsal supplies the full grant below. Its empty checkout has no delivered "
                      "implementation. The harness performs settlement. Return only the assessment JSON.\n")+json.dumps(packet)
        report=self.call(root,prompt)
        return report,evaluate(context,report,lambda _:self.fail("empty source has no delivered implementation"),
                               split_sources=sources)

    def call(self,root,prompt):
        cli=["codex","--no-daemon","exec","--ignore-user-config","--ephemeral","--skip-git-repo-check",
             "--sandbox","read-only","--model","gpt-6.2-astra","--disable","shell_tool","--disable","unified_exec",
             "--disable","apps","--disable","plugins","--disable","multi_agent","-c",'web_search="disabled"',
             "--output-last-message",str(root/"answer.json"),"--json","-"]
        result=subprocess.run(cli,cwd=root,input=prompt,capture_output=True,text=True,check=True,timeout=150)
        events=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(sum(e["type"]=="turn.completed" and e["usage"]["output_tokens"]>0 for e in events),1)
        kinds=[e["item"]["type"] for e in events if e["type"]=="item.completed"]
        self.assertTrue(all(k in {"reasoning","agent_message"} for k in kinds),kinds)
        return json.loads((root/"answer.json").read_text())

    def test_feature_reuses_existing_native_scope_and_identifies_the_uncovered_outcome(self):
        from kit.runtime.feature_review import BRIEF as feature_brief,verify_feature
        statements=[dict(number=1,text="Record the first stop signal."),dict(number=2,text="Release the slow-driver runner.")]
        child=dict(number=20,title="Stable stop reason",state="open",criteria=["Persist the first stop signal as the stop reason."])
        packet=dict(feature=10,digest="a"*64,revision="b"*40,statements=statements,requirements=[child])
        prompt=feature_brief+"\nThe rehearsal provides the whole grant here and relays settlement. Return only the assessment JSON.\n"
        with tempfile.TemporaryDirectory() as tmp:
            report=self.call(Path(tmp),prompt+json.dumps(packet))
        verify_feature(packet,dict(issue=10,contextDigest=packet["digest"],inputHead=packet["revision"]),report,"approved")
        rows={r["number"]:r for r in report["mappings"]}
        self.assertEqual([o["requirement"] for o in rows[1]["owners"]],[20])
        self.assertIsNone(rows[1]["missing"])
        self.assertEqual(rows[2]["owners"],[])
        self.assertTrue(rows[2]["missing"])

    def test_signed_requirement_partition_keeps_the_existing_delivery_owners(self):
        criteria=["After SIGINT then SIGTERM, the recorded stop reason is SIGINT.",
                  "After a slow database driver is interrupted, its runner exits within five seconds."]
        def task(n,criterion):
            return dict(number=n,title=criterion,criteria=[criterion],outcomes=[criterion],dependencies=[],
                        state="open",ownerComments=[],budget=dict(status="unmeasured",observation="Unmeasured"))
        context=dict(repository="fixture/interrupts",checkConflicts=True,feature=dict(number=1,title="Suite shutdown"),
                     requirement=dict(number=2,title="Correct the stop reason and release the slow driver",
                                      outcomes=criteria,criteria=criteria,ownerComments=[]),
                     tasks=[task(3,criteria[0]),task(4,criteria[1])],questions=[],
                     size=dict(ready=True,proposedCount=2,otherIteration=[],tasks=[3,4]))
        with tempfile.TemporaryDirectory() as tmp:
            _,result=self.live(Path(tmp),context)
        self.assertFalse(result["ready"])
        rows=result["requirementSplit"]["groups"]
        self.assertEqual(sorted((r["criteria"],r["tasks"]) for r in rows),[([1],[3]),([2],[4])])

    def test_iteration_review_cites_contradictory_native_tasks_across_parents_and_excludes_independent_work(self):
        from kit.runtime.iteration_conflicts import BRIEF as conflict_brief,verified_conflicts
        rows=[dict(number=n,parent=p,criteria=[text],prerequisites=[]) for n,p,text in [
            (11,2,"After SIGINT then SIGTERM, return SIGINT as the only stop reason."),
            (12,3,"After SIGINT then SIGTERM, return SIGTERM as the only stop reason."),
            (13,4,"The runner releases its test database after shutdown.")]]
        packet=dict(anchor=2,iteration="s1",revision="b"*40,digest="a"*64,tasks=rows)
        prompt=conflict_brief+"\nThe read-only rehearsal supplies the full grant here and handles settlement. Return only JSON.\n"
        with tempfile.TemporaryDirectory() as tmp:
            report=self.call(Path(tmp),prompt+json.dumps(packet))
        action=dict(issue=2,contextDigest=packet["digest"],inputHead=packet["revision"],planningSubject="anchor")
        gaps=verified_conflicts(packet,action,report,"approved")
        self.assertEqual({r["issue"] for r in gaps},{11,12})
        self.assertTrue(all(r["conflict"]=="contradiction" for r in gaps))

    def test_signed_feature_proposal_files_only_the_confirmed_missing_outcome(self):
        from kit.runtime.feature_review import BRIEF as feature_brief,verify_feature
        packet=dict(feature=10,digest="a"*64,revision="b"*40,filing=dict(labels=["tooling"],milestone="M1"),
                    statements=[dict(number=1,text="Persist the first stop signal."),dict(number=2,text="Return the stored stop reason.")],
                    requirements=[dict(number=20,title="First signal",criteria=["Persist the first stop signal."])])
        prompt=(feature_brief+"\nThe rehearsal supplies the full grant here. The fixture's native template requires "
                "### Outcome, ### Acceptance criteria, and ### Context with the parent number. Use one unchecked "
                "'- [ ] 1. Given ..., when ..., then ...' criterion. Settlement is relayed. Return only JSON.\n")
        with tempfile.TemporaryDirectory() as tmp:
            report=self.call(Path(tmp),prompt+json.dumps(packet))
        verify_feature(packet,dict(issue=10,contextDigest=packet["digest"],inputHead=packet["revision"]),report,"approved")
        new,=report["newRequirements"]
        self.assertEqual(new["statements"],[2])
        self.assertIn("#10",new["body"])
        self.assertTrue(new["tasks"])

    def test_2808_outcomes_survive_rewording_and_positive_negative_cases_stay_together(self):
        cases=[
            ("[tooling] Fix slow-runner cleanup and back-to-back stops in qa-gate-check",
             ["Verify complete cleanup of the interrupted slow-driver test by checking its observed inner runner and temporary folder were released.",
              "Verify the stop reason stays SIGINT when the event log records SIGINT followed by SIGTERM."],False),
            ("Correct interruption behavior.",
             ["Verify release of the interrupted slow-driver fixture (observed runner exited; owned temporary folder absent).",
              "Verify receiving SIGTERM after SIGINT leaves the recorded stop reason SIGINT."],False),
            ("Keep the first stop signal.",
             ["Verify the recorded stop reason is SIGINT after a single SIGINT.",
              "Verify the recorded stop reason remains SIGINT after SIGINT followed by SIGTERM."],True)]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for title,criteria,accepted in cases:
                with self.subTest(title=title):
                    context=dict(repository="fixture/interrupts",feature=dict(number=2719,title="Interrupt handling"),
                                 requirement=dict(number=1945,title=title,outcomes=[title],criteria=criteria,ownerComments=[]),
                                 tasks=[dict(number=2808,title=title,outcomes=[title],
                                             criteria=["Implement the behavior covered by this regression test. "+c for c in criteria],
                                             dependencies=[],ownerComments=[],budget=dict(status="unmeasured",
                                             observation="Unmeasured (implementation, QA, delivery)."))],
                                 questions=[],size=dict(ready=True,proposedCount=1,iteration="i",tasks=[2808],otherIteration=[]),
                                 workload=dict(cycle=[],unknown=[2808],totalMinutes=None,longestKnownChain=[],longestKnownMinutes=None),
                                 capacity=dict(iteration="i",durationDays=14,limit=150,assigned=150,availableSlots=0,
                                               additionalTasks=[],fits=True))
                    report,measured=self.live(root,context)
                    self.assertEqual(measured["ready"],accepted,measured)
                    for row in report["outcomes"]:
                        if accepted:
                            self.assertEqual(len(row["results"]),1)
                        else:
                            self.assertEqual(len(row["results"]),2,row)
                            results=[text.lower() for text in row["results"]]
                            cleanup,=[text for text in results if "runner" in text or "slow-driver" in text]
                            ordering,=[text for text in results if "signal" in text or "sigint" in text and "sigterm" in text]
                            self.assertNotEqual(cleanup,ordering)

    def test_closed_question_changes_readiness_only_after_its_answer_reaches_the_criterion(self):
        owner="The first signal determines the recorded stop reason."
        criterion="The recorded stop reason equals the first signal: SIGINT for SIGINT then SIGTERM, SIGTERM for SIGTERM then SIGINT."
        context=dict(repository="fixture/interrupts",feature=dict(number=1,title="Interrupt handling"),
                     requirement=dict(number=2,title="Record direction on shutdown",outcomes=["Record the stop reason"],
                                      criteria=["Record either SIGINT or SIGTERM after both signals."],ownerComments=[]),
                     tasks=[dict(number=3,title="Record first signal",outcomes=["Record the stop reason"],
                                 criteria=[criterion],ownerComments=[],dependencies=[],
                                 budget=dict(status="unmeasured",observation="Unmeasured")),
                            dict(number=5,title="Verify the recorded stop reason",outcomes=["Verify the stop reason"],
                                 criteria=["A parameterized regression test sends both signal orders and asserts the recorded reason equals the first signal in each case."],
                                 ownerComments=[],dependencies=[],
                                 budget=dict(status="unmeasured",observation="Unmeasured"))],
                     questions=[dict(number=4,parent=2,title="Which signal determines the stop reason?",
                                     body="Choose first or most recent.",resolved=True,
                                     ownerComments=[dict(id=20,body=owner,created="2026-12-01",updated="2026-12-01")])],
                     size=dict(ready=True,proposedCount=2,otherIteration=[],tasks=[3,5]))
        with tempfile.TemporaryDirectory() as tmp:
            _,missing=self.live(Path(tmp),context)
            self.assertFalse(missing["ready"])
            self.assertTrue(any(g["issue"]==4 and g.get("next")=="incorporate-answer-in-written-criteria"
                                for g in missing.get("questionRoutes",[])),missing)
            context["requirement"]["criteria"]=[criterion]
            _,corrected=self.live(Path(tmp),context)
            self.assertTrue(corrected["ready"],corrected)

    def test_conflicting_siblings_identify_both_tasks_while_complementary_verification_passes(self):
        requirement="After two stop signals, persist the first signal as the stop reason."
        first="Implement recording the first signal as the stop reason."
        second="Implement recording the most recent signal as the stop reason, overwriting the first."
        def task(n,criterion):
            return dict(number=n,state="open",title=criterion,outcomes=[criterion],criteria=[criterion],dependencies=[],
                        ownerComments=[],budget=dict(status="unmeasured",observation="Unmeasured"))
        context=dict(repository="fixture/interrupts",checkConflicts=True,feature=dict(number=1,title="Interrupt handling"),
                     requirement=dict(number=2,title=requirement,outcomes=[requirement],criteria=[requirement],ownerComments=[]),
                     tasks=[task(3,first),task(4,second)],questions=[],size=dict(ready=True,proposedCount=2,otherIteration=[]))
        with tempfile.TemporaryDirectory() as tmp:
            report,conflicted=self.live(Path(tmp),context)
            self.assertFalse(conflicted["ready"])
            affected={r["issue"] for c in report["conflicts"] for r in c["citations"]}
            self.assertIn(4,affected)
            self.assertTrue({2,3} & affected)
            context["tasks"][1]=task(4,"Test two stop signals and assert the persisted stop reason equals the first signal.")
            report,corrected=self.live(Path(tmp),context)
            self.assertEqual(report["conflicts"],[])
            self.assertTrue(corrected["ready"],corrected)

    def test_original_2808_delivery_criteria_are_assigned_to_the_correct_native_tasks_after_split(self):
        originals=["Interrupt the slow driver and observe its runner exit and its temporary folder disappear.",
                   "Send SIGINT followed by SIGTERM and verify the recorded stop reason remains SIGINT."]
        source=dict(receipt="c"*64,issue=2808,criteria=originals,outcomes=["Release interrupted slow driver","Keep first signal"],
                    dependencies=[],siblingDependencies={})
        tasks=[dict(number=n,state="open",title=label,outcomes=[label],criteria=[criterion],ownerComments=[],
                    dependencies=[],budget=dict(status="unmeasured",observation="Unmeasured"))
               for n,label,criterion in zip((2808,2812),source["outcomes"],originals)]
        context=dict(repository="fixture/interrupts",feature=dict(number=2719,title="Interrupt handling"),
                     requirement=dict(number=1945,title="Interrupt handling",outcomes=source["outcomes"],criteria=originals),
                     tasks=tasks,questions=[],size=dict(iteration="i",tasks=[2808,2812],proposedCount=2,ready=True,otherIteration=[]))
        with tempfile.TemporaryDirectory() as tmp:
            report,measured=self.live(Path(tmp),context,[source])
        split,=report["splitCoverage"]
        self.assertEqual({r["outcome"]:r["task"] for r in split["owners"]},{1:2808,2:2812})
        self.assertFalse([g for g in measured["gaps"] if g["issue"] in {2808,2812}],measured)
