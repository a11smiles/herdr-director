"""Where the seconds of a measurement go: GitHub reads, journal reads and writes, programs started. A slow selection pass names
the candidate and step that took longest and says which of these it waited on. Seconds are summed over the reads that ran
side by side, so they can add up to more than the step took."""
import threading
import time

LOCK=threading.Lock()
SPENT={}   # kind -> [calls, seconds]
KINDS=("GitHub reads","journal","programs")


def charge(kind,seconds):
    with LOCK:
        row=SPENT.setdefault(kind,[0,0.0])
        row[0]+=1
        row[1]+=seconds


def counted(kind,function):
    """`function`, with each call's duration charged to `kind`."""
    def run(*args,**kwargs):
        begun=time.monotonic()
        try:
            return function(*args,**kwargs)
        finally:
            charge(kind,time.monotonic()-begun)
    run.__wrapped__=function
    return run


def snapshot():
    with LOCK:
        return {kind:list(row) for kind,row in SPENT.items()}


def since(before):
    """What was charged after `before` was taken: {kind: (calls, seconds)}."""
    now=snapshot()
    return {kind:(row[0]-before.get(kind,[0,0.0])[0],row[1]-before.get(kind,[0,0.0])[1]) for kind,row in now.items()
            if row[0]>before.get(kind,[0,0.0])[0]}


def words(spent):
    """The breakdown as one phrase: '41 s in 58 GitHub reads, 1 s in 11 journal reads, 2 s in 1 programs'."""
    return ", ".join(f"{int(spent[kind][1])} s in {spent[kind][0]} {kind}" for kind in KINDS if kind in spent) or "no time in reads"
