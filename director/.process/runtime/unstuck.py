"""The last resort: no Task stays stuck, whatever defect exists elsewhere in the kit.

wait_faults says every wait that outlived the bound of its place. This module ACTS on the waits that are the process's
own, by a fixed ladder for the kind of wait, using only operations the kit already has for the same purpose. A rung is
tried once per fault episode; the next rung comes after the bound of the wait (wait_faults.BOUNDS) has passed again
with the episode unchanged; every rung that changed the record is said once as "Unstuck: Task #N <rung>: <why>".

  process (a stop the process or the Governor holds; an unseated Task past its bound):
    1 reexamine       stop_rulings.reexamine (a Governor stop and a queued Task never go past this rung)
    2 fresh-worker    the exact refusal text goes to the next lead as a seatYields note (seat_yield.brief_note) and the
                      Task is resumed through the slot queue (owner_stop.resume) or its lead is stood down
    3 fresh-team      the team is stood down (seat_yield.give_up) and the Task is requeued at its stage from its last
                      accepted head; never for a Task that has a publication or a completion check
  There is no rung that returns a Task to plan, and none that drops a hold, a yield or a replacement count.
  queued: only when every seat is really free (reserved and replacing leads count as busy) at every pass of the whole
    bound, and the Task is the head of the slot queue; the one rung is reexamine, which never moves a queued Task.
  held: no rung; the broker owns its holds and writes them again, and unstuck never drops one.
  blocker (waits on Tasks): untouched while any blocker is under work; all blockers delivered -> the park is released;
    a blocker that is not under work and cannot start is said once; the dependent itself is never moved.
  question (waits on a product Question): untouched while its Alert is open; the Alert is raised again through
    question_alerts.ask_for otherwise. A Question answered and not applied is released through question_hold.release
    and nothing else. An owner stop is never on a ladder here.
  seated (a lead and no turn out past the bound): never while the lead's terminal works, and a terminal that cannot be
    read is "unknown": the Task is left alone.
  Never acted on: a Task with no team step owed (seat_yield.no_team_reason, e.g. waiting for its train), or at a stage
    the process takes itself (verify-task-completion, publish-task-pr, adjudicate*).

Safety: nothing here seats a lead; one rung per Task per pass; all state is `unstuck[issue]={episode,rung,at,spent,
free,capped}`, cleared when the place or stage changes or the fault ends; only a rung that changed the record counts,
and at CAP counted rungs in 24 hours the Task is left alone, said once; before acting the fault is read again on the
fresh journal state and must be the same; one Task's dirty data never stops the others."""
import json
import re
import sys

from .dispatch import check_epoch
from .journal import Conflict
from .seat_yield import fault
from .wait_faults import BOUNDS,one_line,question_done,record_of,seen_key

RUNGS=("reexamine","fresh-worker","fresh-team")
ROUNDS=2                 # full ladders a Task is given in DAY seconds
CAP=ROUNDS*len(RUNGS)    # rungs that changed the record, per Task, in DAY seconds
DAY=86400
QUESTION="re-alert"
FINISHED=("complete","done")
TAKEN=("verify-task-completion","publish-task-pr")      # stages the process takes itself
NEAR={"complete":1,"done":1,"verify-task-completion":1,"publish-task-pr":1,"adjudicate-delivery-gate":1,"qa":2,"conformance":2,
      "security":2,"completion":2,"development":3}
TOLD=set()               # failures already said, so that a pass that fails the same way says it once


def say(text):
    print(text,file=sys.stderr,flush=True)


def once(out,text):
    if text not in TOLD:
        TOLD.add(text)
        out(text)


def number(value,default=0):
    """A timestamp or count the record holds, or the default when it holds anything else."""
    return value if type(value) in (int,float) else default


def numbers_of(text):
    return [int(n) for n in re.findall(r"#(\d+)",str(text or ""))]


def entry_of(state,issue):
    return str(issue) not in state.get("tasks",{}) and str(issue) in state.get("migrationInventory",{})


