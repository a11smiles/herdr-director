"""The Tasks the project has started and not finished, and the one rule that decides whether another may start.

A Task is in progress from the moment the process registers it (or adopts its existing pull request) until it is
delivered: it costs a worktree, branches, a pull request, terminals and memory the whole time, whether it holds a
team seat, waits in the slot queue, waits for files, rests, is carried by the process or is parked on other Tasks.
Two things are left out and said so: a Task that is delivered and only waits for its delivery review or the train
(it is no wait row at all), and a Task whose only wait is the product owner's own answer to an open Question or
Alert (it can do nothing until the owner answers, and it takes no seat).

The project's cap bounds this count, not only the seats. Selection starts nothing while the count is at the cap,
with one exception: a Task that an in-progress Task is parked on and that has not started, because otherwise the
parked Task could never finish."""
from collections import Counter
import sys
import time

ORDER=("seated","queued","parked","unseated","held","process")
SAID={}


def left_out(state,row):
    """Why this started Task is not counted, or None."""
    if row.get("place")!="parked":
        return None
    record=state.get("tasks",{}).get(str(row["issue"])) or state.get("migrationInventory",{}).get(str(row["issue"])) or {}
    own=record.get("ownerDecision") or {}
    if own.get("governor") or own.get("process") or own.get("defect") or own.get("waitsOnTasks") or own.get("waitsOnFiling"):
        return None
    if row.get("who")=="owner" or str(row.get("who","")).startswith("Question"):
        return "waits only for the product owner's own answer"
    return None


def started(state,now=None):
    """(counted rows, [(issue, why it is left out)]) of the Tasks started and not delivered, from the same rows the
    under-work view shows."""
    from .foresee import waiting
    counted,left=[],[]
    for row in waiting(state,time.time() if now is None else now):
        why=left_out(state,row)
        if why:
            left.append((row["issue"],why))
        else:
            counted.append(row)
    return counted,left


def count(state,now=None):
    return len(started(state,now)[0])


def blockers(state,now=None):
    """The Tasks that in-progress Tasks are parked on, with the parked Task each serves: {blocker: parked Task}."""
    found={}
    counted,_=started(state,now)
    for row in counted:
        record=state.get("tasks",{}).get(str(row["issue"])) or state.get("migrationInventory",{}).get(str(row["issue"])) or {}
        own=record.get("ownerDecision") or {}
        if row.get("place")=="parked":
            for number in [*(own.get("waitsOnTasks") or []),*(record.get("answerBlockers") or [])]:
                if type(number) is int and number!=row["issue"]:
                    found.setdefault(number,row["issue"])
    return found


CHAINS={}   # project -> {Task: (the parked Task it serves, the blocker it is behind)}: the Tasks behind a blocker that is itself blocked (extend)


def extend(project,chain):
    """Selection names the blockers of a blocker that has not started (the tracker's open dependencies, read at the cap),
    so that the whole chain behind a parked Task can start: a blocker's blocker serves the same parked Task."""
    if chain:
        CHAINS[project]=dict(chain)
    else:
        CHAINS.pop(project,None)


def served(state,issue,now=None):
    """The started Tasks that wait for this Task, directly or through other started Tasks (and, for a Task named by
    extend, the parked Task it serves): none of them can be waited for by it."""
    direct=blockers(state,now)
    waiters={}
    for blocker,parked in direct.items():
        waiters.setdefault(blocker,set()).add(parked)
    found,todo=set(),[issue]
    root=(CHAINS.get(state.get("project"),{}).get(issue) or (None,None))[0]
    if root is not None:
        found.add(root)
        todo.append(root)
    while todo:
        for number in waiters.get(todo.pop(),()):
            if number not in found:
                found.add(number)
                todo.append(number)
    found.discard(issue)
    return found


def fresh(state,issue,now=None):
    """Whether the Task has not started: the process holds no Task and no existing-PR record that is under work."""
    return str(issue) not in state.get("tasks",{}) and issue not in {row["issue"] for row in started(state,now)[0]}


def exempt(state,issue,now=None):
    """The in-progress Task that waits on this one, when it may start at the cap; None otherwise."""
    if str(issue) in state.get("landedTasks",{}):
        return None
    return blockers(state,now).get(issue) or (CHAINS.get(state.get("project"),{}).get(issue) or (None,None))[0]


def behind(state,issue):
    """The blocker that this Task, a blocker of a blocker, works for: the slot kept for that blocker is its own."""
    return (CHAINS.get(state.get("project"),{}).get(issue) or (None,None))[1]


def refusal(state,cap,issue,now=None):
    """None when the Task may start as far as the count goes, otherwise why not. A Task already started is never refused."""
    if type(cap) is not int or cap<1 or not fresh(state,issue,now):
        return None
    number=count(state,now)
    if number<cap or exempt(state,issue,now) is not None:
        return None
    return f"project Task cap reached: {number} Tasks are in progress and the cap is {cap}"


def room(state,cap,now=None):
    """How many more Tasks may start at all."""
    return max(0,cap-count(state,now)) if type(cap) is int and cap>=1 else 0


def summary(state,cap,now=None):
    """The one line that says where the count stands, or None while it is under the cap."""
    counted,left=started(state,now)
    if type(cap) is not int or len(counted)<cap:
        return None
    places=Counter(row["place"] for row in counted)
    parts=[f"{places[name]} {name if name!='seated' else 'seated'}" for name in ORDER if places[name]]
    parts+=[f"{places[name]} {name}" for name in sorted(places) if name not in ORDER]
    line=f"In progress: {len(counted)} of cap {cap} ("+", ".join(parts)+")"
    if left:
        line+="; not counted: "+", ".join(f"#{issue} ({why})" for issue,why in left)
    return line


def say(key,text,out=None):
    """Said once per change of the text for this key, so an idle pass logs nothing."""
    if text is None or SAID.get(key)==text:
        return
    SAID[key]=text
    print(text,file=out or sys.stderr,flush=True)


def not_run(state,cap,project,out=None):
    """Say, once per change, that selection starts nothing because the count is at the cap."""
    number=count(state)
    say((project,"cap"),f"Selection not run: {number} Tasks are in progress and the cap is {cap}",out)
    say((project,"progress"),summary(state,cap),out)
