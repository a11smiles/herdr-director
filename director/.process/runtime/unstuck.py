"""The last resort: no Task stays stuck, whatever defect exists elsewhere in the kit.

wait_faults says every wait that outlived the bound of its place. This module ACTS on each of them, by a fixed ladder
for the kind of wait, using only operations the kit already has for the same purpose. A rung is tried once per
fault episode; the next rung comes after the bound of the wait (wait_faults.BOUNDS) has passed again with the
episode unchanged; every rung is said once as "Unstuck: Task #N <rung>: <why>".

  process (who the process; parked for repair or the Governor; held; queued/resting/unseated past bound):
    1 reexamine       stop_rulings.reexamine (or dispatch_wait.release / a fresh queue stamp / question_hold.release)
    2 fresh-worker    the exact refusal text goes to the next lead as a seatYields note (seat_yield.brief_note) and the
                      Task is resumed through the slot queue (owner_stop.resume): the refused turn's count is gone with it
    3 fresh-team      the team is stood down (seat_yield.give_up) and the Task is requeued at its stage from its
                      last accepted head: the holds, yields and refusals recorded on it are dropped
    4 restart-at-plan the Task returns to plan keeping its branch, pull request and delivered commits, with a note of
                      everything tried (operational.draft_brief); an existing pull request is resumed with its turns
                      and measured again at its current head (owner_park.resume_turns)
  blocker (waits on Tasks): untouched while any blocker is under work (its own ladder runs when it is faulted); all
    blockers delivered -> the park is released; a blocker that is not under work and cannot start is said once and its
    dispatch hold is released and read again; the dependent itself is never moved.
  question (waits on a product Question): untouched while its Alert is open; the Alert is raised again through
    question_alerts.ask_for otherwise. The only outcome that faces the owner.
  seated (a lead and no turn out past the bound): never while the lead's terminal works; the broker's idle and stall
    handling is rung 1, then fresh-worker, fresh-team and restart-at-plan.

Safety: nothing here seats a lead (every rung leaves the Task in the slot queue, so the seat cap cannot be passed);
one rung per Task per pass; all state is `unstuck[issue]={episode,rung,at,spent}`, cleared when the place or stage
changes or the fault ends; at most ROUNDS full ladders per Task in 24 hours, after which the Task is restarted at plan
once and left alone until the window has passed; an exception inside a rung is logged and counts as that rung tried."""
import hashlib
import re
import sys
import time

from .authority import canonical
from .dispatch import check_epoch
from .journal import Conflict
from .seat_yield import fault
from .wait_faults import BOUNDS,one_line,question_done,record_of,seen_key

RUNGS=("reexamine","fresh-worker","fresh-team","restart-at-plan")
ROUNDS=2                 # full ladders a Task is given in DAY seconds
DAY=86400
QUESTION="re-alert"
FINISHED=("complete","done")
NEAR={"complete":1,"done":1,"verify-task-completion":1,"publish-task-pr":1,"adjudicate-delivery-gate":1,"qa":2,"conformance":2,
      "security":2,"completion":2,"development":3}


def say(text):
    print(text,file=sys.stderr,flush=True)


def numbers_of(text):
    return [int(n) for n in re.findall(r"#(\d+)",str(text or ""))]


def entry_of(state,issue):
    return str(issue) not in state.get("tasks",{}) and str(issue) in state.get("migrationInventory",{})


def lead_of(state,issue):
    from .dispatch_wait import seated_lead
    return seated_lead(state,issue)


def delivered(state,number):
    task=state.get("tasks",{}).get(str(number)) or {}
    return str(number) in state.get("landedTasks",{}) or task.get("stage") in FINISHED


