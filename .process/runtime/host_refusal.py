"""GitHub Actions that refuses to start jobs is an account condition, not a Task's finding.

A hosted job the host never started has no steps and no log, and a failure annotation says why ("recent account payments
have failed"). Every pull request whose checks failed that way waits as a named process wait; no developer, re-run, reopen,
Governor turn or delivery-gate decision is spent on it. The owner gets ONE Alert for the project. The process probes by
re-running one check every PROBE_EVERY seconds, or at once when the Alert is answered; when a job really starts, the
condition ends, the Alert is withdrawn and the waiting pull requests are re-triggered (gate_findings.route, paced)."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
import time

from .dispatch import Refused
from .journal import Conflict
from .plans import read_plan

PREFIX="host-refused/"
PROBE_EVERY=600
PROBE_WAIT=300
OPTIONS=["fixed"]
# What the host said about a job, by job id: a job is never changed once it has completed.
_said={}


def epoch(stamp):
    try:
        return int(datetime.fromisoformat(str(stamp).replace("Z","+00:00")).timestamp())
    except ValueError:
        return 0


def refusal(slug,job_id,*,job=None,read=None):
    """The host's reason when this failed Actions job was never started (no steps, a failure annotation), else None."""
    if read is None:
        from .tracker import query as read
    if job_id in _said:
        return _said[job_id]
    job=job if job is not None else read(["api",f"repos/{slug}/actions/jobs/{job_id}"])
    text=None
    if job.get("conclusion")=="failure" and not job.get("steps"):
        notes=read(["api",f"repos/{slug}/check-runs/{job_id}/annotations"])
        said=[" ".join(str(row.get("message") or "").split()) for row in notes if row.get("annotation_level") in (None,"failure")]
        text=" ".join(part for part in said if part)[:400] or None
    if job.get("status")=="completed":
        _said[job_id]=text
    return text


def run_refusal(slug,run_id,*,read=None):
    """The host's reason when every failed job of this run was never started, else None."""
    if read is None:
        from .tracker import query as read
    jobs=read(["api",f"repos/{slug}/actions/runs/{run_id}/jobs?filter=latest&per_page=100"]).get("jobs",[])
    failed=[job for job in jobs if job.get("conclusion")=="failure"]
    said=[refusal(slug,job["id"],job=job,read=read) if job.get("id") else None for job in failed]
    return said[0] if failed and all(said) else None


def held(state,row):
    """Whether a failed check still stands under the condition: one that failed before the host recovered is stale,
    and is run again like any other check that failed without a reason."""
    cleared=(state.get("hostRefused") or {}).get("clearedAt")
    return not (cleared and (row.get("completedAt") or 0)<cleared)


def waiting(state):
    """(key, Task) of every Task whose recorded completion check waits on the host for the head it published."""
    found=[]
    for key,task in state.get("tasks",{}).items():
        check=task.get("completionCheck") or {}
        published=task.get("publication") or {}
        if (check.get("hostRefused") and check.get("head")==published.get("head") and not published.get("merged")
                and key not in state.get("landedTasks",{})):
            found.append((key,task))
    return found


def packet(state,text,since,count):
    project=state["project"]
    evidence=(f"GitHub did not start the hosted jobs on {project}: {text} {count} pull request{'' if count==1 else 's'} "
              "wait for it, and nothing merges meanwhile. This is the account's to fix (billing or spending limit). Answer "
              "fixed once it is; the process also probes by running one check again every 10 minutes, and when a job really "
              "starts it re-triggers every waiting pull request and withdraws this Alert.")
    action=PREFIX+str(since)
    return dict(project=project,issue=None,action=action,category="implementation",criteria=[],risk="unknown",
                options=list(OPTIONS),evidence=" ".join(evidence.split()),
                measurement=hashlib.sha256(f"{project}/{action}".encode()).hexdigest())


def alert_text(details):
    return details["reason"],details["evidence"]


def stale(state,rec,details):
    """The Alert is current only while the condition it names stands."""
    if not str(details.get("action")).startswith(PREFIX):
        return False
    cond=state.get("hostRefused") or {}
    return bool(cond.get("clearedAt")) or details["action"]!=PREFIX+str(cond.get("since"))


def apply(state,details,answer,now=None):
    """The owner's answer asks for a probe at once."""
    if isinstance(details,dict) and str(details.get("action")).startswith(PREFIX) and state.get("hostRefused"):
        state["hostRefused"]["answered"]=int(time.time() if now is None else now)


def _update(cfg,store,change):
    for _ in range(8):
        tip,state=store.read()
        if state["project"]!=cfg["project"] or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
            raise Refused("host refusal belongs to another Director")
        if change(state) is False:
            return False
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    raise Conflict("host refusal record busy")


