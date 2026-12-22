"""Wait faults: the process says when a wait has outlived its bound. Detection and reporting only: nothing here recovers
a wait, changes a routing, admission, seat or stop decision, or writes the journal. The rows are the ones the
`under-work` reading already holds (foresee.waiting), and the facts are the ones already in the record.

A fault is said once on stderr and again every REPEAT minutes while it lasts; when it clears, once. What was said
is kept in memory and in a small JSON file beside the broker's other files (`<witness>.wait-faults.json`), the only
thing this module writes, so a restart does not say everything again."""
import json,os,sys,threading,time
from pathlib import Path

from .owner_stop import OwnerStops
from .seat_yield import fault

# Bounds in minutes by kind of wait.
BOUNDS={
    "queued":10,           # head of the slot queue while a seat has been free, continuously, for the whole bound
    "process-step":30,     # the process owns the step: publish, verify, adjudicate, criterion write, admission
    "process-repair":30,   # held for process repair, or waiting for the Governor on a process defect
    "hosted-checks":45,    # hosted checks or the train are pending
    "owner-no-alert":5,    # waits for the owner and no live Alert is recorded for it
    "answer-unapplied":15, # a Question is answered or closed and its answer is not applied
    "lead-unmoved":30,     # a lead is seated for a team step the Task owes, and no turn has come out of it
    "unknown":60,
    "governor-case-unsettled":30,  # a Governor case waits to be tried again behind another case of the Task that is not settled
}
RULED_AT=3          # rulings of the Governor on one stop receipt that are one too many
REPEAT=30           # minutes between two sayings of the same fault
EVERY=60            # seconds between two checks


def say(text):
    print(text,file=sys.stderr,flush=True)


def one_line(text,size=240):
    return " ".join(str(text or "").split())[:size]


def record_of(state,issue):
    return state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue)) or {}


def question_done(state,own):
    """Whether every Question the Task waits on is answered or closed, as the journal records its row."""
    numbers=own.get("waitsOn") or []
    rows=[row for row in state.get("productQuestions",{}).values() if row.get("number") in numbers]
    return bool(rows) and all(row.get("status") in ("answered","closed") or row.get("applied") for row in rows)


def lead_unmoved(row,record,state):
    """Whether a seated lead holds a Task at its completion step, owed a team step, with no turn out and none begun."""
    from .seat_yield import no_team_reason
    issue=row["issue"]
    if record.get("stage")!="verify-task-completion" or record.get("active") or no_team_reason(state,issue):
        return False
    return not any(a.get("issue")==issue and a.get("stage")!="issue-team" and a.get("status") in ("reserved","launched","acknowledged")
                   for a in state.get("actions",{}).values())


def classify(row,record,state,seated,cap):
    """(kind, bound in minutes) of the wait a row stands in, or None for a wait that is legitimate and has no bound."""
    who,place,low=str(row.get("who") or ""),row.get("place"),str(row.get("reason") or "").lower()
    own=record.get("ownerDecision") or {}
    if place=="claimant-wait":
        # Waiting for the earlier claimant of its files, which moves (seated or launchable in the queue): no fault of its
        # own. If that Task does not take the seat, the queued bound names it.
        return None
    if place=="seated" or who=="lead" or who.startswith("Task"):
        return ("lead-unmoved",BOUNDS["lead-unmoved"]) if place=="seated" and lead_unmoved(row,record,state) else None
    if who.startswith("Question"):
        return ("answer-unapplied",BOUNDS["answer-unapplied"]) if question_done(state,own) else None
    if who=="owner":
        return None if own.get("question") else ("owner-no-alert",BOUNDS["owner-no-alert"])
    if place=="queued":
        return ("queued",BOUNDS["queued"]) if cap else None
    if place=="unseated" and low.startswith("waits for a free seat"):
        return None   # every seat is taken: a wait on the seats, which selection serves when one is free
    if "being applied by the process" in low:
        return "answer-unapplied",BOUNDS["answer-unapplied"]
    if "hosted check" in low or "hosted validation" in low or "train" in low:
        return "hosted-checks",BOUNDS["hosted-checks"]
    if own.get("defect") or "process repair" in low or "process defect" in low:
        return "process-repair",BOUNDS["process-repair"]
    if place in ("parked","held") or row.get("stage") in ("publish-task-pr","verify-task-completion","adjudicate-delivery-gate",
                                                          "await-admission","criterion","parked","returned"):
        return ("unknown",BOUNDS["unknown"]) if own.get("governor") else ("process-step",BOUNDS["process-step"])
    return "unknown",BOUNDS["unknown"]


