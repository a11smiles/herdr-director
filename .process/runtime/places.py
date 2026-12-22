"""Where every open pull request of the project stands: seated, queued, parked, on a train, or nowhere.

The audit reads the open pull requests once and the journal once and writes nothing. A pull request the process
owns that has no place is a defect, and it is said so. The same pass gives a Task that has no Lane line the default
lane without a team slot, so that a missing lane never keeps a Task Not Ready while every worker is busy."""
from datetime import date
import re
import sys
import time

from .dispatch import Refused
from .journal import look
from .owner_stop import OwnerStops
from .seat_yield import fault

BRANCH=re.compile(r"issue-(\d+)(?:-|$)")
PROCESS_STAGES=frozenset({"publish-task-pr","verify-task-completion","parked","returned"})
FIELDS="number,headRefName,headRefOid,baseRefName,isDraft,mergeable,closingIssuesReferences,body"
AUDIT_SECONDS=600


def open_pulls(binding,*,read=None):
    if read is None:
        from .tracker import query as read
    return read(["pr","list","--repo",binding["slug"],"--state","open","--limit","200","--json",FIELDS])


def task_of(state,row):
    """The Task a pull request delivers: the one the journal ties it to, else the single issue it closes, else the
    issue its branch names. None for a pull request that belongs to no Task."""
    number=row["number"]
    for key,task in state.get("tasks",{}).items():
        if isinstance(task.get("publication"),dict) and task["publication"].get("pr")==number:
            return int(key)
    for key,entry in state.get("migrationInventory",{}).items():
        if entry.get("pr")==number:
            return int(key)
    for route in (state.get("repairQueue") or {}).get("routes",[]):
        if any(pull.get("pr")==number for pull in route.get("pulls",[])):
            return route["issue"]
    closing=[entry["number"] for entry in row.get("closingIssuesReferences") or []]
    if len(closing)==1:
        return closing[0]
    named=BRANCH.match(row.get("headRefName") or "")
    return int(named.group(1)) if named else None


def waiting_routes(state):
    """The existing pull requests the repair queue holds that no team has taken yet (director.waiting_routes)."""
    from .director import waiting_routes as routes
    return routes(state)


def line_up(state):
    """The Tasks that wait for a team, in the order they are taken (director.seat_line)."""
    from .director import seat_line
    return seat_line(state)


def queue_reason(state,route,cap=None,seated=()):
    """Why a queued existing pull request has no team yet."""
    selection=route.get("selection") or {}
    if selection.get("next") and selection["next"]!="dispatched":
        return "selection answered %s%s"%(selection["next"]," (%s)"%selection["reason"] if selection.get("reason") else "")
    if cap is not None and len(seated)>=cap:
        return "every team slot is taken (%d of %d: %s)"%(len(seated),cap,", ".join("#%d"%n for n in sorted(seated)))
    return "its turn in the repair queue has not come"


def now():
    from datetime import datetime,timezone
    return datetime.now(timezone.utc)


