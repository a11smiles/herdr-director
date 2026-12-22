"""The Complete write records what the process measured on the head it wrote Complete for, gate by gate."""
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.plans import save_bytes
from kit.runtime.task_completion import DeliveryCheckFailed, complete_task

HEAD = "a" * 40


def harness(tmp):
    storage = Path(tmp)/"qa"
    qa = dict(issue=7,head=HEAD,report="Passed 2 tests",plan="p",criteria=[dict(criterion="Met",evidence="2 tests passed")])
    digest = save_bytes(storage,json.dumps(qa).encode())
    state = dict(tasks={"7":dict(publication=dict(pr=77,head=HEAD),qaReceipt="approval",approvedPlan="p",
                                 securityReview=dict(head=HEAD,base="b"*40,verdict="pass"))},
                 actions={"approval":dict(stage="qa",disposition="approved",assessment=digest)})
    binding = dict(branch="main",project=dict(tracker=dict(completion=dict(status="Complete",finished=["Complete","Ready"]),
                                                           openStatuses=["In Progress"])))
    pull = dict(base="main",baseOid="b"*40,state="OPEN",body=qa["report"],head=HEAD,unresolved=[],pendingChecks=[],
                reviewedHead=True,mergeable="MERGEABLE",checkRollup="SUCCESS",threadCount=3,draft=False,
                checks=[dict(name="build",conclusion="SUCCESS"),dict(name="lint",conclusion="SUCCESS")])
    source = dict(criteria=[dict(number=1,text="Met")],criterionProblems=[],qaRecords={"1":dict(evidence=HEAD+" 2 tests passed")})
    packet = dict(pull=pull,task=source,metadata=dict(current=True,valid=True),qaGate=dict(required=True,passed=True),
                  exemptions=dict(required=False),trunk=dict(required=False),provenance=dict(exit=0))
    return storage,state,binding,pull,source,packet


def run(tmp,write,**more):
    storage,state,binding,pull,source,packet = harness(tmp)
    status = Mock(return_value="In Progress")
    def written(*_):
        status.return_value = "Complete"
    write = write or Mock(side_effect=written)
    risk = dict(intermediate=dict(verdict="not required"))
    return complete_task(binding,state,7,storage,storage,Mock(),inspect=Mock(return_value=pull),evidence=Mock(return_value=source),
                         measure=Mock(return_value=packet),ledger=Mock(),metadata=Mock(return_value=dict(current=True,evidence=dict(risk=risk))),
                         checkout=nullcontext,current_status=status,write=write,**more)


class CompleteTaskMeasuredTests(unittest.TestCase):
    def test_the_complete_result_lists_every_gate_the_process_measured_with_its_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run(tmp,None)
        self.assertEqual(result["next"],"complete")
        measured = result["measured"]
        self.assertEqual(measured["head"],HEAD)
        gates = {gate["name"]:gate for gate in measured["gates"]}
        for name in ("hosted-checks","mergeable","review-threads","security-review","metadata-validation","delivery-check"):
            self.assertEqual(gates[name]["result"],"passed",name)
            self.assertIsInstance(gates[name]["at"],int)
            self.assertTrue(gates[name]["evidence"],name)
        self.assertIn("build: SUCCESS",gates["hosted-checks"]["evidence"])
        self.assertIn("lint: SUCCESS",gates["hosted-checks"]["evidence"])
        self.assertIn("MERGEABLE",gates["mergeable"]["evidence"])
        self.assertIn("3 review threads, 0 unresolved",gates["review-threads"]["evidence"])
        self.assertIn("pass",gates["security-review"]["evidence"])
