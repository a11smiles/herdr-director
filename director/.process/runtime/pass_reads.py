"""What the Requirement of several Tasks says is read once for the Tasks of one selection pass, not once for each.

A pass belongs to the thread that runs it and to the steps it carries beside it (carry): every other thread, the start gate of a
Task included, reads afresh. What a pass keeps is dropped when the pass ends."""
import contextlib
import copy
import threading
import time
import uuid

LOCKS={}  # (pass, what, project, issue) -> the turn of whoever is reading it now: a second asker waits for that answer
MEMO={}   # (pass, what, project, issue) -> (when it was read, what was read)
FRESH=45
LIVE=set()          # the passes under way
HERE=threading.local()
GUARD=threading.Lock()


def active():
    """The id of the selection pass this thread is in (or carries a step for), or None: outside one, and while the thread must
    read afresh (fresh), nothing is shared."""
    found=getattr(HERE,"pass_id",None)
    return found if found in LIVE and not getattr(HERE,"fresh",False) else None


@contextlib.contextmanager
def fresh():
    """Everything read inside is read afresh, whatever pass this thread is in: the start gate of a Task measures the Task itself."""
    before=getattr(HERE,"fresh",False)
    HERE.fresh=True
    try:
        yield
    finally:
        HERE.fresh=before


def carry(function):
    """`function`, to run on another thread as part of the pass this thread is in; it shares only while that pass is under way."""
    found=active()
    def run(*args,**kwargs):
        before=getattr(HERE,"pass_id",None)
        HERE.pass_id=found
        try:
            return function(*args,**kwargs)
        finally:
            HERE.pass_id=before
    return run


def during(function):
    """Run `function` as one selection pass: what it reads once is shared inside it, and nothing outlives it."""
    def run(*args,**kwargs):
        outer=getattr(HERE,"pass_id",None)
        mine=outer if outer in LIVE else uuid.uuid4().hex
        with GUARD:
            LIVE.add(mine)
        HERE.pass_id=mine
        try:
            return function(*args,**kwargs)
        finally:
            HERE.pass_id=outer
            if mine!=outer:
                with GUARD:
                    LIVE.discard(mine)
                    for table in (MEMO,LOCKS):
                        for key in [key for key in list(table) if key[0]==mine]:
                            table.pop(key,None)
    run.__wrapped__=function
    return run


def remember(what,binding,issue,answer):
    """Put `answer` in the pass's memo for what was just measured again."""
    mine=active()
    if mine:
        with GUARD:
            if mine in LIVE:
                MEMO[(mine,what,binding.get("slug"),issue)]=(time.time(),copy.deepcopy(answer))


def once(what,binding,issue,read,measure,*,clock=time.time,keep=None):
    """`measure()`, shared by the Tasks of one Requirement measured within FRESH seconds in one pass, when `read` is the process's
    own reader of GitHub; any other reader (a test's, a rehearsal's) is asked every time, and so is any thread outside the pass. An
    answer that failed (an exception, or `keep(answer)` false) is not kept."""
    from .tracker import query
    mine=active()
    if read is not query or not mine:
        return measure()
    key=(mine,what,binding.get("slug"),issue)
    with GUARD:
        turn=LOCKS.setdefault(key,threading.Lock())
    with turn:
        found=MEMO.get(key)
        if found and clock()-found[0]<FRESH:
            return copy.deepcopy(found[1])
        answer=measure()
        with GUARD:
            if mine not in LIVE:
                LOCKS.pop(key,None)     # the pass ended while this step measured: nothing is written under its id
            elif keep is None or keep(answer):
                MEMO[key]=(clock(),copy.deepcopy(answer))
        return answer


def project_view(binding,read):
    """The Project's own record (its id), asked of GitHub once in a pass: it is one answer for every Task and Requirement of the pass."""
    tracker=binding["project"]["tracker"]
    return once("project-view",binding,tracker["number"],read,
                lambda:read(["project","view",str(tracker["number"]),"--owner",tracker["owner"],"--format","json"]),
                keep=lambda found:isinstance(found,dict) and bool(found.get("id")))
