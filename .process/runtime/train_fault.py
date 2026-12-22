"""A member that owes review comments is never left waiting without a word.

A Task whose pull request (or draft train) has unresolved review comments recorded owes each a correction or a reason.
Within GRACE seconds of the record it must hold a seat, stand in the slot queue, have a turn or a Governor case out, or
be parked on a named wait. When it does none of these the process says so once for that state of the Task, as a
"Train comment fault" line (a "Review comment fault" line when the comments are not a draft train's) in the broker
log; it never raises an owner Alert. The GRACE clock starts when nothing is working the comments, not when they were seen."""
import sys

GRACE=600
SAID={}
IDLE={}
SEATED={}


def standing_fault(state,issue,now):
    """Why this Task, which owes comments, is neither seated, queued, at work nor parked; None when it is one of them."""
    from .dispatch_wait import OPEN,seated_lead
    from .director import slot_queue
    from .foresee import standing
    if seated_lead(state,issue) or issue in slot_queue(state,now):
        return None
    from .seat_yield import gates_measured,process_owned
    task=state.get("tasks",{}).get(str(issue)) or {}
    if task.get("active") or gates_measured(state,issue) or process_owned(state,issue):
        return None
    if any(row.get("issue")==issue and row.get("status") in OPEN and row.get("epoch")==state.get("epoch")
           for row in state.get("actions",{}).values()):
        return None
    if any((state.get("actions",{}).get(receipt) or {}).get("status") in OPEN
           and (state.get("actions",{}).get(receipt) or {}).get("issue")==issue
           for receipt in (state.get("governorCases") or {}).values()):
        return None
    place,detail=standing(state,issue,now,None)
    return None if place=="parked" else f"{place}: {detail}"


def current_head(state,key):
    """The head the Task's pull request stands on now, or None when the journal names none."""
    task=state.get("tasks",{}).get(key) or {}
    return (task.get("publication") or {}).get("head") or (state.get("migrationInventory",{}).get(key) or {}).get("head")


def where(pr,rows):
    """Where each owed comment is: its pull request (a draft train's, for a member's), thread, author and file."""
    return "; ".join("PR #%s thread %s by %s%s%s"%((row.get("train") or {}).get("pr",pr),row.get("thread"),row.get("author"),
                                                  " on "+row["path"] if row.get("path") else "",
                                                  " "+row["url"] if row.get("url") else "") for row in rows)


def placed(state,issue,now):
    """Whether the Task holds a seat, stands in the slot queue or has a turn out: its comments have someone to work them."""
    from .dispatch_wait import seated_lead
    from .director import slot_queue
    return bool(seated_lead(state,issue) or issue in slot_queue(state,now) or (state.get("tasks",{}).get(str(issue)) or {}).get("active"))


def say(state,now,*,out=None):
    """One line for each Task that owes comments and waits with nobody working it, once for each state it is in."""
    from .review_threads import owned
    for key,pr in owned(state):
        seen=(state.get("reviewThreads") or {}).get(str(pr)) or {}
        rows=seen.get("threads") or []
        head=current_head(state,key)
        try:
            # Threads recorded on an older head are already answered by the correction on the newer one.
            why=None if not rows or (head and seen.get("head") and seen["head"]!=head) else standing_fault(state,int(key),now)
        except (KeyError,TypeError,ValueError,AttributeError):
            why="its place could not be read"
        if why is None:
            SAID.pop(key,None)
            IDLE.pop(key,None)
            trains=sorted({row["train"]["pr"] for row in rows if row.get("train")})
            if trains and placed(state,int(key),now) and SEATED.get(key)!=(pr,tuple(trains),tuple(sorted(row["thread"] for row in rows))):
                SEATED[key]=(pr,tuple(trains),tuple(sorted(row["thread"] for row in rows)))
                for train in trains:
                    print(f"Train comment on #{train} for PR #{pr}: Task #{key} is seated to answer it",
                          file=out or sys.stderr,flush=True)
            elif not trains:
                SEATED.pop(key,None)
            continue
        if now-IDLE.setdefault(key,now)<GRACE:
            continue
        mark=(seen.get("head"),tuple(sorted(row["thread"] for row in rows)),why)
        if SAID.get(key)!=mark:
            SAID[key]=mark
            kind="Train" if any(row.get("train") for row in rows) else "Review"
            print(f"{kind} comment fault: Task #{key} owes {len(rows)} review comment{'' if len(rows)==1 else 's'} on PR #{pr} "
                  f"and nobody works them ({why}); where: {where(pr,rows)}",file=out or sys.stderr,flush=True)
