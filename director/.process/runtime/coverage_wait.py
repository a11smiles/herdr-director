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
import collections
import concurrent.futures
import sys
import threading
import time
from concurrent.futures import Future

RUNNING={}      # (project, Task) -> [the step's future, when it was submitted, when it ended or None, its Requirement or None, its Step]
GROUPS={}       # (project, Requirement) -> the Line that lets one step of that Requirement run at a time, in the order they were asked
LOCK=threading.Lock()
CAP=threading.BoundedSemaphore(8)   # steps at once; a step beyond it waits in its own thread, not in the pass
LEND_AFTER=60                       # seconds a step may be prepared before the seat kept for the blocker it judges is lent
STUCK_AFTER=600                     # seconds a step may RUN (from when it starts, not from when it was asked): older is a wait fault
MOST_ABANDONS=3                     # abandons of one Task's step after which no further thread is started for it until BACKOFF has passed
BACKOFF=1800                        # the longest a step that keeps hanging is left alone (each hung run leaves a thread behind)
FIRST_BACKOFF=60                    # the wait after the MOST_ABANDONS-th abandon; each further abandon doubles it, up to BACKOFF
HUNG={}                             # (project, Task) -> dict(count, at: when it was last abandoned, wall: the same on the wall clock, since: the first)
KEPT_AFTER_END=900                  # seconds an answer nobody collected is kept before it is pruned
HERE=threading.local()


class Superseded(BaseException):
    """Raised to a step that was abandoned and started again when it tries to write: only the step now current may write.
    Not an Exception: no `except Exception` of the code it interrupts can swallow it and go on."""


class Step:
    """One run of a coverage step: when it began to run (None while it is queued), its permit, and whether it was superseded."""
    def __init__(self):
        self.started=None
        self.superseded=False
        self.permit=None        # the semaphore whose permit this step holds right now, or None
        self.lock=threading.Lock()

    def take(self,semaphore):
        semaphore.acquire()
        with self.lock:
            self.permit=semaphore

    def give_back(self):
        """Give the permit back, once: the thread that ends and the pass that abandons it both call this."""
        with self.lock:
            semaphore,self.permit=self.permit,None
        if semaphore is not None:
            semaphore.release()


class Line:
    """A first-come first-served turn: the steps of one Requirement run one at a time, in the order they were asked."""
    def __init__(self):
        self.turns=collections.deque()
        self.changed=threading.Condition()

    def join(self,step):
        with self.changed:
            self.turns.append(step)

    def wait(self,step):
        with self.changed:
            while step in self.turns and self.turns[0] is not step:
                self.changed.wait()

    def leave(self,step):
        with self.changed:
            try:
                self.turns.remove(step)
            except ValueError:
                pass
            self.changed.notify_all()


def check():
    """Refuse a write to a step that was superseded; nothing to a thread that is not a coverage step."""
    step=getattr(HERE,"step",None)
    if step is not None and step.superseded:
        raise Superseded("this Requirement review step was abandoned and started again; its writes are refused")


class _Fenced:
    """The journal, as a coverage step sees it: every append is refused once the step is superseded."""
    def __init__(self,store):
        self.__dict__["store"]=store

    def append(self,*args,**kwargs):
        check()
        return self.store.append(*args,**kwargs)

    def __getattr__(self,name):
        return getattr(self.store,name)


def fenced(store,enabled):
    """The store and the enabled gate a coverage step is handed: a superseded step cannot append, and reads the gate as closed."""
    def gate():
        step=getattr(HERE,"step",None)
        return False if step is not None and step.superseded else enabled()
    return _Fenced(store),gate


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
    """A step that has RUN longer than STUCK_AFTER is a wait fault: it is superseded (every write it makes from now on is refused,
    see check), its permit and its Requirement's turn are given up, and the next ask starts the step again."""
    RUNNING.pop(key,None)
    step=found[4]
    step.superseded=True
    if found[3] is not None and (project,found[3]) in GROUPS:
        GROUPS[(project,found[3])].leave(step)
    step.give_back()
    row=HUNG.setdefault(key,dict(count=0,since=time.time()))
    row.update(count=row["count"]+1,at=clock(),wall=time.time())
    print(f"Requirement review step for Task #{key[1]} ran {int(clock()-step.started)} s: abandoned"
          +(f" ({row['count']} times; no new step is started for it for {int(wait_after(row['count']))} s)" if row["count"]>=MOST_ABANDONS else " and started again"),file=sys.stderr,flush=True)