def started(slug,head,since,*,read=None):
    """True when a job of `head` began after `since`, False when one was refused again, None while none has reported."""
    if read is None:
        from .tracker import query as read
    pages=read(["api","--paginate","--slurp",f"repos/{slug}/commits/{head}/check-runs?per_page=100"])
    refused=False
    for page in pages:
        for row in page.get("check_runs",[]):
            if (row.get("app") or {}).get("slug")!="github-actions" or max(epoch(row.get("started_at")),epoch(row.get("completed_at")))<since-5:
                continue
            job=read(["api",f"repos/{slug}/actions/jobs/{row['id']}"])
            if job.get("status")!="completed" or job.get("steps") or job.get("conclusion")=="success":
                return True
            refused=True
    return False if refused else None


def sweep(cfg,store,binding,*,rerun,reopen,member,queue=None,read=None,clock=time.time,out=None):
    """One pass over the condition: record it, raise its one Alert, probe, and end it when a job starts."""
    say=out or (lambda text:print(text,file=sys.stderr,flush=True))
    slug=binding["slug"]
    now=int(clock())
    _,state=store.read()
    if not state or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
        return
    cond=state.get("hostRefused") or {}
    rows=waiting(state)
    live=bool(cond) and not cond.get("clearedAt")
    if rows and not live:
        text=rows[0][1]["completionCheck"]["hostRefused"]
        def open_it(live_state):
            if live_state.get("hostRefused") and not live_state["hostRefused"].get("clearedAt"):
                return False
            live_state["hostRefused"]=dict(text=text,since=now,probeAt=now,alert=None,clearedAt=None)
        _update(cfg,store,open_it)
        say(f"GitHub Actions is not starting jobs on {slug}: {text}; {len(rows)} pull request"
            f"{'' if len(rows)==1 else 's'} wait, and one Alert asks the owner")
        _,state=store.read()
        cond=state["hostRefused"]
        live=True
    if not live:
        return
    if not cond.get("alert"):
        if queue is None:
            from .alerts import queue_question as queue
        key=queue(cfg,store,state["epoch"],packet(state,cond["text"],cond["since"],len(rows)),
                  dict(route="owner",reason=f"GitHub Actions is not starting jobs on {slug}"))
        _update(cfg,store,lambda live_state:live_state["hostRefused"].update(alert=key))
        _,state=store.read()
        cond=state["hostRefused"]
    probe=cond.get("probe")
    if probe:
        outcome=started(slug,probe["head"],probe["at"],read=read)
        if outcome is None and now-probe["at"]>=PROBE_WAIT:
            outcome=False
        if outcome:
            _update(cfg,store,lambda live_state:live_state["hostRefused"].update(clearedAt=now,probe=None))
            say(f"GitHub Actions started a job on {slug} again: the condition is cleared, its Alert is withdrawn and "
                "the waiting pull requests are re-triggered")
        elif outcome is False:
            _update(cfg,store,lambda live_state:live_state["hostRefused"].update(probe=None,probeAt=now,answered=None))
        return
    if not (cond.get("answered") or now-cond.get("probeAt",0)>=PROBE_EVERY) or not rows:
        return
    chosen=sorted(rows,key=lambda pair:(member(state,pair[1]),int(pair[0])))[0]
    key,task=chosen
    if member(state,task):
        return
    published=task["publication"]
    try:
        for run in task["completionCheck"].get("runs") or []:
            rerun(slug,run)
            break
        else:
            raise Refused("no run to run again")
    except Refused:
        reopen(key,task)
    _update(cfg,store,lambda live_state:live_state["hostRefused"].update(
        probe=dict(key=key,pr=published["pr"],head=published["head"],at=now),probeAt=now,answered=None))
    say(f"Task #{key}: PR #{published['pr']} is probed with its check run again to see whether GitHub starts jobs")


def refused_packet(storage,slug,digest,*,read=None,load=read_plan):
    """Whether this gate-finding packet is failed checks the host never started: every check of it is such a job and it
    has no review comment."""
    try:
        found=json.loads(load(storage,digest))
    except (OSError,ValueError,TypeError,Refused):
        return False
    checks=found.get("checks") or []
    if found.get("gate")!="checks" or found.get("threads") or not checks or any(row.get("excerpt") or row.get("failing") for row in checks):
        return False
    for row in checks:
        job=str(row.get("url") or "").rsplit("/job/",1)
        if len(job)!=2 or not job[1].isdigit() or not refusal(slug,int(job[1]),read=read):
            return False
    return True