def kind_of(state,row,seen,cap,now):
    """(ladder, kind, bound minutes, since) of a wait that has no bound of its own in wait_faults, or the ladder wait_faults
    classifies it in; None for a wait that is legitimate."""
    issue,who=row["issue"],str(row.get("who") or "")
    record=record_of(state,issue)
    since=row.get("since") if row.get("since") is not None else seen.get(seen_key(row))
    if row.get("place")=="seated" or who=="lead":
        from .seat_yield import last_change
        if not lead_of(state,issue):
            return None
        return "seated","seated",BOUNDS["unknown"],last_change(state,issue) or None
    if who.startswith("Task"):
        return "blocker","blocker",BOUNDS["unknown"],since
    if who.startswith("Question") and not question_done(state,record.get("ownerDecision") or {}):
        return "question","owner-no-alert",BOUNDS["owner-no-alert"],since
    return None


def due_rows(state,rows,now,cap,seen):
    """[(row, ladder, kind, bound, minutes)] of every wait past its bound, nearest to merging first."""
    from .wait_faults import faults
    flagged={item["issue"]:item for item in faults(state,rows,now,cap,seen) if item["kind"]!="ruled"}
    out=[]
    for row in rows:
        issue=row["issue"]
        picked=kind_of(state,row,seen,cap,now)
        if picked is None:
            item=flagged.get(issue)
            if item is None:
                continue
            if head_of_line(state,row,now):
                out.append((row,"process",item["kind"],item["bound"],item["minutes"]))
            continue
        ladder,kind,bound,since=picked
        if not head_of_line(state,row,now):
            continue
        if since is None or (now-since)//60<bound:
            continue
        out.append((row,ladder,kind,bound,int((now-since)//60)))
    out.sort(key=lambda found:(nearness(state,found[0]["issue"]),found[0]["issue"]))
    return out


def head_of_line(state,row,now):
    """A queued Task is acted on only when it is the head of the slot queue: a Task behind it cannot be seated before it,
    and a rung must not reorder a line that is moving. When the head moves on the next Task becomes the head."""
    if row.get("place")!="queued":
        return True
    from .director import slot_queue
    queue=slot_queue(state,now)
    return not queue or queue[0]==row["issue"]


def nearness(state,issue):
    """0 for a member of a train, then by how near the Task is to merging."""
    for job in (state.get("jobs") or {}).values():
        if job.get("job")=="train-build" and any(row.get("issue")==issue for row in job.get("candidates",[]) if isinstance(row,dict)):
            return 0
    record=record_of(state,issue)
    return NEAR.get(str(record.get("stage") or record.get("next") or ""),4)


def episode_of(row):
    return "%s|%s|%s"%(row.get("place"),row.get("stage"),row.get("who"))


def fresh(spent,now):
    return [at for at in spent if now-at<DAY]


# ---- the rungs: each changes `state` as the kit's own operation does and returns what it did (a sentence)

def note(state,issue,record,text,now):
    """The exact refusal or finding, handed to the next lead through the brief the kit gives it (seat_yield.brief_note)."""
    from .seat_yield import mark
    rows=record.get("seatYields") or []
    record["seatYields"]=[*rows[-4:],dict(at=now,step="unstuck",mark=mark(state,issue),lead=None,kind="process",
                                          reason="unstuck: "+" ".join(str(text).split()))]


def exact_text(record):
    own=record.get("ownerDecision") or {}
    wait=record.get("dispatchWait") or {}
    return str(own.get("stopped") or own.get("reason") or wait.get("reason") or "").strip()


def requeue(record,now,*,back=False):
    """Queue the Task for a seat. A Task already queued keeps its place unless it is sent to the back (`back`) or it rested
    on a yield (that rest ends here): the queue is ordered by slotWait, and a rung must not push a Task behind the rest
    when it is next in line."""
    if back or not record.get("slotWait") or record.get("slotWait")==record.get("slotYielded"):
        record["slotWait"]=now
    record.pop("slotYielded",None)


def rung_reexamine(ctx):
    state,issue,record,now=ctx["state"],ctx["issue"],ctx["record"],ctx["now"]
    entry=entry_of(state,issue)
    if record.get("ownerDecision"):
        own=record["ownerDecision"]
        if own.get("waitsOnTasks") and all(delivered(state,n) for n in own["waitsOnTasks"]) and not entry:
            from .question_hold import release
            release(state,issue,record,now)
            return "every Task it waited on is delivered: the park is released"
        from .stop_rulings import reexamine
        said=reexamine(state,issue,record,now,entry=entry)
        return said or "re-measured: nothing changed in the stop since it was judged"
    if record.get("dispatchWait"):
        from .dispatch_wait import release
        why=record["dispatchWait"].get("reason")
        release(state,issue,now)
        return "its dispatch hold is dropped so admission reads it again now: "+one_line(why,200)
    requeue(record,now)
    return "its place in the slot queue is stamped again"


def rung_fresh_worker(ctx):
    state,issue,record,now=ctx["state"],ctx["issue"],ctx["record"],ctx["now"]
    text=exact_text(record)
    lead=lead_of(state,issue)
    if lead:
        from .seat_yield import give_up
        note(state,issue,record,text or ctx["why"],now)
        give_up(state,lead,text or ctx["why"],now,kind="process",cfg=ctx["cfg"])
        return "its lead is stood down and the Task is queued for a fresh lead, told: "+one_line(text or ctx["why"],200)
    note(state,issue,record,text or ctx["why"],now)
    if entry_of(state,issue):
        from .owner_park import resume_turns
        record.pop("ownerDecision",None)
        resume_turns(state,issue,record)
        record.pop("dispatchWait",None)
        requeue(record,now)
    elif record.get("ownerDecision") and record.get("stage")=="owner-decision":
        from .owner_stop import resume
        resume(state,issue,record,grant=5)
    else:
        record.pop("dispatchWait",None)
        requeue(record,now)
    return "its next turn is given to a fresh worker, told: "+one_line(text or ctx["why"],200)


def stand_down(state,issue,record,now,cfg):
    """Stand the team down and queue the Task at its stage, holds and refusals dropped."""
    lead=lead_of(state,issue)
    if lead:
        from .seat_yield import give_up
        give_up(state,lead,ctxwhy(record),now,kind="process",cfg=cfg)
    if record.get("ownerDecision") and record.get("stage")=="owner-decision" and not entry_of(state,issue):
        from .owner_stop import resume
        resume(state,issue,record,grant=0)
    elif entry_of(state,issue):
        from .owner_park import resume_turns
        record.pop("ownerDecision",None)
        resume_turns(state,issue,record)
    from .owner_stop import recall_team
    recall_team(state,issue)
    for name in ("seatYields","idleReplacements","exhaustedLaunch","dispatchWait","slotResumed"):
        record.pop(name,None)
    state.get("fileWaits",{}).pop(str(issue),None)
    requeue(record,now,back=True)


def ctxwhy(record):
    return exact_text(record) or "the Task waited past its bound"


def rung_fresh_team(ctx):
    stand_down(ctx["state"],ctx["issue"],ctx["record"],ctx["now"],ctx["cfg"])
    return "its team is stood down and a fresh team takes it at %s from its last accepted head"%ctx["record"].get("stage",ctx["record"].get("next"))


def rung_restart(ctx):
    state,issue,record,now=ctx["state"],ctx["issue"],ctx["record"],ctx["now"]
    tried=list(ctx.get("tried") or [])
    stand_down(state,issue,record,now,ctx["cfg"])
    if entry_of(state,issue):
        record.pop("completionCheck",None)
        record["verifyCompletion"]=True
        return "the existing pull request is resumed with fresh turns and measured again at its current head"
    for name in ("approvedPlan","noRepositoryChange"):
        record.pop(name,None)
    record.update(stage="plan",active=None)
    record["planReturn"]=dict(kind="unstuck",tried=tried,receipt=hashlib.sha256(canonical([state.get("project"),issue,"unstuck",now,tried])).hexdigest())
    return "the Task returns to plan from its last accepted head with a fresh team, told what was tried: "+"; ".join(tried)[:300]


DO={"reexamine":rung_reexamine,"fresh-worker":rung_fresh_worker,"fresh-team":rung_fresh_team,"restart-at-plan":rung_restart}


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


def settle(state,key,now,*,episode=None,rung=None,rungs=None):
    """The one record of a Task: `unstuck[key]={episode,rung,at,spent}`; spent is kept for the day's bound."""
    book=state.setdefault("unstuck",{})
    row=dict(book.get(key) or {})
    spent=fresh(row.get("spent") or [],now)
    if rung is not None:
        spent=[*spent,now]
        row.update(episode=episode,rung=rung,at=now)
    else:
        row.pop("episode",None),row.pop("rung",None),row.pop("at",None)
    row["spent"]=spent
    if row.get("capped") and now-row["capped"]>=DAY:
        row.pop("capped")
    if rung is None and not spent and not row.get("capped"):
        book.pop(key,None)
    else:
        book[key]=row
    if not book:
        state.pop("unstuck",None)


def run(cfg,store,enabled,*,rows,seen,now,cap,out=say,observe=None,read=None,queue=None,alert=None):
    """One pass. `rows` are foresee.waiting's. Returns the lines said."""
    snapshot=store.read()[1]
    if not snapshot:
        return []
    said=[]
    due=due_rows(snapshot,rows,now,cap,seen)
    flagged={row["issue"] for row,*_ in due}
    book=snapshot.get("unstuck") or {}
    # a record whose Task moved on (place or stage changed, or the fault ended) is cleared; the day's count stays
    for key,row in sorted(book.items()):
        mine=next((found for found in due if str(found[0]["issue"])==key),None)
        if row.get("episode") and (mine is None or episode_of(mine[0])!=row["episode"]):
            try:
                write(store,snapshot,enabled,lambda state,key=key:settle(state,key,now))
            except Exception as error:
                out("Unstuck failed: "+one_line("%s %s"%(fault(error),error),300))
    snapshot=store.read()[1]
    book=snapshot.get("unstuck") or {}
    for row,ladder,kind,bound,minutes in due:
        issue=row["issue"]
        key=str(issue)
        rec=book.get(key) or {}
        ep=episode_of(row)
        if rec.get("episode")==ep and now-rec.get("at",0)<bound*60:
            continue
        try:
            line=step(cfg,store,enabled,snapshot,row,ladder,kind,bound,minutes,ep,rec,rows,flagged,now,cap,observe,read,queue,alert)
        except Exception as error:
            line=None
            out("Unstuck failed: Task #%d: %s"%(issue,one_line("%s %s"%(fault(error),error),300)))
            try:
                write(store,snapshot,enabled,lambda state,issue=issue,row=row,ep=ep,rec=rec:settle(
                    state,str(issue),now,episode=ep,rung=min(len(RUNGS),rec.get("rung",0)+1)))
            except Exception:
                pass
        if line:
            said.append(line)
            out(line)
        snapshot=store.read()[1]
        book=snapshot.get("unstuck") or {}
    return said


def step(cfg,store,enabled,snapshot,row,ladder,kind,bound,minutes,ep,rec,rows,flagged,now,cap,observe,read,queue,alert):
    """One rung for one Task, or None when nothing is owed. Returns the line to say."""
    issue=row["issue"]
    key=str(issue)
    record=record_of(snapshot,issue)
    spent=fresh(rec.get("spent") or [],now)
    done_rung=rec.get("rung",0) if rec.get("episode")==ep else 0
    # after the last rung the next round begins; the day's bound (ROUNDS) is what ends the rounds
    next_rung=1 if done_rung>=len(RUNGS) else done_rung+1
    if ladder=="question":
        if rec.get("episode")==ep:
            return None
        own=record.get("ownerDecision") or {}
        from .question_alerts import ask_for
        (alert or ask_for)(cfg,store,snapshot,own.get("waitsOn") or numbers_of(row.get("who")),read=read,queue=queue)
        if not write(store,snapshot,enabled,lambda state:settle(state,key,now,episode=ep,rung=len(RUNGS))):
            return None
        return "Unstuck: Task #%d %s: its Question has no open Alert, so the Alert is raised again"%(issue,QUESTION)
    if ladder=="blocker":
        return blocker_step(cfg,store,enabled,snapshot,row,ep,rec,flagged,rows,now)
    if ladder=="seated":
        lead=lead_of(snapshot,issue)
        if lead and live(cfg,snapshot,lead,observe):
            return None
        if lead and any(live(cfg,snapshot,turn,observe) for turn in open_turns(snapshot,issue,lead)):
            return None
        ctx_ladder=("seated",)
    capped=len(spent)>=ROUNDS*len(RUNGS)
    if capped:
        if rec.get("capped") and now-rec["capped"]<DAY:
            return None
        name="restart-at-plan"
    else:
        name=RUNGS[next_rung-1]
    why="%s at %s for %d min, past its %d-min bound: %s"%(row.get("place"),row.get("stage") or "?",minutes,bound,one_line(row.get("reason"),300))
    done={}
    def change(state):
        live_row_now=live_row(state,issue,now)
        # another path of the process moved the Task this pass: it is not acted on again
        if live_row_now is None or episode_of(live_row_now)!=ep:
            return False
        record=record_of(state,issue)
        before=state.get("unstuck",{}).get(key) or {}
        ctx=dict(state=state,issue=issue,record=record,now=now,cfg=cfg,why=why,
                 tried=list(RUNGS[:min(before.get("rung",0),len(RUNGS))])+[name])
        if ladder=="seated" and name=="reexamine":
            done["text"]=seated_reexamine(ctx)
        else:
            done["text"]=DO[name](ctx)
        settle(state,key,now,episode=ep,rung=next_rung if not capped else len(RUNGS))
        if capped:
            state["unstuck"][key]["capped"]=now
    if not write(store,snapshot,enabled,change):
        return None
    if capped:
        return "Unstuck: Task #%d %s: restarted %d times in 24 hours, back of the queue at plan: %s"%(issue,name,len(spent),done["text"])
    return "Unstuck: Task #%d %s: %s"%(issue,name,done["text"])


def open_turns(state,issue,lead):
    """The turns of this Task that are out besides its lead's own: a worker may work while its lead waits."""
    from .dispatch_wait import OPEN
    return [row for row in state.get("actions",{}).values() if row.get("issue")==issue and row.get("status") in OPEN
            and row.get("epoch")==state.get("epoch") and row.get("id")!=lead["id"] and row.get("stage")!="issue-team"]


def live(cfg,state,lead,observe):
    """Whether this lead's terminal works now. A terminal that cannot be read counts as not working: the bound it has
    already outlasted is the reason to act."""
    from .refused_handoff import working
    try:
        if observe is None:
            from .herdr import launch_info,worker_launch_parent
            info=launch_info(lead["id"],worker_launch_parent(state,lead["id"]),cfg["worktree"])
        else:
            info=observe(lead)
    except Exception:
        return False
    return working(lead,info)


def blocker_step(cfg,store,enabled,snapshot,row,ep,rec,flagged,rows,now):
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
        ctx=dict(state=None)
        def change(state):
            live=live_row(state,issue,now)
            if live is None or episode_of(live)!=ep:
                return False
            record=record_of(state,issue)
            if record.get("ownerDecision",{}).get("waitsOnTasks"):
                from .question_hold import release
                release(state,issue,record,now)
            settle(state,key,now,episode=ep,rung=1)
        if not write(store,snapshot,enabled,change):
            return None
        return "Unstuck: Task #%d blocker: every Task it waited on is delivered, so the park is released"%issue
    from .seat_yield import no_team_reason
    reasons=[]
    for number in waiting:
        record=record_of(snapshot,number)
        wait=(record.get("dispatchWait") or {}).get("reason")
        reasons.append("#%d, which cannot start: %s"%(number,one_line(wait or no_team_reason(snapshot,number,now) or "it is in no queue and has no team step owed",200)))
    def change(state):
        live=live_row(state,issue,now)
        if live is None or episode_of(live)!=ep:
            return False
        from .dispatch_wait import release
        for number in waiting:
            if record_of(state,number).get("dispatchWait"):
                release(state,number,now)
        settle(state,key,now,episode=ep,rung=1)
    if not write(store,snapshot,enabled,change):
        return None
    return "Unstuck: Task #%d waits on %s"%(issue,"; ".join(reasons))
