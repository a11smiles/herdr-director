"""A selection pass never waits for one candidate's Requirement review.

The coverage step of a candidate (analyst.task_review) reads its Requirement and the Requirement's Tasks, takes a checkout and
launches the reviewer; one such step took 126 s while every free seat waited. The step is carried on in the background, one at a time
for each Task. The pass waits for it only a short time: a review that is not on record by then holds the candidate as awaiting
its Requirement review (the same hold a review that is out gives), the pass measures the next candidate, and the candidate is taken
by the pass after the step ends. Nothing about the review changes: a Requirement's Tasks still do not start while its review or
correction is open, and the step is the same function that ran inline."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as Waited

RUNNING={}      # (project, Task) -> (the step running or ended, when it was started)
LOCK=threading.Lock()
POOL=ThreadPoolExecutor(max_workers=8,thread_name_prefix="requirement-coverage")
KEPT=45         # seconds the answer of a step that ended between passes stands


def settled(key):
    """Whether no step is running for this key."""
    with LOCK:
        found=RUNNING.get(key)
    return found is None or found[0].done()


def bounded(project,issue,step,wait,*,clock=time.monotonic):
    """`step(issue)`, waited for at most `wait` seconds. A step still running then answers that the candidate awaits its
    review; the step is not started again while it runs. A step that ended answers what it answered, within KEPT seconds of
    its start (a later pass measures anew); one that raised raises its error to the pass that collects it."""
    key=(project,issue)
    with LOCK:
        found=RUNNING.get(key)
        if found is not None and found[0].done() and clock()-found[1]>=KEPT:
            found=None
        if found is None:
            found=RUNNING[key]=(POOL.submit(step,issue),clock())
    future=found[0]
    try:
        answer=future.result(timeout=wait)
    except Waited:
        return dict(issue=issue,ready=False,next="await-requirement-review",
                    waits=f"the review of Task #{issue}'s Requirement is being prepared beside this pass; the Task is taken the pass after it ends",
                    gaps=[])
    except BaseException:
        with LOCK:
            if RUNNING.get(key,(None,))[0] is future:
                RUNNING.pop(key,None)
        raise
    return answer
