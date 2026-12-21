from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.plans import save_bytes
from kit.runtime.task_completion import complete_task
from kit.runtime.task_publication import KEPT,TaskPublication,_Turn,amend_description
from kit.runtime.dispatch import Refused
from kit.runtime.workflow import authorize_stage
from test_effects import MemoryStore


class TaskCompletionTests(unittest.TestCase):
    def test_invalid_metadata_reopens_only_completion_and_honors_imported_remaining_turns(self):
        head="a"*40
        result=dict(next="correct-task-metadata",pr=42,head=head,digest="b"*64,finding="c"*64)
        with tempfile.TemporaryDirectory() as tmp:
            metadata=dict(assessments=dict(risk=dict(assessor="unknown")))
            details=dict(body="<!-- pr-metadata:\n"+json.dumps(metadata)+"\n-->",
                         validator="- assessments.risk.level R0 is below the floor R1")
            result["digest"]=save_bytes((Path(tmp)/"head").with_suffix(".pr-evidence"),json.dumps(details).encode())
            for remaining,repeated in ((2,False),(1,False),(2,True)):
                with self.subTest(remaining=remaining,repeated=repeated):
                    store=MemoryStore()
                    store.state.update(owner=dict(machine="m"),tasks={"7":dict(stage="verify-task-completion",
                        active=None,publication=dict(pr=42,head=head),prReceipt="old",artifact="dev",
                        historyBaseline=dict(remaining=dict(completion=remaining)))},
                        stages={"7/completion":["old"]},actions=dict(dev=dict(head=head),
                            old=dict(status="settled",disposition="approved",metadataFinding=result["finding"] if repeated else None)))
                    job=TaskPublication(dict(machine="m",witness=tmp+"/head",worktree=tmp,
                                        targets=dict(completion=dict(role="application-architect",harness="claude"))),store,lambda:True)
                    try:
                        state=store.read()[1]
                        task=state["tasks"]["7"]
                        turn=_Turn(binding=dict(slug="r"),state=state,key="7",task=task,issue=7,witness=Path(tmp)/"head",
                                   starting=False,funcs={},measured_tip=None,fence=job._fence(state,"7",task))
                        job._record(turn,job._metadata_changes(turn,result))
                    finally:
                        job.close()
                    task=store.state["tasks"]["7"]
                    if remaining==1 or repeated:
                        self.assertEqual(task["stage"],"adjudicate-delivery-gate")
                        self.assertEqual(task["gateDecision"]["gate"],"metadata")
                    else:
                        action=authorize_stage(store.state,7,"completion",1)
                        self.assertEqual((action["ordinal"],action["metadataEvidence"]),(5,result["digest"]))
                    self.assertEqual(set(store.state["stages"]),{"7/completion"})

    def test_overlapping_human_edit_is_preserved_on_corrected_handoff(self):
        corrected = amend_description("Owner's updated result\n","Original result\n","Corrected result\n")
        self.assertEqual(corrected.splitlines(),["Corrected result","",KEPT,"Owner's updated result"])
        self.assertEqual(amend_description(corrected,"Original result\n","Corrected result\n"),corrected)

    def test_metadata_repair_preserves_an_independent_owner_note_on_the_pr(self):
        original = "QA evidence pending\n\n## Details\n\nCloses #413\n"
        current = original + "\nOwner verified the deployment.\n"
        proposed = original.replace("QA evidence pending", "QA passed on the PR head")
        corrected = amend_description(current, original, proposed)
        self.assertEqual(corrected, proposed + "\nOwner verified the deployment.\n")
        self.assertEqual(amend_description(corrected, current, corrected), corrected)

    def test_one_unavailable_pr_does_not_stop_other_tasks_or_duplicate_error_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = dict(project="o/r",epoch=1,owner=dict(machine="m"),
                         tasks={str(i):dict(stage="verify-task-completion") for i in (7,8)})
            store = Mock()
            store.read.side_effect=lambda: ("tip",deepcopy(state))
            store.append.side_effect=lambda tip,live: state.update(live)
            job = TaskPublication(dict(machine="m",witness=tmp+"/head",worktree=tmp),store,lambda:True)
            def check(binding,snapshot,issue,*args):
                if issue==7:
                    raise Refused("PR lookup unavailable")
                return dict(next="complete",status="Complete")
            try:
                with patch("kit.runtime.task_publication.project_binding",return_value=dict(slug="o/r")):
                    job.advance(complete=check)
                    job.advance(complete=check)
            finally:
                job.close()
            self.assertEqual(state["tasks"]["7"]["publicationError"]["error"],"Refused")
            self.assertEqual(state["tasks"]["8"]["stage"],"complete")
            self.assertEqual(store.append.call_count,2)

    def test_a_head_its_reviewer_never_answered_is_completed_once_the_process_recorded_that(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)/"qa"
            head = "a"*40
            qa = dict(issue=7,head=head,report="Passed 2 tests",plan="p",criteria=[dict(criterion="Met",evidence="2 tests passed")])
            digest = save_bytes(storage,json.dumps(qa).encode())
            state = dict(tasks={"7":dict(publication=dict(pr=77,head=head),qaReceipt="approval",approvedPlan="p",
                                         securityReview=dict(head=head,base="b"*40,verdict="pass"))},
                         actions={"approval":dict(stage="qa",disposition="approved",assessment=digest)})
            binding = dict(branch="main",project=dict(tracker=dict(completion=dict(status="Complete",finished=["Complete","Ready"]),
                                                                   openStatuses=["In Progress"])))
            pull = dict(base="main",baseOid="b"*40,state="OPEN",body=qa["report"],head=head,unresolved=[],pendingChecks=[],
                        reviewedHead=False,mergeable="MERGEABLE")
            source = dict(criteria=[dict(number=1,text="Met")],criterionProblems=[],qaRecords={"1":dict(evidence=head+" 2 tests passed")})
            packet = dict(pull=pull,task=source,metadata=dict(current=True,valid=True),qaGate=dict(required=True,passed=True),
                          exemptions=dict(required=False),trunk=dict(required=False),provenance=dict(exit=0))
            write = Mock()
            def advance():
                return complete_task(binding,state,7,storage,storage,Mock(),inspect=Mock(return_value=pull),
                        evidence=Mock(return_value=source),measure=Mock(return_value=packet),ledger=Mock(),
                        metadata=Mock(return_value=dict(current=True,evidence=dict(risk=dict(intermediate=dict(verdict="passed"),principalCovered=True)))),
                        checkout=nullcontext,current_status=lambda *_: "Complete" if write.called else "In Progress",write=write)
            result = advance()
            self.assertEqual((result["next"],result["failed"]),("resolve-task-gates",["reviewed"]))
            write.assert_not_called()
            state["tasks"]["7"]["reviewAsked"]=dict(head="c"*40,waived=1)       # another head's record does not count
            self.assertEqual(advance()["failed"],["reviewed"])
            state["tasks"]["7"]["reviewAsked"]=dict(head=head,waived=1)
            self.assertEqual(advance()["next"],"complete")
            write.assert_called_once()

    def test_complete_requires_final_head_gates_and_tracker_readback(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)/"qa"
            head = "a"*40
            qa = dict(issue=7,head=head,report="Passed 2 tests",plan="p",criteria=[dict(criterion="Met",evidence="2 tests passed")])
            digest = save_bytes(storage,json.dumps(qa).encode())
            state = dict(tasks={"7":dict(publication=dict(pr=77,head=head),qaReceipt="approval",approvedPlan="p")},
                         actions={"approval":dict(stage="qa",disposition="approved",assessment=digest)})
            binding = dict(branch="main",project=dict(tracker=dict(completion=dict(status="Complete",finished=["Complete","Ready"]),
                                                                   openStatuses=["In Progress"])))
            pull = dict(base="main",baseOid="b"*40,state="OPEN",body=qa["report"],head=head,unresolved=[],pendingChecks=[],
                        reviewedHead=True,mergeable="MERGEABLE")
            source = dict(criteria=[dict(number=1,text="Met")],criterionProblems=[],qaRecords={})
            parent_source=dict(source,parent=6)
            with patch("kit.runtime.task_publication.update_description") as edit:
                changed=dict(pull,body=pull["body"]+"\n\nRefs #6\n")
                result=complete_task(binding,state,7,storage,storage,Mock(),
                    inspect=Mock(side_effect=[pull,pull,changed]), evidence=Mock(return_value=parent_source),
                    checkout=nullcontext,current_status=Mock(return_value="In Progress"),
                    ledger=Mock(side_effect=AssertionError("validate the corrected description on the next observation")))
                edit.assert_called_once_with(binding,77,changed["body"])
                self.assertEqual(result["next"],"await-task-checks")
            packet = dict(pull=pull,task=source,metadata=dict(current=True,valid=True),qaGate=dict(required=True,passed=True),
                          exemptions=dict(required=False),trunk=dict(required=False),provenance=dict(exit=0))
            ledger,write = Mock(),Mock()
            status = Mock(return_value="In Progress")
            security = dict(verdict="not run")
            risk = dict(intermediate=security)
            def advance():
                return complete_task(binding,state,7,storage,storage,Mock(),inspect=Mock(return_value=pull),
                        evidence=Mock(return_value=source),measure=Mock(return_value=packet),ledger=ledger,
                        metadata=Mock(return_value=dict(current=True,evidence=dict(risk=risk))),
                        checkout=nullcontext,current_status=status,write=write)
            def tick(*_):
                source["qaRecords"]={"1":dict(evidence=head+" 2 tests passed")}
            ledger.side_effect=tick
            state["actions"]["approval"]["verificationKind"]="architect-self-check"
            for rollup in (None,"PENDING"):
                pull["checkRollup"]=rollup
                self.assertEqual(advance()["next"],"await-task-checks")
                write.assert_not_called()
            pull["checkRollup"]="FAILURE"
            self.assertEqual(advance()["next"],"review-task-security")
            write.assert_not_called()
            # The hosted metadata check cannot turn green until the architect can fix its report.
            invalid=dict(current=False,valid=False,malformed=True,evidence={"head":head},validationReport="invalid metadata block")
            result=complete_task(binding,state,7,storage,storage,Mock(),inspect=Mock(return_value=pull),
                    evidence=Mock(return_value=source),ledger=ledger,metadata=Mock(return_value=invalid),
                    comment=Mock(return_value="hosted failure"),checkout=nullcontext,current_status=status,write=write)
            self.assertEqual(result["next"],"correct-task-metadata")
            write.assert_not_called()
            pull["checkRollup"]="SUCCESS"
            self.assertEqual(advance()["next"],"review-task-security")
            security["verdict"]="passed"
            self.assertEqual(advance()["next"],"review-task-security")
            state["tasks"]["7"]["securityReview"]=dict(head=head,base="c"*40,verdict="fail",review=4)
            self.assertEqual(advance()["next"],"review-task-security")
            # a pass stands for its head whatever the default branch is now when the train's principal review covers the
            # PR; one it does not cover counts only on the base it was made on. Not stated, it is not covered.
            for covered,base,expected in ((True,"c"*40,"checks"),(True,pull["baseOid"],"checks"),(False,pull["baseOid"],"checks"),
                                          (False,"c"*40,"review-task-security"),(None,"c"*40,"review-task-security")):
                risk.pop("principalCovered",None)
                if covered is not None:
                    risk["principalCovered"]=covered
                state["tasks"]["7"]["securityReview"]=dict(head=head,base=base,verdict="pass")
                pull["checkRollup"]="FAILURE"
                result=advance()
                self.assertEqual(result.get("failed",[result["next"]])[0] if expected=="checks" else result["next"],expected)
            risk["principalCovered"]=True
            state["tasks"]["7"]["securityReview"]=dict(head="d"*40,base=pull["baseOid"],verdict="pass")
            self.assertEqual(advance()["next"],"review-task-security")       # another head: reviewed again
            state["tasks"]["7"]["securityReview"]=dict(head=head,base=pull["baseOid"],verdict="pass")
            write.assert_not_called()
            pull.update(verifiedBillingChecks=["verified"],unresolved=["thread"])
            self.assertEqual(advance()["failed"],["threads"])
            pull.pop("verifiedBillingChecks")
            pull["unresolved"]=[]
            pull["checkRollup"]="SUCCESS"
            packet["provenance"]=dict(exit=2,claims=[dict(verdict="FAILED",text=qa["report"],start=0,
                                                          end=len(qa["report"]),reason="not a commit")])
            finding=advance()
            self.assertEqual((finding["next"],finding["reportOwner"]),("correct-provenance-report","qa"))
            packet["provenance"]=dict(exit=0)
            pull["unresolved"]=["thread"]
            self.assertEqual(advance()["failed"],["threads"])
            write.assert_not_called()
            pull["unresolved"]=[]
            # The native attribution check can pass while risk.domains is stale.
            measured=dict(current=True,valid=False,evidence=dict(risk=dict(intermediate=security)),
                          validationReport="- assessments.risk.domains lacks the computed domain api-contract")
            fixed=dict(measured,valid=True,validationReport="")
            refresh=Mock()
            result=complete_task(binding,state,7,storage,storage,Mock(),inspect=Mock(return_value=pull),
                    evidence=Mock(return_value=source),measure=Mock(return_value=packet),ledger=ledger,
                    metadata=Mock(side_effect=[measured,fixed]),refresh=refresh,checkout=nullcontext,
                    current_status=Mock(side_effect=["In Progress","In Progress","Complete"]),write=Mock())
            self.assertEqual(result["next"],"complete")
            refresh.assert_called_once_with(binding,77,head,derived_domains=True)
            stale=dict(measured,evidence=dict(risk=dict(intermediate=security,securityReview="completed")),
                       validationReport="- the High lane needs a completed security review; securityReview is not-performed")
            result=complete_task(binding,state,7,storage,storage,Mock(),inspect=Mock(return_value=pull),
                    evidence=Mock(return_value=source),measure=Mock(return_value=packet),ledger=ledger,
                    metadata=Mock(side_effect=[stale,fixed]),refresh=refresh,checkout=nullcontext,
                    current_status=Mock(side_effect=["In Progress","In Progress","Complete"]),write=Mock(),comment=Mock())
            self.assertEqual(result["next"],"complete")
            refresh.assert_called_with(binding,77,head,derived_security=True)
            write.side_effect=lambda *_:setattr(status,"return_value","Complete")
            pull["updatedAt"]="later observation"
            for changed in (dict(body="changed"),dict(head="b"*40)):
                with self.subTest(changed=changed):
                    packet["pull"] = dict(pull,**changed)
                    with self.assertRaisesRegex(Refused,"before its Complete write"):
                        advance()
                    write.assert_not_called()
            packet["pull"] = dict(pull,updatedAt="earlier observation")
            self.assertEqual(advance()["status"],"Complete")
            packet["pull"]=pull
            status.return_value="Ready"
            self.assertEqual(advance()["status"],"Ready")
            pull["unresolved"]=["late-thread"]
            self.assertEqual(advance()["failed"],["threads"])
            write.assert_called_once()
            ledger.assert_called_once()
