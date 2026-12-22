"""The one place that says whether a Task's recorded narrow correction still stands, from a journal state alone.

The runtime (`narrow_correction`) and the hosted check (`pr-metadata.py`, reading the signed journal) both import this
module, so the proof the hosted check reads is the validation the runtime applies: the chain of entries is sealed and runs
from one fully reviewed head to the accepted head, its caps hold, and conformance and QA still hold approving turns on the
fully reviewed head with nothing disputed, reopened or unshown. It reads only plain dicts."""
import hashlib
import json
import re

TOTAL_LINES=100
STACK=3
REVIEWED=("conformance","qa")
SHA=re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()


def seal(entry):
    keys=("prior","start","head","lines","files","hunks","threads","action")
    return hashlib.sha256(canonical({key:entry.get(key) for key in keys})).hexdigest()


def receipts(state,issue,stage):
    """The turns of a stage that left a review receipt, as (id, action): a turn that was not delivered, was interrupted
    or ended without a verdict reviewed nothing (the runtime's dispatch.review_receipts reads the same list)."""
    rows=((key,state["actions"][key]) for key in state["stages"].get(f"{issue}/{stage}",[]))
    return [(key,row) for key,row in rows if row.get("disposition") not in ("not-delivered","interrupted")
            and not (row.get("missingVerdict") and not row.get("finding") and not row.get("assessment"))]


def approved(state,issue,task,head):
    """Whether conformance and QA each hold an approving turn on `head` and its plan, with nothing disputed or unshown."""
    if (not head or task.get("disputedReview") or (task.get("disputeCase") or {}).get("state")=="pending"
            or task.get("unverifiedChecks") or task.get("metadataCorrection") or task.get("baseConflict")):
        return False
    for stage in REVIEWED:
        rows=[row for key,row in receipts(state,issue,stage) if key not in task.get("ownerReopened",())]
        if not any(row.get("disposition")=="approved" and row.get("inputHead")==head
                   and row.get("plan")==task.get("approvedPlan") and row.get("texts")==task.get("textDigest") for row in rows):
            return False
    return True


def valid(state,issue,task,head):
    """The Task's recorded narrow correction when it stands for `head`: its chain is sealed, runs from one fully reviewed
    head to `head`, and the reviews of that head are still approvals. None otherwise."""
    record=task.get("narrow")
    if not isinstance(record,dict) or record.get("head")!=head or not isinstance(record.get("entries"),list) or not record["entries"]:
        return None
    prior=record.get("base")
    lines=0
    for entry in record["entries"]:
        if (not isinstance(entry,dict) or entry.get("prior")!=prior or entry.get("digest")!=seal(entry)
                or not SHA.fullmatch(str(entry.get("head")))):
            return None
        prior=entry["head"]
        if type(entry.get("lines")) is not int or entry["lines"]<0:
            return None
        lines+=entry["lines"]
    try:
        standing=approved(state,issue,task,record["base"])
    except (KeyError,AttributeError,TypeError):
        return None
    if (prior!=head or lines!=record.get("lines") or len(record["entries"])!=record.get("rounds") or record["rounds"]>STACK
            or lines>TOTAL_LINES or not standing):
        return None
    return record
