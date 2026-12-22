"""What the process itself measured on a published head when it wrote Complete, gate by gate, kept with the Task's
completion record so that the delivery reviewer is shown it (the section "Measured by the process at this head")."""
import time

from .pull_review import hosted_checks_failed


def gate(name,passed,evidence,at):
    return dict(name=name,result="passed" if passed else "failed",at=at,evidence=evidence)


def measured_gates(head,packet,security,*,delivery=None,clock=time.time):
    """Every completion gate the process measured for this head, as {name,result,at,evidence}. `security` is the
    verdict the completion check counted for the head; `delivery` is the delivery check's result at the Complete
    write, or None when this pass did not run it. A gate nobody measured is not listed."""
    at,pull = int(clock()),packet["pull"]
    runs = [f'{run["name"]}: {run["conclusion"]}' for run in pull.get("checks") or []]
    pending = list(pull.get("pendingChecks") or [])
    metadata = packet["metadata"]
    gates = [
        gate("hosted-checks",not hosted_checks_failed(pull) and not pending,
             "; ".join([f'rollup {pull.get("checkRollup")}',*runs,"none pending" if not pending else "pending: "+", ".join(pending)]),at),
        gate("mergeable",pull["mergeable"]=="MERGEABLE",f'GitHub reports {pull["mergeable"]}',at),
        gate("review-threads",not pull["unresolved"],
             f'{pull.get("threadCount",len(pull["unresolved"]))} review threads, {len(pull["unresolved"])} unresolved',at),
        gate("security-review",security["verdict"] in ("pass","passed","not required"),security["evidence"],at),
        gate("metadata-validation",bool(metadata["current"] and metadata["valid"]),
             "the pr-metadata block is "+("current and valid" if metadata["current"] and metadata["valid"] else "not current or not valid"),at),
        gate("criteria",not packet["task"]["criterionProblems"],f'{len(packet["task"]["criterionProblems"])} criterion problems',at),
        gate("code-review",bool(pull["reviewedHead"]),"the head "+("has" if pull["reviewedHead"] else "has not")+" been reviewed",at),
        gate("draft",not pull.get("draft"),"the pull request is "+("a draft" if pull.get("draft") else "ready for review"),at),
    ]
    if packet["qaGate"].get("required"):
        gates.append(gate("qa-gate",bool(packet["qaGate"]["passed"]),"the QA gate check ran without the project's delivery check",at))
    if packet["trunk"].get("required"):
        gates.append(gate("trunk-check",bool(packet["trunk"]["passed"]),"the trunk check ran",at))
    provenance = packet["provenance"]
    if "exit" in provenance or provenance.get("required"):
        gates.append(gate("provenance",provenance.get("exit",0)==0,f'the provenance check exited {provenance.get("exit",0)}',at))
    if delivery is not None:
        gates.append(gate("delivery-check",delivery["passed"],delivery["evidence"],at))
    return gates
