"""Verify a Requirement's own acceptance criteria once every one of its Tasks has landed, tick what is satisfied, have the
business analyst file a Task for each gap, and have the business analyst mark an accepted Requirement done.

Nothing else checked a Requirement's criteria: Tasks are ticked by QA, and a Requirement was only "delivered" when its Tasks
merged (ancestor_blockers). This step runs beside the teams (director.BESIDE_TEAMS: it holds no seat) and keeps one record per
Requirement, `state["acceptance"][<number>]`:

* A Requirement is due when it is open and every direct Task is delivered (merged). Its identity is the digest of its criteria
  text and the set of its Tasks with the commit each merged at. The default-branch head the review used is recorded in the
  packet and the record but is not part of the identity, or every merge to the branch would reopen every finished Requirement.
  A later Task landing or a changed criterion is a new identity and is reviewed anew.
* Review (stage requirement-acceptance, role business-analyst, at most REVIEWS per identity): for each written criterion the
  reviewer judges, from the merged default branch and the Tasks' recorded evidence, satisfied | not-satisfied | cannot-verify,
  with a citation and, for a gap, the one atomic Task that closes it. The signed verdict ticks each satisfied criterion on the
  Requirement (criteria.accept, ledger by "requirement-acceptance") and one evidence comment is written.
* Gaps: one Task per not-satisfied or cannot-verify criterion is filed under the Requirement through the kit's Task filer (a
  repeat finds the same Task by its criterion and files nothing). These Tasks are the owner's exception to the agent limit of
  TASK_LIMIT Tasks under a Requirement, and only these: each carries `acceptanceGap` (identity, criterion), is recorded in
  `state["acceptanceGapTasks"]`, and takes the Requirement's own iteration whatever the limits say, because the Requirement
  completes in its iteration (task_create.create_task; new_issue.py gives a Task its parent's iteration, never refused for room).
* Done: when every criterion is ticked a second business-analyst turn (at most MARKS per identity) confirms the evidence, and
  the process on that signed confirmation marks the Requirement Done and closes it (set-status.sh --requirement-done, which
  checks the ticks itself). The record keeps who marked it and when.
* A named wait row in the under-work view while a step is out, and a wait fault when it outlives BOUND."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from .authority import canonical
from .dispatch import Refused
from .journal import Conflict
from .plans import read_plan,save_bytes
from .task_links import owned_state
from .launch_argv import argv_for

STAGE="requirement-acceptance"
ARCHIVE=".acceptance-evidence"
REVIEWS=2
MARKS=2
BOUND=2*3600
EVERY=600
PER_SWEEP=3
SCAN=15
READS=25
VERDICTS=("satisfied","not-satisfied","cannot-verify")
FAILURES=(Refused,Conflict,OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError)
MARK="<!-- process-requirement-acceptance:"
WAITS={"reviewing":"its acceptance review is out: every Task landed and each written criterion is being checked",
       "marking":"every criterion is ticked: the business analyst is confirming and marking it done",
       "waiting-on-tasks":"a criterion is not satisfied: its gap Tasks are filed, and acceptance runs again when they land",
       "stuck":"its acceptance review or done turn ended without a result twice for this text and these Tasks"}
TIMED=("reviewing","marking","stuck")

REVIEW_BRIEF=("Acknowledge this assignment first by running /run/process-grant/process-worker ack through the workspace tool. "
    "Read /run/process-grant/packet.json. Every Task of packet.requirement has merged. For each written acceptance criterion of "
    "the Requirement judge, from the merged default branch in your checkout (packet.defaultHead) and the Tasks' recorded evidence "
    "(packet.tasks: their criteria, ticks, QA evidence, merged commits), whether it is satisfied. Write a JSON object to "
    "/tmp/assessment.json: requirement, identity (both from the packet) and criteria: one row for each Requirement criterion in "
    "order, {number, verdict, citation, reason, task}. verdict is satisfied, not-satisfied or cannot-verify. citation is the file, "
    "test or PR that shows it (required for satisfied). For not-satisfied or cannot-verify give reason (what is missing or why it "
    "cannot be verified) and task: {title, body}, one atomic Task that closes exactly that gap: its body has an '### Outcome' "
    "section and an '### Acceptance criteria' section holding exactly one unchecked '- [ ] 1. <observable result>' line, names "
    "'criterion N' of the Requirement and the gap you found with your citation, and neither title, outcome nor result contains the "
    "word 'and'. A satisfied row has no task. Judge only what is written; never rewrite a criterion. Return it with "
    "/run/process-grant/process-worker settle approved /tmp/assessment.json; the assignment is complete only when settle prints its receipt.")
MARK_BRIEF=("Acknowledge this assignment first by running /run/process-grant/process-worker ack through the workspace tool. "
    "Read /run/process-grant/packet.json. Every criterion of packet.requirement is ticked by its acceptance review. Confirm that "
    "each box is ticked and carries evidence (packet.requirement.criteria), then write a JSON object to /tmp/assessment.json: "
    "requirement, identity (both from the packet), confirmed true, and criteria: one row {number, evidence} for each criterion in "
    "order, evidence quoting the recorded citation. Return it with /run/process-grant/process-worker settle approved "
    "/tmp/assessment.json. The process marks the Requirement Done on your confirmation.")


def native_criteria():
    from .requirement_context import native
    return native("criteria.py")


def identity_of(criteria,tasks):
    """The digest that says one state of a Requirement and of what delivered it."""
    texts=[" ".join(c["text"].split()) for c in criteria]
    rows=[[t["number"],t.get("mergedHead") or ""] for t in sorted(tasks,key=lambda t:t["number"])]
    return hashlib.sha256(canonical([texts,rows])).hexdigest()


def merged_head(state,number):
    """The commit a landed Task merged at, as the record holds it, else empty."""
    landed=(state.get("landedTasks") or {}).get(str(number)) or {}
    inner=landed.get("record") if isinstance(landed.get("record"),dict) else {}
    for source in (landed,inner):
        for key in ("mergeCommit","merge","head"):
            if isinstance(source.get(key),str) and source[key]:
                return source[key]
    return ""


def observe(binding,number,state,*,read,delivered=None,branch_head=None):
    """The packet for a Requirement whose Tasks have all landed, or None while it is not due (closed, not a Requirement, no
    Tasks, or a Task not merged)."""
    from .ancestor_blockers import Pass
    slug=binding["slug"]
    issue=read(["api",f"repos/{slug}/issues/{number}"])
    if issue.get("number")!=number or issue.get("state")!="open" or (issue.get("type") or {}).get("name")!="Requirement":
        return None
    work=Pass(binding,read=read,delivered=delivered)
    tasks=[child for child in work.children(number) if child["type"]=="Task"]
    if not tasks or any(not work.task_delivered(child) for child in tasks):
        return None
    criteria=native_criteria()
    rows=[]
    for child in sorted(tasks,key=lambda c:c["number"]):
        task=read(["api",f"repos/{slug}/issues/{child['number']}"])
        text=task.get("body") or ""
        proof=criteria["ledger"](text)
        rows.append(dict(number=child["number"],title=task.get("title",""),mergedHead=merged_head(state,child["number"]),
                         criteria=[dict(number=c["number"],text=c["text"],ticked=c["ticked"],
                                        evidence=(proof.get(str(c["number"])) or {}).get("evidence"))
                                   for c in criteria["parse"](text)]))
    body=issue.get("body") or ""
    written=criteria["requirement_parse"](body)
    proof=criteria["ledger"](body)
    head=branch_head(binding) if branch_head else read(["api",f"repos/{slug}/commits/"+
                      binding["project"].get("repository",{}).get("defaultBranch","main")]).get("sha","")
    return dict(project=slug,requirement=dict(number=number,title=issue.get("title",""),
                criteria=[dict(number=c["number"],text=c["text"],ticked=c["ticked"],
                               evidence=(proof.get(str(c["number"])) or {}).get("evidence")) for c in written]),
                tasks=rows,defaultHead=head,identity=identity_of(written,rows))


def refuse_if(condition,text):
    if condition:
        raise Refused(text)


def verify_acceptance(packet,action,report,outcome):
    """Refuse an acceptance report for the one thing wrong with it. Serves both turns, told apart by the action's cause: the
    review's verdict and the business analyst's confirmation."""
    refuse_if(outcome!="approved","an acceptance report is settled approved")
    refuse_if(not isinstance(report,dict) or report.get("requirement")!=packet["requirement"]["number"]
              or report.get("identity")!=packet["identity"],"the acceptance report must name this Requirement and its identity")
    rows=report.get("criteria")
    wanted=[c["number"] for c in packet["requirement"]["criteria"]]
    refuse_if(not isinstance(rows,list) or [r.get("number") if isinstance(r,dict) else None for r in rows]!=wanted,
              "the acceptance report must hold one row for each written criterion of the Requirement, in order")
    if str(action.get("cause","")).startswith("done/"):
        refuse_if(set(report)!={"requirement","identity","confirmed","criteria"} or report["confirmed"] is not True,
                  "the confirmation is {requirement, identity, confirmed: true, criteria}")
        refuse_if(any(c["ticked"] is not True for c in packet["requirement"]["criteria"]),"a criterion is not ticked yet")
        for row in rows:
            refuse_if(set(row)!={"number","evidence"} or not isinstance(row["evidence"],str) or not row["evidence"].strip(),
                      "each confirmed criterion needs its evidence")
        return
    refuse_if(set(report)!={"requirement","identity","criteria"},"the review is {requirement, identity, criteria}")
    from .planning_filing import atomic_item
    for row in rows:
        n=row["number"]
        refuse_if(row.get("verdict") not in VERDICTS,f"criterion {n}: verdict is satisfied, not-satisfied or cannot-verify")
        refuse_if(set(row)-{"number","verdict","citation","reason","task"},f"criterion {n}: unknown fields")
        if row["verdict"]=="satisfied":
            refuse_if(not str(row.get("citation") or "").strip(),f"criterion {n} is satisfied: cite the file, test or PR")
            refuse_if("task" in row,f"criterion {n} is satisfied: it has no task")
            continue
        refuse_if(not str(row.get("reason") or "").strip(),f"criterion {n}: say what is missing or why it cannot be verified")
        task=row.get("task")
        refuse_if(not isinstance(task,dict) or set(task)!={"title","body"},f"criterion {n} is a gap: give task {{title, body}} for exactly that gap")
        atomic_item(task)
        refuse_if(not re.search(rf"criterion {n}\b",task["body"],re.I),f"the Task for criterion {n} must name 'criterion {n}' in its body")


def rows(state):
    """The named wait rows for the under-work view: one per Requirement whose acceptance step is out or waiting."""
    found=[]
    for number,rec in sorted((state.get("acceptance") or {}).items(),key=lambda r:int(r[0])):
        if isinstance(rec,dict) and rec.get("status") in WAITS:
            found.append(dict(issue=int(number),stage=STAGE,place="requirement-acceptance",
                              who="process" if rec["status"] in ("stuck","waiting-on-tasks") else "business-analyst",
                              reason=f"Requirement #{number}: {WAITS[rec['status']]}",since=rec.get("since"),status=rec["status"]))
    return found


def faults(state,now):
    """The acceptance steps past BOUND, as wait faults for the under-work reading."""
    return [dict(issue=r["issue"],stage=STAGE,kind="requirement-acceptance",minutes=int((now-r["since"])//60),bound=BOUND//60,reason=r["reason"])
            for r in rows(state) if r["status"] in TIMED and isinstance(r["since"],int) and now-r["since"]>BOUND]


def update(cfg,store,binding,enabled,number,change):
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        rec=state.setdefault("acceptance",{}).setdefault(str(number),{})
        before=json.dumps(rec,sort_keys=True)
        change(rec,state)
        if json.dumps(rec,sort_keys=True)==before:
            if not before.strip("{}"):
                state["acceptance"].pop(str(number))
            return rec
        try:
            store.append(tip,state)
            return rec
        except Conflict:
            continue
    raise Conflict("acceptance record journal busy")


def fresh_record(rec,identity,packet,now):
    """The record for this identity; the old one is kept as history when the identity moved."""
    if rec.get("identity")==identity:
        return
    past=rec.get("history",[])
    if rec.get("identity"):
        past=[*past[-9:],{k:rec[k] for k in ("identity","status","markedAt") if k in rec}]
    rec.clear()
    rec.update(identity=identity,status="reviewing",since=int(now),reviews=[],marks=[],defaultHead=packet["defaultHead"],history=past)


def attempts(state,rec,kind):
    """(the actions of this kind, whether one is unsettled)."""
    found=[state["actions"][k] for k in rec.get(kind,[]) if k in state["actions"]]
    return found,any(r["status"]!="settled" for r in found)


def send(cfg,store,binding,enabled,capacity,state,number,packet,cause,brief,*,sender=None):
    """Reserve and deliver one business-analyst turn for the Requirement."""
    from .dispatch import reserve
    from .effects import deliver
    from .harness import launch_argv
    from .pull_review import review_checkout
    from .reviewer_launch import send_reviewer
    from .train_source import git
    spec=cfg["targets"][STAGE]
    command=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
    evidence=save_bytes(Path(cfg["witness"]).with_suffix(ARCHIVE),canonical(packet))
    def admit(live,*args):
        if not enabled() or live["owner"]!=state["owner"]:
            raise Refused("the acceptance step requires the owning broker")
        if capacity is not None:
            capacity()
        row=reserve(live,*args,verified_delivery_head=True,reassessment=True)
        row.update(evidence=evidence)
        return row
    with review_checkout(binding) as source:
        head=git(source["root"],"rev-parse","HEAD")
        deliver(store,number,STAGE,cause,state["epoch"],
                lambda row:(sender or send_reviewer)(cfg,store,enabled,source,head,spec,command,{"packet.json":canonical(packet)},row,writable=False),
                admit=admit)


def action_for(state,cause):
    return next((a for a in state["actions"].values() if a["stage"]==STAGE and a["cause"]==cause),None)


def comment_text(packet,report):
    lines=[f"{MARK}{packet['identity']} -->",f"Acceptance review of this Requirement (every Task landed; default branch {packet['defaultHead'][:12]}):"]
    for row in report["criteria"]:
        lines.append(f"- criterion {row['number']}: {row['verdict']} - "+" ".join(str(row.get("citation") or row.get("reason") or "").split())[:300])
    return "\n".join(lines)


def file_gaps(binding,number,packet,report,*,filer=None,find=None,context=None):
    """File one Task for each gap not filed yet. Each is the owner's exception to the agent Task limit (acceptanceGap) and
    takes the Requirement's iteration. Returns the Task numbers, filed or found."""
    from .debt_filing import file_native,filing_child
    from .pull_review import review_checkout
    from .requirement_context import requirement_context
    gaps=[row for row in report["criteria"] if row["verdict"]!="satisfied"]
    if not gaps:
        return []
    context=context or requirement_context(binding,number)
    found=[]
    with review_checkout(binding) as source:
        for row in gaps:
            existing=(find or filing_child)(binding,number,row["task"]["body"])
            if existing is None:
                existing=(filer or file_native)(source,packet["identity"],context["filing"],"Task",number,row["task"],planning=True,
                                                gap=dict(identity=packet["identity"],criterion=row["number"]))
            found.append(existing)
    return found


