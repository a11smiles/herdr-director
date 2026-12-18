"""Have the business analyst write the criteria a Requirement review found missing or wrong, so that the review's
verdict is worked instead of only recorded.

A review that answers correct-requirement names what is wrong with the written criteria of the Requirement and of
its Tasks that have not started. Criteria that are only unnumbered the process numbers itself. The rest goes to the
registered business analyst in one session beside the issue teams: it rewrites the descriptions from the recorded
owner answers, the process writes them through the registered issue editor, and the changed text is reviewed again.
Only descriptions of issues that already exist are written: nothing is filed, closed, split, merged or moved. A
criterion that needs a product decision nobody recorded becomes a Question, and the Requirement waits on it. Three
corrections are tried; after them the owner is told once."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from .authority import canonical
from .description_rewrite import CRITERION,check_body
from .dispatch import Refused
from .journal import Conflict
from .plans import read_plan
from .task_links import owned_state
from .tracker import query

ATTEMPTS=3
SUBJECT="correction"
STAGE="requirement-review"
ARCHIVE="requirement-evidence"
ALERT="requirement-correction/"
UNWRITTEN="missing written acceptance criteria"
INCORPORATE="incorporate-answer-in-written-criteria"
CORRECTING="await-requirement-correction"
REVIEWING="await-requirement-review"
QUESTION="await-product-question"
OWNER="resolve-requirement-correction"
FAILURES=(Refused,Conflict,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError)
BRIEF="""Acknowledge your assignment with process-worker ack. Read /run/process-grant/packet.json. A review of
packet.requirement found its written acceptance criteria, or those of its Tasks in packet.tasks, missing or wrong:
packet.items names each issue and what its criteria lack. packet.answers holds the owner's recorded answers to the
product Questions that govern it, and packet.questions the Questions already raised with any recorded answer: a
recorded answer is binding, and a recommended default that the owner did not choose is not an answer. Correct the
descriptions so every item is met: write each missing criterion from the recorded answer, the Requirement, its
Feature and the default-branch checkout, and state the observable expected result where a criterion is vague.
Change nothing else. These issues already exist and keep their shape: never split, merge, move, retitle, close or
replace a Requirement or a Task, never propose a new issue, keep every section, keep every criterion that still
holds under its number, and add a new criterion after the last one. Each description ends its "### Acceptance
criteria" section with one line per criterion in the form "- [ ] 1. <observable result>", numbered from 1 in order.
An item the current text already meets needs no change. Invent no scope the Requirement, the Feature and the
recorded answers do not contain. Write {"requirement":<number>,"bodies":[{"issue":<number>,"body":"<the complete
new description>"}]} to /tmp/correction.json, with one entry for each description you changed. If a criterion
cannot be written without a product decision that nobody recorded, do not guess and do not write that criterion:
add "question":{"title":"<the decision in one line>","body":"<what must be decided, the options, and what each
changes>"} beside the bodies you could correct, or in place of them. Submit with process-worker settle approved
/tmp/correction.json. The worker has no network. Nobody answers questions in this terminal, so never wait for an
answer."""


def unstarted_tasks(state,context):
    """The Requirement's open Tasks that no team has taken up: only their descriptions may still be corrected."""
    taken=set(state.get("tasks",{}))|set(state.get("migrationInventory",{}))|set(state.get("landedTasks",{}))
    return sorted(row["number"] for row in context["tasks"] if row["state"]=="open" and str(row["number"]) not in taken)


def correction_items(state,context,result):
    """What the analyst is asked to correct, from the signed review: the Requirement's own criteria, the recorded
    owner answers no criterion carries, and the criteria of its Tasks that have not started."""
    number=context["requirement"]["number"]
    open_tasks=set(unstarted_tasks(state,context))
    findings=result.get("findings",[])
    items=[dict(issue=number,reason=UNWRITTEN) for gap in result.get("gaps",[])
           if gap.get("issue")==number and gap.get("reason")==UNWRITTEN][:1]
    answers=[]
    asked={row["number"]:row for row in context.get("questions",[])}
    for route in result.get("questionRoutes",[]):
        if route.get("role")!="business-analyst" or route.get("next")!=INCORPORATE or route["issue"] not in asked:
            continue
        question=asked[route["issue"]]
        comment=next((row for row in question.get("ownerComments",[]) if row["id"]==route.get("answerComment")),None)
        if comment:
            items.append(dict(issue=number,reason=f"the owner's answer to Question #{route['issue']} is in no written "
                                                    "criterion of the Requirement"))
            answers.append(dict(question=route["issue"],title=question.get("title"),comment=comment["id"],text=comment["body"]))
    # A review that proposes Tasks found criteria nobody owns: what it says about the Requirement is then about the
    # missing Tasks, which a rewritten description cannot supply.
    proposed=bool(result.get("proposedTasks"))
    items.extend(dict(issue=gap["issue"],reason=gap["reason"]) for gap in findings
                 if (gap["issue"]==number and not proposed) or gap["issue"] in open_tasks)
    return items,answers


def observe(binding,anchor,context,items,answers,receipt,state=None,*,read=query,head=None,answer=None):
    """What the analyst corrects from: the Requirement and the unstarted Tasks named by an item as they read now,
    the Feature, the items and the recorded answers."""
    prefix=f"repos/{binding['slug']}/issues/"
    def shape(row):
        return dict(number=row["number"],title=row["title"],body=row.get("body") or "",kind=(row.get("type") or {}).get("name"))
    number=context["requirement"]["number"]
    requirement=read(["api",prefix+str(number)])
    if requirement.get("number")!=number or requirement.get("state")!="open":
        raise Refused("criteria are corrected only on the current open Requirement")
    feature=read(["api",prefix+str(number)+"/parent"])
    tasks=[]
    for task in sorted({row["issue"] for row in items}-{number}):
        row=read(["api",prefix+str(task)])
        if row.get("number")!=task or row.get("state")!="open" or "<!-- criteria-ledger" in (row.get("body") or ""):
            raise Refused(f"Task #{task} changed before its criteria were corrected")
        tasks.append(shape(row))
    questions=[]
    for key,row in sorted((state or {}).get("productQuestions",{}).items()):
        if row["issue"]==anchor and row.get("number"):
            questions.append(dict(number=row["number"],answer=answer(row) if answer else None))
    if head is None:
        from .base_merge import default_head as head
    packet=dict(correction=anchor,review=receipt,requirement=shape(requirement),
                feature=shape(feature) if feature and feature.get("number") else None,tasks=tasks,items=items,
                answers=answers,questions=questions)
    return dict(packet,digest=hashlib.sha256(canonical(packet)).hexdigest(),revision=head(binding))


def criteria_count(body):
    lines=[line.rstrip("\r") for line in body.split("\n")]
    start=next((i for i,line in enumerate(lines) if re.match(r"^###\s+Acceptance criteria\s*$",line)),None)
    count=0
    for line in lines[start+1:] if start is not None else []:
        if line.startswith("### "):
            break
        count+=bool(CRITERION.match(line))
    return count


def headings(body):
    return {line.strip() for line in body.replace("\r","").split("\n") if line.startswith("### ")}


def verify_correction(packet,assigned,report,disposition):
    """Validate the analyst's signed report against the descriptions it was given. A corrected description keeps
    every section and at least as many criteria as it had: an existing issue is never emptied into another."""
    if (disposition!="approved" or assigned["issue"]!=packet["correction"] or assigned["contextDigest"]!=packet["digest"]
            or assigned["inputHead"]!=packet["revision"]):
        raise Refused("criteria correction differs from its measured Requirement or assignment")
    if (not isinstance(report,dict) or report.get("requirement")!=packet["requirement"]["number"]
            or not {"requirement"}<set(report)<={"requirement","bodies","question"}):
        raise Refused("return the corrected descriptions, one product Question, or both, for the assigned Requirement")
    originals={row["number"]:row["body"] for row in [packet["requirement"],*packet["tasks"]]}
    if "bodies" in report:
        bodies=report["bodies"]
        if (not isinstance(bodies,list) or not bodies or any(not isinstance(row,dict) or set(row)!={"issue","body"} for row in bodies)
                or len({row["issue"] for row in bodies})!=len(bodies) or any(row["issue"] not in originals for row in bodies)):
            raise Refused("each corrected description names once the Requirement or one of the Tasks it was given")
        for row in bodies:
            check_body(row["body"])
            before=originals[row["issue"]]
            if row["body"].strip()==before.strip():
                raise Refused(f"the corrected description of #{row['issue']} is the description that failed")
            if criteria_count(row["body"])<criteria_count(before) or headings(before)-headings(row["body"]):
                raise Refused(f"the corrected description of #{row['issue']} dropped a section or a criterion it had")
    if "question" in report:
        question=report["question"]
        if (not isinstance(question,dict) or set(question)!={"title","body"}
                or not all(isinstance(question[k],str) and question[k].strip() for k in question)):
            raise Refused("a product Question needs its title and body")


def brief(items):
    text="; ".join(f"#{row['issue']} {' '.join(row['reason'].split())[:110]}" for row in items)
    return text if len(text)<=900 else text[:897]+"..."


def update(cfg,store,binding,enabled,requirement,change):
    """Record one step of the Requirement's correction. False when the journal moved eight times in a row."""
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        row=state.setdefault("requirementCorrections",{}).setdefault(str(requirement),{})
        change(row)
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    return False


def alert_packet(state,requirement,problem):
    evidence=(f"Requirement #{requirement} keeps its Tasks from starting: {problem}. The business analyst corrected its "
              f"written criteria {ATTEMPTS} times and the review still finds them missing or wrong. Correct the criteria "
              "on the Requirement; its Tasks start once its review passes.")
    return dict(project=state["project"],issue=requirement,action=ALERT+str(requirement),category="implementation",criteria=[],
                risk="unknown",options=["I corrected the criteria","Leave this Requirement for now"],evidence=evidence,
                measurement=hashlib.sha256(str(requirement).encode()).hexdigest())


def ask_owner(cfg,store,state,requirement,problem):
    from .alerts import queue_question
    return queue_question(cfg,store,state["epoch"],alert_packet(state,requirement,problem),
                          dict(route="owner",reason=f"Requirement #{requirement} still needs its criteria corrected: {problem}"))


def advance(cfg,store,binding,requirement,enabled,result=None,*,read=query,review=None,write=None,number=None,ask=ask_owner,
            waits=None,head=None,answer=None,raise_question=None,out=None,clock=time.time):
    """Move the Requirement's correction one step. Without a verdict it only carries a correction already under way.
    Returns what its Tasks wait for, or None when there is nothing the analyst can correct."""
    out=out or sys.stderr
    archive=Path(cfg["witness"]).with_suffix("."+ARCHIVE)
    if review is None:
        from .prior_work import planning_review
        # The analyst works beside the issue teams: no team slot is asked for.
        review=lambda packet:planning_review(cfg,store,binding,packet,enabled,None,subject=SUBJECT,stage=STAGE,
                                             archive_name=ARCHIVE,brief=BRIEF,report_fields=("bodies","question"))
    if write is None:
        from .scope_reconciliation import edit_body as write
    if head is None:
        from .base_merge import default_head as head
    _,state=owned_state(cfg,store,binding,enabled)
    row=dict(state.get("requirementCorrections",{}).get(str(requirement)) or {})
    def current(issue):
        live=read(["api",f"repos/{binding['slug']}/issues/{issue}"])
        if live.get("number")!=issue or live.get("state")!="open":
            raise Refused(f"#{issue} changed before its criteria were corrected")
        return live.get("body") or ""
    def apply(packet,report,receipt):
        originals={r["number"]:r["body"] for r in [packet["requirement"],*packet["tasks"]]}
        written=[]
        for entry in report.get("bodies",[]):
            issue,body=entry["issue"],entry["body"]
            live=current(issue)
            if live!=body:
                if live!=originals[issue]:
                    update(cfg,store,binding,enabled,requirement,lambda r:r.update(status="stale"))
                    return REVIEWING
                def fence(issue=issue,before=live):
                    if current(issue)!=before:
                        raise Refused(f"#{issue} changed before its criteria were corrected")
                write(binding,issue,body,head(binding),fence)
            written.append(issue)
        if "question" in report:
            if raise_question is None:
                from .description_rewrite import raise_question as file
            else:
                file=raise_question
            file(cfg,store,binding,enabled,packet["correction"],receipt,packet,report["question"])
        update(cfg,store,binding,enabled,requirement,lambda r:r.update(status="written" if written else "question",written=written))
        if written:
            print(f"Requirement #{requirement} corrected: "+", ".join(f"#{n}" for n in written)+
                  " rewritten by the business analyst; the Requirement is reviewed again",file=out,flush=True)
        if "question" in report:
            print(f"Requirement #{requirement} correction raised a product Question: {report['question']['title'].strip()}",
                  file=out,flush=True)
        return REVIEWING if written else QUESTION
    if row.get("status")=="dispatched":
        action=state["actions"].get(row.get("action")) or {}
        if not action:
            update(cfg,store,binding,enabled,requirement,lambda r:r.update(status="failed"))
            return CORRECTING
        packet=json.loads(read_plan(archive,action["evidence"]))
        if action["status"]!="settled":
            if state["stages"].get(f"{action['issue']}/{STAGE}",[])[-1:]==[action["id"]]:
                review(packet)
            return CORRECTING
        if action.get("disposition")=="approved" and action.get("assessment"):
            return apply(packet,json.loads(read_plan(archive,action["assessment"])),action["id"])
        update(cfg,store,binding,enabled,requirement,lambda r:r.update(status="failed"))
        return CORRECTING
    if not result or result.get("next")!="correct-requirement" or not result.get("receipt"):
        return None
    if row.get("status")=="written" and row.get("review")==result["receipt"]:
        return REVIEWING  # the corrected text has not been reviewed yet
    source=state["actions"].get(result["receipt"]) or {}
    if source.get("stage")!=STAGE or source.get("issue")!=requirement or not source.get("evidence"):
        return None
    context=json.loads(read_plan(archive,source["evidence"]))["context"]
    items,answers=correction_items(state,context,result)
    if not items:
        return None
    candidates=unstarted_tasks(state,context)
    if not candidates:
        return None
    anchor=row.get("anchor") if row.get("anchor") in candidates else candidates[0]
    if waits is None:
        from .description_rewrite import waits_on_question as waits
    if waits(store,binding,enabled,state,anchor):
        return QUESTION
    numbered=False
    if items[0]["reason"]==UNWRITTEN:
        if number is None:
            from .scope_reconciliation import number_criteria as number
        numbered=number(binding,requirement)
        if numbered:
            print(f"Requirement #{requirement}: the process numbered its written acceptance criteria",file=out,flush=True)
            items=items[1:]
            if not items:
                return REVIEWING
    problem=brief(items)
    if row.get("turns",0)>=ATTEMPTS:
        if not row.get("asked"):
            ask(cfg,store,state,requirement,problem)
            update(cfg,store,binding,enabled,requirement,lambda r:r.update(asked=True))
        return OWNER
    if answer is None:
        from .question_hold import recorded_answer
        answer=lambda question:recorded_answer(cfg,state,question)
    packet=observe(binding,anchor,context,items,answers,result["receipt"],state,read=read,head=head,answer=answer)
    reviewed=review(packet)
    receipt=reviewed.get("receipt")
    if reviewed["next"]=="reviewed":
        return apply(packet,{k:reviewed[k] for k in ("bodies","question") if k in reviewed},receipt)
    if not reviewed["next"].startswith("await-") or not receipt:
        if not row.get("asked"):
            ask(cfg,store,state,requirement,problem)
            update(cfg,store,binding,enabled,requirement,lambda r:r.update(asked=True))
        return OWNER
    if row.get("action")!=receipt:
        update(cfg,store,binding,enabled,requirement,lambda r:r.update(
            status="dispatched",action=receipt,review=result["receipt"],anchor=anchor,items=problem,
            turns=r.get("turns",0)+1,at=int(clock())))
        print(f"Requirement #{requirement} correction dispatched: {problem}",file=out,flush=True)
    return CORRECTING


def blocking(result,issue,tasks):
    """The verdict as it holds this Task. An analyst finding about another Task of the Requirement holds that Task,
    never this one."""
    findings=result.get("findings",[])
    others={int(n) for n in tasks}-{issue}
    gaps=[gap for gap in result.get("gaps",[]) if not (gap.get("issue") in others and gap in findings)]
    if gaps:
        return dict(result,gaps=gaps)
    return dict(result,ready=True,next="ready",gaps=[])
