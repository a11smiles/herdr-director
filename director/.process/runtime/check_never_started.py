"""A required hosted check that GitHub never started is a fault the process repairs, never a wait without an end.

"The hosted checks are still running" is true only while a required check (the contexts the base branch's rules name) has
a run queued or in progress on the CURRENT head. A required context with no run at all on the head GRACE seconds after
the process first saw it (or after the pull request was marked ready) is "required check `name` never started on
<sha7>". The process then starts it again itself, by closing and opening the pull request, at most RETRIES times GRACE
seconds apart; when that has not helped it raises ONE project Alert naming the check and the head. Evaluations live in
files of the evidence storage (the promotion service has no journal); a broker pass mirrors them into the journal, raises
the Alert and withdraws it when the check has started or nothing waits on it any more."""
import hashlib
import json
from pathlib import Path
import sys
import time

from .dispatch import Refused

PREFIX="check-never-started/"
GRACE=600
RETRIES=2
OPTIONS=["fixed"]
IDLE=1800          # an evaluation nothing refreshed for this long no longer has anything waiting on it
REQUIRED_TTL=3600
_required={}


def required_contexts(slug,base,*,read=None,now=None):
    """The required status contexts of the base branch's rules, read through the gateway and cached."""
    now=time.time() if now is None else now
    held=_required.get((slug,base))
    if held and now-held[0]<REQUIRED_TTL:
        return held[1]
    if read is None:
        from .tracker import query as read
    names=sorted({check["context"] for rule in read(["api",f"repos/{slug}/rules/branches/{base}"])
                  if rule.get("type")=="required_status_checks"
                  for check in (rule.get("parameters") or {}).get("required_status_checks",[])})
    _required[(slug,base)]=(now,names)
    return names


def runs_on(slug,head,*,read=None):
    """{check name: status} of the check runs on this head; a run in progress outranks a finished one."""
    if read is None:
        from .tracker import query as read
    found={}
    for page in read(["api","--paginate","--slurp",f"repos/{slug}/commits/{head}/check-runs?per_page=100"]):
        for row in page.get("check_runs",[]):
            old=found.get(row["name"])
            if old in ("queued","in_progress") and row["status"]=="completed":
                continue
            found[row["name"]]=row["status"]
    return found


def has_run(context,runs):
    return any(context==name or context.endswith(" / "+name) or name.endswith(" / "+context) for name in runs)


def running(required,runs):
    """Whether a required check has a run that is queued or in progress."""
    return any(status in ("queued","in_progress") and has_run(name,{run:status}) for name in required
               for run,status in runs.items())


def epoch_of(value):
    from .host_refusal import epoch
    return epoch(value) if value else None


def stamp(at):
    return time.strftime("%H:%M:%SZ",time.gmtime(at))


def reason(rec):
    return f"required check `{rec['name']}` never started on {rec['head'][:7]} (waiting for it since {stamp(rec['since'])})"


def path_of(storage,pr,head):
    return Path(storage)/"never-started"/f"{pr}-{head[:12]}.json"


def load(path):
    try:
        return json.loads(path.read_text())
    except (OSError,ValueError):
        return None


def save(path,rec):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(".tmp")
    temp.write_text(json.dumps(rec,sort_keys=True))
    temp.replace(path)


def evaluate(slug,base,pr,head,storage,*,reopen,since=None,kind="task",key=None,read=None,now=None):
    """The reason a required check waits, or None when every required check has started. Acts as it goes: starts the
    check again by `reopen()` once GRACE seconds have passed, and records the Alert due after RETRIES such attempts."""
    now=int(time.time() if now is None else now)
    try:
        required=required_contexts(slug,base,read=read,now=now)
        runs=runs_on(slug,head,read=read)
    except (Refused,OSError,ValueError,KeyError,TypeError):
        return None
    path=path_of(storage,pr,head)
    rec=load(path)
    missing=[name for name in required if not has_run(name,runs)]
    if not missing:
        if rec and not rec.get("clearedAt"):
            save(path,dict(rec,clearedAt=now,seenAt=now))
        return None
    name=missing[0]
    if not rec or rec.get("clearedAt") or rec["name"]!=name:
        print(f"PR #{pr} waits for required check `{name}`, which has no run on {head[:7]}",file=sys.stderr,flush=True)
        rec=dict(slug=slug,pr=pr,head=head,name=name,since=max(now,int(since or 0)),tries=0,lastAt=0,alert=None,
                 kind=kind,key=key,clearedAt=None)
    rec["since"]=max(rec["since"],int(since or 0))
    rec["seenAt"]=now
    last=max(rec["since"],rec["lastAt"])
    if now-last>=GRACE:
        if rec["tries"]<RETRIES:
            rec.update(tries=rec["tries"]+1,lastAt=now)
            save(path,rec)
            print(f"Required check `{name}` never started on {head[:7]} of PR #{pr}: the pull request is closed and opened "
                  f"again to start it (attempt {rec['tries']} of {RETRIES})",file=sys.stderr,flush=True)
            try:
                reopen()
            except Refused as error:
                print("Required check restart refused: "+" ".join(str(error).split())[:300],file=sys.stderr,flush=True)
        elif not rec.get("due"):
            rec["due"]=now
            print(f"Required check `{name}` never started on {head[:7]} of PR #{pr} after {RETRIES} restarts: the owner is "
                  "asked once",file=sys.stderr,flush=True)
    save(path,rec)
    return reason(rec)


