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


def run(state,issue,last):
    """The turns of the last turn's stage that ended in a row on refusals (none of them delivered), on the head and plan of the
    last turn, oldest first."""
    turns=[row for row in settled(state,issue) if row.get("stage")==last["stage"]]
    found=[]
    for row in reversed(turns[:turns.index(last)+1]):
        if row.get("disposition")==DELIVERED or not told(row) or (row.get("inputHead"),row.get("previousPlan"))!=(last.get("inputHead"),last.get("previousPlan")):
            break
        found.insert(0,row)
    return found


def twice(turns):
    """Whether the last two of these turns ended on the identical set of refusals (the same words again)."""
    sets=[set(told(row)) for row in turns]
    return len(sets)>=2 and sets[-1]==sets[-2]


def repeated(state,issue,record):
    """(the turn, the refusal) when the process has refused the Task's turns with nothing new, else None. Every refusal a
    turn was told is kept as a digest (worker_receipts.remember_refusal, at most ten distinct); a turn that did not deliver
    ended on the set of them. The last turn and the turns before it, on one head and plan, are held when
      two in a row ended on the identical set (the same words again), or
      three in a row, the last set within the union of the two before it (the latest refusals were all already said in
      the two turns before: nothing new was said).
    A new refusal is progress, a delivered turn ends the run, and a turn already held for this is not held again: a
    release gets its turn."""
    last=latest(state,issue,record)
    if not last:
        return None
    turns=run(state,issue,last)
    sets=[set(told(row)) for row in turns]
    if twice(turns) or len(sets)>=3 and sets[-1]<=(sets[-2]|sets[-3]):
        return last,last["lastRefusal"]
    return None


def hold(state,issue,record):
    """The result that holds a stop after the same refusal twice, or None."""
    found=repeated(state,issue,record)
    if not found:
        return None
    return dict(route="implement",choice=HOLD,refusalTurn=found[0]["id"],ruledBy="process",
                closure=f"the process refused the {found[0]['stage']} turn for {SAID} on one head and plan, and no turn could clear it: {found[1][:300]}")