def apply_review(cfg,store,binding,enabled,number,packet,report,*,read,write=None,comment=None,filer=None,find=None,context=None):
    """Tick what the verdict calls satisfied, write the evidence comment once, file the gap Tasks. Returns the Task numbers."""
    from .planning_filing import edit_issue
    from .pull_review import review_checkout
    criteria=native_criteria()
    fetch=lambda:read(["api",f"repos/{binding['slug']}/issues/{number}"]).get("body") or ""
    body=fetch()
    norm=lambda rows:[" ".join(c["text"].split()) for c in rows]
    if norm(criteria["requirement_parse"](body))!=norm(packet["requirement"]["criteria"]):
        raise Refused("the Requirement's criteria changed since the review: it is reviewed anew")
    fresh,ticked=criteria["accept"](body,report)
    with review_checkout(binding) as source:
        if fresh!=body:
            if fetch()!=body:
                raise Refused("the Requirement changed while its ticks were made; they are made again")
            (write or (lambda text:edit_issue(source,"body",number,text=text)))(fresh)
        first=[]
        def intent(rec,_):
            if rec.get("commentIntent")!=packet["identity"]:
                rec["commentIntent"]=packet["identity"]
                first.append(True)
            rec["ticked"]=ticked
        update(cfg,store,binding,enabled,number,intent)
        if first:
            (comment or (lambda text:edit_issue(source,"comment",number,text=text)))(comment_text(packet,report))
    return file_gaps(binding,number,packet,report,filer=filer,find=find,context=context)


