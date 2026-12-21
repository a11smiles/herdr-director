"""Publish one recoverable tracker handoff for a plan with no remaining automatic review."""
import hashlib
import json
import os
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
from .launch_argv import argv_for

FEEDBACK_LIMIT=2000


def public_feedback(text):
    text="\n".join("".join(c for c in line if c.isprintable()) for line in text.splitlines()).strip()
    text=re.sub(r"(?i)\b(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>]+","[link]",text)
    text=re.sub(r"(?<![\w/])([\"'`])(?:/|~/|[A-Za-z]:[\\/]|\\\\).*?\1","[path]",text)
    text=re.sub(r"(?<![\w/])(?:~?/|[A-Za-z]:[\\/]|\\\\)[^\s<>\x60]+","[path]",text)
    text=re.sub(r"@[A-Za-z0-9][\w.-]*(?:/[\w.-]+)?","[mention]",text)
    return text if len(text)<=FEEDBACK_LIMIT else text[:FEEDBACK_LIMIT-1].rstrip()+"…"


def defect_held(task):
    """Whether the Task is parked as a defect of the process, which its owner is not asked about: no answer is needed,
    so the board must not say that one is."""
    own=(task or {}).get("ownerDecision") or {}
    return bool(own.get("defect") and own.get("governor")=="stop" and not own.get("ask"))


def stopped(state,issue):
    key=str(issue)
    if key in state.get("landedTasks",{}) or defect_held(state.get("tasks",{}).get(key)):
        return None
    info=progress(state,issue)
    last=info["latest"]
    if info["turnsUsed"]<5 or not last or last["result"] not in {"rejected","revision-required","exhausted"}:
        return None
    task=state.get("tasks",{}).get(key)
    if task and (task.get("approvedPlan") or task.get("stage") not in {"plan","owner-decision"}):
        return None
    if task:
        # While a turn of the Task is out, or the dispatch still has a plan review to give (it gives back turns the
        # history counts: an overturned finding, an outage, turns its owner added), the review has not ended: a
        # hand-off now would take the Task off the board under a review that may approve it.
        from .dispatch import owner_turns,refunded_turns
        if task.get("active") or info["turnsUsed"]-owner_turns(state,issue,"plan")-refunded_turns(state,issue,"plan")<5:
            return None
    return info


def owed(state,issue):
    """Whether the owner's review status is to be set for this plan history. A registered Task whose plan review has no
    turn left is the Governor's: the stage with no turn is stopped for a ruling (dispatch_wait, stop_rulings), which gives
    it turns or holds it, and nobody is asked. Only a history no Task of this project carries is handed to the board."""
    return str(issue) not in state.get("tasks",{}) and stopped(state,issue)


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
        from .config import registered_program
        script = registered_program(source, "setStatus")
        fence()
        result=subprocess.run([*argv_for(script),str(issue),target],cwd=root,capture_output=True,stdin=subprocess.DEVNULL,
                              env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)),timeout=300)
        if result.returncode:
            raise Refused("plan handoff needs native status readback")


# The status a Task goes back to when its plan-limit hand-off is withdrawn: its plan is approved.
PLANNED="Planned"


def withdraw_limit(cfg,store,binding,issue,fence,*,status=task_status,write=native_status):
    """Take back the process's own plan-limit hand-off of a Task whose plan was approved after all: the status the
    hand-off set keeps the project's start command from starting it. True when a hand-off was withdrawn."""
    key=str(issue)
    _,state=store.read()
    task=(state or {}).get("tasks",{}).get(key) or {}
    if key not in (state or {}).get("planLimitHandoffs",{}) or not task.get("approvedPlan"):
        return False
    if status(binding,issue)==review_target(binding):
        write(binding,issue,PLANNED,fence)
        if status(binding,issue)!=PLANNED:
            raise Refused("withdrawn plan hand-off awaits native status readback")
    for _ in range(8):
        tip,live=fence()
        live.get("planLimitHandoffs",{}).pop(key,None)
        if not live.get("planLimitHandoffs"):
            live.pop("planLimitHandoffs",None)
        try:
            store.append(tip,live)
            return True
        except Conflict:
            continue
    raise Conflict("plan limit hand-off needs journal reconciliation")


