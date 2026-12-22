"""A Requirement's own review or correction turn that no worker delivered.

A turn is undelivered when it ended with no receipt at all: its launch was never delivered, or the process ended it because
its worker stopped (idle_worker) or its session lingered (lingering_sessions). Nothing was said about the Requirement, so
nothing is released and no Task starts unreviewed; a fresh turn goes to a fresh worker. The wait before it grows with the
turns in a row that were not delivered (the first goes at once, then 60, 120, 240 ... seconds, never more than CAP), a
fault names the Requirement, the count and the next attempt from the third turn in a row (FAULT_AT), and the first turn that
delivers ends the run and the fault. A turn that delivered and was refused is not undelivered: it counts against the bounds
of the review or the correction exactly as any delivered turn does.

The turns in a row are counted for the Requirement (or the Task, for its description), whatever its text was in each: a text that
changes after every stopped turn waits and faults like one that does not. A Task's description rewrite is given the same way
out as a correction; no turn that no worker delivered counts as a rewrite. Every other planning review (a Task's prior work,
an iteration's conflicts, a Feature's coverage, a Task's text) is resolved by its first ended turn."""
import time

from .dispatch import unstarted

STAGE="requirement-review"
OWN=(None,"correction","description")   # planningSubject of a Requirement's plain review (none), its correction turn and a Task's description rewrite
FIRST=60
CAP=1800
FAULT_AT=3
FRESH=7200


def renewed(row):
    """Whether this row is a Requirement's own review or correction turn, or a Task's description rewrite turn."""
    return bool(row) and row.get("stage")==STAGE and row.get("planningSubject") in OWN


def parks(row):
    """Whether ending this turn may park its stage as exhausted: not a Requirement's own turn that no receipt reached."""
    return not (renewed(row) and not row.get("receiptRefusal"))


def lost(row):
    """Whether this settled turn ended with no receipt at all, accepted or refused. A turn whose settlement the process refused
    (`lastRefusal`, the digests it kept) was delivered, whatever ended it after."""
    if (not renewed(row) or row.get("status")!="settled" or row.get("assessment") or row.get("receiptRefusal") or unstarted(row)
            or row.get("moot") or row.get("lastRefusal") or row.get("refusalDigests")):
        return False
    if row.get("disposition")=="not-delivered":
        return True
    return row.get("disposition") in ("interrupted","exhausted") and bool(row.get("idleClosed") or row.get("endedBy"))


def wait(count):
    """Seconds before the next attempt after `count` turns in a row that were not delivered: at once, then 60, 120, 240 ..."""
    return 0 if count<=1 else min(FIRST*2**(count-2),CAP)


def run(state,history):
    """The turns at the end of `history` that were not delivered, whatever the text was in each. A turn still out is not one
    of them yet."""
    actions=state.get("actions",{})
    rows=[actions[key] for key in history if key in actions]
    if rows and rows[-1].get("status")!="settled":
        rows=rows[:-1]
    found=[]
    for row in reversed(rows):
        if not lost(row):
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
            and not unstarted(actions[key]) and not lost(actions[key]) and not actions[key].get("moot")]


def paired(row):
    """[(time, turn id)] of the correction row's dispatches; the id is None for a dispatch recorded before turns were named."""
    at=list(row.get("dispatches",[]))
    ids=list(row.get("dispatchActions",[]))[-len(at):] if at else []
    return list(zip(at,[None]*(len(at)-len(ids))+ids))


def kept(row):
    """[(time, turn id)] of the dispatches that were delivered turns: a lost one is known by its turn, never by its second (a
    dispatch recorded before turns were named is known by its second, as it was)."""
    skipped=list(row.get("lost",[]))
    gone=set(row.get("lostActions",[]))
    found=[]
    for at,key in paired(row):
        if key is None:
            if at in skipped:
                skipped.remove(at)
                continue
        elif key in gone:
            continue
        found.append((at,key))
    return found


def counted(row,now,span):
    """The correction row's dispatch times within `span` that were delivered turns: the bounds count those alone."""
    return [at for at,_ in kept(row) if now-at<span]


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


def described(state):
    """[(Task, history key)] of every Task whose latest description rewrite turn is on the journal."""
    found=[]
    actions=state.get("actions",{})
    for key,history in sorted((state.get("stages") or {}).items()):
        number,_,stage=key.partition("/")
        last=actions.get(history[-1]) if history else None
        if stage==STAGE and number.isdigit() and last and renewed(last) and last.get("planningSubject")=="description":
            found.append((number,key))
    return found


def faults(state,now):
    """The wait faults for Requirements (and Tasks, for a description rewrite) with FAULT_AT turns or more in a row that no
    worker delivered: one for each, naming the count and the next attempt, said on every reading while the run stands and
    gone when a turn delivers or nothing is left to review."""
    found={}
    actions=state.get("actions",{})
    for number,key in [*standing(state),*described(state)]:
        history=state["stages"][key]
        latest=actions[history[-1]]
        out=run(state,history)
        stamp=max(int(latest.get("settledAt") or 0),int(latest.get("reservedAt") or 0))
        if len(out)<FAULT_AT or now-stamp>FRESH:
            continue
        subject=latest.get("planningSubject")
        kind="correction" if subject=="correction" else "description" if subject=="description" else "review"
        first=int(out[-1].get("reservedAt") or out[-1].get("settledAt") or now)
        again=("a fresh turn is out" if latest.get("status")!="settled" else
               "next attempt at %s UTC"%time.strftime("%H:%M:%S",time.gmtime(due(out))))
        who="Task #%s: its description rewrite"%number if kind=="description" else "Requirement #%s: its %s"%(number,kind)
        reason=("%s turn ended with no worker delivering %d turns in a row; %s, nobody is asked, %s"
                %(who,len(out),"it is not filed for the architect" if kind=="description" else "its Tasks stay held",again))
        name="%s|undelivered|%s"%(number,kind)
        found[name]=dict(key=name,issue=int(number),kind="undelivered-turns",place=kind,stage=STAGE,
            minutes=int(max(now-first,0)//60),bound=0,reason=reason,text="Wait fault: "+reason,
            cleared="Wait fault cleared: %s turn no longer waits on a worker (a worker delivered it, or nothing is left for it to review)"%who)
    return list(found.values())