def mark_done(binding,number,*,run=subprocess.run):
    """Mark the accepted Requirement Done and close it through the registered status program; its own checks refuse a
    Requirement whose criteria aren't all ticked by the acceptance review."""
    import os
    from .config import registered_program
    from .pull_review import review_checkout
    with review_checkout(binding) as source:
        root=Path(source["root"])
        done=run([*argv_for(str(registered_program(source,"setStatus"))),"--requirement-done",str(number),"--by","business-analyst"],cwd=root,
                 capture_output=True,text=True,timeout=300,stdin=subprocess.DEVNULL,env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)))
    if done.returncode:
        raise Refused(f"Requirement #{number} was not marked Done: "+" ".join((done.stderr or "").split())[:300])


def turn(cfg,store,binding,enabled,capacity,state,number,packet,kind,brief,prefix,limit,say,sender):
    """The finished turn of this kind, or None after sending one (or waiting for the one out, or giving up at the limit)."""
    rec=state["acceptance"][str(number)]
    sent,out_now=attempts(state,rec,kind)
    done=next((a for a in sent if a.get("status")=="settled" and a.get("assessment")),None)
    if done is not None or out_now:
        return done
    if len(sent)>=limit:
        update(cfg,store,binding,enabled,number,lambda r,_:r.update(status="stuck",since=r.get("since")))
        say(f"Requirement acceptance fault: Requirement #{number}: {limit} {kind} turns of this text and these Tasks ended without a result; "
            "nobody is asked, and a change to it or its Tasks is reviewed anew")
        return None
    cause=f"{prefix}/{packet['identity']}"+("" if not sent else f"/again/{len(sent)}")
    send(cfg,store,binding,enabled,capacity,state,number,packet,cause,brief,sender=sender)
    _,live=owned_state(cfg,store,binding,enabled)
    action=action_for(live,cause)
    if action:
        update(cfg,store,binding,enabled,number,lambda r,_:r.setdefault(kind,[]).append(action["id"]) if action["id"] not in r.get(kind,[]) else None)
    return None