def ready_place(state,issue,pr,head,*,coming=None):
    """The place of a delivered pull request whose delivery review approved this head, or None when no review has.
    It waits for the next hourly train build. Once a build that began after the approval has ended, it must be on a
    train (said elsewhere), taken by that build, or left out of it with a recorded reason: anything else is a defect."""
    from datetime import datetime,timedelta,timezone
    approved=[action.get("settledAt") or 0 for action in state.get("actions",{}).values()
              if action.get("issue")==issue and action.get("stage")=="delivery-review" and action.get("status")=="settled"
              and action.get("disposition")=="approved" and (action.get("pr"),action.get("head"))==(pr,head)]
    if not approved:
        return None
    since=max(approved)
    builds=[]
    for slot,job in state.get("jobs",{}).items():
        if job.get("job")=="train-build":
            try:
                builds.append((datetime.fromisoformat(slot.rsplit("/",1)[-1]).astimezone(timezone.utc),job))
            except ValueError:
                continue
    builds.sort(key=lambda pair:pair[0])
    later=[(at,job) for at,job in builds if at.timestamp()>=since]
    if not later:
        if not builds:
            return "ready","Ready: waits for the next train build",None
        last,job=builds[-1]
        # The next build is the scheduler's own next slot; with no schedule to read, an hour after the last recorded one.
        following=coming(now()) if coming else None
        if following is None:
            following=last+timedelta(hours=1)
            while following<=now():
                following+=timedelta(hours=1)
        said="Ready: waits for the next train build"+following.strftime(" (%H:%M UTC)")
        clock=last.strftime("%H:%M UTC")
        if job.get("fault"):
            said+="; the %s build failed (%s)"%(clock,str(job["fault"])[:120])
        elif job.get("state")!="complete" and last+timedelta(minutes=30)<now():
            said+="; the %s build did not finish"%clock
        elif now()-last>timedelta(hours=2):
            said+="; the last recorded build, %s, is hours old"%clock
        return "ready",said,None
    at,job=later[-1]
    clock=at.strftime("%H:%M UTC")
    left=[row for row in job.get("excluded",[]) if row.get("pr")==pr or row.get("issue")==issue]
    if left:
        from .ready_left_out import step
        reason=left[0].get("reason") or "no reason recorded"
        return "ready","Ready: left out of the %s train build (%s)%s"%(clock,reason,"; "+step(reason) if step(reason) else ""),None
    if any(row.get("pr")==pr for row in job.get("candidates",[])):
        ended=job.get("result") or job.get("next") or "is under way"
        return "ready","Ready: the %s train build took it (%s)"%(clock,ended),None
    if job.get("state")!="complete":
        return "ready","Ready: the %s train build is reading the board"%clock,None
    return "none","Ready, and the %s train build neither took it nor recorded why it was left out"%clock,None


def live_reason(state,own):
    """The reason a Task is parked, read now: a wait on Tasks names only those still undelivered (the stored text was written
    when the hold began and keeps naming a blocker that has merged since)."""
    from .seat_chain import open_task
    from .question_hold import blocker_reason
    numbers=[n for n in own.get("waitsOnTasks") or [] if type(n) is int]
    if not numbers or own.get("reason")!=blocker_reason(numbers):
        return own.get("reason")
    left=[n for n in numbers if open_task(state,n)]
    return blocker_reason(left) if left else "every Task that blocked it is delivered; it resumes by itself"


def held_note(own):
    """What a defect hold adds to its place: it holds no seat, and what makes the process look at it again."""
    if own.get("gate") and own.get("process") and "examined" in own:
        return "; the Governor kept its delivery hold, and its gates are measured again when the kit release or the Task's state changes"
    return ("; held as a process defect with no team seat, examined again when the kit release or the Task's state changes"
            if own.get("defect") else "")


REPLACE_WITHIN=600


def replacing(state,issue,now):
    """The seconds since this Task's lead ended as one the team service replaces (its container went, its kit was
    older than the release, it was interrupted), or None: there is no such lead, it gave its seat up, or the
    replacement has not come within REPLACE_WITHIN, which is then a Task without a place."""
    lead=state.get("actions",{}).get(state.get("issueTeams",{}).get(str(issue))) or {}
    if (lead.get("status")!="settled" or lead.get("disposition")!="interrupted" or lead.get("seatYield")
            or lead.get("epoch")!=state.get("epoch") or not lead.get("settledAt")):
        return None
    since=int(now-lead["settledAt"])
    return since if 0<=since<REPLACE_WITHIN else None


