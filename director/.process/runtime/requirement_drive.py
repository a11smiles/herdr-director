"""Carry every Requirement correction to its end whether or not selection has a free seat.

A correction (`requirementCorrections`) is advanced and its corrected text reviewed again only through `task_review`
of one of the Requirement's Tasks, and that runs only when selection offers a Task. Selection is not run while the
three team seats are taken, so a correction left at `written`, `dispatched`, `failed` or `stale` waited for a seat
that did not come, while the Tasks that depend on it waited on the correction. This pass reviews the Requirement's
anchor Task on its own, on a bound, every fifteen seconds the backlog service runs."""
import subprocess
import sys
import time

from .admission import LaunchHeld
from .broker import CapacityFull
from .dispatch import Refused
from .journal import Conflict

DRIVEN=("written","dispatched","failed","stale")
EVERY=120
FAILURES=(Conflict,Refused,OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError)


def driven(state):
    """The Requirements whose correction is under way and the Task each is carried by, ordered by Requirement number."""
    return [(int(requirement),row["anchor"]) for requirement,row in sorted((state.get("requirementCorrections") or {}).items(),
            key=lambda item:int(item[0])) if isinstance(row,dict) and row.get("status") in DRIVEN and isinstance(row.get("anchor"),int)]


def anchor_of(cfg,state,requirement):
    """An open Task of the Requirement as its last review read it, for a Requirement with no correction row to carry it:
    one no team has taken up first, as the correction itself would choose."""
    import json
    from pathlib import Path
    from .plans import read_plan
    from .requirement_correction import unstarted_tasks
    key=next(iter(reversed(state.get("stages",{}).get(f"{requirement}/requirement-review",[]))),None)
    action=(state.get("actions") or {}).get(key) or {}
    if not action.get("evidence"):
        return None
    context=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".requirement-evidence"),action["evidence"]))["context"]
    options=unstarted_tasks(state,context) or sorted(row["number"] for row in context["tasks"] if row["state"]=="open")
    return options[0] if options else None


def faulted(cfg,state,clock):
    """The Requirements whose owner's ruling stayed unamended past its bound, with a Task to carry the correction: a
    ruling fault is said until the criterion is amended, so the correction is started or restarted for it."""
    from .rulings import overdue
    rows=[]
    for requirement in overdue(cfg,state,clock()):
        try:
            anchor=anchor_of(cfg,state,requirement)
        except (OSError,ValueError,KeyError,TypeError):
            anchor=None
        if anchor:
            rows.append((int(requirement),anchor))
    return rows


def drive(cfg,store,binding,enabled,capacity,*,memory,review=None,clock=time.time,out=None):
    """Advance each Requirement correction once per EVERY seconds. A failure of one never stops the others. Returns the
    Requirement numbers driven."""
    out=out or sys.stderr
    if not binding["project"].get("tracker",{}).get("requirementCoverage"):
        return []
    if review is None:
        from .analyst import task_review as review
    _,state=store.read()
    done=[]
    rows=driven(state or {})
    try:
        rows+=[row for row in faulted(cfg,state or {},clock) if row[0] not in {n for n,_ in rows}]
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        print(f"Ruling faults not read for their corrections: {' '.join(str(error).split())[:200]}",file=out,flush=True)
    for requirement,anchor in rows:
        if clock()<memory.get(requirement,0):
            continue
        memory[requirement]=clock()+EVERY
        try:
            review(cfg,store,binding,anchor,enabled,capacity)
            done.append(requirement)
        except (LaunchHeld,CapacityFull):
            continue  # a seat or an admission hold: the next bound tries again
        except FAILURES as error:
            print(f"Requirement #{requirement} correction not advanced by the process: {' '.join(str(error).split())[:300]}; "
                  f"it is tried again in {EVERY} seconds",file=out,flush=True)
    return done