def resting(cfg,store,binding,enabled,number):
    """What the step did when no finished turn was there: "stuck" when it gave up at the limit, else "turn"."""
    _,live=owned_state(cfg,store,binding,enabled)
    return "stuck" if live["acceptance"][str(number)]["status"]=="stuck" else "turn"


def step(cfg,store,binding,enabled,capacity,number,*,read,clock=time.time,out=None,observer=None,sender=None,applier=None,marker=None):
    """Move one Requirement one step. Returns what was done, or None."""
    say=lambda text:print(text,file=out or sys.stderr,flush=True)
    now=int(clock())
    _,state=owned_state(cfg,store,binding,enabled)
    packet=(observer or observe)(binding,number,state,read=read)
    if packet is None:
        return None
    identity=packet["identity"]
    rec=(state.get("acceptance") or {}).get(str(number)) or {}
    if rec.get("identity")==identity and rec.get("status") in ("done","waiting-on-tasks"):
        return None
    update(cfg,store,binding,enabled,number,lambda r,_:fresh_record(r,identity,packet,now))
    _,state=owned_state(cfg,store,binding,enabled)
    rec=state["acceptance"][str(number)]
    archive=Path(cfg["witness"]).with_suffix(ARCHIVE)
    if rec["status"]=="reviewing":
        done=turn(cfg,store,binding,enabled,capacity,state,number,packet,"reviews",REVIEW_BRIEF,"accept",REVIEWS,say,sender)
        if done is None:
            return resting(cfg,store,binding,enabled,number)
        report=json.loads(read_plan(archive,done["assessment"]))
        verify_acceptance(packet,done,report,"approved")
        gaps=[r["number"] for r in report["criteria"] if r["verdict"]!="satisfied"]
        update(cfg,store,binding,enabled,number,lambda r,_:r.update(gaps=gaps))
        filed=(applier or apply_review)(cfg,store,binding,enabled,number,packet,report,read=read)
        update(cfg,store,binding,enabled,number,lambda r,_:r.update(status="waiting-on-tasks" if gaps else "marking",since=int(now),
                                                                   filedTasks=filed,reviewed=done["id"]))
        if gaps:
            say(f"Requirement #{number} is not satisfied: criteria {', '.join(map(str,gaps))} have Tasks "+", ".join(f"#{n}" for n in filed)
                +" in its iteration; its acceptance runs again when they land")
        return "reviewed"
    if rec["status"]=="marking":
        done=turn(cfg,store,binding,enabled,capacity,state,number,packet,"marks",MARK_BRIEF,"done",MARKS,say,sender)
        if done is None:
            return resting(cfg,store,binding,enabled,number)
        report=json.loads(read_plan(archive,done["assessment"]))
        verify_acceptance(packet,done,report,"approved")
        (marker or mark_done)(binding,number)
        from datetime import datetime,timezone
        update(cfg,store,binding,enabled,number,lambda r,_:r.update(status="done",markedBy="business-analyst",markAction=done["id"],
               markedAt=datetime.fromtimestamp(now,timezone.utc).isoformat()))
        say(f"Requirement #{number} accepted: every criterion ticked, marked Done by the business analyst")
        return "done"
    return None