def train_reopen(slug,pr,storage):
    """Close and open the train again. The marker is written first, so a train left closed is opened by the next pass
    (finish_reopen) and never read as abandoned."""
    from . import gate_findings
    marker=Path(storage)/"never-started"/f"reopening-{pr}.json"
    marker.parent.mkdir(parents=True,exist_ok=True)
    marker.write_text(json.dumps(dict(pr=pr,at=int(time.time()))))
    gate_findings.reopen_pull(slug,pr)
    marker.unlink(missing_ok=True)


def finish_reopen(slug,pr,storage,*,query=None):
    """Open a train this process closed to start its check and could not open again. True when it did."""
    marker=Path(storage)/"never-started"/f"reopening-{pr}.json"
    if not marker.exists():
        return False
    if query is None:
        from .tracker import query
    from . import gate_findings
    pull=query(["api",f"repos/{slug}/pulls/{pr}"])
    if pull.get("state")=="closed" and not pull.get("merged_at") and not pull.get("merged"):
        gate_findings.open_pull(slug,pr)
    marker.unlink(missing_ok=True)
    return True


def packet(slug,rec):
    action=f"{PREFIX}{rec['pr']}/{rec['head'][:12]}"
    evidence=(f"GitHub never started the required check `{rec['name']}` on {rec['head'][:7]} of pull request #{rec['pr']} in "
              f"{slug}; it has waited since {stamp(rec['since'])} and the process closed and opened the pull request "
              f"{rec['tries']} times to start it. Nothing merges meanwhile. Answer fixed once it can start; the process "
              "withdraws this Alert itself when the check starts.")
    return dict(project=slug,issue=None,action=action,category="implementation",criteria=[],risk="unknown",options=list(OPTIONS),
                evidence=" ".join(evidence.split()),measurement=hashlib.sha256(f"{slug}/{action}".encode()).hexdigest())


def alert_text(details):
    return details["reason"],details["evidence"]


def stale(state,rec,details):
    """The Alert is current only while the condition it names stands."""
    action=str(details.get("action"))
    if not action.startswith(PREFIX):
        return False
    cond=(state.get("checkNeverStarted") or {}).get(action)
    return not cond or bool(cond.get("clearedAt"))


def _update(cfg,store,change):
    from .journal import Conflict
    for _ in range(8):
        tip,state=store.read()
        if (state.get("owner") or {}).get("machine")!=cfg["machine"]:
            return False
        if change(state) is False:
            return False
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    raise Conflict("check restart record busy")


def candidates(state):
    """(key, Task) of every Task whose completion waits on its hosted checks for the head it published."""
    found=[]
    for key,task in state.get("tasks",{}).items():
        check=task.get("completionCheck") or {}
        published=task.get("publication") or {}
        if (check.get("next") in ("await-task-checks","await-existing-pr-ci") and check.get("head")==published.get("head")
                and published.get("pr") and not published.get("merged") and key not in state.get("landedTasks",{})):
            found.append((key,task))
    return found


def sweep(cfg,store,binding,storage,*,reopen,queue=None,read=None,clock=time.time):
    """One pass: look at every Task waiting on its checks, mirror the evaluations into the journal, and raise or
    withdraw the one Alert of each condition."""
    now=int(clock())
    _,state=store.read()
    if not state or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
        return
    slug,base=binding["slug"],binding["branch"]
    first=None
    for key,task in candidates(state):
        published=task["publication"]
        try:
            evaluate(slug,base,published["pr"],published["head"],storage,kind="task",key=key,read=read,now=now,
                     reopen=lambda key=key,task=task:reopen(key,task))
            from .read_faults import clear,holder
            clear(holder(cfg.get("project")),"Check sweep",key)
        except Exception as error:
            # One Task whose checks cannot be read now is read again next pass; the Tasks after it are evaluated. The
            # same failure for five minutes is said once as a process defect.
            from .dispatch import transient
            from .read_faults import hold,holder
            if transient(error):
                hold(holder(cfg.get("project")),"Check sweep",error,issue=key)
            first=first or error
    root=Path(storage)/"never-started"
    for path in sorted(root.glob("*.json")) if root.exists() else []:
        rec=load(path)
        if not rec or "head" not in rec:
            continue
        action=f"{PREFIX}{rec['pr']}/{rec['head'][:12]}"
        over=bool(rec.get("clearedAt")) or now-rec.get("seenAt",0)>=IDLE
        held=(state.get("checkNeverStarted") or {}).get(action)
        if over:
            if held and not held.get("clearedAt"):
                _update(cfg,store,lambda live:live["checkNeverStarted"][action].update(clearedAt=now))
                print(f"Required check `{rec['name']}` on PR #{rec['pr']} is no longer waited on: its Alert is withdrawn",
                      file=sys.stderr,flush=True)
            if now-rec.get("seenAt",0)>=2*IDLE:
                path.unlink(missing_ok=True)
            continue
        if not rec.get("due"):
            continue
        if not held:
            _update(cfg,store,lambda live:live.setdefault("checkNeverStarted",{}).setdefault(action,dict(alert=None,clearedAt=None)))
            _,state=store.read()
            held=state["checkNeverStarted"][action]
        if held.get("alert"):
            continue
        if queue is None:
            from .alerts import queue_question as queue
        alert=queue(cfg,store,state["epoch"],packet(slug,rec),
                    dict(route="owner",reason=f"Required check `{rec['name']}` never started on {rec['head'][:7]}"))
        _update(cfg,store,lambda live:live["checkNeverStarted"][action].update(alert=alert))
        _,state=store.read()
    if first:
        raise first