def liftable(state,issue):
    """Whether this Task's published plan-limit hand-off no longer stands: it is not landed, the Task is known, and its
    plan is not approved (withdraw_limit takes that hand-off back), its plan review has not ended with no turn left (a turn lost to a process fault is given back, or the Task is held
    as a defect of the process, which asks its owner nothing)."""
    key=str(issue)
    return bool(state.get("planLimitHandoffs",{}).get(key,{}).get("status")=="complete" and key in state.get("tasks",{})
                and key not in state.get("landedTasks",{}) and not state["tasks"][key].get("approvedPlan")
                and not owed(state,issue))


LIFTED=("Automatic plan review is open again for this Task. It was handed to the owner as out of reviews, and the process "
        "has since given its plan review a turn back or is repairing a defect in the process itself. No answer is needed.")


def lift_limit(cfg,store,binding,issue,enabled,*,read=query,status=task_status,write=native_status,working=None):
    """Take back a hand-off that no longer stands: the board status the hand-off set returns to the Task's working
    status, its comment says no answer is needed, and the record is removed. True when one was lifted."""
    key=str(issue)
    with requirement_lock(cfg,f"plan-limit-{issue}"):
        _,state=owned_state(cfg,store,binding,enabled)
        if not liftable(state,issue):
            return False
        prior=state["planLimitHandoffs"][key]
        epoch=state["epoch"]
        def fence():
            tip,live=owned_state(cfg,store,binding,enabled)
            if live["epoch"]!=epoch or live.get("retirement") or not liftable(live,issue):
                raise Refused("plan limit ownership or evidence changed")
            return tip,live
        target=working or "In Progress"
        if status(binding,issue)==review_target(binding):
            write(binding,issue,target,fence)
            if status(binding,issue)!=target:
                raise Refused("lifted plan hand-off awaits native readback")
        path=f"repos/{binding['slug']}/issues/comments/{prior['comment']}"
        note=read(["api",path])
        if (prior.get("comment") and note.get("id")==prior["comment"] and note["body"].splitlines()[:1]==[marker_for(issue)]
                and LIFTED not in note["body"]):
            authorized_authors(binding,read(["api","user"])["login"])
            fence()
            read(["api","--method","PATCH",path,"-f","body="+marker_for(issue)+"\n"+LIFTED])
        for _ in range(8):
            tip,live=fence()
            live.get("planLimitHandoffs",{}).pop(key,None)
            if not live.get("planLimitHandoffs"):
                live.pop("planLimitHandoffs",None)
            try:
                store.append(tip,live)
                return True
            except Conflict:
                continue
    raise Conflict("plan limit hand-off needs journal reconciliation")


def handoff_body(issue,info,detail):
    qualifier="" if info["completeHistory"] else "at least "
    return (f"{marker_for(issue)}\nAutomatic plan review ended after {info['turnsUsed']} consumed turns. "
            f"The review history contains {qualifier}{info['changedRevisions']} distinct changed revisions.\n\n"
            f"Plan `{info['latest']['candidate']}` awaits a decision on the latest unresolved feedback.\n\n"+
            "\n".join("    "+line for line in detail.splitlines()))


def marker_for(issue):
    return f"<!-- plan-review-escalation: #{issue} -->"


def review_target(binding):
    target=binding["project"].get("review",{}).get("queue",{}).get("needsReviewStatus")
    if not target:
        raise Refused("plan limit requires the project's configured owner-review status")
    return target


def authorized_authors(binding,author):
    authors=binding["project"]["review"]["queue"].get("escalationAuthors",[author])
    if not isinstance(authors,list) or not all(isinstance(name,str) and name.strip() for name in authors):
        raise Refused("invalid registered escalation authors")
    authorized={name.casefold() for name in authors}
    if author.casefold() not in authorized:
        raise Refused("authenticated account is not a registered escalation author")
    return authorized