def lead_of(state,issue):
    from .dispatch_wait import seated_lead
    return seated_lead(state,issue)


def delivered(state,issue):
    task=state.get("tasks",{}).get(str(issue)) or {}
    return str(issue) in state.get("landedTasks",{}) or task.get("stage") in FINISHED


def book_of(state):
    book=state.get("unstuck")
    return book if isinstance(book,dict) else {}


def fresh(spent,now):
    return [at for at in spent if type(at) in (int,float) and now-at<DAY] if isinstance(spent,list) else []


def skipped(state,row,now):
    """Whether the process owes this Task no team step or takes its step itself: it is never on a ladder."""
    stage=str(row.get("stage") or "")
    if stage in TAKEN or stage.startswith("adjudicate"):
        return True
    if row.get("place")=="parked":
        return False
    from .seat_yield import no_team_reason
    return bool(no_team_reason(state,row["issue"],now))


def busy_seats(state):
    """Every issue that holds a seat or is on its way to one: seated, reserved or replacing leads count as busy."""
    from .director import occupied_issues
    busy={issue for issue in occupied_issues(state,()) if type(issue) is int}
    for key in state.get("tasks",{}):
        if lead_of(state,key):
            busy.add(int(key))
    for action in state.get("actions",{}).values():
        if (action.get("stage")=="issue-team" and action.get("status") in ("reserved","launched","acknowledged")
                and action.get("epoch")==state.get("epoch") and type(action.get("issue")) is int):
            busy.add(action["issue"])
    return busy


def free_seat(state,rows,cap):
    return type(cap) is int and cap>=1 and len(busy_seats(state)|{row["issue"] for row in rows if row.get("place")=="seated"})<cap


def head_of_line(state,row,now):
    """A queued Task is acted on only when it is the head of the slot queue: a Task behind it cannot be seated before it."""
    if row.get("place")!="queued":
        return True
    from .director import slot_queue
    queue=slot_queue(state,now)
    return bool(queue) and queue[0]==row["issue"]


def queued_eligible(state,rows,now,cap):
    """The queued head whose fault clock may run: nothing owed it elsewhere and every seat really free now."""
    found=set()
    try:
        if not free_seat(state,rows,cap):
            return found
        for row in rows:
            if row.get("place")=="queued" and not skipped(state,row,now):
                try:
                    if head_of_line(state,row,now):
                        found.add(str(row["issue"]))
                except Exception:
                    continue
    except Exception:
        return set()
    return found


def kind_of(state,row,seen,now):
    """(ladder, kind, bound minutes, since) of a wait this module answers other than the process ladder, or None."""
    issue,who=row["issue"],str(row.get("who") or "")
    record=record_of(state,issue)
    own=record.get("ownerDecision") or {}
    since=row.get("since") if row.get("since") is not None else seen.get(seen_key(row))
    if row.get("place")=="seated" or who=="lead":
        from .seat_yield import last_change
        if not lead_of(state,issue):
            return None,None,None,None
        return "seated","seated",BOUNDS["unknown"],last_change(state,issue) or None
    if row.get("place")=="parked":
        if who.startswith("Task") or own.get("waitsOnTasks"):
            return "blocker","blocker",BOUNDS["unknown"],since
        if who.startswith("Question") or own.get("waitsOn"):
            if question_done(state,own):
                return "answered","answer-unapplied",BOUNDS["answer-unapplied"],since
            if who.startswith("Question"):
                return "question","owner-no-alert",BOUNDS["owner-no-alert"],since
            return None,None,None,None
        if who=="owner":
            return None,None,None,None
    return "process",None,None,None


def process_rungs(record):
    """The rungs a Task may be given: a Governor stop is only re-examined; a Task with a publication or a completion check
    is never stood down to a fresh team."""
    own=record.get("ownerDecision") or {}
    if own.get("governor") or own.get("waitsOnFiling"):
        return ("reexamine",)
    if record.get("publication") or record.get("completionCheck"):
        return RUNGS[:2]
    return RUNGS


