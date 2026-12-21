"""Publish verified preparation through the project's conditional status writer."""
import hashlib
import os
from pathlib import Path
import re
import subprocess

from .authority import canonical
from .directions import effective
from .dispatch import Refused
from .journal import Conflict, turns
from .plans import extract_scope,read_plan
from .pull_review import review_checkout
from .task_completion import task_status
from .task_links import owned_state,requirement_lock
from .tracker import query
from .launch_argv import argv_for


def publication_plan(scope,report,packets):
    items={r["issue"]:r for r in scope["items"]}
    problems=[]
    excluded=set(report.get("excludedDelivered",[]))
    def gap(n,reason):
        issue=dict(issue=n,reason=reason)
        if issue not in problems:
            problems.append(issue)
    for r in report["scopeGaps"]+report["evidenceGaps"]+report["awaitingCapacity"]:
        gap(r.get("issue"),r.get("reason") or "await "+r["stage"])
    for r in report["requirements"]:
        if not r["ready"]:
            gap(r["requirement"],r.get("next","resolve Requirement coverage"))
    for r in report["features"]:
        if not r.get("coverage") or any(c["missing"] for c in r["coverage"]) or r.get("questionRoutes"):
            gap(r["feature"],"resolve Feature coverage or decisions")
    for r in report["taskReadiness"]:
        if not r["ready"] and r["issue"] not in excluded:
            gap(r["issue"],"resolve Task readiness")
    for r in report["priorWork"]:
        if r.get("next") not in {"check-task-readiness","reconcile-in-flight-ownership"} and r["task"] not in excluded:
            gap(r["task"],r.get("next","resolve prior-work review"))
    conflicts=report["conflicts"]
    if not conflicts["ready"]:
        for r in conflicts.get("gaps",[]):
            for n in r.get("issues") or r.get("affected") or [r.get("issue")]:
                gap(n,r["reason"])
        if not conflicts.get("gaps"):
            gap(None,conflicts.get("next","await iteration conflict review"))
    finished=set(report["finishedTasks"])
    observed=sorted(set(scope["tasks"])-finished)
    tasks=sorted(set(observed)-excluded)
    families=sorted({items[n]["parent"] for n in tasks if items[n]["parent"] in scope["requirements"]})
    features=sorted({items[n]["parent"] for n in families if items[n]["parent"] in scope["features"]})
    for n in tasks+families+features:
        if not items[n]["status"]:
            gap(n,"missing native project status")
    target=[n for n in tasks+families+features if items[n]["status"]=="Todo" and items[n]["state"]=="OPEN"]
    if not target:
        return dict(targets=[],gaps=problems)
    for key,field,expected in (("requirements","requirement",families),("features","feature",features),
                               ("taskReadiness","issue",tasks),("priorWork","task",tasks)):
        observed={r[field] for r in report[key]}
        for n in sorted(set(expected)-observed):
            gap(n,"missing "+key+" evidence")
    written={p["task"]:[c["text"] for c in p["criteria"]] for p in packets if "criteria" in p and "task" in p}
    for n in tasks:
        if not written.get(n):
            gap(n,"missing measured Task criteria")
    refs={}
    for key,field,stage in (("requirements","requirement","requirement-review"),("features","feature","requirement-review"),
                            ("priorWork","task","prior-work-review")):
        for r in report[key]:
            if r.get("receipt"):
                refs[f"{r[field]}/{stage}"]=r["receipt"]
            else:
                gap(r[field],"missing signed "+stage+" receipt")
    iteration_key=hashlib.sha256(canonical([scope["repository"],scope["project"],scope["iteration"]])).hexdigest()
    if len(tasks)>1:
        if conflicts.get("receipt"):
            refs[f"iteration/{iteration_key}/iteration-conflict-review"]=conflicts["receipt"]
        else:
            gap(None,"missing signed iteration conflict receipt")
    hierarchy=[[n,items[n]["kind"],items[n]["parent"],items[n]["iteration"]] for n in tasks+families+features]
    digest=hashlib.sha256(canonical(dict(iteration=iteration_key,criteria=written,receipts=refs,hierarchy=hierarchy))).hexdigest()
    return dict(targets=target,gaps=problems,criteria=written,receipts=refs,digest=digest,iterationKey=iteration_key,
                anchor=min(features or families or tasks),tasks=tasks,observed=observed)


