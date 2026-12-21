"""The last resort for waits that have no other owner: three actions only, each using an operation the kit already has.

wait_faults says every wait that outlived the bound of its place. This module acts on three of them and on nothing else:

  1 reexamine   a stop the process or the Governor holds (a parked Task whose `who` is the process): stop_rulings.reexamine,
                the kit's own re-measure of a defect hold. Nothing is resumed, no turn is granted, no team is stood down.
  2 blocker     a Task parked on other Tasks that are not under work and cannot start is said once ("waits on #N, which
                cannot start"). The kit's own hold_on_tasks releases the dependent when the blocker lands; nothing here does.
  3 question    a Task parked on a product Question whose Alert is not open: the Alert is raised again through
                question_alerts.ask_for. A failed read is tried again at the next pass.

Never acted on: a Task at a seat, queued, resting, held or unseated (seat_yield and idle_worker own the seats, the broker
owns its holds), a Task that waits for its train or takes no team step, a stage the process takes itself, a stop its owner
decides. No rung returns a Task to plan, drops a hold, a yield or a replacement count, or writes to seatYields.

State is `unstuck[issue]={episode,rung,at,spent,capped}`, written only when a rung changed the record or a line was said, and
cleared when the place or stage changes or the fault ends; at CAP counted rungs in 24 hours the Task is left alone, said once;
the fault is read again on the fresh journal state before acting; one Task's dirty data never stops the others."""
import json
import re
import sys

from .dispatch import check_epoch
from .journal import Conflict
from .seat_yield import fault
from .wait_faults import BOUNDS,one_line,question_done,record_of,seen_key

RUNGS=("reexamine",)
CAP=6                    # rungs that changed the record, per Task, in DAY seconds
DAY=86400
QUESTION="re-alert"
FINISHED=("complete","done")
TAKEN=("verify-task-completion","publish-task-pr")      # stages the process takes itself
NEAR={"complete":1,"done":1,"verify-task-completion":1,"publish-task-pr":1,"adjudicate-delivery-gate":1,"qa":2,"conformance":2,
      "security":2,"completion":2,"development":3}
TOLD=set()               # failures already said, so that a pass that fails the same way says it once
TRIED={}                 # (issue, episode) -> when a re-examination last found nothing to change; memory only, never journaled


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


def open_blocker(state,issue):
    """Whether this blocker is still to be delivered: neither landed nor finished."""
    task=state.get("tasks",{}).get(str(issue)) or {}
    return str(issue) not in (state.get("landedTasks") or {}) and task.get("stage") not in FINISHED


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
    from .seat_yield import no_team_reason
    return row.get("place")!="parked" and bool(no_team_reason(state,row["issue"],now))


def kind_of(state,row,seen):
    """(ladder, kind, bound minutes, since) of a parked wait this module answers, or None."""
    if row.get("place")!="parked":
        return None
    who=str(row.get("who") or "")
    own=record_of(state,row["issue"]).get("ownerDecision")
    if not isinstance(own,dict):
        return None
    since=row.get("since") if row.get("since") is not None else seen.get(seen_key(row))
    if who.startswith("Task") or own.get("waitsOnTasks"):
        return "blocker","blocker",BOUNDS["unknown"],since
    if who.startswith("Question") or own.get("waitsOn"):
        if who.startswith("Question") and not question_done(state,own):
            return "question","owner-no-alert",BOUNDS["owner-no-alert"],since
        return None
    if who=="process":
        return "process",None,None,None
    return None