def ruled_counts(task):
    """{stop receipt: rulings of the Governor on it}, an outage or a retry not counted."""
    found={}
    for row in task.get("governorRulings",[]) or []:
        if not isinstance(row,dict) or row.get("stage")!="stop" or row.get("outage") or row.get("retry"):
            continue
        case=str(row.get("case",""))
        if case.count("/")>=3:
            found[case.rsplit("/",1)[0]]=found.get(case.rsplit("/",1)[0],0)+1
    return found


TOLD=set()


def free_since(state,rows,now,cap,free):
    """Keeps in `free` ({issue: the first pass that saw a free seat while the Task headed the queue}) and returns it. A seat
    taken, or a Task that is not the head, ends the clock. Memory only: with no `free` no queued row is ever a fault."""
    if free is None:
        return {}
    queued=[row["issue"] for row in rows if row.get("place")=="queued"]
    head=None
    open_seat=False
    try:
        if queued and type(cap) is int and cap>=1:
            from .director import slot_queue
            from .foresee import clean,seats_taken
            tidy=clean(state)[0]
            open_seat=seats_taken(tidy)<cap
            line=[issue for issue in slot_queue(tidy,now) if issue in queued]
            head=line[0] if line else None
    except Exception:
        head,open_seat=None,False
    for issue in list(free):
        if issue!=head or not open_seat:
            free.pop(issue)
    if head is not None and open_seat:
        free.setdefault(head,now)
    return free


def faults(state,rows,now,cap=None,seen=None,free=None):
    """The waits past their bound: dicts with key, issue, kind, place, stage, minutes, bound, reason, text. It reads `state`
    and `rows`, and keeps `free` (see free_since) when it is given. `seen` gives the first time a row with no `since` was
    seen. A row it cannot read is said once and left out."""
    seen=seen or {}
    seated=sum(1 for row in rows if row.get("place")=="seated")
    free=free_since(state,rows,now,cap,free)
    found=[]
    for row in rows:
        try:
            found+=row_faults(state,row,now,cap,seen,seated,free)
        except Exception as error:
            text="Wait fault check: Task #%s is left out: %s"%(row.get("issue"),one_line("%s %s"%(fault(error),error),200))
            if text not in TOLD:
                TOLD.add(text)
                say(text)
    found+=seat_faults(state,now,seen)
    found+=claim_faults(state,rows,now)
    from .queue_first import faults as queue_faults
    found+=queue_faults(state,rows,now,cap)
    try:
        from .undelivered import faults as undelivered_faults
        found+=undelivered_faults(state,now)
    except (AttributeError,KeyError,TypeError,ValueError) as error:
        text="Wait fault check: the Requirement turns no worker delivered are left out: %s"%one_line(error,200)
        if text not in TOLD:
            TOLD.add(text)
            say(text)
    from .coverage_wait import hung_faults
    found+=hung_faults(now)
    found+=assessment_faults(state)
    found+=unsettled_faults(state,now,seen)
    return found


def unsettled_key(issue,blocking):
    return "governor-case|%s|%s"%(issue,blocking)