def signed_plans(cfg,state,plan,eligible):
    missing=[]
    for n in eligible:
        task=state.get("tasks",{}).get(str(n),{})
        history=state["stages"].get(f"{n}/plan",[])
        review=state["actions"].get(history[-1],{}) if history else {}
        digest=task.get("approvedPlan")
        if (not digest or task.get("criteria")!=plan["criteria"][n] or review.get("plan")!=digest or review.get("issue")!=n or review.get("stage")!="plan"
                or review.get("status")!="settled" or review.get("disposition")!="approved"):
            missing.append(n)
            continue
        try:
            extract_scope(read_plan(Path(cfg["witness"]).with_suffix(".plans"),digest).decode(),plan["criteria"][n])
        except (OSError,Refused,UnicodeError):
            missing.append(n)
    return missing


def owner_signoff(cfg,state,binding,plan,read=query):
    action="iteration-plan/"+plan["iterationKey"]+"/"+plan["digest"]
    scope=dict(issue=plan["anchor"],action=action)
    command="Approve iteration plan "+plan["digest"]
    entries=[row for row in effective(cfg,state,scope["issue"],action) if row["scope"]==scope]
    if entries:
        return entries[-1]["instruction"].strip().casefold() in {"approve","approved",command.casefold()}
    owner=binding["project"].get("productOwnerLogin")
    if not owner:
        return False
    path=f'repos/{binding["slug"]}/issues/{plan["anchor"]}'
    pages=read(["api","--paginate","--slurp",path+"/comments?per_page=100"])
    rulings=[c["body"].strip().casefold() for page in pages for c in page
             if c["user"]["login"].casefold()==owner.casefold() and c["issue_url"].casefold()==("https://api.github.com/"+path).casefold()
             and re.fullmatch(r"(approve|revoke) iteration plan "+plan["digest"],c["body"].strip(),re.IGNORECASE)]
    return bool(rulings and rulings[-1]==command.casefold())


def native_planned(source,n):
    root=Path(source["root"]).resolve(strict=True)
    from .config import registered_program
    writer = registered_program(source, "setStatus")
    run=subprocess.run([*argv_for(writer),"--plan-if-todo",str(n)],cwd=root,stdin=subprocess.DEVNULL,text=True,capture_output=True,
                       env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)),timeout=900)
    if run.returncode:
        raise Refused(f"conditional status writer refused #{n} (exit {run.returncode})")


def require_digest(plan,state,n,stage,packet):
    reference=plan["receipts"][f"{n}/{stage}"]
    if state["actions"][reference].get("contextDigest")!=packet["digest"]:
        raise Refused(f"current scope differs from signed {stage} for #{n}")


def recheck_requirements(binding,plan,state,work,read):
    from .feature_review import feature_packet
    from .requirement_context import requirement_context
    for receipt in plan["receipts"].values():
        action=state["actions"][receipt]
        if action["stage"]=="requirement-review":
            n=action["issue"]
            packet=(feature_packet(binding,n,work[0],read=read) if action.get("planningSubject")=="feature"
                    else requirement_context(binding,n,read=read))
            require_digest(plan,state,n,"requirement-review",packet)


def recheck_tasks(binding,scope,plan,state,work,read):
    """Re-measure every observed Task against its signed prior-work review; the packets of the iteration's own Tasks."""
    from .preparation import preparation_task
    from .tracker import task_readiness
    tasks=[]
    for n in plan["observed"]:
        if n in plan["tasks"]:
            measured=task_readiness(binding["root"],n)
            if measured["issue"]!=n or measured["ready"] is not True:
                raise Refused(f"current Definition of Ready failed for #{n}")
        packet=preparation_task(binding,scope,n,read=read,work=work)
        require_digest(plan,state,n,"prior-work-review",packet)
        if n in plan["tasks"]:
            tasks.append(packet)
    return tasks


def recheck_scope(binding,scope,plan,state,read):
    from .iteration_conflicts import iteration_packet
    from .preparation import open_work
    work=open_work(binding,read)
    recheck_requirements(binding,plan,state,work,read)
    tasks=recheck_tasks(binding,scope,plan,state,work,read)
    if len(tasks)>1:
        cross=iteration_packet(binding,scope,tasks,work[0],read=read)
        action=state["actions"][plan["receipts"]["iteration/"+plan["iterationKey"]+"/iteration-conflict-review"]]
        if action["contextDigest"]!=cross["digest"]:
            raise Refused("native dependencies changed after iteration conflict review")