class Handoff:
    """Journaled state and native tracker access for one plan-limit handoff."""

    def __init__(self,cfg,store,binding,issue,enabled,read,info,prior,body):
        self.cfg,self.store,self.binding,self.issue,self.enabled,self.read=cfg,store,binding,issue,enabled,read
        self.key=str(issue)
        self.info,self.prior,self.body=info,prior,body
        self.digest=hashlib.sha256(body.encode()).hexdigest()
        self.path=f"repos/{binding['slug']}/issues/{issue}"
        self.marker=marker_for(issue)
        self.epoch=owned_state(cfg,store,binding,enabled)[1]["epoch"]

    def current(self):
        tip,state=owned_state(self.cfg,self.store,self.binding,self.enabled)
        if state["epoch"]!=self.epoch or state.get("retirement") or stopped(state,self.issue)!=self.info:
            raise Refused("plan limit ownership or evidence changed")
        return tip,state

    def save(self,status_name,comment=None):
        for _ in range(8):
            tip,live=self.current()
            old=live.setdefault("planLimitHandoffs",{}).get(self.key,{})
            if old and old["digest"]!=self.digest:
                raise Refused("plan limit handoff evidence changed")
            row=dict(status=status_name,digest=self.digest,comment=comment)
            if old==row:
                return False
            live["planLimitHandoffs"][self.key]=row
            try:
                self.store.append(tip,live)
                return True
            except Conflict:
                continue
        raise Conflict("plan limit handoff needs journal reconciliation")

    def open_issue(self):
        native=self.read(["api",self.path])
        if native.get("number")!=self.issue or native.get("url","").casefold()!=("https://api.github.com/"+self.path).casefold():
            raise Refused("plan handoff read a different native issue")
        return native["state"]=="open"

    def find(self,authorized):
        pages=self.read(["api","--paginate","--slurp",self.path+"/comments?per_page=100"])
        notes=[r for page in pages for r in page
               if r["user"]["login"].casefold() in authorized and r["body"].splitlines()[:1]==[self.marker]]
        if len(notes)>1:
            raise Refused("native plan handoff differs from its journaled evidence")
        if not notes:
            return None
        note=notes[0]
        if self.prior.get("comment") and self.prior["comment"]!=note["id"]:
            raise Refused("plan limit handoff no longer has its original native identity")
        if note["body"]!=self.body:
            self.revise(note)
        return note["id"]

    def revise(self,note):
        if not note["body"].startswith(self.marker+f"\nplan-review stopped automatic review of #{self.issue}"):
            raise Refused("existing plan handoff changed outside the recorded review")
        self.current()
        endpoint=f"repos/{self.binding['slug']}/issues/comments/{note['id']}"
        self.read(["api","--method","PATCH",endpoint,"-f","body="+self.body])
        revised=self.read(["api",endpoint])
        if revised["id"]!=note["id"] or revised["body"]!=self.body or revised["user"]["login"]!=note["user"]["login"]:
            raise Refused("updated plan handoff needs native readback")

    def ensure_comment(self,authorized):
        comment=self.find(authorized)
        if comment is None and not self.prior:
            if self.save("comment-intent"):
                self.current()
                self.read(["api","--method","POST",self.path+"/comments","-f","body="+self.body])
            comment=self.find(authorized)
        if comment is None:
            raise Refused("plan limit comment awaits native readback")
        return comment


def publish_limit(cfg,store,binding,issue,enabled,*,read=query,status=task_status,write=native_status,load=feedback):
    key=str(issue)
    with requirement_lock(cfg,f"plan-limit-{issue}"):
        _,state=owned_state(cfg,store,binding,enabled)
        info=stopped(state,issue)
        if not info:
            return
        prior=state.get("planLimitHandoffs",{}).get(key,{})
        if prior.get("status")=="complete":
            return prior
        target=review_target(binding)
        job=Handoff(cfg,store,binding,issue,enabled,read,info,prior,handoff_body(issue,info,public_feedback(load(cfg,info["latest"]))))
        finished=binding["project"].get("tracker",{}).get("completion",{}).get("finished",[])
        if not job.open_issue() or status(binding,issue) in finished:
            return
        authorized=authorized_authors(binding,read(["api","user"])["login"])
        comment=job.ensure_comment(authorized)
        job.save("comment-confirmed",comment)
        if status(binding,issue)!=target:
            job.current()
            if not job.open_issue() or status(binding,issue) in finished:
                return
            write(binding,issue,target,job.current)
        if status(binding,issue)!=target:
            raise Refused("plan limit status awaits native readback")
        job.save("complete",comment)
        return dict(status="complete",digest=job.digest,comment=comment)
