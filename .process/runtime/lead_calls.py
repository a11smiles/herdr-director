"""What the process answered when a lead called its dispatch.

A lead that was told a step and then sat idle was judged to have left the step undone, whether or not the dispatch it
ran could be answered with a turn. The kit now records each call and its answer in the lead's own mailbox, so that
"left the step undone" is said only of a lead that did not call, or whose call was answered with a turn. A call the
process refused or answered with no turn is the process's: the seat is held by the process for that answer."""
import json
import time

FILE="dispatch-answer.json"


def record(area, packet, *, error=None, result=None, clock=time.time):
    """Write the answer to a lead's dispatch. Never raises: a record that cannot be written changes nothing else."""
    if area is None:
        return
    if error is not None:
        from .dispatch import Refused
        from .journal import Conflict
        from .seat_yield import fault
        # A refusal is the process's own answer, in its own words; any other error is named by fault, never by its bare type.
        answer=" ".join((str(error) if isinstance(error,(Refused,Conflict)) else fault(error)).split())[:300] or "refused"
        turn=False
    else:
        answer=" ".join(str((result or {}).get("next") or "no next step").split())[:300]
        turn=bool((result or {}).get("id") or (result or {}).get("receipt"))
    row=dict(at=int(clock()),operation=packet.get("operation"),role=packet.get("role"),turn=turn,answer=answer,
             refused=error is not None)
    try:
        (area/FILE).write_text(json.dumps(row))
    except OSError:
        return


def unanswered(area, since=0):
    """The latest call of the lead made at or after `since` that the process refused or answered with no turn, or None."""
    try:
        row=json.loads((area/FILE).read_text())
    except (OSError,ValueError,TypeError,AttributeError):
        return None
    if not isinstance(row,dict) or row.get("turn") or int(row.get("at") or 0)<since:
        return None
    return row
