"""The section "Measured by the process at this head" of a delivery reviewer's packet.

It is built FRESH, at review preparation, for the exact head under review, from the one packet it is stored with: the hosted
checks by name and conclusion, GitHub's mergeable flag, the unresolved review threads, the draft flag, the pr-metadata
validation, the criteria, the QA gate script, the trunk and provenance checks, and the two measurements the packet does not
carry: the project's delivery check, run read-only in a disposable checkout (pull_review.review_delivery_check), and the
security review's recorded verdict for this head. Nothing is replayed from a record written when the Task reached Complete: a
Task finished on any earlier release, an adopted pull request and a Task reviewed again an hour later are measured the same
way, and the section and `packet.pull` can never disagree because they are one measurement.

Each entry says exactly what it measured and nothing more: the entry for GitHub's flag says it is not `git merge-tree`; the
entry for the hosted checks says it reads conclusions, not code-scanning alerts; the QA gate entry names the gate lines the
script verified. A gate nobody measured is listed as not measured, with the reason. Why no Complete-time record is kept at all:
the delivery check reads the pull request body and the commits, and the security verdict depends on the base, so a "passed
when Complete was written" can say nothing about this head an hour later; every entry is measured again."""
import time
from datetime import datetime,timezone

SECTION = "Measured by the process at this head"
NOT_MEASURED = "not measured"
NOT_REQUIRED = "not required"
# Every gate the section names, in the order it is read; a gate nobody measured is listed as not measured.
LISTED = ("hosted-checks","pull-request-head","mergeable","review-threads","security-review","metadata-validation","delivery-check",
          "criteria","code-review","draft","qa-gate","trunk-check","provenance")

RULE = ("A row that says it waits for publication is judged against the section 'Measured by the process at this head' of your "
        "packet: it is not a finding only when the section names the very thing the row waits for and shows it passed at this "
        "head; when the section shows it failed, does not name it, or names only part of what the row requires, the row is a "
        "finding as before.")


def entry(name,result,evidence,when=None):
    row = dict(name=name,result=result,evidence=evidence)
    if when and result not in (NOT_MEASURED,NOT_REQUIRED):
        row["when"] = when
    return row


def hosted(pull,when):
    from .pull_review import FAILED_RUNS
    named = [f'{run.get("name")}: {run.get("conclusion")}' for run in pull.get("checks") or []]
    pending = list(pull.get("pendingChecks") or [])
    state = pull.get("checkRollup")
    scope = "conclusions of the head's checks by name, not code-scanning alerts"
    said = "; ".join([f"rollup {state}",*named]) if named else f"rollup {state}"
    if pending:
        return entry("hosted-checks",NOT_MEASURED,f'checks still pending: {", ".join(pending)}')
    if state is None:
        return entry("hosted-checks",NOT_MEASURED,"no hosted check has run for this head")
    if state == "SUCCESS":
        return entry("hosted-checks","passed",f"{said} ({scope})",when)
    if state == "FAILURE" and pull.get("verifiedBillingChecks"):
        return entry("hosted-checks","failed",f"failed: billing — verified by the process as not a code failure; {said} ({scope})",when)
    if state in ("FAILURE","ERROR"):
        return entry("hosted-checks","failed",f"{said} ({scope})",when)
    return entry("hosted-checks",NOT_MEASURED,f"the rollup is {state}: the checks have not finished")