def sweep(clock=time.monotonic):
    """Abandon every step that has run longer than STUCK_AFTER, whoever is asked about now: a Task that left the queue is never asked
    about again, and its Requirement's other steps and its permit would be held for ever. A record of hangs that was neither abandoned nor
    asked about for BACKOFF (and whose step is not running) is dropped: a Task still asked about keeps its count, so the wait stays at
    its cap and the fault stays raised. Called with LOCK held."""
    for key,found in list(RUNNING.items()):
        if not found[0].done() and found[4].started is not None and clock()-found[4].started>STUCK_AFTER:
            _abandon(key[0],key,found,clock)
    for key,row in list(HUNG.items()):
        if key not in RUNNING and clock()-max(row["at"],row.get("asked",row["at"]))>BACKOFF:
            HUNG.pop(key,None)


def sweep_all(clock=time.monotonic,*,project=None,present=None):
    """`sweep`, taking the lock: the start of a selection pass. Given the Tasks of the project's own queue (`present`), the record of
    a Task of that project that is no longer in it is dropped: its fault is over."""
    with LOCK:
        sweep(clock)
        if present is not None:
            for key in [key for key in HUNG if key[0]==project and key[1] not in present and key not in RUNNING]:
                HUNG.pop(key,None)


def wait_after(count):
    """Seconds a step that hung `count` times is left alone: none before MOST_ABANDONS, then FIRST_BACKOFF, doubling, up to BACKOFF."""
    return 0 if count<MOST_ABANDONS else min(FIRST_BACKOFF*2**min(count-MOST_ABANDONS,32),BACKOFF)


def held_back(key,clock):
    """Whether this Task's step has hung MOST_ABANDONS times and the wait since the last has not passed. Called with LOCK held."""
    row=HUNG.get(key)
    return bool(row and row["count"]>=MOST_ABANDONS and clock()-row["at"]<wait_after(row["count"]))


def hung_faults(now):
    """The wait faults (wait_faults.faults) of steps that hung MOST_ABANDONS times: named while the Task's step stays held back or
    hung, cleared when a step of it answers."""
    found=[]
    with LOCK:
        rows=[(key,dict(row)) for key,row in HUNG.items() if row["count"]>=MOST_ABANDONS]
    for (project,issue),row in sorted(rows):
        text=(f"Requirement review step of Task #{issue} ({project}) hung {row['count']} times, each run ran over {STUCK_AFTER / 60:g} min and was "
              f"abandoned; the next step is tried at "
              +time.strftime("%H:%M:%S UTC",time.gmtime(row.get("wall",now)+wait_after(row["count"]))))
        found.append(dict(key=f"{issue}|review-hung",issue=issue,kind="review-hung",place="coverage-step",stage=None,
                          minutes=int((now-row["since"])//60),bound=STUCK_AFTER//60,reason=text,text="Wait fault: "+text,
                          cleared="Wait fault cleared: "+text))
    return found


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
        sweep(clock)
        found=RUNNING.get(key)
        if key in HUNG:
            HUNG[key]["asked"]=clock()
        if found is None and held_back(key,clock):
            return dict(issue=issue,ready=False,next="await-requirement-review",preparing=True,gaps=[],
                        held=True,waits=f"the review step of Task #{issue}'s Requirement hung {HUNG[key]['count']} times; it is tried again after the backoff")
        if found is None:
            line=GROUPS.setdefault((project,group),Line()) if group is not None else None
            from .pass_reads import carry
            step=carry(step)
            turn=Step()
            if line is not None:
                line.join(turn)         # the turn is taken when the step is asked, so the order of the asks is the order of the runs
            def work(number):
                HERE.step=turn
                try:
                    if line is not None:
                        line.wait(turn)
                    turn.take(CAP)
                    turn.started=clock()
                    return step(number)
                finally:
                    HERE.step=None
                    turn.give_back()
                    if line is not None:
                        line.leave(turn)
            busy=group is not None and any(row[3]==group and not row[0].done() for (name,_),row in RUNNING.items() if name==project)
            first=not busy
            found=RUNNING[key]=[_submit(work,issue),clock(),None,group,turn]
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
    with LOCK:
        HUNG.pop(key,None)      # a step of it answered: the fault is over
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
        HUNG.clear()