def task_place(state,issue,*,cap=None,seated=None,coming=None):
    """(place, detail, position) of one Task's open pull request, or ("none", why, None)."""
    from .director import teamed_issues
    from .owner_park import parked
    from .seat_yield import no_team_reason,place_note,resting
    from .dispatch_wait import place_note as held_note,unseated
    key=str(issue)
    seated=teamed_issues(state) if seated is None else seated
    task=state.get("tasks",{}).get(key)
    entry=state.get("migrationInventory",{}).get(key)
    waiting=line_up(state)
    released=state.get("tasks",{}).get(key,{}).get("slotWait") or (entry or {}).get("slotWait")
    if key in state.get("landedTasks",{}):
        if state["landedTasks"][key].get("status")=="verified-by-owner":
            return "landed","its owner verified it by hand; closed in the process with no pull request, and the owner sets Done",None
        if state["landedTasks"][key].get("status")=="closed-by-owner":
            return "landed","its owner closed the issue and finished it in the process",None
        return "landed","its merge is recorded; the pull request is left for the host to close",None
    if task:
        stage=task.get("stage")
        own=task.get("ownerDecision") or {}
        if stage=="owner-decision" and not own:
            # A stop the broker wrote and has not yet recorded (owner_stop.advance records it or returns the Task): the
            # process owns it, and no owner is asked.
            return "process","the process is recording why it stopped and where it resumes; no owner is asked",None
        if stage=="owner-decision" or (own and parked(task)):
            if own.get("governor") or own.get("process"):
                return "parked","waits for the process, not the owner: "+str(live_reason(state,own))+held_note(own),None
            return "parked","waits for the owner: "+str(live_reason(state,own) or own.get("question") or "an owner decision"),None
        if released and issue in waiting:
            return "queued","released and waits for a free team slot"+place_note(task),waiting.index(issue)+1
        if unseated(state,issue):
            return "held",held_note(task),None
        if resting(state,issue,time.time()):
            owned=no_team_reason(state,issue)
            if owned:
                return "process",owned,None
            return "queued","waits its turn for a team slot"+place_note(task),None
        if stage in {"complete","done"}:
            sent=task.get("publication") if isinstance(task.get("publication"),dict) else {}
            return ready_place(state,issue,sent.get("pr"),sent.get("head"),coming=coming) or (
                "delivered","Task complete: waits for its delivery review",None)
        if stage in PROCESS_STAGES:
            return "process","the process is at "+stage,None
        if issue in seated:
            return "seated","its team is at "+str(stage),None
        ended=replacing(state,issue,time.time())
        if ended is not None:
            # Between the end of a lead and the seating of its replacement the Task has its seat and no lead: that
            # is the team service's next step, not a Task without a place.
            return "seated","its lead ended %d minute(s) ago and its replacement is being seated; its team is at %s"%(ended//60,stage),None
        return "none","tracked at %s with no team seated in this epoch"%stage,None
    if entry:
        own=entry.get("ownerDecision") or {}
        if parked(entry):
            if own.get("governor"):
                return "parked","waits for the process, not the owner: "+str(live_reason(state,own))+held_note(own),None
            return "parked","waits for the owner: "+str(live_reason(state,own) or "an owner decision"),None
        if released and issue in waiting:
            return "queued","resumed and waits for a free team slot"+place_note(entry),waiting.index(issue)+1
        if unseated(state,issue):
            return "held",held_note(entry),None
        if resting(state,issue,time.time()):
            return "queued","waits its turn for a team slot"+place_note(entry),None
        if issue in seated:
            return "seated","its team resumes the existing pull request",None
    done=(entry or {}).get("completionCheck") or {}
    # Ready is the status a delivery review gave this head: such an existing pull request is as delivered as a Complete one.
    if entry and done.get("status") in ("Complete","Ready") and (done.get("pr"),done.get("head"))==(entry.get("pr"),entry.get("head")):
        return ready_place(state,issue,entry.get("pr"),entry.get("head"),coming=coming) or (
            "delivered","existing pull request complete at this head: waits for its delivery review",None)
    for route in waiting_routes(state):
        if route["issue"]==issue:
            return "queued",queue_reason(state,route,cap,seated),waiting.index(issue)+1
    for route in (state.get("repairQueue") or {}).get("routes",[]):
        if route["issue"]==issue:
            return "waiting","repair route "+str(route.get("next")),None
    if entry:
        return "none","measured as an existing pull request (%s) and in no queue"%(entry.get("next") or "no next step"),None
    return "none","in no queue: the journal has no Task, no existing-PR record and no repair route for it",None


def owes(state,issue):
    """What a pull request listed on a train still owes before it can ride, or None. A member whose completion is
    being measured again, or fails a gate, is held off the train: promotion assembles the train without it."""
    task=state.get("tasks",{}).get(str(issue))
    entry=state.get("migrationInventory",{}).get(str(issue)) or {}
    done=(task or entry).get("completionCheck") or {}
    failed=", ".join(done.get("failed") or [])
    if task:
        if task.get("stage") in {"complete","done"}:
            return None
        return "its Task is at %s"%task.get("stage")+(", and its completion fails "+failed if failed else "")
    if done.get("next") not in (None,"complete"):
        return "its completion "+("fails "+failed if failed else "is at "+str(done["next"]))
    if entry.get("verifyCompletion") and not done:
        return "its completion is measured again"
    return None


# Minutes a draft train may stay unpromoted after its slot before its place is a defect.
TRAIN_OVERDUE=30


def train_wait(binding,state,row,now):
    """Why a draft train is not promoted yet: (what it waits for, whether that is a defect).

    The one wait the rules give a verified draft train is its promotion slot: `train.promotions` in the process
    configuration names the times of day, in `train.timeZone`, at which a train is promoted, and the train's
    branch carries its slot. A train still a draft half an hour past its slot says what its promotion last
    recorded, and that is a defect."""
    from datetime import datetime,timezone
    from .train_cleanup import promotions,slot_instant
    config=(binding.get("project") or {}).get("train") or {}
    if not row.get("isDraft") or not config.get("promotions") or not config.get("timeZone"):
        return None,False
    slot=slot_instant(config,row["headRefName"])
    if slot is not None and slot.strftime("%H:%M") not in config["promotions"] \
            and promotions(binding,state).get(slot.astimezone(timezone.utc)) is None:
        slot=None  # a minute on no schedule is a slot only of a promotion run ahead of it, which has its own record
    if slot is None:
        return "its branch names no promotion slot of this project, so no promotion takes it",True
    at=slot.astimezone(timezone.utc)
    named="%s %s (%s UTC)"%(slot.strftime("%H:%M"),config["timeZone"],at.strftime("%Y-%m-%d %H:%M"))
    minutes=int((datetime.fromtimestamp(now,timezone.utc)-at).total_seconds()//60)
    if minutes<0:
        return "it is promoted at its slot, "+named,False
    record=promotions(binding,state).get(at)
    if record is None:
        said="no promotion has started for it"
    else:
        said="its promotion is at "+str(record.get("next") or record.get("result") or record.get("state"))
        if record.get("state")=="complete":
            said="its promotion ended ("+str(record.get("result") or record.get("next") or "no result")+") and left it a draft"
    return "its slot, %s, has passed and %s"%(named,said),minutes>=TRAIN_OVERDUE


def next_build(binding):
    """A function from an instant to the next train build the scheduler runs after it, read from the schedule the project
    holds (the owner's included), or None when that schedule cannot be read. One reading serves the whole pass."""
    held={}
    def coming(after):
        if "plan" not in held:
            try:
                from .job_cli import schedules
                held["plan"]=schedules(binding)
            except Exception:  # an unreadable schedule leaves the place to its own estimate
                held["plan"]=None
        if held["plan"] is None:
            return None
        from .scheduler import next_due
        try:
            return next_due(binding["slug"],"train-build",after,schedules=held["plan"],train_enabled=True)
        except (KeyError,TypeError,ValueError):
            return None
    return coming


def places(binding,state,rows,*,cap=None,now=None):
    """One row per open pull request: dict(pr, issue, place, detail, position, defect)."""
    from .director import teamed_issues
    from .train_cleanup import members
    prefix=((binding.get("project") or {}).get("train") or {}).get("branchPrefix")
    trains={row["number"]:members(row.get("body")) for row in rows if prefix and row["headRefName"].startswith(prefix)}
    riding={number:train for train,included in trains.items() for number in included}
    seated=teamed_issues(state)
    found=[]
    coming=next_build(binding)
    for row in sorted(rows,key=lambda item:item["number"]):
        number=row["number"]
        if number in trains:
            import time
            wait,overdue=train_wait(binding,state,row,time.time() if now is None else now)
            found.append(dict(pr=number,issue=None,place="train",position=None,defect=overdue,
                              detail="%s train %s carrying %s"%("draft" if row.get("isDraft") else "promoted",row["headRefName"],
                                                             ", ".join("#%d"%n for n in trains[number]) or "nothing")
                                     +(": "+wait if wait else "")))
            continue
        issue=task_of(state,row)
        if issue is None:
            found.append(dict(pr=number,issue=None,place="outside",position=None,defect=False,
                              detail="belongs to no Task: the process does not own it"))
            continue
        place,detail,position=task_place(state,issue,cap=cap,seated=seated,coming=coming)
        if number in riding:
            owed=owes(state,issue)
            place,detail,position="train member",("held off train #%d, which lists it: %s; the train is assembled "
                                                  "without it until that is settled"%(riding[number],owed) if owed
                                                  else "rides train #%d"%riding[number]),None
        if row.get("mergeable")=="CONFLICTING" and place!="train member":
            detail+="; conflicts with "+str(row.get("baseRefName"))
            if (state.get("tasks",{}).get(str(issue)) or {}).get("baseMerge") and place!="none":
                detail+=": its developer is to resolve its merge with "+str(row.get("baseRefName"))
        found.append(dict(pr=number,issue=issue,place=place,detail=detail,position=position,
                          defect=place=="none" or (place=="held" and held_long(state,issue,now))
                                 or (place=="parked" and governor_out(state,issue,now))))
    shown={row["issue"] for row in found}
    from .dispatch_wait import unseated
    for key in sorted({*state.get("tasks",{}),*state.get("migrationInventory",{})},key=int):
        # A Task whose dispatch is held before it has a pull request is said as well: a hold is never silent.
        if int(key) not in shown and unseated(state,int(key)):
            place,detail,position=task_place(state,int(key),cap=cap,seated=seated,coming=coming)
            if place=="held":
                found.append(dict(pr=None,issue=int(key),place=place,detail=detail,position=position,
                                  defect=held_long(state,int(key),now)))
    for key in sorted({*state.get("tasks",{}),*state.get("migrationInventory",{})},key=int):
        # An open case the Governor has not answered for an hour is said for a Task without a pull request as well.
        if int(key) not in shown and governor_out(state,int(key),now):
            place,detail,position=task_place(state,int(key),cap=cap,seated=seated,coming=coming)
            if place=="parked":
                found.append(dict(pr=None,issue=int(key),place=place,detail=detail,position=position,defect=True))
    return found


def governor_out(state,issue,now=None):
    """Whether this issue's open Governor case has gone an hour without the Governor's provider answering: nobody
    else is asked, so it is said as a defect."""
    import time
    from .dispatch_wait import record_of
    from .stop_rulings import out_long
    return out_long(record_of(state,issue),time.time() if now is None else now)


def held_long(state,issue,now=None):
    """Whether this issue's dispatch has been held for an hour: that is said as a defect."""
    import time
    from .dispatch_wait import overdue,record_of
    return overdue(record_of(state,issue),time.time() if now is None else now)


def line(row):
    """The log line for one pull request's place."""
    name=("PR #%d"%row["pr"]+(" (Task #%d)"%row["issue"] if row["issue"] is not None else "")
          if row["pr"] is not None else "Task #%d"%row["issue"])
    if row["defect"] and row["place"]=="held":
        return "Place defect: %s has been held for over an hour: %s"%(name,row["detail"])
    if row["defect"] and row["place"]=="parked":
        return ("Place defect: %s has an open Governor case and the Governor's provider has not answered for over an hour; "
                "it is asked again every ten minutes and nobody else is asked: %s"%(name,row["detail"]))
    if row["defect"] and row["place"]=="train":
        return "Place defect: %s is a train not promoted: %s"%(name,row["detail"])
    if row["defect"]:
        return "Place defect: %s has no place: %s"%(name,row["detail"])
    if row["place"]=="queued":
        # A Task that rests after yielding its seat is not in the queue yet: it has no position.
        return "Existing %s waits: %s"%(name,row["detail"])+(", position %d"%row["position"] if row["position"] is not None else "")
    return "Place: %s %s: %s"%(name,row["place"],row["detail"])


def changed(rows,said):
    """The lines to say now: one for each pull request whose place or reason changed, and one for each that left.
    A queue position that moves alone is not said again. `said` is updated."""
    lines=[]
    def key(row):
        # A held Task with no pull request is kept under its own number, apart from every pull request.
        return row["pr"] if row["pr"] is not None else -row["issue"]
    for row in rows:
        mark=(row["place"],row["detail"],bool(row["defect"]))
        if said.get(key(row))!=mark:
            said[key(row)]=mark
            lines.append(line(row))
    for number in sorted(set(said)-{key(row) for row in rows}):
        del said[number]
        lines.append("Place: PR #%d is no longer open"%number if number>0 else "Place: Task #%d is no longer held"%-number)
    return lines


def lane_targets(queue,claimed):
    """The Tasks whose readiness the process keeps without a team: the returned Tasks that have a pull request, then
    the unstarted Tasks of the working iteration, the earliest that is still open."""
    returned=[row["issue"] for row in queue["issues"] if row["status"]=="Not Ready" and row.get("closingPulls")]
    working=[row["issue"] for row in queue["issues"] if row.get("iteration")==queue["iteration"]]
    return [issue for issue in dict.fromkeys([*returned,*working]) if issue not in claimed]


def keep_lanes(root,targets,done,*,assign=None,log=None):
    """Give each target that has no Lane line the default lane, once per Task. The Tasks written, in order."""
    if assign is None:
        from .tracker import assign_default_lane as assign
    written=[]
    for issue in targets:
        if issue in done:
            continue
        try:
            wrote=assign(root,issue)
        except (OSError,ValueError) as error:
            (log or print)("Lane check pending for Task #%d: %s"%(issue,str(error)[:200] or fault(error)))
            continue
        done.add(issue)
        if wrote:
            written.append(issue)
            (log or print)("Task #%d had no Lane line: the process set the default lane and told the program manager"%issue)
    return written


def report(cfg,store,capacity=None,*,read=None):
    """The audit as data, for the broker's read-only `places` command."""
    from .config import project_binding
    _,state=look(store)
    binding=project_binding(cfg["worktree"])
    if not state or binding["slug"]!=state.get("project"):
        raise Refused("the place audit belongs to another registered checkout")
    cap=None
    if capacity is not None:
        try:
            cap=capacity()[0]
        except Exception:
            cap=None
    rows=places(binding,state,open_pulls(binding,read=read),cap=cap)
    from . import defects
    lasting=defects.open_defects(cfg)
    # What the process told the program manager about the size and placement of existing issues: it holds nothing.
    advised=["Advisory: Requirement #%s, told to the program manager, holds nothing: %s"%(number,"; ".join(row.get("lines",[])))
             for number,row in sorted(state.get("requirementAdvisories",{}).items(),key=lambda item:int(item[0])) if row.get("lines")]
    return dict(project=binding["slug"],epoch=state.get("epoch"),cap=cap,places=rows,advisories=advised,
                lines=[*(line(row) for row in rows),*(defects.line(row) for row in lasting),*advised],
                defects=[row["pr"] if row["pr"] is not None else "task #%d"%row["issue"] for row in rows if row["defect"]],processDefects=lasting)


class PlaceAudit(OwnerStops):
    """Every ten minutes, on its own thread: say what changed about the open pull requests' places and keep the
    lanes of the Tasks that wait."""

    def __init__(self,cfg,store,enabled,capacity=None,*,clock=time.monotonic,work=None,every=AUDIT_SECONDS):
        super().__init__(cfg,store,enabled,clock=clock,work=work)
        self.capacity,self.every=capacity,every
        self.said,self.laned={},set()

    def poll(self):
        before=self.due
        super().poll()
        if self.due!=before:
            self.due=self.clock()+self.every

    def run(self):
        try:
            self.work()
        except Exception as error:
            print("Place audit pending",fault(error)," ".join(str(error).split())[:300],file=sys.stderr,flush=True)

    def sweep(self,*,queue=None,pulls=open_pulls,assign=None,hosted=None,update=None,threads=None,job=None):
        from .config import project_binding
        if not self.enabled():
            return
        _,state=self.store.read()
        if not state or (state.get("owner") or {}).get("machine")!=self.cfg["machine"]:
            return
        binding=project_binding(self.cfg["worktree"])
        if binding["slug"]!=state["project"]:
            raise Refused("the place audit belongs to another registered checkout")
        say=lambda text:print(text,file=sys.stderr,flush=True)
        cap=None
        if self.capacity is not None:
            try:
                cap=self.capacity()[0]
            except Exception:
                cap=None
        rows=pulls(binding)
        for text in changed(places(binding,state,rows,cap=cap),self.said):
            say(text)
        try:
            # The conflicts with the default branch just read are kept on the Tasks, for the publication pass to put back into work.
            from . import pr_conflict
            pr_conflict.note(self.store,rows)
        except Exception as error:
            say("Conflicting pull requests not recorded "+fault(error)+" "+" ".join(str(error).split())[:200])
        try:
            # Once per kit release and default-branch head; a broker start and a kit refresh both begin a new memory.
            from . import hosted_validator
            (hosted or hosted_validator.check)(self.cfg,binding,self.__dict__.setdefault("hostedSeen",{}))
        except Exception as error:
            say("Hosted validator check pending "+fault(error)+" "+" ".join(str(error).split())[:200])
        try:
            # With the project's setting on, the process opens the pull request that brings the kit's copy there.
            from . import validator_update
            def fence():
                _,live=look(self.store)
                if not self.enabled() or (live.get("owner") or {}).get("machine")!=self.cfg["machine"] or live["epoch"]!=state["epoch"]:
                    raise Refused("the validator update belongs to the owning, enabled Director")
            updated=(update or validator_update.advance)(self.cfg,binding,self.hostedSeen,fence=fence)
        except Exception as error:
            updated=None
            say("Hosted validator update pending "+fault(error)+" "+" ".join(str(error).split())[:200])
        try:
            # One assessed-and-reviewed job for the open update pull request's head; its wording feeds the next step.
            from . import validator_job
            (job or validator_job.ensure)(self.cfg,self.store,binding,self.hostedSeen)
        except Exception as error:
            say("Validator update job pending "+fault(error)+" "+" ".join(str(error).split())[:200])
        try:
            # After the update pass, so a finding the new files fixed is answered and resolved in the same sweep.
            from . import validator_threads
            (threads or validator_threads.advance)(self.cfg,binding,self.hostedSeen,fence=fence,force=bool(updated))
        except Exception as error:
            say("Validator update review comments pending "+fault(error)+" "+" ".join(str(error).split())[:200])
        if not binding["project"].get("tracker"):
            return
        if queue is None:
            from .iteration import selected_iteration
            from .tracker import selection_queue
            queue=lambda:selection_queue(binding,date.today(),include_items=True,selected=selected_iteration(binding),
                                         tracked=set(map(int,state.get("migrationInventory",{}))))
        claimed={int(key) for key in state.get("tasks",{})}|{int(key) for key in state.get("landedTasks",{})}
        keep_lanes(binding["root"],lane_targets(queue(),claimed),self.laned,assign=assign,log=say)
