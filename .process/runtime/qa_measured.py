"""The facts the completion check measured on a published head, as the QA analyst is handed them to record a stale QA
record: every gate the process really measured with its name, result and evidence, and the rows of the record each one
answers (a hint: the analyst reads each row). A row the delivery reviewer owns (its text says the reviewer runs gates after
publication) is the reviewer's gate, and a row waiting for something the process did not measure is left unmapped."""
import re

from .pull_review import hosted_checks_failed
from .qa_record import rows_of

# The gate a row answers, by what the row says it was waiting for. Specific words come first; "hosted CI" and the
# project matrix are answered by the hosted checks when no specific gate is named.
SPECIFIC=(("delivery-check",r"delivery[- ]check"),("mergeable",r"mergeab"),("threads",r"thread|review comment"),
          ("checks",r"scann"),("head",r"head comparison|compar\w*\s+(?:the\s+)?(?:pr\s+|pull request\s+)?head"),
          ("metadata",r"metadata|pr body|description"),("security",r"security"))
GENERIC=("checks",r"hosted|\bci\b|matrix")
REVIEWERS=re.compile(r"(?i)\breviewer\b")


def row_text(cells):
    """What a row says besides its id and its commands."""
    return re.sub(r"`[^`]*`",""," ".join(cells[1:]))


def reviewer_owned(cells):
    """Whether the row's own text names the reviewer: the same rule the QA gate check holds a REVIEWER result to."""
    return bool(REVIEWERS.search(row_text(cells)))


def gates_for(text):
    found=[name for name,pattern in SPECIFIC if re.search(pattern,text,re.I)]
    return found or ([GENERIC[0]] if re.search(GENERIC[1],text,re.I) else [])


NOT_MEASURED=(dict(name="delivery-check",reason="the project's delivery check runs only when the Complete status is written, and the "
                                                 "process does not run it for this packet"),)


def measured_gates(head,pull,packet,security,risk):
    """Every gate the process measured on this head, and the security review, as {name,result,evidence}. A gate that was not
    required or did not run is not listed: its absence is not a pass. The delivery check is not among them (NOT_MEASURED)."""
    def gate(name,passed,evidence):
        return dict(name=name,result="PASS" if passed else "FAIL",evidence=evidence)
    runs=[f'{run["name"]}: {run["conclusion"]}' for run in pull.get("checks") or []]
    metadata=packet["metadata"]
    current=bool(metadata["current"] and metadata["valid"])
    gates=[
        gate("checks",not hosted_checks_failed(pull) and not pull["pendingChecks"],
             "; ".join([f'rollup {pull.get("checkRollup")}',*runs,"none pending" if not pull["pendingChecks"] else "pending: "+", ".join(pull["pendingChecks"])])),
        gate("head",pull.get("head",head)==head,f"the pull request head is {head}"),
        gate("threads",not pull["unresolved"],f'{pull.get("threadCount",len(pull["unresolved"]))} review threads, {len(pull["unresolved"])} unresolved'),
        gate("mergeable",pull["mergeable"]=="MERGEABLE",f'GitHub reports {pull["mergeable"]}'),
        gate("reviewed",bool(pull["reviewedHead"]),"the head has been reviewed" if pull["reviewedHead"] else "the head has not been reviewed"),
        gate("draft",not pull.get("draft"),"the pull request is "+("a draft" if pull.get("draft") else "ready for review")),
        gate("metadata",current,"the pr-metadata block is "+("current and valid" if current else "not current or not valid")),
        gate("criteria",not packet["task"]["criterionProblems"],f'{len(packet["task"]["criterionProblems"])} criterion problems'),
    ]
    if packet["qaGate"].get("required"):
        passed=bool(packet["qaGate"]["passed"])
        gates.append(gate("qa",passed,"the QA gate check, run without the project's delivery check, "+("passed" if passed else "failed on this description")))
    if packet["trunk"].get("required"):
        gates.append(gate("trunk",bool(packet["trunk"]["passed"]),"the trunk check "+("passed" if packet["trunk"]["passed"] else "failed")))
    provenance=packet["provenance"]
    if "exit" in provenance or provenance.get("required"):
        gates.append(gate("provenance",provenance.get("exit",0)==0,f'the provenance check exited {provenance.get("exit",0)}'))
    verdict=security.get("verdict") or risk
    if verdict:
        gates.append(gate("security",verdict in ("pass","passed","not required"),f"security review {verdict}"+(f' at {security["head"]}' if security.get("head") else "")))
    return gates


def measured_packet(head,pull,packet,security,risk,report,rows):
    """The `measured` section of a stale-record correction."""
    gates=measured_gates(head,pull,packet,security or {},risk)
    table={name:cells for name,_,cells in rows_of(report)}
    mine=[]
    unmeasured=[]
    listed={gate["name"]:gate for gate in gates}
    for name in rows:
        cells=table.get(name,[name])
        if reviewer_owned(cells):
            mine.append(name)
            continue
        for gate_name in gates_for(row_text(cells)):
            if gate_name in listed:
                listed[gate_name].setdefault("rows",[]).append(name)
                break
        else:
            unmeasured.append(name)
    for gate in gates:
        gate.setdefault("rows",[])
    return dict(head=head,checks=dict(rollup=pull.get("checkRollup"),pending=list(pull["pendingChecks"]),
                                      runs=[dict(name=run["name"],conclusion=run["conclusion"]) for run in pull.get("checks") or []]),
                mergeable=pull["mergeable"],unresolvedThreads=len(pull["unresolved"]),
                security=dict(verdict=(security or {}).get("verdict"),head=(security or {}).get("head")),
                gates=gates,notMeasured=[dict(entry) for entry in NOT_MEASURED],reviewerRows=mine,unmeasured=unmeasured)