def unsettled_faults(state,now,seen):
    """A Governor case that waits to be tried again behind another case of the Task that is not settled, for 30 minutes
    (`seen` holds when the wait was first seen, under unsettled_key). Said until the other case settles."""
    from .governor import unsettled_waits
    found=[]
    try:
        waits=unsettled_waits(state)
    except (AttributeError,KeyError,TypeError,ValueError):
        return found
    for issue,blocking in waits:
        since=seen.get(unsettled_key(issue,blocking))
        if since is None or now-since<BOUNDS["governor-case-unsettled"]*60:
            continue
        text="Task #%s: its Governor case waits for its earlier case %s to settle (%d min)"%(issue,blocking,int((now-since)//60))
        found.append(dict(key="%s|governor-case-unsettled|%s"%(issue,blocking),issue=issue,kind="governor-case-unsettled",place="governor",
                          stage=record_of(state,issue).get("stage"),minutes=int((now-since)//60),bound=BOUNDS["governor-case-unsettled"],
                          blocking=blocking,reason=text,text="Wait fault: "+text,cleared="Wait fault cleared: "+text))
    return found


def assessment_faults(state):
    """A project job whose architect turns, round after round, ended without an assessment (metadataFault on the job): said
    on every reading until a turn delivers. The job tries again after its own growing wait; nothing here recovers it."""
    found=[]
    for slot,job in (state.get("jobs") or {}).items():
        held=job.get("metadataFault") if isinstance(job,dict) and job.get("state")=="checking-publication" else None
        if not isinstance(held,dict):
            continue
        text="%s: %s assessment turns ended without an assessment (round %s): %s; the next round starts at %s"%(
            held.get("label") or slot,held.get("count"),held.get("round"),held.get("dispositions"),held.get("at"))
        found.append(dict(key="%s|assessment-undelivered"%slot,issue=None,kind="assessment-undelivered",place="job",stage="metadata",
                          minutes=0,bound=0,reason=text,text="Wait fault: "+text,cleared="Wait fault cleared: "+text))
    return found


def claim_faults(state,rows,now):
    """A Task that waits for the files of a claimant that has not moved for 30 minutes (seat_chain.stalled_claims): said once, naming both
    and the claimant's own wait. A claimant that cannot start holds no files (seat_chain.can_hold), so the files have passed by then."""
    from .seat_chain import stalled_claims
    found=[]
    try:
        stalled=stalled_claims(state,int(now))
    except (AttributeError,KeyError,TypeError,ValueError):
        return found
    for waiter,claimant,minutes in stalled:
        own=next((one_line(row.get("reason")) for row in rows if row.get("issue")==claimant),"") or "no wait is recorded for it"
        text="Task #%d waits for the files of Task #%d, which has not moved for %d min (its own wait: %s)"%(waiter,claimant,minutes,own)
        found.append(dict(key="%d|claimant-unmoved|%d"%(waiter,claimant),issue=waiter,kind="claimant-unmoved",place="claimant-wait",
                          stage=record_of(state,waiter).get("stage"),minutes=minutes,bound=30,reason=text,text="Wait fault: "+text,
                          cleared="Wait fault cleared: "+text))
    return found


def seat_faults(state,now,seen):
    """A seat held by a Task that cannot work (it waits on a Task that is undelivered), for more than one pass. `seen` holds
    when each was first seen under its key `blocked|<Task>`."""
    from .blocked_seat import seated_faults
    found=[]
    try:
        rows=seated_faults(state)
    except (AttributeError,KeyError,TypeError,ValueError):
        return found
    for issue,numbers in rows:
        since=seen.get("blocked|%d"%issue)
        if since is None or now-since<EVERY:
            continue
        names=", ".join("#%d"%n for n in numbers)
        text="seat held by a Task that cannot work: Task #%d waits for Task %s, which must be delivered first"%(issue,names)
        found.append(dict(key="%d|blocked-seat"%issue,issue=issue,kind="blocked-seat",place="seated",stage=record_of(state,issue).get("stage"),
                          minutes=int((now-since)//60),bound=1,reason=text,text="Wait fault: "+text,cleared="Wait fault cleared: "+text))
    return found


def row_faults(state,row,now,cap,seen,seated,free):
    found=[]
    issue=row["issue"]
    record=record_of(state,issue)
    kind=classify(row,record,state,seated,cap)
    since=row.get("since") if row.get("since") is not None else seen.get(seen_key(row))
    if kind and kind[0]=="queued":
        since=free.get(issue)
    if kind and kind[0]=="lead-unmoved":
        from .seat_yield import last_change
        since=last_change(state,issue) or None
    if kind and since is not None:
        minutes=int((now-since)//60)
        if minutes>=kind[1]:
            reason=one_line(row.get("reason"))
            head="Task #%d %s at %s for %d min, past its %d-min bound: %s"%(issue,row.get("place"),row.get("stage") or "?",minutes,kind[1],reason)
            found.append(dict(key="%d|%s"%(issue,kind[0]),issue=issue,kind=kind[0],place=row.get("place"),stage=row.get("stage"),
                              minutes=minutes,bound=kind[1],reason=reason,text="Wait fault: "+head,cleared="Wait fault cleared: "+head))
    own=record.get("ownerDecision") or {}
    current="stop/task/%s"%(own.get("asked") or own.get("receipt")) if row.get("place")=="parked" and own else None
    for receipt,count in sorted(ruled_counts(record).items()):
        # Only the stop the Task stands at now: an earlier stop that was settled and ruled on again is history.
        if count>=RULED_AT and receipt==current:
            found.append(dict(key="%d|ruled|%s"%(issue,receipt),issue=issue,kind="ruled",place=row.get("place"),stage=row.get("stage"),
                              minutes=0,bound=0,reason=receipt,count=count,
                              text="Wait fault: Task #%d has been ruled on %d times for the same stop"%(issue,count),
                              cleared="Wait fault cleared: Task #%d has been ruled on %d times for the same stop"%(issue,count)))
    return found


def seen_key(row):
    return "%s|%s|%s"%(row["issue"],row.get("place"),row.get("who"))


def session_cap(cfg):
    """The project's seat cap from the settings files, or None when it cannot be read. No terminal is asked."""
    from .config import project_binding
    from .settings import shared_settings
    cap=project_binding(cfg["worktree"])["project"].get("director",{}).get("settings",{}).get("sessionCap")
    if cap is None:
        cap=shared_settings()["director"]["settings"]["sessionCap"]
    return cap if type(cap) is int and cap>=1 else None


class WaitFaults(OwnerStops):
    """Every minute, on its own thread: say the waits past their bound, again every REPEAT minutes, and when they clear."""

    def __init__(self,cfg,store,enabled,*,clock=time.monotonic,work=None,wall=time.time,cap=None,out=None):
        super().__init__(cfg,store,enabled,clock=clock,work=work)
        self.wall,self.cap,self.out=wall,cap or (lambda:session_cap(cfg)),out or say
        self.said,self.seen,self.failed,self.loaded={},{},set(),False
        self.free={}
        self.path=Path(cfg["witness"]).with_suffix(".wait-faults.json")

    def poll(self):
        before=self.due
        super().poll()
        if self.due!=before:
            self.due=self.clock()+EVERY

    def run(self):
        try:
            self.work()
        except Exception as error:
            text=one_line("%s %s"%(fault(error),error),300)
            if text not in self.failed:
                self.failed.add(text)
                self.out("Wait fault check failed: "+text)

    def load(self):
        if self.loaded:
            return
        self.loaded=True
        try:
            held=json.loads(self.path.read_text())
            self.said={key:dict(value) for key,value in held.get("said",{}).items()}
            self.seen={key:float(value) for key,value in held.get("seen",{}).items()}
        except (OSError,ValueError,AttributeError,TypeError):
            self.said,self.seen={},{}

    def save(self):
        body=json.dumps(dict(said=self.said,seen=self.seen),sort_keys=True)
        try:
            if self.path.exists() and self.path.read_text()==body:
                return
        except OSError:
            pass
        tmp=self.path.with_name(self.path.name+".%d.tmp"%os.getpid())
        tmp.write_text(body)
        os.replace(tmp,self.path)

    def sweep(self):
        from .foresee import waiting
        if not self.enabled():
            return
        _,state=self.store.read()
        if not state or (state.get("owner") or {}).get("machine")!=self.cfg["machine"]:
            return
        self.load()
        now=self.wall()
        try:
            cap=self.cap()
        except Exception:
            cap=None
        rows=waiting(state,int(now),cap)
        from .blocked_seat import seated_faults
        from .governor import unsettled_waits
        keys={seen_key(row) for row in rows}|{"blocked|%d"%issue for issue,_ in seated_faults(state)}
        try:
            keys|={unsettled_key(issue,blocking) for issue,blocking in unsettled_waits(state)}
        except (AttributeError,KeyError,TypeError,ValueError):
            pass
        self.seen={key:value for key,value in self.seen.items() if key in keys}
        for row in rows:
            if row.get("since") is None:
                self.seen.setdefault(seen_key(row),now)
        for key in keys:
            if key.startswith(("blocked|","governor-case|")):
                self.seen.setdefault(key,now)
        current={fault["key"]:fault for fault in faults(state,rows,now,cap,self.seen,self.free)}
        for key,fault in sorted(current.items()):
            if key not in self.said or now-self.said[key]["at"]>=REPEAT*60:
                self.out(fault["text"])
                self.said[key]=dict(at=now,cleared=fault["cleared"])
        for key in sorted(set(self.said)-set(current)):
            self.out(self.said.pop(key)["cleared"])
        self.save()