def due_row(state,row,now,cap,seen,stamps):
    """A dict for a wait past its bound that has a ladder here, or None."""
    from .wait_faults import faults
    issue=row["issue"]
    record=record_of(state,issue)
    place=row.get("place")
    if place=="held" or skipped(state,row,now):
        return None
    ladder,kind,bound,since=kind_of(state,row,seen,now)
    if kind is None and ladder is None:
        return None
    if place=="queued":
        free=number((stamps.get(str(issue)) or {}).get("free"),None)
        if free is None or not head_of_line(state,row,now):
            return None
        ladder,kind,bound,since="process","queued",BOUNDS["queued"],free
        rungs=("reexamine",)
    elif ladder=="process":
        item=next((item for item in faults(state,[row],now,cap,seen) if item["kind"]!="ruled" and item["issue"]==issue),None)
        if item is None:
            return None
        kind,bound,since=item["kind"],item["bound"],now-item["minutes"]*60
        rungs=process_rungs(record)
    elif ladder=="seated":
        rungs=process_rungs(record)
    else:
        rungs=()
    if since is None or (now-number(since,now))//60<bound:
        return None
    return dict(row=row,ladder=ladder,kind=kind,bound=bound,minutes=int((now-number(since,now))//60),rungs=rungs)


def due_rows(state,rows,now,cap,seen,out=None):
    """[dict(row, ladder, kind, bound, minutes, rungs)] of every wait past its bound, nearest to merging first. One Task's
    dirty data skips that Task and is said once."""
    stamps=book_of(state)
    stamps={key:value for key,value in stamps.items() if isinstance(value,dict)}
    found=[]
    for row in rows:
        try:
            item=due_row(state,row,now,cap,seen,stamps)
        except Exception as error:
            if out:
                once(out,"Unstuck failed: Task #%s: %s"%(row.get("issue"),one_line("%s %s"%(fault(error),error),300)))
            continue
        if item:
            found.append(item)
    try:
        found.sort(key=lambda item:(nearness(state,item["row"]["issue"]),item["row"]["issue"]))
    except Exception:
        found.sort(key=lambda item:item["row"]["issue"])
    return found


def nearness(state,issue):
    """0 for a member of a train, then by how near the Task is to merging."""
    for job in (state.get("jobs") or {}).values():
        if isinstance(job,dict) and job.get("job")=="train-build" and issue in (job.get("issues") or []):
            return 0
    record=record_of(state,issue)
    return NEAR.get(str(record.get("stage") or record.get("next") or ""),4)


def episode_of(row):
    return "%s|%s|%s"%(row.get("place"),row.get("stage"),row.get("who"))


# ---- the rungs: each changes `state` as the kit's own operation does and returns what it did (a sentence); whether it
# changed the record at all is read from the journal state, not from what the rung says

def note(state,issue,record,text,now):
    """The exact refusal or finding, handed to the next lead through the brief the kit gives it (seat_yield.brief_note)."""
    from .seat_yield import mark
    rows=record.get("seatYields") or []
    record["seatYields"]=[*rows,dict(at=now,step="unstuck",mark=mark(state,issue),lead=None,kind="process",
                                     reason="unstuck: "+" ".join(str(text).split()))]


def exact_text(record):
    own=record.get("ownerDecision") or {}
    wait=record.get("dispatchWait") or {}
    return str(own.get("stopped") or own.get("reason") or wait.get("reason") or "").strip()


def requeue(state,issue,record,now,*,back=False):
    """Queue the Task for a seat. A Task already in the queue keeps its place; one that rests on a yield is not stamped."""
    from .seat_yield import resting
    if resting(state,issue,now):
        return
    if back or not record.get("slotWait"):
        record["slotWait"]=now


def own_stop(record):
    """The stop of a Task its owner, a Question or a blocking Task decides: no rung here resumes it."""
    own=record.get("ownerDecision") or {}
    return bool(own) and (own.get("waitsOn") or own.get("waitsOnTasks") or own.get("governor") or own.get("waitsOnFiling")
                          or not own.get("process"))


def rung_reexamine(ctx):
    state,issue,record,now=ctx["state"],ctx["issue"],ctx["record"],ctx["now"]
    if record.get("ownerDecision"):
        from .stop_rulings import reexamine
        return reexamine(state,issue,record,now,entry=entry_of(state,issue)) or "re-measured: nothing changed in the stop since it was judged"
    if record.get("dispatchWait"):
        return "its dispatch hold is the broker's and is left as it is"
    requeue(state,issue,record,now)
    return "its place in the slot queue is kept, stamped when it had none"


def rung_fresh_worker(ctx):
    state,issue,record,now=ctx["state"],ctx["issue"],ctx["record"],ctx["now"]
    text=exact_text(record)
    lead=lead_of(state,issue)
    if lead:
        from .seat_yield import give_up
        note(state,issue,record,text or ctx["why"],now)
        give_up(state,lead,text or ctx["why"],now,kind="process",cfg=ctx["cfg"])
        return "its lead is stood down and the Task is queued for a fresh lead, told: "+one_line(text or ctx["why"],200)
    if own_stop(record):
        return None
    from .seat_yield import resting
    stopped=bool(record.get("ownerDecision"))
    if not stopped and (record.get("slotWait") or resting(state,issue,now)):
        return None      # already in the queue, or resting on a yield: there is nothing here to give a fresh worker
    note(state,issue,record,text or ctx["why"],now)
    if entry_of(state,issue):
        from .owner_park import resume_turns
        record.pop("ownerDecision",None)
        resume_turns(state,issue,record)
        requeue(state,issue,record,now)
    elif stopped and record.get("stage")=="owner-decision":
        from .owner_stop import resume
        resume(state,issue,record,grant=5)
    else:
        requeue(state,issue,record,now)
    return "its next turn is given to a fresh worker, told: "+one_line(text or ctx["why"],200)


def rung_fresh_team(ctx):
    state,issue,record,now=ctx["state"],ctx["issue"],ctx["record"],ctx["now"]
    if record.get("publication") or record.get("completionCheck") or own_stop(record):
        return None
    lead=lead_of(state,issue)
    if lead:
        from .seat_yield import give_up
        give_up(state,lead,exact_text(record) or "the Task waited past its bound",now,kind="process",cfg=ctx["cfg"])
    if record.get("ownerDecision") and record.get("stage")=="owner-decision" and not entry_of(state,issue):
        from .owner_stop import resume
        resume(state,issue,record,grant=0)
    elif entry_of(state,issue):
        from .owner_park import resume_turns
        record.pop("ownerDecision",None)
        resume_turns(state,issue,record)
    from .owner_stop import recall_team
    recall_team(state,issue)
    requeue(state,issue,record,now,back=True)
    return "its team is stood down and a fresh team takes it at %s from its last accepted head"%record.get("stage",record.get("next"))


DO={"reexamine":rung_reexamine,"fresh-worker":rung_fresh_worker,"fresh-team":rung_fresh_team}


def seated_reexamine(ctx):
    return "its lead is left to the broker's own idle and stall handling first"


# ---- the pass

def write(store,snapshot,enabled,change):
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,snapshot["epoch"])
        if not enabled() or state["owner"]!=snapshot["owner"]:
            return False
        if change(state) is False:
            return False
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    return False


def live_row(state,issue,now):
    from .foresee import waiting
    for row in waiting(state,int(now)):
        if row["issue"]==issue:
            return row
    return None


def settle(state,key,now,*,episode=None,rung=None,counted=False):
    """The one record of a Task: `unstuck[key]={episode,rung,at,spent}`; spent (rungs that changed the record) is kept for
    the day's bound."""
    if not isinstance(state.get("unstuck"),dict):
        state["unstuck"]={}
    book=state["unstuck"]
    row=dict(book.get(key) or {}) if isinstance(book.get(key),dict) else {}
    spent=fresh(row.get("spent"),now)
    if rung is not None:
        if counted:
            spent=[*spent,now]
        row.update(episode=episode,rung=rung,at=now)
    else:
        row.pop("episode",None),row.pop("rung",None),row.pop("at",None)
    row["spent"]=spent
    if row.get("capped") is not None and (type(row["capped"]) not in (int,float) or now-row["capped"]>=DAY):
        row.pop("capped")
    if rung is None and not spent and not row.get("capped") and row.get("free") is None:
        book.pop(key,None)
    else:
        book[key]=row
    if not book:
        state.pop("unstuck",None)


def tidy(state,now,episodes,eligible):
    """Keep the book honest: a record whose Task moved on is cleared, a stale one expires after a day, the clock of a queued
    head runs only while every seat is free. Returns False when nothing changed."""
    before=json.dumps(state.get("unstuck"),sort_keys=True,default=str)
    book=state.get("unstuck")
    if book is not None and not isinstance(book,dict):
        state.pop("unstuck")
        book={}
    book=book or {}
    for key,row in sorted(book.items()):
        if not isinstance(row,dict):
            del book[key]
            continue
        if row.get("episode") is not None and episodes.get(key)!=row["episode"]:
            row.pop("episode",None),row.pop("rung",None),row.pop("at",None)
        if key not in eligible:
            row.pop("free",None)
        elif type(row.get("free")) not in (int,float):
            row["free"]=now
        if row.get("capped") is not None and (type(row["capped"]) not in (int,float) or now-row["capped"]>=DAY):
            row.pop("capped")
        if row.get("episode") is None and row.get("free") is None and not row.get("capped") and not fresh(row.get("spent"),now):
            del book[key]
    for key in sorted(eligible):
        if key not in book:
            book[key]=dict(free=now,spent=[])
    if book:
        state["unstuck"]=book
    else:
        state.pop("unstuck",None)
    if json.dumps(state.get("unstuck"),sort_keys=True,default=str)==before:
        return False


def run(cfg,store,enabled,*,rows,seen,now,cap,out=say,observe=None,read=None,queue=None,alert=None):
    """One pass. `rows` are foresee.waiting's. Returns the lines said."""
    snapshot=store.read()[1]
    if not snapshot:
        return []
    said=[]
    eligible=queued_eligible(snapshot,rows,now,cap)
    due=due_rows(snapshot,rows,now,cap,seen,out)
    book=book_of(snapshot)
    stamped={key for key in eligible if type((book.get(key) or {}).get("free") if isinstance(book.get(key),dict) else None) in (int,float)}
    if eligible-stamped or snapshot.get("unstuck") is not None:
        episodes={str(item["row"]["issue"]):episode_of(item["row"]) for item in due}
        try:
            write(store,snapshot,enabled,lambda state:tidy(state,now,episodes,eligible))
        except Exception as error:
            once(out,"Unstuck failed: "+one_line("%s %s"%(fault(error),error),300))
        snapshot=store.read()[1]
        due=due_rows(snapshot,rows,now,cap,seen,out)
    book=book_of(snapshot)
    for item in due:
        row=item["row"]
        issue=row["issue"]
        key=str(issue)
        rec=book.get(key) if isinstance(book.get(key),dict) else {}
        ep=episode_of(row)
        if rec.get("episode")==ep and now-number(rec.get("at"))<item["bound"]*60:
            continue
        try:
            line=step(cfg,store,enabled,snapshot,item,ep,rec,rows,seen,now,cap,observe,read,queue,alert,out)
        except Exception as error:
            line=None
            once(out,"Unstuck failed: Task #%d: %s"%(issue,one_line("%s %s"%(fault(error),error),300)))
            if item["ladder"] in ("process","seated"):
                try:
                    write(store,snapshot,enabled,lambda state,key=key,ep=ep,rec=rec:settle(
                        state,key,now,episode=ep,rung=min(len(RUNGS),number(rec.get("rung") if rec.get("episode")==ep else 0)+1)))
                except Exception:
                    pass
        if line:
            said.append(line)
            out(line)
        snapshot=store.read()[1]
        book=book_of(snapshot)
    return said


def step(cfg,store,enabled,snapshot,item,ep,rec,rows,seen,now,cap,observe,read,queue,alert,out):
    """One rung for one Task, or None when nothing is owed. Returns the line to say."""
    row,ladder,bound,minutes=item["row"],item["ladder"],item["bound"],item["minutes"]
    issue=row["issue"]
    key=str(issue)
    record=record_of(snapshot,issue)
    spent=fresh(rec.get("spent"),now)

    def same(state):
        """The fault read again on the journal as it is now (its dict), or None when it is not this fault any more."""
        fresh_row=live_row(state,issue,now)
        if fresh_row is None or episode_of(fresh_row)!=ep:
            return False
        again=[found for found in due_rows(state,[fresh_row],now,cap,seen) if found["row"]["issue"]==issue]
        return again[0] if again and again[0]["ladder"]==ladder else None
    if ladder=="question":
        if rec.get("episode")==ep:
            return None
        own=record.get("ownerDecision") or {}
        opened=(snapshot.get("questions") or {}).get(own.get("question")) if own.get("question") else None
        if isinstance(opened,dict) and opened.get("state")=="open":
            return None
        from .question_alerts import ask_for
        try:
            (alert or ask_for)(cfg,store,snapshot,own.get("waitsOn") or numbers_of(row.get("who")),read=read,queue=queue)
        except Exception as error:
            once(out,"Unstuck failed: Task #%d: %s"%(issue,one_line("%s %s"%(fault(error),error),300)))
            return None
        def asked(state):
            if not same(state):
                return False
            settle(state,key,now,episode=ep,rung=len(RUNGS))
        if not write(store,snapshot,enabled,asked):
            return None
        return "Unstuck: Task #%d %s: its Question has no open Alert, so the Alert is raised again"%(issue,QUESTION)
    if ladder=="answered":
        if rec.get("episode")==ep or entry_of(snapshot,issue) or not record.get("ownerDecision"):
            return None
        def release_answered(state):
            if not same(state):
                return False
            from .question_hold import release
            task=record_of(state,issue)
            release(state,issue,task,now)
            settle(state,key,now,episode=ep,rung=len(RUNGS),counted=True)
        try:
            if not write(store,snapshot,enabled,release_answered):
                return None
        except Exception as error:
            once(out,"Unstuck failed: Task #%d: %s"%(issue,one_line("%s %s"%(fault(error),error),300)))
            return None
        return "Unstuck: Task #%d answered: its Question is answered and not applied, so the hold is released"%issue
    if ladder=="blocker":
        return blocker_step(cfg,store,enabled,snapshot,row,ep,rec,rows,now,same,out)
    fingerprint=None
    if ladder=="seated":
        from .seat_yield import last_change
        fingerprint=last_change(snapshot,issue)
        lead=lead_of(snapshot,issue)
        if lead and live(cfg,snapshot,lead,observe) is not False:
            return None
        if lead and any(live(cfg,snapshot,turn,observe) is not False for turn in open_turns(snapshot,issue,lead)):
            return None
    if len(spent)>=CAP:
        if rec.get("capped") is not None and now-number(rec["capped"])<DAY:
            return None
        if not write(store,snapshot,enabled,lambda state:False if not same(state) else settle_capped(state,key,now,ep)):
            return None
        return "Unstuck: Task #%d capped: %d rungs changed its record in 24 hours and none moved it; nothing more is done until the day has passed"%(issue,len(spent))
    rungs=[name for name in RUNGS if name in item["rungs"]]
    if not rungs:
        return None
    done_rung=number(rec.get("rung")) if rec.get("episode")==ep else 0
    after=[name for name in rungs if RUNGS.index(name)+1>done_rung]
    name=(after or rungs)[0]
    next_rung=RUNGS.index(name)+1
    why="%s at %s for %d min, past its %d-min bound: %s"%(row.get("place"),row.get("stage") or "?",minutes,bound,one_line(row.get("reason"),300))
    done={}

    def change(state):
        again=same(state)
        if not again or name not in again["rungs"]:
            return False
        if ladder=="seated":
            from .seat_yield import last_change
            if last_change(state,issue)!=fingerprint:
                return False
        record=record_of(state,issue)
        ctx=dict(state=state,issue=issue,record=record,now=now,cfg=cfg,why=why)
        held=state.pop("unstuck",None)
        was=json.dumps(state,sort_keys=True,default=str)
        done["text"]=seated_reexamine(ctx) if ladder=="seated" and name=="reexamine" else DO[name](ctx)
        done["changed"]=json.dumps(state,sort_keys=True,default=str)!=was
        if held is not None:
            state["unstuck"]=held
        settle(state,key,now,episode=ep,rung=next_rung,counted=done["changed"])
    if not write(store,snapshot,enabled,change):
        return None
    if not done.get("changed") or not done.get("text"):
        return None
    return "Unstuck: Task #%d %s: %s"%(issue,name,done["text"])


def settle_capped(state,key,now,ep):
    settle(state,key,now)
    book=state.setdefault("unstuck",{})
    book.setdefault(key,dict(spent=[]))["capped"]=now


def open_turns(state,issue,lead):
    """The turns of this Task that are out besides its lead's own: a worker may work while its lead waits."""
    from .dispatch_wait import OPEN
    return [row for row in state.get("actions",{}).values() if row.get("issue")==issue and row.get("status") in OPEN
            and row.get("epoch")==state.get("epoch") and row.get("id")!=lead["id"] and row.get("stage")!="issue-team"]


def live(cfg,state,lead,observe):
    """Whether this lead's terminal works now: True or False; None when it cannot be read, which is unknown and never dead."""
    from .refused_handoff import working
    try:
        if observe is None:
            from .herdr import launch_info,worker_launch_parent
            info=launch_info(lead["id"],worker_launch_parent(state,lead["id"]),cfg["worktree"])
        else:
            info=observe(lead)
    except Exception:
        return None
    if not info:
        return None
    return working(lead,info)


def blocker_step(cfg,store,enabled,snapshot,row,ep,rec,rows,now,same,out):
    issue=row["issue"]
    key=str(issue)
    if rec.get("episode")==ep:
        return None
    own=record_of(snapshot,issue).get("ownerDecision") or {}
    blockers=own.get("waitsOnTasks") or numbers_of(row.get("who"))
    underway={r["issue"] for r in rows}
    waiting=[n for n in blockers if not delivered(snapshot,n)]
    if not blockers:
        return None
    if any(n in underway for n in waiting):
        # a blocker that is under work: it is moving, or it is faulted and its own ladder runs
        return None
    if not waiting:
        if entry_of(snapshot,issue):
            return None
        def release_parked(state):
            if not same(state):
                return False
            record=record_of(state,issue)
            if record.get("ownerDecision",{}).get("waitsOnTasks"):
                from .question_hold import release
                release(state,issue,record,now)
            settle(state,key,now,episode=ep,rung=1,counted=True)
        try:
            if not write(store,snapshot,enabled,release_parked):
                return None
        except Exception as error:
            once(out,"Unstuck failed: Task #%d: %s"%(issue,one_line("%s %s"%(fault(error),error),300)))
            return None
        return "Unstuck: Task #%d blocker: every Task it waited on is delivered, so the park is released"%issue
    from .seat_yield import no_team_reason
    reasons=[]
    for n in waiting:
        record=record_of(snapshot,n)
        wait=(record.get("dispatchWait") or {}).get("reason")
        reasons.append("#%d, which cannot start: %s"%(n,one_line(wait or no_team_reason(snapshot,n,now) or "it is in no queue and has no team step owed",200)))
    if not write(store,snapshot,enabled,lambda state:settle(state,key,now,episode=ep,rung=1) if same(state) else False):
        return None
    return "Unstuck: Task #%d waits on %s"%(issue,"; ".join(reasons))
