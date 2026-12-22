"""The completion check of one published Task, run on the real shapes its callers pass (task_publication._completion_changes)."""
from contextlib import nullcontext
import json
from pathlib import Path
from unittest.mock import Mock

from kit.runtime.plans import save_bytes
from kit.runtime.task_completion import complete_task

HEAD = "a" * 40
STALE = """## QA matrix

| Row | Command | Head | Exit | Summary | Result |
| --- | --- | --- | --- | --- | --- |
| infra-policy | `pnpm check:infra` | %s | 0 | static check | PASS |
| typecheck | `pnpm typecheck` | %s | none | no local result reported | BLOCKED: hosted CI pending publication |
| lint | `pnpm lint` | %s | none | no local result reported | BLOCKED: hosted CI pending publication |

## Independent QA report

| Gate | Result | Evidence |
| --- | --- | --- |
| G1 | BLOCKED | PR head comparison pending publication. |
| G2 | PASS | Candidate checks freshly executed. |
""" % (HEAD, HEAD, HEAD)
CLEAN = STALE.replace("BLOCKED: hosted CI pending publication","PASS").replace("| BLOCKED | PR head comparison pending publication.","| PASS | Verified.")


def completion(body,tmp,*,status="In Progress",task=None,unresolved=(),pull_extra=None,qa_gate_passed=True,**extra):
    """complete_task on `body` for Task 7; returns its answer and the Complete writer."""
    storage = Path(tmp)/"qa"
    qa = dict(issue=7,head=HEAD,report=body,plan="p",criteria=[dict(criterion="Met",evidence="2 tests passed")])
    digest = save_bytes(storage,json.dumps(qa).encode())
    record = dict(publication=dict(pr=77,head=HEAD),qaReceipt="approval",approvedPlan="p",**(task or {}))
    state = dict(tasks={"7":record},actions={"approval":dict(stage="qa",disposition="approved",assessment=digest)})
    binding = dict(branch="main",slug="o/r",project=dict(tracker=dict(completion=dict(status="Complete",finished=["Complete","Ready"]),
                                                                      openStatuses=["In Progress","Not Ready"])))
    pull = dict(base="main",baseOid="b"*40,state="OPEN",body=body,head=HEAD,unresolved=list(unresolved),pendingChecks=[],
                reviewedHead=True,mergeable="MERGEABLE",checkRollup="SUCCESS",**(pull_extra or {}))
    source = dict(criteria=[dict(number=1,text="Met")],criterionProblems=[],qaRecords={})
    packet = dict(pull=pull,task=source,metadata=dict(current=True,valid=True),qaGate=dict(required=True,passed=qa_gate_passed),
                  exemptions=dict(required=False),trunk=dict(required=False),provenance=dict(exit=0))
    current = Mock(return_value=status)
    write = Mock(side_effect=lambda *_:setattr(current,"return_value","Complete"))
    result = complete_task(binding,state,7,storage,storage,Mock(),inspect=Mock(return_value=pull),
                           evidence=Mock(return_value=source),measure=Mock(return_value=packet),ledger=Mock(),
                           metadata=Mock(return_value=dict(current=True,evidence=dict(risk=dict(intermediate=dict(verdict="not required"))))),
                           checkout=nullcontext,current_status=current,write=write,**extra)
    return result,write,storage


def record_turn(stage,tmp,body=STALE,**extra):
    """The brief and the correction grant of the QA or the architect turn that carries a stale-record finding, built by the
    real destination from the finding the real completion check wrote (the shape broker_cli reads back from storage)."""
    from kit.runtime.authority import canonical
    from kit.runtime.plans import read_plan
    from test_broker_cli_destination import Fixture
    result,_,storage = completion(body,tmp,**extra)
    finding = read_plan(storage,result["digest"])
    fixture = Fixture(stage,tmp,inputHead=HEAD)
    fixture.action["gateEvidence"] = result["digest"]
    fixture.state["actions"]["qa1"] = dict(assessment="d")
    fixture.send(read_plan=Mock(return_value=canonical(json.loads(finding))))
    return fixture.brief
