"""The completion check of one published Task, run on the real shapes its callers pass (task_publication._completion_changes)."""
from contextlib import nullcontext
import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock

from kit.runtime import settings
from kit.runtime.plans import save_bytes
from kit.runtime.task_completion import complete_task

HEAD = "a" * 40
CHECKER = Path(settings.__file__).resolve().parents[1]/"scripts/qa-gate-check.py"


def gate_check(body):
    """What the process's own QA gate check measures of a description: it runs with --no-delivery-check (pull_review.review_qa_gate),
    so the answer is whether the tables hold (Head, Result words, no row that holds Complete) and nothing about the delivery check."""
    spec = importlib.util.spec_from_file_location("qa_gate_check",CHECKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return dict(required=True,passed=not module.check_tables(body.splitlines(),HEAD,[]))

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


def completion(body,tmp,*,status="In Progress",task=None,unresolved=(),pull_extra=None,**extra):
    """complete_task on `body` for Task 7; returns its answer and the Complete writer. The QA gate check's answer is the real
    script's on `body`, never one a caller sets."""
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
    packet = dict(pull=pull,task=source,metadata=dict(current=True,valid=True),qaGate=gate_check(body),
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


def finding_of(body,tmp,**extra):
    """The stale-record finding the real completion check wrote for `body`, and the folder it was saved in."""
    from kit.runtime.plans import read_plan
    result,_,storage = completion(body,tmp,**extra)
    return result,json.loads(read_plan(storage,result["digest"])),storage


def honest_refresh(report,measured):
    """The record an analyst writes who follows the packet: each unsettled row takes the result of the gate the packet says
    answers it (PASS or FAIL), REVIEWER when the packet names it the reviewer's, and is left as it was when the packet has
    no measurement for it. Returns the new record and the rows it left."""
    from kit.runtime.qa_record import cells_of,plain,result_word,SETTLED
    gates = {row:gate for gate in measured["gates"] for row in gate["rows"]}
    out,column,left = [],None,[]
    for line in report.splitlines():
        cells = cells_of(line)
        if cells and not set(line)<=set("|-: "):
            names = [plain(cell).casefold() for cell in cells]
            if "result" in names or "status" in names:
                column = names.index("result" if "result" in names else "status")
            elif column is not None and len(cells)>column and result_word(cells[column]) not in SETTLED:
                row = cells[0].strip("`* ")
                new = "REVIEWER" if row in measured["reviewerRows"] else gates[row]["result"] if row in gates else None
                if new is None:
                    left.append(row)
                else:
                    cells[column] = new
                    line = "| "+" | ".join(cells)+" |"
        elif not cells:
            column = None
        out.append(line)
    return "\n".join(out)+"\n",left


def unsettled_ids(report):
    from kit.runtime.qa_record import unsettled_rows
    return [name for name,_ in unsettled_rows(report)]


def refresh_answer(tmp,finding,report,unmeasured=None,*,record=True,task=None):
    """QA's settle JSON for a stale-record turn, taken through the real receipt assessment (worker_receipts.assess_qa): returns
    the Task as it stands after the receipt was accepted; a refusal is raised."""
    import hashlib
    from kit.runtime.authority import canonical
    from kit.runtime.plans import save_bytes
    from kit.runtime.worker_receipts import Assessment,assess_qa
    from test_worker_grants import CRITERIA
    area = Path(tmp)/"area"
    (area/"grant").mkdir(parents=True,exist_ok=True)
    (area/"outbox").mkdir(exist_ok=True)
    cfg = dict(witness=str(Path(tmp)/"head"))
    task = task if task is not None else {}
    task.update(artifact="art",approvedPlan="p"*64,criteria=CRITERIA,publication=dict(pr=77,head=HEAD))
    state = dict(tasks={"7":task},actions=dict(art=dict(head=HEAD)))
    action = dict(issue=7,stage="qa",inputHead=HEAD,plan="p"*64)
    if record:
        action["gateEvidence"] = save_bytes(Path(tmp)/"head.pr-evidence",canonical(finding))
    given = dict(issue=7,head=HEAD,plan="p"*64,report=report,criteria=[dict(criterion=CRITERIA[0],evidence="Observed.")])
    if unmeasured is not None:
        given["unmeasured"] = unmeasured
    raw = json.dumps(given).encode()
    digest = hashlib.sha256(raw).hexdigest()
    (area/"outbox"/(digest+".assessment")).write_bytes(raw)
    assess_qa(Assessment(cfg,area,state,action,digest,"approved"))
    return task
