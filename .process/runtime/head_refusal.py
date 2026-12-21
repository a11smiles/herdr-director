"""A queued Task whose lead cannot be launched this pass never holds the free seat from the Task behind it.

Every place that tries to launch a queued Task's lead (the recovery pass, the lead service) says here when it could not,
with the words of the refusal; the Task keeps its place in the slot queue (director.launchable_queue hides it only while
the refusal is fresh) and is tried again each pass. The pass that launches leads then looks, at its end, for every Task
that was offered a free seat and has no lead launched, whatever the reason: that Task is held back here too, so the next
launchable Task in the queue takes the seat in the same pass."""
import time

from .director import REFUSED_HEAD_HOLD,HEADS_REFUSED,launchable_queue,note_head_refused,occupied_issues,require_slot

REASONS={}      # (project, issue) -> the words of the last refusal of this Task's lead
UNLAUNCHED="its lead was not launched in this pass and no refusal was recorded"


def words(error):
    """The refusal in words: its class and its own text, never the bare name."""
    from .dispatch import Refused
    from .journal import Conflict
    from .seat_yield import fault
    text=" ".join(str(error).split())[:300]
    name=fault(error)
    # A refusal or a journal conflict is the process's own answer: its words are added here. Any other error is
    # named by fault alone, with its place.
    return f"{name}: {text}" if text and isinstance(error,(Refused,Conflict)) and not text.startswith(name) else name


def refuse(state,issue,error=None):
    """Hold this queued Task back from the free seat for the hold time, and keep why."""
    note_head_refused(state,issue)
    REASONS[(state.get("project"),int(issue))]=words(error) if isinstance(error,BaseException) else str(error or UNLAUNCHED)


def reason(state,issue,now=None):
    """Why this Task's lead was refused while the refusal is fresh, or None."""
    now=time.time() if now is None else now
    key=(state.get("project"),int(issue))
    return REASONS.get(key) if now-HEADS_REFUSED.get(key,0)<REFUSED_HEAD_HOLD else None


def led(state,issue):
    """Whether a lead of this epoch is reserved or at work for the Task."""
    return any(row.get("issue")==int(issue) and row.get("stage")=="issue-team" and row.get("epoch")==state.get("epoch")
               and row.get("status") in ("reserved","launched","acknowledged") for row in state.get("actions",{}).values())


def offered(state,occupied,cap,now=None,among=None):
    """The queued Tasks that stand at the free seats (in queue order), are admitted to one, and have no lead: whatever kept
    their lead from launching, they are the Tasks that would hold a free seat for another pass. `among` limits it to the
    Tasks this pass launches leads for (an existing pull request is seated by selection itself)."""
    free=cap-len(occupied)
    if free<=0:
        return []
    from .broker import CapacityFull
    found=[]
    for number in launchable_queue(state,None,now):
        if len(found)>=free:
            break
        if (among is not None and number not in among) or led(state,number):
            continue
        try:
            require_slot(state,set(occupied),cap,number)
        except CapacityFull:
            continue
        found.append(number)
    return found


def hold_unlaunched(channel,state,now=None,among=None):
    """After a pass of launches: hold back every Task that stood at a free seat and got no lead. Returns them."""
    try:
        cap,terminals=channel.broker.capacity()
    except Exception:
        return []
    found=offered(state,occupied_issues(state,terminals),cap,now,among)
    for number in found:
        if reason(state,number,now) is None:
            refuse(state,number)
    return found
