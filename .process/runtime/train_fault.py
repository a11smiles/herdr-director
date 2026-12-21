"""A member that owes review comments is never left waiting without a word.

A Task whose pull request (or draft train) has unresolved review comments recorded owes each a correction or a reason.
Within GRACE seconds of the record it must hold a seat, stand in the slot queue, have a turn or a Governor case out, or
be parked on a named wait. When it does none of these the process says so once for that state of the Task, as a
"Train comment fault" line in the broker log; it never raises an owner Alert."""
import sys

GRACE=600
SAID={}


def standing_fault(state,issue,now):
    """Why this Task, which owes comments, is neither seated, queued, at work nor parked; None when it is one of them."""
    from .dispatch_wait import OPEN,seated_lead
    from .director import slot_queue
    from .foresee import standing
    if seated_lead(state,issue) or issue in slot_queue(state,now):
        return None
    task=state.get("tasks",{}).get(str(issue)) or {}
    if task.get("active") or str(task.get("stage") or "").startswith("adjudicate"):
        return None
    if any(row.get("issue")==issue and row.get("status") in OPEN and row.get("epoch")==state.get("epoch")
           for row in state.get("actions",{}).values()):
        return None
    place,detail=standing(state,issue,now,None)
    return None if place=="parked" else f"{place}: {detail}"


def say(state,now,*,out=None):
    """One line for each Task that owes comments and waits with nobody working it, once for each state it is in."""
    from .review_threads import owned
    for key,pr in owned(state):
        seen=(state.get("reviewThreads") or {}).get(str(pr)) or {}
        rows=seen.get("threads") or []
        if not rows or now-int(seen.get("at") or 0)<GRACE:
            continue
        try:
            why=standing_fault(state,int(key),now)
        except (KeyError,TypeError,ValueError,AttributeError):
            why="its place could not be read"
        mark=(seen.get("head"),tuple(sorted(row["thread"] for row in rows)),why)
        if why is None:
            SAID.pop(key,None)
        elif SAID.get(key)!=mark:
            SAID[key]=mark
            print(f"Train comment fault: Task #{key} owes {len(rows)} review comment{'' if len(rows)==1 else 's'} on PR #{pr} "
                  f"and nobody works them ({why})",file=out or sys.stderr,flush=True)
