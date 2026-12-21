"""The Governor's own turns for a Task run out: the process gives it a bounded further allowance, then takes a fixed
forward default. The owner is never asked about a budget (it is no product decision) and nothing is parked for it.

One further allowance is given for each head the Task has published (or a pull request's head) and at most one for each
day; when none is left the stop is ruled by the process itself with the forward default the kit uses at its delivery
gate: the work goes on within the approved scope and the stages' own turn budgets bound it."""
import sys
import time

from .dispatch import check_epoch
from .journal import Conflict

ALLOWANCE=3        # Governor turns one further allowance gives
DAY=86400


def head_of(record):
    return str(((record.get("publication") or {}).get("head")) or record.get("head") or "")


def allowed(record,now):
    """Whether this record has a further allowance left: none for this head yet, or the last one is over a day old."""
    given=record.get("governorExtensions") or []
    return not given or head_of(record) not in {row.get("head") for row in given} or now-given[-1].get("at",0)>=DAY


def extend(store,epoch,issue,*,now=None):
    """Give the Governor its further allowance for this Task or pull request. True when one was given."""
    now=int(now if now is not None else time.time())
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        record=state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue))
        if not record or not allowed(record,now):
            return False
        record["governorExtensions"]=[*(record.get("governorExtensions") or []),dict(head=head_of(record),at=now)]
        record["ownerTurns"]=dict(record.get("ownerTurns") or {},governor=(record.get("ownerTurns") or {}).get("governor",0)+ALLOWANCE)
        try:
            store.append(tip,state)
        except Conflict:
            continue
        print(f"Task #{issue}: the Governor's own turns are used up; the process gives it {ALLOWANCE} more for this head "
              "(none is asked of the owner)",file=sys.stderr,flush=True)
        return True
    return False


def default(packet,choice):
    """The ruling the process takes when the Governor has no turn left and no further allowance: the Task goes on within
    its approved scope, bound by its stages' own turns."""
    criteria=[row for row in (packet.get("criteria") or []) if isinstance(row,str) and row.strip()]
    return dict(route="implement",choice=choice,criterion=criteria[0] if criteria else "Deliver the written criteria of the Task.",
                closure="The Governor's own turns for this Task are used up and its further allowance is spent. Carry the "
                        "work on within the approved plan and the written criteria; the next turn must change what the last "
                        "stop named, or refer it with the exact obstacle.",
                ruledBy="process-default")
