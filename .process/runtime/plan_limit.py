"""Publish one recoverable tracker handoff for a plan with no remaining automatic review."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from .dispatch import Refused
from .journal import Conflict
from .plan_history import progress
from .pull_review import review_checkout
from .task_completion import task_status
from .task_links import owned_state,requirement_lock
from .tracker import query

FEEDBACK_LIMIT=2000


def public_feedback(text):
    text="\n".join("".join(c for c in line if c.isprintable()) for line in text.splitlines()).strip()
    text=re.sub(r"(?i)\b(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>]+","[link]",text)
    text=re.sub(r"(?<![\w/])([\"'`])(?:/|~/|[A-Za-z]:[\\/]|\\\\).*?\1","[path]",text)
    text=re.sub(r"(?<![\w/])(?:~?/|[A-Za-z]:[\\/]|\\\\)[^\s<>\x60]+","[path]",text)
    text=re.sub(r"@[A-Za-z0-9][\w.-]*(?:/[\w.-]+)?","[mention]",text)
    return text if len(text)<=FEEDBACK_LIMIT else text[:FEEDBACK_LIMIT-1].rstrip()+"…"


def stopped(state,issue):
    key=str(issue)
    if key in state.get("landedTasks",{}):
        return None
    info=progress(state,issue)
    last=info["latest"]
    if info["turnsUsed"]<5 or not last or last["result"] not in {"rejected","revision-required","exhausted"}:
        return None
    task=state.get("tasks",{}).get(key)
    if task and (task.get("approvedPlan") or task.get("stage") not in {"plan","owner-decision"}):
        return None
    return info


def feedback(cfg,latest):
    if "nativeAssessment" in latest:
        from .plans import read_plan
        report=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".native-reviews"),latest["nativeAssessment"]))
        return report["text"]
    if "feedback" in latest:
        return latest["feedback"] or "The historical record contains no written finding."
    from .worker_receipts import action_area
    digest=latest["finding"]
    raw=(action_area(cfg,latest["receipt"])/("finding-"+digest)).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=digest:
        raise Refused("plan limit finding differs from its signed receipt")
    report=json.loads(raw)
    rows=report["findings"] if report.get("kind")=="plan-findings" else [report]
    return "\n\n".join(f"{row.get('criterion') or row.get('step')}\nExpected: {row['expected']}\nObserved: {row['observed']}" for row in rows)


def native_status(binding,issue,target,fence):
    with review_checkout(binding) as source:
        root=Path(source["root"]).resolve(strict=True)
        script=(root/source["project"]["scripts"]["setStatus"]).resolve(strict=True)
        if not script.is_relative_to(root):
            raise Refused("plan handoff needs the registered status writer")
        fence()
        result=subprocess.run([script,str(issue),target],cwd=root,capture_output=True,stdin=subprocess.DEVNULL,timeout=300)
        if result.returncode:
            raise Refused("plan handoff needs native status readback")


def publish_limit(cfg,store,binding,issue,enabled,*,read=query,status=task_status,write=native_status,load=feedback):
    key=str(issue)
    with requirement_lock(cfg,f"plan-limit-{issue}"):
        _,state=owned_state(cfg,store,binding,enabled)
        epoch=state["epoch"]
        info=stopped(state,issue)
        if not info:
            return
        prior=state.get("planLimitHandoffs",{}).get(key,{})
        if prior.get("status")=="complete":
            return prior
        latest=info["latest"]
        scope=latest["candidate"]
        target=binding["project"].get("review",{}).get("queue",{}).get("needsReviewStatus")
        if not target:
            raise Refused("plan limit requires the project's configured owner-review status")
        path=f"repos/{binding['slug']}/issues/{issue}"
        marker=f"<!-- plan-review-escalation: #{issue} -->"
        qualifier="" if info["completeHistory"] else "at least "
        detail=public_feedback(load(cfg,latest))
        body=(f"{marker}\nAutomatic plan review ended after {info['turnsUsed']} consumed turns. "
              f"The review history contains {qualifier}{info['changedRevisions']} distinct changed revisions.\n\n"
              f"Plan `{scope}` awaits a decision on the latest unresolved feedback.\n\n"+
              "\n".join("    "+line for line in detail.splitlines()))
        digest=hashlib.sha256(body.encode()).hexdigest()
        def current():
            tip,state=owned_state(cfg,store,binding,enabled)
            if state["epoch"]!=epoch or state.get("retirement") or stopped(state,issue)!=info:
                raise Refused("plan limit ownership or evidence changed")
            return tip,state
        def save(status_name,comment=None):
            for _ in range(8):
                tip,live=current()
                old=live.setdefault("planLimitHandoffs",{}).get(key,{})
                if old and old["digest"]!=digest:
                    raise Refused("plan limit handoff evidence changed")
                row=dict(status=status_name,digest=digest,comment=comment)
                if old==row:
                    return False
                live["planLimitHandoffs"][key]=row
                try:
                    store.append(tip,live)
                    return True
                except Conflict:
                    continue
            raise Conflict("plan limit handoff needs journal reconciliation")
        def open_issue():
            native=read(["api",path])
            if native.get("number")!=issue or native.get("url","").casefold()!=("https://api.github.com/"+path).casefold():
                raise Refused("plan handoff read a different native issue")
            return native["state"]=="open"
        finished=binding["project"].get("tracker",{}).get("completion",{}).get("finished",[])
        if not open_issue() or status(binding,issue) in finished:
            return
        author=read(["api","user"])["login"]
        authors=binding["project"]["review"]["queue"].get("escalationAuthors",[author])
        if not isinstance(authors,list) or not all(isinstance(name,str) and name.strip() for name in authors):
            raise Refused("invalid registered escalation authors")
        authorized={name.casefold() for name in authors}
        if author.casefold() not in authorized:
            raise Refused("authenticated account is not a registered escalation author")
        def find():
            pages=read(["api","--paginate","--slurp",path+"/comments?per_page=100"])
            notes=[r for page in pages for r in page if r["user"]["login"].casefold() in authorized and r["body"].splitlines()[:1]==[marker]]
            if len(notes)>1:
                raise Refused("native plan handoff differs from its journaled evidence")
            if not notes:
                return None
            note=notes[0]
            if prior.get("comment") and prior["comment"]!=note["id"]:
                raise Refused("plan limit handoff no longer has its original native identity")
            if note["body"]!=body:
                if not note["body"].startswith(marker+f"\nplan-review stopped automatic review of #{issue}"):
                    raise Refused("existing plan handoff changed outside the recorded review")
                current()
                endpoint=f"repos/{binding['slug']}/issues/comments/{note['id']}"
                read(["api","--method","PATCH",endpoint,"-f","body="+body])
                revised=read(["api",endpoint])
                if revised["id"]!=note["id"] or revised["body"]!=body or revised["user"]["login"]!=note["user"]["login"]:
                    raise Refused("updated plan handoff needs native readback")
            return note["id"]
        comment=find()
        if comment is None and not prior:
            if save("comment-intent"):
                current()
                read(["api","--method","POST",path+"/comments","-f","body="+body])
            comment=find()
        if comment is None:
            raise Refused("plan limit comment awaits native readback")
        save("comment-confirmed",comment)
        if status(binding,issue)!=target:
            current()
            if not open_issue() or status(binding,issue) in finished:
                return
            write(binding,issue,target,current)
        if status(binding,issue)!=target:
            raise Refused("plan limit status awaits native readback")
        save("complete",comment)
        return dict(status="complete",digest=digest,comment=comment)
