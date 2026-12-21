"""What a Task that has not started waits for, known before it has a plan.

A Task is started only when nothing it depends on is unfinished. Native and stated blockers are judged by the
readiness check and stated_blockers (a blocker counts once its closing change is merged). This module adds the wait
that no blocker records: another Task under way that writes what this one will write. Before a plan exists the files
are what the Task's description declares; a Task that declares none writes files nobody can name, so it waits for any
Task of its own Requirement that is under way (the earlier claimant is waited for, as in seat_chain.claim_edges, which orders the Tasks already started the same way) and for any Task whose files nobody can name. A Task that an in-progress
Task is parked on never waits for that Task (the two would wait for each other)."""
from . import in_progress


def files_of(task):
    """What an in-progress Task is known to write: the plan's files, the launch claim and what its description declared."""
    found=set()
    for name in ("declaredFiles",):
        found.update(task.get(name) or [])
    found.update((task.get("resources") or {}).get("files") or [])
    from .admission import claimed_files
    found.update(claimed_files(task))
    return found


def parent_of(state,number,parents):
    return (parents or {}).get(number) or (state.get("tasks",{}).get(str(number)) or {}).get("parent")


def waits_on(state,issue,files=(),parent=None,parents=None,now=None):
    """[(Task, why)] of the in-progress Tasks the candidate waits for, in number order; empty when it may start. This is the
    one relation selection, registration and the seat order read."""
    declared=set(files)
    served=in_progress.served(state,issue,now)
    found=[]
    counted,_=in_progress.started(state,now)
    for row in sorted(counted,key=lambda found:found["issue"]):
        number=row["issue"]
        if number==issue or number in served:
            continue
        record=state.get("tasks",{}).get(str(number)) or state.get("migrationInventory",{}).get(str(number)) or {}
        known=files_of(record)
        shared=declared&known
        if shared:
            found.append((number,"writes the same files ("+", ".join(sorted(shared)[:3])+(", ..." if len(shared)>3 else "")+")"))
        elif parent is not None and parent_of(state,number,parents)==parent and (not declared or not known):
            found.append((number,f"belongs to the same Requirement #{parent}, and the files it or that Task will write are not named"))
    return found


def words(held):
    return "waits for "+", ".join(f"Task #{number} ({why})" for number,why in held)
