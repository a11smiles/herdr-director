"""A Requirement's own review or correction turn that no worker delivered.

A turn is undelivered when it ended with no receipt at all: its launch was never delivered, or the process ended it because
its worker stopped (idle_worker) or its session lingered (lingering_sessions). Nothing was said about the Requirement, so
nothing is released and no Task starts unreviewed; a fresh turn goes to a fresh worker. The wait before it grows with the
turns in a row that were not delivered (the first goes at once, then 60, 120, 240 ... seconds, never more than CAP), a
fault names the Requirement, the count and the next attempt from the third turn in a row (FAULT_AT), and the first turn that
delivers ends the run and the fault. A turn that delivered and was refused is not undelivered: it counts against the bounds
of the review or the correction exactly as any delivered turn does.

Only a Requirement's plain review and its correction turns are given this way out; every other planning review (a Task's prior
work, an iteration's conflicts, a Feature's coverage, a Task's description or text) is resolved by its first ended turn."""
import time

from .dispatch import unstarted

STAGE="requirement-review"
OWN=(None,"correction")   # planningSubject of a Requirement's plain review (none) and of its correction turn
FIRST=60
CAP=1800
FAULT_AT=3
FRESH=7200


def renewed(row):
    """Whether this row is a Requirement's own review or correction turn."""
    return bool(row) and row.get("stage")==STAGE and row.get("planningSubject") in OWN


def parks(row):
    """Whether ending this turn may park its stage as exhausted: not a Requirement's own turn that no receipt reached."""
    return not (renewed(row) and not row.get("receiptRefusal"))


def lost(row):
    """Whether this settled turn ended with no receipt at all, accepted or refused."""
    if not renewed(row) or row.get("status")!="settled" or row.get("assessment") or row.get("receiptRefusal") or unstarted(row):
        return False
    if row.get("disposition")=="not-delivered":
        return True
    return row.get("disposition") in ("interrupted","exhausted") and bool(row.get("idleClosed") or row.get("endedBy"))


def wait(count):
    """Seconds before the next attempt after `count` turns in a row that were not delivered: at once, then 60, 120, 240 ..."""
    return 0 if count<=1 else min(FIRST*2**(count-2),CAP)


def run(state,history,digest=None):
    """The turns at the end of `history` that were not delivered, for one text of the Requirement (the latest, or `digest`).
    A turn still out is not one of them yet."""
    actions=state.get("actions",{})
    rows=[actions[key] for key in history if key in actions]
    if digest is None and rows:
        digest=rows[-1].get("contextDigest")
    if rows and rows[-1].get("status")!="settled":
        rows=rows[:-1]
    found=[]
    for row in reversed(rows):
        if not lost(row) or row.get("contextDigest")!=digest:
            break
        found.append(row)
    return found


def due(found):
    """When the next attempt may go: the wait for this many turns in a row, from the end of the latest."""
    return int(found[0].get("settledAt") or 0)+wait(len(found))


def delivered(state,history,digest):
    """The turns of this text that reached a worker and were delivered or refused: the ones the five-turn bound counts."""
    actions=state.get("actions",{})
    return [key for key in history if key in actions and actions[key].get("contextDigest")==digest
            and not unstarted(actions[key]) and not lost(actions[key])]


def counted(row,now,span):
    """The correction row's dispatch times within `span` that were delivered turns: the bounds count those alone."""
    skipped=list(row.get("lost",[]))
    found=[]
    for at in row.get("dispatches",[]):
        if now-at>=span:
            continue
        if at in skipped:
            skipped.remove(at)
            continue
        found.append(at)
    return found


def standing(state):
    """[(Requirement, history key)] of every Requirement whose own review or correction turns are on the journal: its plain
    review under its own number, and its correction turns under the Task that carried the latest."""
    found=[]
    actions=state.get("actions",{})
    carried={}
    for number,row in (state.get("requirementCorrections") or {}).items():
        action=actions.get(row.get("action")) if isinstance(row,dict) else None
        if action and renewed(action):
            carried[str(action.get("issue"))]=number
    for key,history in sorted((state.get("stages") or {}).items()):
        number,_,stage=key.partition("/")
        last=actions.get(history[-1]) if history else None
        if stage!=STAGE or not renewed(last):
            continue
        requirement=number if last.get("planningSubject") is None else carried.get(number)
        if requirement is not None:
            found.append((requirement,key))
    return found


def pending(state):
    """{Requirement number: when its next turn may go} for each Requirement whose latest turn ended undelivered: each owes a fresh turn."""
    found={}
    actions=state.get("actions",{})
    for requirement,key in standing(state):
        history=state["stages"][key]
        if lost(actions.get(history[-1])):
            found[int(requirement)]=due(run(state,history))
    return found


def faults(state,now):
    """The wait faults for Requirements with FAULT_AT turns or more in a row that no worker delivered: one per Requirement,
    naming the count and the next attempt, said on every reading while the run stands and gone when a turn delivers."""
    found={}
    actions=state.get("actions",{})
    for requirement,key in standing(state):
        history=state["stages"][key]
        latest=actions[history[-1]]
        out=run(state,history)
        stamp=max(int(latest.get("settledAt") or 0),int(latest.get("reservedAt") or 0))
        if len(out)<FAULT_AT or now-stamp>FRESH:
            continue
        kind="correction" if latest.get("planningSubject")=="correction" else "review"
        first=int(out[-1].get("reservedAt") or out[-1].get("settledAt") or now)
        again=("a fresh turn is out" if latest.get("status")!="settled" else
               "next attempt at %s UTC"%time.strftime("%H:%M:%S",time.gmtime(due(out))))
        reason=("Requirement #%s: its %s turn ended with no worker delivering %d turns in a row; its Tasks stay held, "
                "nobody is asked, %s"%(requirement,kind,len(out),again))
        found["%s|undelivered|%s"%(requirement,kind)]=dict(
            key="%s|undelivered|%s"%(requirement,kind),issue=int(requirement),kind="undelivered-turns",place=kind,stage=STAGE,
            minutes=int(max(now-first,0)//60),bound=0,reason=reason,text="Wait fault: "+reason,
            cleared="Wait fault cleared: Requirement #%s: its %s turn was delivered"%(requirement,kind))
    return list(found.values())
