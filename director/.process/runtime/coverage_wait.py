"""A selection pass never waits for one candidate's Requirement review.

The coverage step of a candidate (analyst.task_review) reads its Requirement and the Requirement's Tasks, takes a checkout and
launches the reviewer; one such step took 126 s while every free seat waited. The step is carried on beside the pass, in a
thread of its own, one at a time for each Requirement (different Requirements run together). The pass waits for it only a short
time: a review that is not on record by then holds the candidate as awaiting its Requirement review (the same hold a review that
is out gives), the pass measures the next candidate, and the candidate is taken by the first pass after the step ends, whatever
the time since it started. The answer is kept until a pass collects it, and dropped then: the next pass measures anew. Nothing
about the review changes: a Requirement's Tasks still do not start while its review or correction is open, and the start gate
(broker_cli.ensure_current) measures readiness itself and never reads this answer.
The threads are daemons: leaving the broker waits for none of them."""
import concurrent.futures
import sys
import threading
import time
from concurrent.futures import Future

RUNNING={}      # (project, Task) -> [the step's future, when it started, when it ended or None, its Requirement or None]
GROUPS={}       # (project, Requirement) -> the lock that lets one step of that Requirement run at a time
LOCK=threading.Lock()
CAP=threading.Semaphore(8)   # steps at once; a step beyond it waits in its own thread, not in the pass
LEND_AFTER=60                       # seconds a step may be prepared before the seat kept for the blocker it judges is lent
STUCK_AFTER=600                     # seconds a step may run: older is a wait fault, abandoned and started again
KEPT_AFTER_END=900                  # seconds an answer nobody collected is kept before it is pruned


def settled(key):
    """Whether no step is running for this key."""
    with LOCK:
        found=RUNNING.get(key)
    return found is None or found[0].done()


def _submit(work,issue):
    future=Future()
    def run():
        if not future.set_running_or_notify_cancel():
            return
        try:
            future.set_result(work(issue))
        except BaseException as error:
            future.set_exception(error)
    threading.Thread(target=run,daemon=True,name="requirement-coverage").start()
    return future


def _prune(clock):
    for key,found in list(RUNNING.items()):
        if found[2] is not None and clock()-found[2]>KEPT_AFTER_END:
            RUNNING.pop(key,None)


def age(project,issue,clock=time.monotonic):
    """Seconds the step of this candidate has been running, or None when none is running."""
    with LOCK:
        found=RUNNING.get((project,issue))
    return None if found is None or found[0].done() else clock()-found[1]


def collected(project,issue):
    """Whether the step of this candidate ended and its answer waits for a pass."""
    with LOCK:
        found=RUNNING.get((project,issue))
    return bool(found and found[0].done())


def _abandon(project,key,found,clock):
    """A step that has run longer than STUCK_AFTER is a wait fault: it is left to end on its own thread, its Requirement's turn and its
    place among the running steps are given up, and the next ask starts the step again."""
    RUNNING.pop(key,None)
    if found[3] is not None:
        GROUPS.pop((project,found[3]),None)
    CAP.release()
    print(f"Requirement review step for Task #{key[1]} ran {int(clock()-found[1])} s: abandoned and started again",file=sys.stderr,flush=True)


def bounded(project,issue,step,wait,*,group=None,clock=time.monotonic,budget=None):
    """`step(issue)`, waited for at most `wait` seconds (for ever when `wait` is None) when it is submitted by this ask, and not at all
    when it is already running. `budget` (a one-element list of seconds) is shared by the asks of one pass: what they wait is taken
    from it, and none waits once it is spent. A step still running answers that the candidate awaits its review (preparing); an
    interrupt of the waiting thread passes through. A step that ended is answered whenever the next pass asks, and is dropped by
    that answer; one that raised raises its own error to that pass. A step running longer than STUCK_AFTER is abandoned."""
    key=(project,issue)
    first=False
    with LOCK:
        _prune(clock)
        found=RUNNING.get(key)
        if found is not None and not found[0].done() and clock()-found[1]>STUCK_AFTER:
            _abandon(project,key,found,clock)
            found=None
        if found is None:
            lock=GROUPS.setdefault((project,group),threading.Lock()) if group is not None else None
            from .pass_reads import carry
            step=carry(step)
            def work(number):
                with CAP:
                    if lock is None:
                        return step(number)
                    with lock:
                        return step(number)
            busy=group is not None and any(row[3]==group and not row[0].done() for (name,_),row in RUNNING.items() if name==project)
            first=not busy
            found=RUNNING[key]=[_submit(work,issue),clock(),None,group]
            found[0].add_done_callback(lambda _,row=found:row.__setitem__(2,clock()))
    future=found[0]
    if not first or (budget is not None and budget[0]<=0):
        wait=0      # a step already running, or one behind a running step of its Requirement, is not waited for again in this pass
    elif budget is not None:
        wait=budget[0] if wait is None else min(wait,budget[0])
    began=clock()
    try:
        try:
            answer=future.result(timeout=wait)
        except (TimeoutError,concurrent.futures.TimeoutError):
            if not future.done():
                return dict(issue=issue,ready=False,next="await-requirement-review",preparing=True,
                            waits=f"the review of Task #{issue}'s Requirement is being prepared beside this pass; the Task is taken the pass after it ends",
                            gaps=[])
            answer=future.result()      # the wait expired as the step ended: its answer, or its own error
    except BaseException:
        if future.done():
            _drop(key,found)
        raise
    finally:
        if budget is not None and first:
            budget[0]-=clock()-began
    _drop(key,found)
    return answer


def _drop(key,found):
    with LOCK:
        if RUNNING.get(key) is found:
            RUNNING.pop(key,None)


def close():
    """Leave: nothing is waited for. The steps running are daemon threads and end with the process."""
    with LOCK:
        RUNNING.clear()
        GROUPS.clear()