def candidates(state,parent_of):
    """The Requirements that have at least one landed Task, oldest first."""
    found=set()
    for key in (state.get("landedTasks") or {}):
        parent=parent_of(int(key)) if key.isdigit() else None
        if parent:
            found.add(parent)
    return sorted(found)


def advance(cfg,store,binding,enabled,capacity,*,memory,read=None,clock=time.time,out=None,**adapters):
    """One acceptance sweep, at most every EVERY seconds: a few Requirements per pass, oldest first (those landed before this
    step existed too). One Requirement's failure never stops the others. Returns the number of steps taken."""
    from .ancestor_blockers import number_of
    from .task_create import say_changed
    from .tracker import query
    now=clock()
    if memory.get("at") and now-memory["at"]<EVERY:
        return 0
    memory["at"]=now
    read=read or query
    _,state=store.read()
    if not state or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
        return 0
    parents=memory.setdefault("parents",{})
    reads=[0]
    def parent_of(task):
        if task not in parents:
            if reads[0]>=READS:
                return None
            reads[0]+=1
            parents[task]=number_of(read(["api",f"repos/{binding['slug']}/issues/{task}"]).get("parent_issue_url"))
        return parents[task]
    taken=0
    found=candidates(state,parent_of)
    start=memory.get("cursor",0)%len(found) if found else 0
    memory["cursor"]=start+SCAN
    for number in [*found[start:],*found[:start]][:SCAN]:
        if taken>=PER_SWEEP:
            break
        try:
            if step(cfg,store,binding,enabled,capacity,number,read=read,clock=clock,out=out,**adapters):
                taken+=1
        except FAILURES as error:
            say_changed(("acceptance",number),f"Requirement #{number} acceptance pending: "+" ".join(str(error).split())[:240])
    for item in faults(store.read()[1],int(now)):
        say_changed(("acceptance-fault",item["issue"]),f"Requirement acceptance fault: Requirement #{item['issue']} has waited {item['minutes']} minutes "
                    f"(bound {item['bound']}): {item['reason']}")
    return taken