def live_publication(cfg,store,binding,enabled,epoch,plan):
    """The owned journal state while the Director that planned this publication still owns it with its evidence."""
    tip,state=owned_state(cfg,store,binding,enabled)
    if state["epoch"]!=epoch or state.get("retirement"):
        raise Refused("iteration publication lost the owning Director")
    for stage,receipt in plan["receipts"].items():
        action=state["actions"].get(receipt,{})
        if (state["stages"].get(stage,[])[-1:]!=[receipt] or action.get("status")!="settled"
                or action.get("disposition")!="approved" or not action.get("assessment")):
            raise Refused("preparation evidence changed before publishing "+stage)
    return tip,state


def record_publication(store,live,key,plan,n,result):
    for _ in range(8):
        tip,state=live()
        ledger=state.setdefault("iterationPublications",{}).setdefault(key,{})
        entry=ledger.setdefault(plan["digest"],{})
        if entry.get(str(n))==result:
            return
        entry[str(n)]=result
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("iteration publication needs journal reconciliation")


def membership(scope):
    return sorted((r["issue"],r["kind"],r["parent"],r["iteration"],r["state"],r["item"]) for r in scope["items"])


def publish_target(cfg,store,binding,plan,key,n,missing,live,source,read,status,write,signoff):
    """Move one Todo target to Planned through the status writer; the status it ends with."""
    _,state=live()
    before=status(binding,n)
    if before is None:
        raise Refused(f"issue #{n} is missing from its project during publication")
    if before!="Todo":
        record_publication(store,live,key,plan,n,before)
        return before
    if missing and not signoff(cfg,state,binding,plan,read):
        raise Refused("iteration plan sign-off changed before publication")
    record_publication(store,live,key,plan,n,"pending")
    live()
    write(source,n)
    after=status(binding,n)
    if after in {None,"Todo"}:
        raise Refused(f"missing Planned status readback for #{n}")
    record_publication(store,live,key,plan,n,after)
    return after


def publish_iteration(cfg,store,binding,scope,report,packets,enabled,*,read=query,checkout=review_checkout,
                      status=task_status,write=native_planned,signoff=owner_signoff,observe=None,confirm=recheck_scope):
    from .preparation import iteration_scope
    plan=publication_plan(scope,report,packets)
    key=hashlib.sha256(canonical([scope["repository"],scope["project"],scope["iteration"]])).hexdigest()
    recover_observations(cfg,store,binding,key,enabled,status)
    if plan["gaps"]:
        return dict(ready=False,next="resolve-preparation-gaps",gaps=plan["gaps"])
    if not plan["targets"]:
        return dict(ready=True,next="no-pending-transitions",planned=[])
    with requirement_lock(cfg,"publish-"+key):
        _,initial=owned_state(cfg,store,binding,enabled)
        epoch=initial["epoch"]
        def live():
            return live_publication(cfg,store,binding,enabled,epoch,plan)
        _,state=live()
        missing=signed_plans(cfg,state,plan,set(plan["targets"]).intersection(plan["tasks"]))
        if missing and not signoff(cfg,state,binding,plan,read):
            return dict(ready=False,next="await-plan-signoff",issues=sorted(missing),digest=plan["digest"],anchor=plan["anchor"])
        fresh=(observe or iteration_scope)(binding,scope["iteration"],read=read)
        if fresh["gaps"] or membership(fresh)!=membership(scope):
            raise Refused("iteration membership changed before Planned publication")
        confirm(binding,fresh,plan,state,read)
        planned=[]
        preserved=[]
        with checkout(binding) as source:
            for n in plan["targets"]:
                after=publish_target(cfg,store,binding,plan,key,n,missing,live,source,read,status,write,signoff)
                if after=="Planned":
                    planned.append(n)
                else:
                    preserved.append(dict(issue=n,status=after))
        return dict(ready=True,next="published",planned=planned,preserved=preserved,digest=plan["digest"])


def recover_observations(cfg,store,binding,key,enabled,status):
    """A lost final writer response can leave no Todo target on the next inventory."""
    for _ in turns(store, 8):
        tip,state=owned_state(cfg,store,binding,enabled)
        changed=False
        for entry in state.get("iterationPublications",{}).get(key,{}).values():
            for issue,previous in list(entry.items()):
                if previous=="pending":
                    current=status(binding,int(issue))
                    if current not in {None,"Todo"}:
                        entry[issue]=current
                        changed=True
        if not changed:
            return
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("pending status readbacks changed during recovery")
