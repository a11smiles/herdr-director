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
import threading
import time
from concurrent.futures import Future

RUNNING={}      # (project, Task) -> [the step's future, when it started, when it ended or None, its Requirement or None]
GROUPS={}       # (project, Requirement) -> the lock that lets one step of that Requirement run at a time
LOCK=threading.Lock()
CAP=threading.BoundedSemaphore(8)   # steps at once; a step beyond it waits in its own thread, not in the pass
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


def bounded(project,issue,step,wait,*,group=None,clock=time.monotonic):
    """`step(issue)`, waited for at most `wait` seconds (for ever when `wait` is None). A step still running then answers that
    the candidate awaits its review (preparing); an interrupt of the waiting thread passes through; it is not started again while it runs. A step that ended is answered whenever the next pass
    asks, and is dropped by that answer; one that raised raises its own error to that pass (a TimeoutError of its own included)."""
    key=(project,issue)
    busy=False
    with LOCK:
        _prune(clock)
        found=RUNNING.get(key)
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
            found=RUNNING[key]=[_submit(work,issue),clock(),None,group]
            found[0].add_done_callback(lambda _,row=found:row.__setitem__(2,clock()))
    future=found[0]
    if busy:
        wait=0      # a step of its Requirement is running: the review it waits for is that step's, which this pass does not wait for
    try:
        try:
            answer=future.result(timeout=wait)
        except TimeoutError:
            if not future.done():
                return dict(issue=issue,ready=False,next="await-requirement-review",preparing=True,
                            waits=f"the review of Task #{issue}'s Requirement is being prepared beside this pass; the Task is taken the pass after it ends",
                            gaps=[])
            answer=future.result()      # the wait expired as the step ended: its answer, or its own error
    except Exception:
        _drop(key,found)
        raise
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