def fresh_section(packet,head,*,delivery=None,security=None,clock=time.time):
    """The section for `head`, from `packet` alone plus `delivery` and `security` ({result,evidence} each, or None when that
    measurement was not made). Every field the packet might lack is read tolerantly: a missing one is not measured."""
    when = datetime.fromtimestamp(int(clock()),timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    pull = packet.get("pull") or {}
    metadata = packet.get("metadata") or {}
    unresolved = pull.get("unresolved")
    rows = {"hosted-checks":hosted(pull,when)}
    rows["pull-request-head"] = (entry("pull-request-head","passed" if pull["head"]==head else "failed",
                                       f'the pull request head is {pull["head"]}; the head under review is {head}',when)
                                 if "head" in pull else entry("pull-request-head",NOT_MEASURED,"the packet names no pull request head"))
    rows["mergeable"] = (entry("mergeable","passed" if pull["mergeable"]=="MERGEABLE" else "failed",
                               f'GitHub reports {pull["mergeable"]} (GitHub\'s flag only, not git merge-tree)',when)
                         if "mergeable" in pull else entry("mergeable",NOT_MEASURED,"the packet carries no mergeable flag"))
    rows["review-threads"] = (entry("review-threads","failed" if unresolved else "passed",
                                    f'{pull.get("threadCount",len(unresolved))} review threads, {len(unresolved)} unresolved',when)
                              if unresolved is not None else entry("review-threads",NOT_MEASURED,"the packet carries no review threads"))
    rows["security-review"] = (entry("security-review",security["result"],security["evidence"],when) if security else
                               entry("security-review",NOT_MEASURED,"the process's record of the security verdict for this head was not read"))
    ok = metadata.get("current") and metadata.get("valid")
    rows["metadata-validation"] = (entry("metadata-validation","passed" if ok else "failed",
                                         "the pr-metadata block is "+("current and valid" if ok else "not current or not valid"),when)
                                   if "current" in metadata else entry("metadata-validation",NOT_MEASURED,"the packet carries no metadata validation"))
    rows["delivery-check"] = (entry("delivery-check",delivery["result"],delivery["evidence"],when) if delivery else
                              entry("delivery-check",NOT_MEASURED,"the project's delivery check was not run for this packet"))
    problems = (packet.get("task") or {}).get("criterionProblems")
    rows["criteria"] = (entry("criteria","failed" if problems else "passed",f"{len(problems)} criterion problems",when)
                        if problems is not None else entry("criteria",NOT_MEASURED,"the packet carries no criteria"))
    rows["code-review"] = (entry("code-review","passed" if pull["reviewedHead"] else "failed",
                                 "the head "+("has" if pull["reviewedHead"] else "has not")+" been reviewed",when)
                           if "reviewedHead" in pull else entry("code-review",NOT_MEASURED,"the packet carries no code-review state"))
    rows["draft"] = (entry("draft","failed" if pull["draft"] else "passed","the pull request is "+("a draft" if pull["draft"] else "ready for review"),when)
                     if "draft" in pull else entry("draft",NOT_MEASURED,"the packet carries no draft flag"))
    qa = packet.get("qaGate") or {}
    rows["qa-gate"] = (entry("qa-gate","passed" if qa.get("passed") else "failed",
                             "the project's QA gate script, run without its delivery check, "+("passed" if qa.get("passed") else "failed")+
                             ": it verifies the head line, the QA table, `git merge-tree` and GitHub's mergeable flag, every check "
                             "including a code-scanning check, zero open code-scanning alerts, no unresolved review thread, the PR "
                             "body's fields (Closes, Refs, Lane, Head, no local path) and the tracker dependencies",when)
                       if qa.get("required") else entry("qa-gate",NOT_REQUIRED,"the project configures no QA gate script"))
    trunk = packet.get("trunk") or {}
    rows["trunk-check"] = (entry("trunk-check","passed" if trunk.get("passed") else "failed","the trunk check ran for this head",when)
                           if trunk.get("required") else entry("trunk-check",NOT_REQUIRED,"the project configures no trunk check"))
    provenance = packet.get("provenance") or {}
    rows["provenance"] = (entry("provenance","passed" if provenance.get("exit",0)==0 else "failed",
                                f'the provenance check exited {provenance.get("exit",0)}',when)
                          if "exit" in provenance or provenance.get("required") else entry("provenance",NOT_REQUIRED,"the project configures no provenance check"))
    return dict(head=head,gates=[rows[name] for name in LISTED])


def recorded_security(holder,head,packet):
    """The security review's recorded verdict for `head` as {result,evidence}, read from the Task's (or the adopted pull
    request's) record, never re-run; None when the record holds nothing about this head and the head needs none."""
    recorded = (holder or {}).get("securityReview") or {}
    if recorded.get("head")==head and recorded.get("verdict") in ("pass","fail"):
        passed = recorded["verdict"]=="pass"
        return dict(result="passed" if passed else "failed",
                    evidence=f"the security review of this head {'passed' if passed else 'failed'} (read from the process record, not re-run)")
    try:
        verdict = packet["metadata"]["evidence"]["risk"]["intermediate"]["verdict"]
    except (KeyError,TypeError):
        verdict = None
    if verdict == "not required":
        return dict(result=NOT_REQUIRED,evidence="the risk verdict is not required: no security review is required for this head")
    return dict(result=NOT_MEASURED,evidence="the process record holds no security review verdict for this head")


def prepared_section(binding,state,row,packet,*,delivery=None,clock=time.time):
    """The section for delivery review preparation of `row` (its issue, pr and head): measures the project's delivery check
    now and reads the recorded security verdict. A measurement that cannot be made is listed as not measured; this never raises."""
    from .delivery_review import review_holder
    from .pull_review import review_delivery_check
    from .seat_yield import fault
    head = row["head"]
    try:
        measured = (delivery or review_delivery_check)(binding,row["pr"],head)
    except Exception as error:
        measured = dict(result=NOT_MEASURED,evidence=f"the delivery check could not be run: {fault(error)}")
    return fresh_section(packet,head,delivery=measured,security=recorded_security(review_holder(state,row["issue"]),head,packet),clock=clock)


def derived_section(packet,head):
    """The section for a packet prepared before this kit measured them: what the packet itself carries, and the two
    measurements it does not carry listed as not measured. Nothing is invented."""
    return fresh_section(packet,head)


def note(found):
    """The section as the reviewer's brief states it, one line per gate, under the sentence that reads it."""
    lines = [f'{row["name"]}: {row["result"]} at {row["when"]}: {row["evidence"]}' if "when" in row else
             f'{row["name"]}: {row["result"]}'+(f': {row["evidence"]}' if row.get("evidence") else "") for row in found["gates"]]
    return f'\n\n{SECTION} ({found["head"]}):\n'+"\n".join(lines)+"\n"+RULE