def refused_rounds(state,key,task,storage,slug,*,read=None,load=read_plan):
    """The turns of every round this Task spent on a gate finding whose checks the host never started, in all stages: the
    development turn that was sent for them and each review and completion turn on the head it delivered. Their
    Governor rulings follow (dispatch.process_fault_turns). Turns already noted are not named again."""
    noted=set(task.get("processFaultTurns") or [])
    found=[]
    for name in state.get("stages",{}).get(f"{key}/development",[]):
        row=state["actions"][name]
        cause=str(row.get("cause") or "")
        if not cause.startswith("correction/") or not refused_packet(storage,slug,cause.split("/",1)[1],read=read,load=load):
            continue
        found.append(name)
        for stage in ("conformance","qa","completion"):
            found+=[turn for turn in state.get("stages",{}).get(f"{key}/{stage}",[])
                    if row.get("head") and state["actions"][turn].get("inputHead")==row["head"]]
    return [name for name in dict.fromkeys(found) if name not in noted]


def credit_rounds(cfg,store,binding,storage,*,read=None,out=None):
    """Count, as turns lost to a fault of the process, every round opened by failed checks the host never started. Stage
    limits and the Governor's budget are then counted after the credit, and a park that only existed because of the
    uncounted turns is undone (owner_stop.credited_stage)."""
    say=out or (lambda text:print(text,file=sys.stderr,flush=True))
    _,state=store.read()
    if not state or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
        return
    for key,task in sorted(state.get("tasks",{}).items()):
        if key in state.get("landedTasks",{}):
            continue
        found=refused_rounds(state,key,task,storage,binding["slug"],read=read)
        if not found:
            continue
        def note(live,key=key,found=found):
            current=live["tasks"][key]
            new=[name for name in found if name not in (current.get("processFaultTurns") or [])]
            if not new:
                return False
            current["processFaultTurns"]=[*(current.get("processFaultTurns") or []),*new]
        if _update(cfg,store,note):
            say(f"Task #{key}: {len(found)} turns of rounds opened by hosted checks GitHub never started are credited as the "
                "process's own fault")


def stranded(state,key,task,storage,slug,*,read=None,load=read_plan):
    """The digest of a correction or delivery-gate decision this Task was sent for failed checks the host never started,
    else None: every check of the packet is such a job and the packet has no review comment."""
    digest=task.get("correction") if task.get("stage")=="development" and task.get("gateCorrection") else (
        (task.get("gateDecision") or {}).get("digest") if task.get("stage")=="adjudicate-delivery-gate"
        and (task.get("gateDecision") or {}).get("gate")=="checks" else None)
    if not digest:
        return None
    try:
        found=json.loads(load(storage,digest))
    except (OSError,ValueError,TypeError,Refused):
        return None
    checks=found.get("checks") or []
    if found.get("gate")!="checks" or found.get("threads") or not checks or any(row.get("excerpt") or row.get("failing") for row in checks):
        return None
    for row in checks:
        job=str(row.get("url") or "").rsplit("/job/",1)
        if len(job)!=2 or not job[1].isdigit() or not refusal(slug,int(job[1]),read=read):
            return None
    return digest


def return_stranded(cfg,store,binding,storage,*,read=None,clock=time.time,out=None):
    """A Task sent to its developer or to the delivery-gate decision for such failed checks goes back to waiting for its
    checks, and the turn it was given for them is credited as the process's own fault."""
    say=out or (lambda text:print(text,file=sys.stderr,flush=True))
    _,state=store.read()
    if not state or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
        return
    from .gate_findings import STAGES
    for key,task in sorted(state.get("tasks",{}).items()):
        digest=stranded(state,key,task,storage,binding["slug"],read=read)
        if not digest:
            continue
        def back(live):
            current=live["tasks"][key]
            if stranded(live,key,current,storage,binding["slug"],read=read)!=digest:
                return False
            now=int(clock())
            credited=bool(current.get("gateCorrection"))
            for row in live["actions"].values():
                if row.get("issue")==int(key) and row.get("status") in ("reserved","launched","acknowledged"):
                    row.update(status="settled",disposition="interrupted",settledAt=now)
            if credited:
                current["ownerTurns"]={name:max(0,count-1) if name in STAGES else count
                                       for name,count in (current.get("ownerTurns") or {}).items()}
            current["gateFindings"]=[item for item in current.get("gateFindings",[]) if item!=digest]
            current["resolved"]=[item for item in current.get("resolved",[]) if item!=digest]
            current["processFaultTurns"]=[*current.get("processFaultTurns",[]),dict(digest=digest,at=now,credited=credited)]
            published=current.get("publication") or {}
            for name in ("correction","gateCorrection","gateDecision","ownerDecision"):
                current.pop(name,None)
            current.update(stage="verify-task-completion",active=None,completionCheck=dict(
                next="await-task-checks",head=published.get("head"),pr=published.get("pr"),failed=["checks"],checks=[],
                evidence=None,outside=[]))
        if _update(cfg,store,back):
            say(f"Task #{key} returns to waiting for its hosted checks: they were never started by GitHub, which is no finding "
                "for its developer or the delivery-gate decision; its turn for them is credited as the process's own fault")