def due_row(state,row,now,cap,seen):
    """A dict for a wait past its bound that has an action here, or None."""
    from .wait_faults import faults
    issue=row["issue"]
    if skipped(state,row,now):
        return None
    picked=kind_of(state,row,seen)
    if picked is None:
        return None
    ladder,kind,bound,since=picked
    if ladder=="process":
        item=next((item for item in faults(state,[row],now,cap,seen) if item["kind"]!="ruled" and item["issue"]==issue),None)
        if item is None:
            return None
        kind,bound,since=item["kind"],item["bound"],now-item["minutes"]*60
    if since is None or (now-number(since,now))//60<bound:
        return None
    return dict(row=row,ladder=ladder,kind=kind,bound=bound,minutes=int((now-number(since,now))//60))


def due_rows(state,rows,now,cap,seen,out=None):
    """[dict(row, ladder, kind, bound, minutes)] of every wait past its bound, nearest to merging first. One Task's dirty data
    skips that Task and is said once."""
    found=[]
    for row in rows:
        try:
            item=due_row(state,row,now,cap,seen)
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


def rung_reexamine(ctx):
    state,issue,record,now=ctx["state"],ctx["issue"],ctx["record"],ctx["now"]
    if not isinstance(record.get("ownerDecision"),dict):
        return None
    from .stop_rulings import reexamine
    return reexamine(state,issue,record,now,entry=entry_of(state,issue))


DO={"reexamine":rung_reexamine}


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


def settle(state,key,now,*,episode,counted=False):
    """The one record of a Task: `unstuck[key]={episode,rung,at,spent}`; spent (rungs that changed the record) is kept for the
    day's bound."""
    if not isinstance(state.get("unstuck"),dict):
        state["unstuck"]={}
    book=state["unstuck"]
    row=dict(book.get(key) or {}) if isinstance(book.get(key),dict) else {}
    spent=fresh(row.get("spent"),now)
    row.update(episode=episode,rung=1,at=now,spent=[*spent,now] if counted else spent)
    book[key]=row


def tidy(state,now,episodes):
    """Keep the book honest: a record whose Task moved on is cleared and a stale one expires after a day. Returns False when
    nothing changed."""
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
        if row.get("capped") is not None and (type(row["capped"]) not in (int,float) or now-row["capped"]>=DAY):
            row.pop("capped")
        if row.get("episode") is None and not row.get("capped") and not fresh(row.get("spent"),now):
            del book[key]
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
    due=due_rows(snapshot,rows,now,cap,seen,out)
    if snapshot.get("unstuck") is not None:
        episodes={str(item["row"]["issue"]):episode_of(item["row"]) for item in due}
        try:
            if write(store,snapshot,enabled,lambda state:tidy(state,now,episodes)):
                snapshot=store.read()[1]
        except Exception as error:
            once(out,"Unstuck failed: "+one_line("%s %s"%(fault(error),error),300))
    for gone in [key for key in TRIED if str(key[0]) not in {str(item["row"]["issue"]) for item in due}]:
        TRIED.pop(gone)
    book=book_of(snapshot)
    for item in due:
        row=item["row"]
        issue=row["issue"]
        rec=book.get(str(issue)) if isinstance(book.get(str(issue)),dict) else {}
        ep=episode_of(row)
        if rec.get("episode")==ep and now-number(rec.get("at"))<item["bound"]*60:
            continue
        if now-number(TRIED.get((issue,ep)),-DAY)<item["bound"]*60:
            continue
        try:
            line=step(cfg,store,enabled,snapshot,item,ep,rec,rows,seen,now,cap,read,queue,alert,out)
        except Exception as error:
            line=None
            once(out,"Unstuck failed: Task #%d: %s"%(issue,one_line("%s %s"%(fault(error),error),300)))
        if line:
            said.append(line)
            out(line)
        snapshot=store.read()[1]
        book=book_of(snapshot)
    return said


def step(cfg,store,enabled,snapshot,item,ep,rec,rows,seen,now,cap,read,queue,alert,out):
    """One action for one Task, or None when nothing is owed. Returns the line to say."""
    row,ladder,bound,minutes=item["row"],item["ladder"],item["bound"],item["minutes"]
    issue=row["issue"]
    key=str(issue)
    record=record_of(snapshot,issue)

    def same(state):
        """The fault read again on the journal as it is now (its dict), or None when it is not this fault any more."""
        fresh_row=live_row(state,issue,now)
        if fresh_row is None or episode_of(fresh_row)!=ep:
            return None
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
        if not write(store,snapshot,enabled,lambda state:settle(state,key,now,episode=ep) if same(state) else False):
            return None
        return "Unstuck: Task #%d %s: its Question has no open Alert, so the Alert is raised again"%(issue,QUESTION)
    if ladder=="blocker":
        return blocker_step(store,enabled,snapshot,row,ep,rec,rows,now,same,out)
    spent=fresh(rec.get("spent"),now)
    if len(spent)>=CAP:
        once(out,"Unstuck: Task #%d capped: %d rungs changed its record in 24 hours; nothing more is done until the day has passed"%(issue,len(spent)))
        return None
    done={}

    def change(state):
        if not same(state):
            return False
        ctx=dict(state=state,issue=issue,record=record_of(state,issue),now=now,cfg=cfg)
        held=state.pop("unstuck",None)
        was=json.dumps(state,sort_keys=True,default=str)
        done["text"]=rung_reexamine(ctx)
        done["changed"]=json.dumps(state,sort_keys=True,default=str)!=was
        if held is not None:
            state["unstuck"]=held
        if not done["changed"]:
            return False
        settle(state,key,now,episode=ep,counted=True)
    wrote=write(store,snapshot,enabled,change)
    if not wrote:
        if not done or not done.get("changed"):
            TRIED[(issue,ep)]=now
        return None
    return "Unstuck: Task #%d reexamine: %s"%(issue,done["text"])


def blocker_step(store,enabled,snapshot,row,ep,rec,rows,now,same,out):
    issue=row["issue"]
    key=str(issue)
    if rec.get("episode")==ep:
        return None
    own=record_of(snapshot,issue).get("ownerDecision") or {}
    blockers=own.get("waitsOnTasks") or numbers_of(row.get("who"))
    underway={r["issue"] for r in rows}
    waiting=[n for n in blockers if open_blocker(snapshot,n)]
    if not waiting or any(n in underway for n in waiting):
        return None      # delivered: the kit's own hold_on_tasks releases it; under work: it is moving or its own ladder runs
    from .seat_yield import no_team_reason
    reasons=[]
    for n in waiting:
        record=record_of(snapshot,n)
        wait=(record.get("dispatchWait") or {}).get("reason")
        reasons.append("#%d, which cannot start: %s"%(n,one_line(wait or no_team_reason(snapshot,n,now) or "it is in no queue and has no team step owed",200)))
    if not write(store,snapshot,enabled,lambda state:settle(state,key,now,episode=ep) if same(state) else False):
        return None
    return "Unstuck: Task #%d waits on %s"%(issue,"; ".join(reasons))
