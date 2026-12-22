"""What the Requirement of several Tasks says is read once for the Tasks of one selection pass, not once for each."""
import copy
import shutil
import tempfile
import threading
import time

FOLDER_LOCK=threading.Lock()
LOCKS={}  # (what, project, issue) -> the turn of whoever is reading it now: a second asker waits for that answer
MEMO={}   # (what, project, issue) -> (when it was read, what was read)
FRESH=45  


ACTIVE=[0]  # selection passes under way; outside one nothing is shared
FOLDER=[None]  # where the readiness checks of the pass keep what every Task of a parent asks for (scripts/ready-check.py)


def share_folder():
    """The folder the readiness checks of the pass in progress share, or None outside a pass. It is made on first use and
    removed when the last pass ends."""
    if not ACTIVE[0]:
        return None
    with FOLDER_LOCK:
        if FOLDER[0] is None:
            FOLDER[0]=tempfile.mkdtemp(prefix="process-pass-reads-")
        return FOLDER[0]


def _forget_folder():
    with FOLDER_LOCK:
        found,FOLDER[0]=FOLDER[0],None
    if found:
        shutil.rmtree(found,ignore_errors=True)



def during(function):
    """Run `function` as one selection pass: what it reads once is shared inside it, and nothing outlives it."""
    def run(*args,**kwargs):
        if not ACTIVE[0]:
            MEMO.clear()
        ACTIVE[0]+=1
        try:
            return function(*args,**kwargs)
        finally:
            ACTIVE[0]-=1
            if not ACTIVE[0]:
                MEMO.clear()
                _forget_folder()
    run.__wrapped__=function
    return run


def once(what,binding,issue,read,measure,*,clock=time.time):
    """`measure()`, shared by the Tasks of one Requirement measured within FRESH seconds, when `read` is the process's own
    reader of GitHub; any other reader (a test's, a rehearsal's) is asked every time. An answer that failed is not kept."""
    from .tracker import query
    if read is not query or not ACTIVE[0]:
        return measure()
    key=(what,binding.get("slug"),issue)
    with LOCKS.setdefault(key,threading.Lock()):
        found=MEMO.get(key)
        if found and clock()-found[0]<FRESH:
            return copy.deepcopy(found[1])
        answer=measure()
        MEMO[key]=(clock(),copy.deepcopy(answer))
        return answer
