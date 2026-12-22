"""A stop that follows the same settlement refusal twice is a defect of the process, held at once.

A worker whose handoff the process refuses is told what to correct. When the turn after it is refused for the very same
words on the same head and plan, the worker was told the same thing twice and could not clear it: another turn for it
would only be refused again. The stop is then held as a process defect (the hold the Governor's own hold makes, which a
new kit release or a change of the Task examines again) and no Governor turn or worker turn is spent on it. A refusal
with other words, or a round that delivered another head or plan, is ruled on as before."""
import hashlib
import re

from .stop_rulings import HOLD, STAGES, rows

SAID="the same refusal twice"


def normal(text):
    """The refusal without what changes from one telling to the next, and nothing else: a whole token that is a full git sha
    (40 hex) or a sha-256 digest (64 hex), and an ISO timestamp. A shorter hex name, a long number or any other word is
    kept, so that two refusals that differ are never taken as one (the unsafe error is a false hold)."""
    text=re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?Z?","#"," ".join(str(text or "").split()))
    return re.sub(r"(?<![0-9A-Za-z])(?:[0-9a-f]{64}|[0-9a-f]{40})(?![0-9A-Za-z])","#",text)


def digest(text):
    """What identifies a refusal: the hash of its whole normalised text."""
    return hashlib.sha256(normal(text).encode()).hexdigest()


def told(action):
    """The digests of the refusals of a turn, the last one told last: the record the worker receipts keep, or for a turn
    recorded before they kept it the digest of its one last refusal."""
    return list(action.get("refusalDigests") or ([digest(action["lastRefusal"])] if action.get("lastRefusal") else []))


def settled(state,issue):
    """The Task's settled turns of its own work, oldest first."""
    found=[row for row in state.get("actions",{}).values() if row.get("issue")==issue and row.get("stage") in STAGES and row.get("status")=="settled"]
    return sorted(found,key=lambda row:(row.get("settledAt") or 0,row.get("ordinal") or 0))


DELIVERED="approved"


def latest(state,issue,record):
    """The last settled turn when the process refused it and the turn ended on that refusal (it did not deliver: a turn the
    worker corrected and had approved is no refusal), and no ruling has yet held that turn, else None."""
    last=(settled(state,issue) or [{}])[-1]
    if not last.get("lastRefusal") or last.get("disposition")==DELIVERED or any(row.get("refusalTurn")==last["id"] for row in rows(record)):
        return None
    return last


def repeated(state,issue,record):
    """(the turn, the refusal) when the last turn and the one before it in its stage were refused for the same words on
    the same head and plan, else None. A turn already held for this is not held again: a release gets its turn."""
    last=latest(state,issue,record)
    if not last:
        return None
    before=[row for row in settled(state,issue) if row.get("stage")==last["stage"]]
    before=before[before.index(last)-1] if before.index(last) else {}
    if (before.get("lastRefusal") and before.get("disposition")!=DELIVERED and told(before)[-1:]==told(last)[-1:]
            and (before.get("inputHead"),before.get("previousPlan"))==(last.get("inputHead"),last.get("previousPlan"))):
        return last,last["lastRefusal"]
    return None


def hold(state,issue,record):
    """The result that holds a stop after the same refusal twice, or None."""
    found=repeated(state,issue,record)
    if not found:
        return None
    return dict(route="implement",choice=HOLD,refusalTurn=found[0]["id"],ruledBy="process-repeated-refusal",
                closure=f"the process refused the {found[0]['stage']} turn for {SAID} on one head and plan, and no turn could clear it: {found[1][:300]}")
