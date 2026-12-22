"""The finding that sends a published Task's stale QA record back to QA: which rows, why, and the facts the process
measured, as the QA turn and the architect's republish turn read them from correction.json."""
from .qa_record import (about_the_record,architect_instruction,changeable_rows,qa_instruction,unsettled_rows)


def refresh_finding(binding,issue,task,pull,qa,raise_now,changed=None,packet=None,risk=None):
    """(finding, stale rows) for a published Task whose record needs QA again, or None. `raise_now` is the caller's
    decision that this head's record may still be raised."""
    pr,head = (task["publication"][k] for k in ("pr","head"))
    unsettled=unsettled_rows(qa["report"]) if raise_now else []
    review=task.get("reviewFindings") or {}
    said=[]
    if raise_now and review.get("head")==head:
        # The review said Not Ready with every criterion passed and names no file of this diff: its findings are
        # about the record, whatever words they use, and QA gets them as they were written.
        from .gate_findings import changed_files
        if about_the_record(review.get("findings") or [],(changed or changed_files)(binding,pr)):
            said=list(review["findings"])
    # QA may change exactly the rows still unsettled and the rows the findings name; with none of either there is nothing
    # to send, and the finding keeps its installed route.
    changeable=changeable_rows(qa["report"],said) if raise_now else []
    named=list(dict.fromkeys(name for name,_ in changeable))
    if not named:
        return None
    from .qa_measured import measured_packet
    measured=measured_packet(head,pull,packet,task.get("securityReview"),risk,qa["report"],named)
    return dict(gate="qa-record",issue=issue,pr=pr,head=head,rows=named,unsettled=unsettled,changeable=changeable,reviewerFindings=said,
                instruction=architect_instruction(pr,head,named),qaInstruction=qa_instruction(named,said,measured),
                measured=measured,report=qa["report"]),list(dict.fromkeys(name for name,_ in unsettled))
