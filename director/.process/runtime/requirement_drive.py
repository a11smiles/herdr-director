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
    for requirement,anchor in driven(state or {}):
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
