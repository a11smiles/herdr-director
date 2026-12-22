"""A Task that raised a product Question waits for the owner's answer before any more of it is built.

The filed Question blocks the whole Task. Its running worker turn is ended uncharged with the work kept, its lead is
settled and closed, its slot goes to other work, the tracker records the Question as its blocker, and one notice and
one Alert point the owner at the Question. When the answer is recorded the blocker is removed, the answer becomes a
binding instruction for every later worker of the Task, and the Task returns to delivery with a new lead."""
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from .authority import canonical
from .dispatch import Refused,check_epoch
from .journal import Conflict
from .owner_stop import OwnerStops,parked,recall_team
from .seat_yield import fault
from .launch_argv import argv_for

OPTION="noted"
SCOPE="question-answer"
ENDABLE=frozenset(("plan","development","conformance","qa"))
DELIVERED=frozenset(("conformance","qa","completion","publish-task-pr","verify-task-completion"))
FINISHED=frozenset(("complete","done"))
# The turns an answer may need: one more development turn and the reviews of the delivered head against the answer.
ANSWER_TURNS=(("development",1),("conformance",2),("qa",1),("completion",1))


def held(task):
    """Whether this Task is stopped for the answer to a Question it raised."""
    return parked(task) and bool(task["ownerDecision"].get("waitsOn"))


def await_answer(state,answered):
    """The owner is asked nothing once every Question a held Task waits on is Answered: its Alert is withdrawn while the
    answer is assessed, and asked again, as a new Alert, only when a Question leaves Answered (a follow-up was asked)."""
    changed=False
    for task in state.get("tasks",{}).values():
        if not held(task):
            continue
        own=task["ownerDecision"]
        done=set(own["waitsOn"])<=set(answered)
        if done and own.get("ask"):
            own.update(ask=False,answering=True,reason=applying_reason(own))
            changed=True
        elif done and own.get("answering") and own.get("reason")!=applying_reason(own):
            # A hold recorded before its wording was corrected says what is true now.
            own["reason"]=applying_reason(own)
            changed=True
        elif not done and own.pop("answering",False):
            own["ask"]=True
            own["reason"]=waiting_reason(own)
            changed=True
    return changed


def names_of(own):
    return " and ".join(f"Question #{row['number']} ({row['title']})" for row in own.get("questions",[]))


def waiting_reason(own):
    return "it waits on your answer to "+names_of(own)


def applying_reason(own):
    """What a Task held on Questions the owner has answered says: nothing is asked of the owner, the process applies it."""
    many=len(own.get("questions",[]))>1
    return ("its "+names_of(own)+(" are" if many else " is")+" answered and "+("are" if many else "is")+
            " being applied by the process")


def waiting(state):
    """Each Task still in delivery with the filed-or-pending Questions it raised that have no applied answer."""
    found={}
    for key,row in state.get("productQuestions",{}).items():
        task=state.get("tasks",{}).get(str(row["issue"]))
        if (row.get("applied") or not task or task.get("stage") in FINISHED
                or str(row["issue"]) in state.get("landedTasks",{})):
            continue
        found.setdefault(int(row["issue"]),{})[key]=row
    return found


def held_issues(state):
    """The Tasks no delivery may carry forward: each has a filed Question without an applied answer."""
    return {issue for issue,rows in waiting(state).items() if any(row["status"]=="filed" for row in rows.values())}


def without_held(state,observed):
    """A train inventory without the pull requests of a Task that waits on a Question."""
    blocked=held_issues(state)
    if not blocked or "candidates" not in observed:
        return observed
    kept=[row for row in observed["candidates"] if not blocked.intersection(row["issues"])]
    dropped=[dict(issue=issue,pr=row["pr"],head=row["head"],reason="waits-on-question")
             for row in observed["candidates"] if row not in kept for issue in row["issues"] if issue in blocked]
    return dict(observed,candidates=kept,excluded=[*observed.get("excluded",[]),*dropped])


def hold(state,issue,task,questions,now,*,quiet=False):
    """Stop the whole Task where it stands. `questions` lists each filed Question's number, title and link. A Question
    the owner has already answered is held quietly: its answer is on its way, so nothing is posted or asked."""
    numbers=[row["number"] for row in questions]
    own=task["ownerDecision"] if held(task) else None
    if own and own["waitsOn"]==numbers and not quiet and not own["ask"] and not own.get("question"):
        # The answer that was on its way did not settle the Question: the owner is now told and asked.
        own["ask"]=True
        own.pop("noticed",None)
        return True
    if not numbers or (own and own["waitsOn"]==numbers):
        return False
    if not own and (task.get("stage")=="owner-decision" or task.get("active")):
        # Another stop owns the Task, or a turn is still ending: the hold follows.
        return False
    stage=own["resume"] if own else task["stage"]
    receipt=hashlib.sha256(canonical([state["project"],issue,"question-hold",numbers])).hexdigest()
    task["ownerDecision"]=dict(stage=stage,resume=stage,receipt=receipt,reason=(applying_reason if quiet else waiting_reason)(dict(questions=questions)),
                               ask=not quiet,at=now,waitsOn=numbers,questions=questions,
                               **({"noticed":True,"answering":True} if quiet else {}))
    return park(state,issue,task)


def park(state,issue,task):
    """Take the Task out of delivery and settle its lead, so its terminal closes and its slot is free."""
    task.update(stage="owner-decision",active=None)
    task.pop("slotWait",None)
    lead=state["actions"].get(state.get("issueTeams",{}).get(str(issue)))
    if lead and lead["epoch"]==state["epoch"] and lead["status"]!="settled":
        lead.update(status="settled",disposition="owner-decision")
    return True


def notice_lines(own):
    """What the Task's one notice says while it waits on a Question."""
    lines=["Product owner: this Task is held. It raised a question that only you can answer, and nothing more of it "
           "is built until you do:"]
    lines+=[f"- Question #{row['number']}: {row['title']} ({row['url']})" for row in own["questions"]]
    if own.get("closed"):
        lines.append("A Question above was closed without an answer from you on it. Comment your answer there: the Task "
                     "stays held until you do.")
    lines.append("Answer on the Question and set its status to Answered. The Task then resumes by itself with your "
                 "answer as a requirement. Its team has been released and its slot went to other work.")
    return lines


def alert(state,issue,task,own):
    """The one Alert of a held Task: it names the Question and asks for no decision."""
    named="; ".join(f"Question #{row['number']} \"{row['title']}\" {row['url']}" for row in own["questions"])
    if own.get("closed"):
        named+=" (closed without an answer from you on it: comment your answer there)"
    evidence=(f"Task #{issue} waits on {named}. Answer on the Question itself and set its status to Answered: the Task "
              f"then resumes by itself with your answer as a requirement. Nothing is decided here; {OPTION} closes this "
              "Alert and the Task stays held until the Question is answered.")
    return dict(project=state["project"],issue=issue,action="owner-stop/"+own["receipt"],category="implementation",
                criteria=task.get("criteria",[]),risk="unknown",options=[OPTION],evidence=evidence,
                measurement=hashlib.sha256(evidence.encode()).hexdigest())


def alert_text(issue,details):
    """The Alert's title and its one line of text."""
    return f"Task #{issue} waits on your answer to a Question"," ".join(details["evidence"].split())


def end_turn(state,action,now):
    """End the running worker turn of a Task that must stop. The turn is not counted against its stage."""
    from .idle_worker import end_turn as close
    close(state,action,now,True)
    action["idleClosed"].update(toolOutage=False,question=True)
    if own_stage(action) and action["status"]!="settled":
        # The lead's own stage ends with the lead: nothing is left to observe once its terminal closes with the hold.
        action.update(status="settled",disposition="interrupted",settledAt=now)
        task=state.get("tasks",{}).get(str(action["issue"]))
        if task and task.get("active")==action["id"]:
            task["active"]=None


def endable(state,cfg,action):
    """Whether this is a hosted worker turn in its own terminal that the process may end."""
    owner=(state.get("owner") or {})
    return bool(action and action.get("status")=="acknowledged" and action.get("epoch")==state.get("epoch")
                and (own_stage(action) or action.get("stage") in ENDABLE)
                and action.get("terminal") and action["terminal"]!=owner.get("terminal") and not action.get("idleClosed"))


def own_stage(action):
    """Whether the lead performs this stage itself, in its own terminal."""
    return bool(action.get("architectRequest",{}).get("selfStage"))


def release(state,issue,task,now):
    """Return an answered Task to delivery. Delivered work is judged again from conformance against the answer."""
    own=task.pop("ownerDecision")
    rejoin(state,issue,task,rejudged(state,issue,task,own["resume"]),now)


def rejudged(state,issue,task,stage):
    """The stage an answered Task continues at: delivered work goes back to conformance, with the turns that takes."""
    if not task.get("artifact") or stage not in DELIVERED:
        return stage
    reviewed=[key for name in ("conformance","qa") for key in state.get("stages",{}).get(f"{issue}/{name}",[])]
    task["ownerReopened"]=[*task.get("ownerReopened",[]),*(key for key in reviewed if key not in task.get("ownerReopened",[]))]
    turns=dict(task.get("ownerTurns",{}))
    for name,count in ANSWER_TURNS:
        # The answer is the owner's: applying it never spends the Task's own turns.
        turns[name]=turns.get(name,0)+count
    task["ownerTurns"]=turns
    return "conformance"


def rejoin(state,issue,task,stage,now):
    """Return a held Task to delivery. It waits for the next free team slot, ahead of any newly selected Task. The
    turn that stopped the stage (a worker that referred the Question, a budget the Question ended) no longer closes
    it: the answer is the owner's, so the stage takes its next turn as it does for a Task its owner resumed
    (owner_stop.resume), and the dispatch the process names is the one it admits."""
    from .owner_stop import STOPPED
    history=state.get("stages",{}).get(f"{issue}/{stage}",[])
    last=state["actions"].get(history[-1]) if history else None
    if (last and last.get("status")=="settled" and last.get("disposition") in STOPPED
            and last["id"] not in task.get("ownerReopened",[])):
        task["ownerReopened"]=[*task.get("ownerReopened",[]),last["id"]]
    task.update(stage=stage,active=None,slotWait=now)
    recall_team(state,issue)


def blocked(task):
    """Whether this Task is stopped until the Tasks its answer needs first are filed and delivered."""
    return parked(task) and bool(task["ownerDecision"].get("waitsOnTasks") or task["ownerDecision"].get("waitsOnFiling"))


def answered_numbers(state,issue):
    """The answered Questions this Task raised, by number."""
    return sorted(row["number"] for row in state.get("productQuestions",{}).values()
                  if int(row["issue"])==int(issue) and row.get("applied") and row.get("answer") and row.get("number"))


def scope_findings(state,issue):
    """The reports that this Task's answers need work outside it, oldest first, for the Questions answered now."""
    key=answered_numbers(state,issue)
    return [(identity,item) for identity,item in state.get("incidentalFindings",{}).items()
            if item.get("answerScope") and int(item["issue"])==int(issue) and not item.get("mergedInto")
            and item.get("questions",key)==key]


def scope_pending(state,issue):
    """The identity of the report whose Task is not filed yet: the Task it came from cannot be delivered as scoped."""
    return next((identity for identity,item in scope_findings(state,issue) if item["status"]!="filed"),None)


def scope_reported(state,issue):
    """The report a further report of the same gap attaches to, or None when a new one is taken. A new report is
    taken only after every earlier one ended with a blocker Task that was delivered, and never more than three."""
    found=scope_findings(state,issue)
    task=state.get("tasks",{}).get(str(issue)) or {}
    for identity,item in found:
        if item["status"]!="filed" or not item.get("blocking") or blocked(task):
            return identity
    return found[-1][0] if len(found)>=3 else None


def attach_report(item,source,digest):
    """Record a repeated report on the one finding of its gap."""
    sources=item.get("sources",[item["source"]])
    if source not in sources:
        item["sources"]=[*sources,source]
    if digest!=item["digest"] and digest not in item.get("reports",[]):
        item["reports"]=[*item.get("reports",[]),digest]


def collapse(state):
    """Leave one open report per Task and answered Questions: the later ones attach to the first."""
    changed=False
    busy={row.get("cause") for row in state.get("actions",{}).values()
          if row.get("stage")=="backlog-filing" and row.get("status")!="settled"}
    for issue in {int(item["issue"]) for item in state.get("incidentalFindings",{}).values() if item.get("answerScope")}:
        rows=scope_findings(state,issue)
        if rows and "questions" not in rows[0][1]:
            rows[0][1]["questions"]=answered_numbers(state,issue)
            changed=True
        for identity,item in rows:
            if (item["status"]=="ready-to-file" and item.get("reports") and not item.get("numbers") and not item.get("number")
                    and "resession" not in item):
                # Its session was asked for one Task although the reports name several pieces of work: it runs again
                # under the brief that files every Task the answer needs.
                item.update(status="awaiting-architect",resession=[key for key,row in state.get("actions",{}).items()
                            if row.get("stage")=="backlog-filing" and row.get("cause")==identity])
                item.pop("assessment",None)
                changed=True
        keep=next((row for row in rows if row[0] in busy or row[1]["status"]!="awaiting-architect"),rows[0] if rows else None)
        for identity,item in rows:
            if identity!=keep[0] and item["status"]=="awaiting-architect" and identity not in busy:
                for source in item.get("sources",[item["source"]]):
                    attach_report(keep[1],source,item["digest"])
                item.update(status="filed",mergedInto=keep[0],notFiled="the same report as "+keep[0][:12])
                changed=True
    return changed


def scope_note(state,issue):
    """What a worker of an answered Task is told about work the answer needs outside the Task."""
    known=scope_reported(state,issue)
    found=scope_findings(state,issue)
    if not found:
        return SCOPE_REPORT
    item=state["incidentalFindings"][known] if known else found[-1][1]
    numbers=item.get("blocking") or ([item["number"]] if item.get("number") else [])
    if not known:
        return ("Work the owner's answer needs outside this Task's written scope was reported before and filed as "
                +" and ".join(f"Task #{n}" for n in numbers)+". Report only work the answer needs that is covered "
                "neither by this Task nor by that one. "+SCOPE_REPORT)
    where=("It is filed as "+" and ".join(f"Task #{n}" for n in numbers)+", which blocks this Task" if numbers
           else "It was judged and needs no Task of its own" if item["status"]=="filed" else "Its Task is being filed")
    return ("Work the owner's answer needs outside this Task's written scope is already reported. "+where+". Do not "
            "report it again and do not build it here: build and judge only this Task's own written scope against the answer.")


def answered_tasks(state):
    """The unfinished Tasks that carry an owner's answer: an answer may need another Task delivered first."""
    found=set()
    for row in state.get("productQuestions",{}).values():
        task=state.get("tasks",{}).get(str(row["issue"]))
        if (row.get("applied") and row.get("answer") and task and task.get("stage") not in FINISHED
                and str(row["issue"]) not in state.get("landedTasks",{})):
            found.add(int(row["issue"]))
    for key,task in state.get("tasks",{}).items():
        # A Task held on the debt Task that owns a test failing outside its diff waits and resumes the same way.
        if (task.get("completionCheck") or {}).get("next")=="await-task-blocker" and task.get("answerBlockers") and (
                task.get("stage") not in FINISHED and key not in state.get("landedTasks",{})):
            found.add(int(key))
        elif blocked(task) and (task.get("dependencyWait") or {}).get("waitingOn") and key not in state.get("landedTasks",{}):
            # A Task its developer referred until open Tasks are delivered (dependency_wait) is released the same way.
            found.add(int(key))
    return found


def blocker_reason(numbers):
    names=" and ".join(f"Task #{number}" for number in numbers)
    if len(numbers)==1:
        return names+" blocks it and is delivered first. This Task resumes by itself after that"
    return names+" block it and are delivered first. This Task resumes by itself after the last of them"


def hold_on_tasks(state,issue,task,blockers,now):
    """Stop the Task until the open Tasks the tracker records as blocking it are delivered, and release it after."""
    own=task["ownerDecision"] if blocked(task) else None
    filing=scope_pending(state,issue)
    if filing and not blockers:
        # The report itself shows the Task cannot be delivered as scoped: it stops before its blocker is even filed.
        if own or task.get("stage")=="owner-decision" or task.get("active"):
            return False
        asked=" and ".join(f"#{number}" for number in answered_numbers(state,issue))
        receipt=hashlib.sha256(canonical([state["project"],issue,"scope-hold",filing])).hexdigest()
        task["ownerDecision"]=dict(stage=task["stage"],resume=task["stage"],receipt=receipt,ask=False,at=now,
                                   waitsOnTasks=[],waitsOnFiling=filing,
                                   reason=f"it waits on the Task being filed for the owner's answer to {asked}: that work "
                                          "is outside this Task and is delivered first. This Task resumes by itself after that")
        return park(state,issue,task)
    if own and not blockers:
        task.pop("ownerDecision")
        rejoin(state,issue,task,own["resume"],now)
        return True
    if not blockers or (own and own["waitsOnTasks"]==blockers) or (not own and (task.get("stage")=="owner-decision" or task.get("active"))):
        return False
    stage=own["resume"] if own else task["stage"]
    receipt=hashlib.sha256(canonical([state["project"],issue,"blocker-hold",blockers])).hexdigest()
    task["ownerDecision"]=dict(stage=stage,resume=stage,receipt=receipt,ask=False,at=now,waitsOnTasks=blockers,
                               reason=blocker_reason(blockers))
    return park(state,issue,task)


def apply_answer(state,identity,direction,now):
    """Record the answer on its Question and release the Task once none of its Questions is open."""
    row=state["productQuestions"][identity]
    if row.get("applied"):
        return False
    row.update(applied=True,appliedAt=now,fullText=True,**({"answer":direction} if direction else {}))
    issue=int(row["issue"])
    task=state.get("tasks",{}).get(str(issue))
    if task and held(task):
        left=[n for n in task["ownerDecision"]["waitsOn"] if n!=row["number"]]
        if left and issue in waiting(state):
            own=task["ownerDecision"]
            own.update(waitsOn=left,questions=[q for q in own["questions"] if q["number"] in left])
        else:
            release(state,issue,task,now)
    elif task and parked(task) and direction:
        # Another stop holds the Task: the answer is recorded now and the Task resumes bound by it when that stop ends.
        own=task["ownerDecision"]
        own["resume"]=rejudged(state,issue,task,own.get("resume",own["stage"]))
    return True


def instruction(answer,parent):
    """The binding instruction every later worker of the Task reads."""
    text=answer["text"].strip()
    if len(text)>2800:
        text=text[:2800]+" (shortened: read the full answer at its source)"
    return (f"The product owner answered Question #{answer['number']} ({answer['title']}), which this Task raised. The "
            "answer is a binding requirement of this Task and replaces the Question's recommended default. Build and "
            "judge the Task against it. Work the answer needs on this Task's own files, its page, header, footer or styles, "
            "is built in this Task. Only work on files outside this Task's files is never added to "
            f"this Task: report it as a finding naming those files so it is filed as its own Task under #{parent} that blocks this one. "
            +WORDS+text)


WORDS="The owner's words: "
FILED=("Question","Why it matters","Options")


def question_sections(body):
    """The filed Question's own sections, in order: the question, why it matters and the options."""
    parts=re.split(r"(?m)^### +(.+?)[ \t]*\n",body or "")
    found=dict(zip((name.strip() for name in parts[1::2]),(text.strip() for text in parts[2::2])))
    return [(name,found[name]) for name in FILED if found.get(name)]


def named_option(options,words):
    """The numbered option the owner's words name, as (number, its text as filed), or None. Never a paraphrase."""
    named=re.search(r"(?i)\boption\s*#?(\d+)\b",words) or re.match(r"\s*(\d+)[.)](?:\s|$)",words)
    if not named:
        return None
    for chunk in re.split(r"(?m)^(?=\d+\.\s)",options):
        entry=re.match(r"(\d+)\.\s+(.*)",chunk,re.S)
        if entry and entry[1]==named[1]:
            return int(entry[1])," ".join(re.split(r"(?mi)^recommended default",entry[2])[0].split())
    return None


def full_answer(lead,number,report,words,limit=12000):
    """The answer as every reader of it gets it: the Question in full as filed, then the owner's words verbatim."""
    sections=dict(question_sections(report["body"]))
    text=[lead.rstrip(),"",f"Question #{number} as filed: {' '.join(report['title'].split())}"]
    for name,content in sections.items():
        if name=="Options":
            content=re.sub(r"(?mi)^recommended default\s*:",
                           "Recommended default (not chosen unless the owner's words below say so):",content)
        text+=["",name+":",content[:limit]]
    chosen=named_option(sections.get("Options",""),words)
    if chosen:
        text+=["",f"The owner's words name option {chosen[0]}. As filed, option {chosen[0]} is: {chosen[1]}"]
    text+=["","The owner's words, verbatim: "+words]
    return "\n".join(text)


def with_question(cfg,state,direction):
    """An answer instruction with its Question added in full. Any other instruction is returned as it is."""
    scope=direction.get("scope")
    if not isinstance(scope,dict) or scope.get("action")!=SCOPE or WORDS not in direction.get("instruction",""):
        return direction
    row=next((row for row in state.get("productQuestions",{}).values() if row.get("answer")==direction.get("id")),None)
    if not row:
        return direction
    from .product_questions import report_for
    try:
        report=report_for(cfg,row)
    except (OSError,KeyError,TypeError,ValueError,RuntimeError):
        return direction
    lead,words=direction["instruction"].split(WORDS,1)
    return dict(direction,instruction=full_answer(lead,row["number"],report,words))


def untold(state):
    """The answered Questions whose answer first went out without the Question's text."""
    return {identity:row for identity,row in state.get("productQuestions",{}).items()
            if row.get("applied") and row.get("answer") and not row.get("fullText")}


def retell(state,identity,now):
    """An answer first delivered without its Question: note since when it is delivered in full, and undo a park that
    a reviewer caused meanwhile by referring the Task for the missing text. Its turn is not counted and it runs again."""
    row=state["productQuestions"][identity]
    since=row.setdefault("fullTextAt",now)
    issue=int(row["issue"])
    task=state.get("tasks",{}).get(str(issue))
    if not task or task.get("stage") in FINISHED or str(issue) in state.get("landedTasks",{}):
        row["fullText"]=True
        return True
    from .owner_stop import stopping_action
    last=stopping_action(state,issue,task) if task.get("stage")=="owner-decision" and not task.get("active") else None
    if (last and last["stage"] in ("conformance","qa") and last.get("disposition")=="referred-to-owner"
            and row.get("appliedAt",0)<=last.get("settledAt",0) and last.get("reservedAt",0)<since
            and not held(task) and not blocked(task) and not task.get("gateDecision")):
        task.pop("ownerDecision",None)
        task.pop("spentStage",None)
        turns=dict(task.get("ownerTurns",{}))
        turns[last["stage"]]=turns.get(last["stage"],0)+1
        task.update(stage=last["stage"],active=None,ownerTurns=turns,
                    ownerReopened=[*task.get("ownerReopened",[]),*([] if last["id"] in task.get("ownerReopened",[]) else [last["id"]])])
        state.get("reviewAssignments",{}).pop(last["id"],None)
        last["retold"]=True
        # The Task keeps the seat it held: its lead is replaced without waiting in the slot queue.
        recall_team(state,issue)
        return True
    running=[key for name in ("conformance","qa","development") for key in state.get("stages",{}).get(f"{issue}/{name}",[])
             if state["actions"][key].get("status")!="settled" and state["actions"][key].get("reservedAt",0)<since]
    referred=[key for name in ("conformance","qa") for key in state.get("stages",{}).get(f"{issue}/{name}",[])
              if state["actions"][key].get("disposition")=="referred-to-owner" and not state["actions"][key].get("retold")
              and row.get("appliedAt",0)<=state["actions"][key].get("settledAt",0) and state["actions"][key].get("reservedAt",0)<since]
    if not running and not referred and since!=now:
        # Every turn briefed without the Question has ended and none referred the Task: nothing is left to undo.
        row["fullText"]=True
        return True
    return since==now


SCOPE_MARK="answer scope:"
SCOPE_REPORT=("When the owner's answer needs work on files outside the files this Task writes (another layer, service or contract; "
              "never the Task's own page, its header, footer or styles, or any file of its app: that is built in this Task), "
              "name those files in the report. Work on this Task's own files is never reported: do not build it here and do not leave it unsaid. Report it before you settle with "
              "/run/process-grant/process-worker incidental <file>: JSON with title starting \"Answer scope: \" and naming "
              "the missing outcome, observed saying what the answer requires, in which layer and area, and why this "
              "Task's files exclude it, and outcome giving the one verifiable result the missing work must reach. The "
              "process files that work as its own Task, links it as a blocker and holds this Task until it is delivered.")
SCOPE_TASKS=5
SCOPE_BRIEF=("Read /run/process-grant/packet.json and the project's issue templates. The product owner's answer in "
             "answerScope.answers needs work outside the written scope of the Task in answerScope.task. observation and "
             "every report in answerScope.alsoReported say what is missing: workers reported it several times and the "
             "reports may name different pieces of work, in different layers. Decide the complete set of outcomes the "
             "answer needs that the Task itself does not deliver, on files outside answerScope.taskFiles and their app. Work on "
             "those files or their app is corrected in the Task itself: file nothing for it and submit finding and notFiled. First read answerScope.requirement.tasks, "
             "answerScope.shortlisted (the open Tasks closest to the report, in full) and the titles of every open Task "
             "in answerScope.openTasks. When open Tasks already cover every missing outcome, in any words, file nothing "
             "and submit settle approved <filing.json> holding finding, existing (the number of the Task that covers "
             "it) and why (one line saying what in it covers the outcome). Otherwise submit settle approved "
             "<filing.json> with finding, milestone, labels and tasks: a list of one to five Tasks [{title, body, "
             "labels, after}], one for each missing outcome no open Task covers. Each Task is one independently "
             "deliverable outcome in one layer with its own observable acceptance criteria, in the normal Task body "
             "template with the layer and area the work belongs to and, in its Scope, the files it changes; it quotes the owner's answer and cites the Question "
             "and the Task. labels is optional and gives that Task's own labels when they differ from the filing's. "
             "List the Tasks in the order they must be delivered: when a Task cannot start until earlier Tasks of your "
             "list are done, give it after: [their positions, counted from 1]. The broker files them under the "
             "Requirement in answerScope.requirement, links each as a blocker of the Task and holds the Task until all "
             "are delivered. Supply no iteration and no issue numbers as blockers. That Requirement takes "
             "answerScope.requirement.room more Tasks and is never changed. When your Tasks do not fit, or "
             "answerScope.requirement.full is true, submit instead finding, feature (answerScope.feature), milestone, "
             "labels including debt, requirement {title, body} and tasks [{title, body}], each with one observable "
             "criterion and @requirement for the new parent number in the Task bodies. When the answer needs nothing "
             "outside the Task after all, submit finding and notFiled, a one-line reason. Always settle: never stop to "
             "ask and never wait for a decision.")


def scope_tasks(spec):
    """The Tasks of a scope filing, in filing order. An earlier filing gave a single Task."""
    from .lane_default import with_lane
    found=spec["tasks"] if "tasks" in spec else [spec["task"]] if "task" in spec else []
    # A Task body without a valid Lane line gets the default lane: the filing is never refused for it.
    return [dict(row,body=with_lane(row["body"])) if isinstance(row,dict) and "body" in row else row for row in found]


def scope_report(state,issue,observation):
    """Whether a worker's report says the owner's answer needs work outside this Task's scope."""
    return observation.get("title","").strip().casefold().startswith(SCOPE_MARK) and issue in answered_tasks(state)


FILE_NAME=re.compile(r"[\w.@-]+(?:/[\w.@{}-]+)+")


def named_files(text):
    """The file paths a text names."""
    return sorted({match.rstrip(".,;:)") for match in FILE_NAME.findall(text or "") if "." in match.rsplit("/",1)[-1]})


def task_files(state,issue):
    """The files this Task writes: its plan's resources and its launch admission."""
    task=state.get("tasks",{}).get(str(issue)) or {}
    found=set((task.get("resources") or {}).get("files") or [])|set((task.get("launchAdmission") or {}).get("writeFiles") or [])
    return sorted(str(name) for name in found)


def inside_files(own,files):
    """The named files that lie inside the Task's own files: the same file, or any file of the app those files belong to
    (the first two folders), because the page, its header, footer and styles are one component of that app."""
    roots={"/".join(name.split("/")[:2]) for name in own if name.count("/")>=2}|{name for name in own if name.count("/")<2}
    return [name for name in files if name in own or any(name==root or name.startswith(root+"/") for root in roots)]


INSIDE=("The work this report names is inside the files this Task already writes ({files}): correct it in this Task. "
        "Build it here, or when you are QA or conformance return the Task to development with this finding. A blocking "
        "Task is filed only for work on files outside this Task's files.")


def scope_inside(state,issue,observation):
    """The files a report names when every one of them is inside the Task's own files, else an empty list."""
    files=named_files(" ".join(str(observation.get(key,"")) for key in ("title","observed","outcome")))
    own=task_files(state,issue)
    return files if files and own and len(inside_files(own,files))==len(files) else []


def scope_packet(cfg,state,binding,item,*,read=None,size=None):
    """What the filing session reads to place the missing work: the Question, the answer, the Task, its Requirement
    with its Tasks, and every open Task so that an existing one is reused."""
    from .plans import read_plan
    from .product_questions import report_for
    if read is None:
        from .tracker import query as read
    base="repos/"+binding["slug"]
    issue=int(item["issue"])
    def shown(row,limit=6000):
        return dict(number=row["number"],title=row["title"],body=(row.get("body") or "")[:limit])
    parent=read(["api",f"{base}/issues/{issue}/parent"])
    if (parent.get("type") or {}).get("name")!="Requirement" or parent.get("state")!="open":
        raise Refused("the Task's parent is not an open Requirement")
    children=[row for page in read(["api","--paginate","--slurp",f"{base}/issues/{parent['number']}/sub_issues?per_page=100"])
              for row in page if (row.get("type") or {}).get("name")=="Task"]
    opened=[row for page in read(["api","--paginate","--slurp",base+"/issues?state=open&per_page=100"]) for row in page
            if (row.get("type") or {}).get("name")=="Task" and row["number"]!=issue]
    questions=[report_for(cfg,row) for row in state.get("productQuestions",{}).values()
               if int(row["issue"])==issue and row.get("answer")]
    if size is None:
        from .requirement_size import requirement_size as size
    feature=read(["api",f"{base}/issues/{parent['number']}/parent"]).get("number")
    report=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".incidental-evidence"),item["digest"]))
    close=shortlist(" ".join(str(value) for value in report.values()),opened)
    measured=size(binding,parent["number"],adding="new")
    measured=dict(overLimit=bool(measured["overLimit"]),proposedCount=measured.get("proposedCount",1))
    return dict(task=shown(read(["api",f"{base}/issues/{issue}"])),feature=feature,taskFiles=task_files(state,issue),
                requirement=dict(shown(parent),full=measured["overLimit"],room=max(0,11-measured["proposedCount"]),
                                 tasks=[dict(shown(row),state=row["state"]) for row in children]),
                questions=[dict(title=row["title"],body=row["body"]) for row in questions],
                answers=answers_for(cfg,state,issue),
                openTasks=[dict(number=row["number"],title=row["title"]) for row in opened],
                alsoReported=list({" ".join(row["title"].split()).casefold():row for row in
                                   (json.loads(read_plan(Path(cfg["witness"]).with_suffix(".incidental-evidence"),digest))
                                    for digest in item.get("reports",[])[:40])}.values())[:8],
                shortlisted=[shown(row,12000) for row in opened if row["number"] in close])


def shortlist(text,tasks,limit=8):
    """The open Tasks whose words overlap the report most: the session reads these in full and the rest by title."""
    def words(value):
        return {word for word in re.findall(r"[a-z0-9_/{}:.-]{4,}",(value or "").casefold())}
    wanted=words(text)
    scored=sorted(((len(wanted&words(row["title"]+" "+(row.get("body") or ""))),row["number"]) for row in tasks),reverse=True)
    return {number for score,number in scored[:limit] if score}


def verify_scope(packet,action,spec,outcome):
    """A scope filing names an open Task that already covers the outcome, or gives the Tasks to file."""
    scope,context=packet["answerScope"],packet["context"]
    if outcome!="approved" or not isinstance(spec,dict) or spec.get("finding")!=packet["finding"] or action["cause"]!=spec["finding"]:
        raise Refused("the filing must settle approved and name its finding")
    if set(spec)=={"finding","existing","why"}:
        if (spec["existing"] not in {row["number"] for row in scope["openTasks"]} or not isinstance(spec["why"],str)
                or not spec["why"].strip() or len(spec["why"])>400):
            raise Refused("existing must be the number of an open Task in answerScope.openTasks, with a one-line why")
        return
    tasks=spec.get("tasks")
    if scope["requirement"].get("full"):
        raise Refused("the Requirement is full: file a new Requirement with its Tasks, or name an existing Task")
    if (set(spec)!={"finding","milestone","labels","tasks"} or not isinstance(tasks,list) or not 1<=len(tasks)<=SCOPE_TASKS
            or spec["milestone"] not in context["milestones"] or not isinstance(spec["labels"],list) or not spec["labels"]
            or not set(spec["labels"])<=set(context["labels"])):
        raise Refused(f"the filing needs finding, a registered milestone and labels, and tasks: one to {SCOPE_TASKS} of {{title, body}}")
    room=scope["requirement"].get("room")
    if room is not None and len(tasks)>room:
        raise Refused(f"the Requirement takes only {room} more Tasks: file a new Requirement with its Tasks instead")
    import runpy
    parser=runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/criteria.py"))
    for position,task in enumerate(tasks,1):
        after=task.get("after",[]) if isinstance(task,dict) else None
        labels=task.get("labels",spec["labels"]) if isinstance(task,dict) else None
        if (not isinstance(task,dict) or set(task)-{"after","labels"}!={"title","body"}
                or any(not isinstance(task[key],str) or not task[key].strip() for key in ("title","body"))
                or "\n" in task["title"].strip() or not isinstance(labels,list) or not labels
                or not set(labels)<=set(context["labels"]) or not isinstance(after,list) or len(set(map(repr,after)))!=len(after)
                or any(type(n)!=int or not 1<=n<position for n in after)):
            raise Refused(f"Task {position} needs title, body, registered labels when given, and after listing earlier positions")
        if not parser["parse"](task["body"]):
            raise Refused(f"the body of Task {position} needs its acceptance criteria in the normal template")
        files=named_files(task["body"])
        if not files:
            raise Refused(f"Task {position} must name in its Scope the files it changes, so that they are shown to lie outside the Task's files")
        held=inside_files(scope.get("taskFiles",[]),files) if scope.get("taskFiles") else []
        if len(held)==len(files):
            raise Refused(f"Task {position} changes only files inside the Task's own files ({', '.join(held)[:300]}): that work is "
                          "corrected in the Task itself and no blocking Task is filed for it. Submit finding and notFiled saying so")
    if len({" ".join(task["title"].split()).casefold() for task in tasks})!=len(tasks):
        raise Refused("each Task of the filing is a different outcome with its own title")


def file_scope(cfg,store,binding,identity,enabled,*,write=None,child=None,link=None,read=None,measure=None):
    """File the Task the answer needs under the held Task's Requirement, or take the existing one, and make it the
    held Task's blocker: on the tracker where its rule allows the link, and always in the Task's own record."""
    from .plans import read_plan
    from .debt_filing import close_unfiled,file_native,filing_child
    if read is None:
        from .tracker import query as read
    _,snapshot=store.read()
    item=snapshot["incidentalFindings"][identity]
    spec=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".incidental-evidence"),item["assessment"]))
    issue=int(item["issue"])
    if "notFiled" in spec:
        return close_unfiled(store,identity,item,spec["notFiled"])
    if "requirement" in spec:
        # The Task's Requirement is full: the work is filed under a new Requirement of the same Feature by the
        # ordinary filing, and adopt_filed then makes its Tasks the blockers.
        from .debt_filing import advance_filing
        from .pull_review import review_checkout
        with review_checkout(binding) as source:
            return advance_filing(cfg,store,source,identity,enabled)
    if spec.get("existing"):
        block_on(store,snapshot,enabled,binding,identity,issue,[spec["existing"]],link)
        return spec["existing"]
    tasks=scope_tasks(spec)
    numbers=list(item.get("numbers",[]))[:len(tasks)]
    if len(numbers)<len(tasks) and not item.get("numbers") and asked_of_owner(cfg,store,binding,snapshot,enabled,identity,item,tasks,read,measure):
        return None
    if len(numbers)<len(tasks):
        parent=read(["api",f"repos/{binding['slug']}/issues/{issue}/parent"])["number"]
        # The Tasks are needed for a criterion of a Task already under work, so they may join a Requirement of the
        # current iteration: the record of which Requirement they were assessed for is what the creation checks.
        outside={task["title"]:named_files(task["body"]) for task in tasks}
        change(store,snapshot,enabled,lambda state:not state["incidentalFindings"][identity].update(scopeParent=parent,outsideFiles=outside))
        for task in tasks[len(numbers):]:
            number=(child or filing_child)(binding,parent,task["body"])
            if not number:
                from .pull_review import review_checkout
                # A Task's `after` names earlier Tasks of the filing: they are filed, so they become its blockers.
                row=dict(title=task["title"],body=task["body"],
                         **({"blockers":[numbers[n-1] for n in task["after"]]} if task.get("after") else {}))
                with review_checkout(binding) as source:
                    number=(write or file_native)(source,identity,dict(milestone=spec["milestone"],
                                                 labels=task.get("labels",spec["labels"])),"Task",parent,row)
            numbers.append(number)
            # Each filed Task is recorded before the next is written, so an interrupted filing continues where it stopped.
            filed=list(numbers)
            change(store,snapshot,enabled,lambda state:not state["incidentalFindings"][identity].update(numbers=filed))
            _,snapshot=store.read()
    block_on(store,snapshot,enabled,binding,identity,issue,numbers,link)
    return numbers[0] if len(numbers)==1 else numbers


def asked_of_owner(cfg,store,binding,snapshot,enabled,identity,item,tasks,read,measure=None):
    """The Task's Requirement already holds ten Tasks, and an agent files no more: the Tasks the answer needs cannot be
    filed, and the filing session cannot be asked again for the same refusal. The owner is asked ONE product Question, by the
    ordinary Question path, which the held Task waits on in place of the filing; his answer releases it. True once asked."""
    if item.get("asked"):
        return True
    issue=int(item["issue"])
    parent=read(["api",f"repos/{binding['slug']}/issues/{issue}/parent"])["number"]
    if measure is None:
        from .requirement_size import requirement_size as measure
    try:
        size=measure(binding,parent,adding="new")
    except (Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        return False  # not measured: the writer decides, as before
    held=size["proposedCount"]-1
    if held+len(tasks)<=10:
        return False
    from .description_rewrite import raise_question
    numbers=item.get("questions") or answered_numbers(snapshot,issue)
    needs="; ".join(" ".join(task["title"].split()) for task in tasks)[:300]
    asked=" and ".join(f"#{n}" for n in numbers) or "its Question"
    title=f"Requirement #{parent} has {held} Tasks; the answer to {asked} needs work no existing Task covers"
    body=(f"### Question\nRequirement #{parent} has {held} Tasks and an agent files no more than ten under one Requirement. "
          f"The owner's answer to {asked} needs work that no existing Task covers: {needs}. How should it be carried?\n\n"
          f"### Options\n1. Add it to Task #{issue}'s criteria.\n2. I will file the Task myself.\n3. Drop it.\n\n"
          "Recommended default: none.")
    key=raise_question(cfg,store,binding,enabled,issue,identity,dict(requirement=dict(number=parent)),dict(title=title,body=body))
    def record(state):
        row=state["incidentalFindings"][identity]
        row.update(asked=key,status="asked-owner")
        task=state.get("tasks",{}).get(str(issue)) or {}
        own=task.get("ownerDecision") or {}
        if own.get("waitsOnFiling")==identity:
            own["reason"]=(f"it waits on the owner's decision on the Question raised for Requirement #{parent}, which has "
                           f"{held} Tasks: the work the answer to {asked} needs cannot be filed under it")
        return True
    change(store,snapshot,enabled,record)
    return True


def release_asked(cfg,store,snapshot,enabled):
    """A filing held for the owner's Question ends when that Question is answered: the Task resumes, and the answer is applied
    to its criteria by the process. Returns the identities released."""
    done=[]
    for identity,item in sorted(snapshot.get("incidentalFindings",{}).items()):
        row=(snapshot.get("productQuestions",{}).get(item.get("asked")) or {}) if item.get("status")=="asked-owner" else None
        if row is not None and (row.get("applied") or row.get("status")=="dropped"):
            def end(state,identity=identity):
                state["incidentalFindings"][identity].update(status="filed",notFiled="the owner decided how the work is carried")
                return True
            if change(store,snapshot,enabled,end):
                done.append(identity)
    return done


def answer_task(cfg,state,parent,spec):
    """Whether this is the Task a settled filing session wrote for an owner's answer, to be filed under this parent."""
    from .plans import read_plan
    from .lane_default import with_lane
    archive=Path(cfg["witness"]).with_suffix(".incidental-evidence")
    for item in state.get("incidentalFindings",{}).values():
        if item.get("answerScope") and item.get("scopeParent")==parent and item.get("assessment") and not item.get("mergedInto"):
            for task in scope_tasks(json.loads(read_plan(archive,item["assessment"]))):
                if task.get("title")==spec["title"] and (task.get("body") or "").strip()==with_lane(spec["body"]).strip():
                    return True
    return False


def block_on(store,snapshot,enabled,binding,identity,issue,numbers,link=None):
    """Make the filed Tasks the held Task's blockers: on the tracker, and always in the Task's own record."""
    refused=None
    for number in numbers:
        try:
            (link or edit)(binding,"blocked-by",issue,number,answer=True)
        except Refused as error:
            refused=str(error)
    def record(state):
        task=state.get("tasks",{}).get(str(issue))
        if task is not None:
            task["answerBlockers"]=[*task.get("answerBlockers",[]),*(n for n in numbers if n not in task.get("answerBlockers",[]))]
        state["incidentalFindings"][identity].update(status="filed",blocking=numbers,**({"linkRefused":refused} if refused else {}))
        if task is not None and blocked(task) and task["ownerDecision"].get("waitsOnFiling")==identity:
            # The hold that began with the report now names the Task it waits on.
            own=task["ownerDecision"]
            own.pop("waitsOnFiling")
            own.update(waitsOnTasks=sorted(numbers),reason=blocker_reason(sorted(numbers)))
        if len(numbers)==1:
            state["incidentalFindings"][identity]["number"]=numbers[0]
        return True
    return change(store,snapshot,enabled,record)


def adopt_filed(store,snapshot,enabled,binding,link=None):
    """A scope filing that went under a new Requirement, because the Task's own was full, blocks its Task too."""
    done=False
    for identity,item in snapshot.get("incidentalFindings",{}).items():
        if item.get("answerScope") and item["status"]=="filed" and item.get("tasks") and "blocking" not in item:
            done|=block_on(store,snapshot,enabled,binding,identity,int(item["issue"]),item["tasks"],link)
    return done


def task_blockers(state):
    """The open Tasks each held Task waits on: selection starts these first."""
    existing={number for entry in state.get("migrationInventory",{}).values()
              for number in ((entry.get("ownerDecision") or {}).get("waitsOnTasks") or [])}
    return sorted({number for task in state.get("tasks",{}).values() if blocked(task)
                   for number in task["ownerDecision"]["waitsOnTasks"]}|existing)


def recorded_answer(cfg,state,row):
    """The owner's answer the Question sweep published as resolved, or None while there is none."""
    from .plans import read_plan
    published=state.get("questionPublications",{}).get(str(row["number"])) or {}
    if published.get("destination")!="Resolved" and row.get("duplicateOf"):
        # Closed by the process as the duplicate of a Question the owner's ruling decided: that ruling is its answer.
        published=state.get("questionPublications",{}).get(str(row["duplicateOf"])) or {}
    if published.get("destination")!="Resolved":
        return None
    action=state["actions"][published["action"]]
    packet=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".question-evidence"),action["evidence"]))
    return dict(number=packet["issue"],title=packet["title"],text=packet["answer"]["body"],parent=packet["parent"],
                url=f"https://github.com/{state['project']}/issues/{packet['issue']}#issuecomment-{packet['answer']['id']}")


BLOCKS=re.compile(r"^### What it blocks[ \t]*\n(.*?)(?=^### |\Z)",re.S|re.M)


def declared_body(body,task):
    """The Question's text with the Task listed under "What it blocks", or None when it already is. The issue editor
    accepts a Question as a blocker only of the issues that section lists."""
    found=BLOCKS.search(body)
    if not found:
        return body.rstrip("\n")+f"\n\n### What it blocks\n\n#{task}\n"
    listed=[word for word in found[1].replace(","," ").split() if word not in ("-","*")]
    plain=bool(listed) and all(re.fullmatch(r"#[1-9][0-9]*",word) for word in listed)
    if plain and f"#{task}" in listed:
        return None
    names=" ".join([*listed,f"#{task}"]) if plain else f"#{task}"
    return body[:found.start(1)]+"\n"+names+"\n\n"+body[found.end(1):]


def features_of(binding):
    """The project's featureBlockers mode, as the issue editor needs it to know whether a Feature's block holds a Task."""
    try:
        from .iteration_limits import feature_mode
        return feature_mode(binding)
    except Exception:
        return "order"


def edit(binding,verb,task,question,*,text=None,answer=False,run=subprocess.run):
    """Write through the project's registered issue editor: the blocked-by relationship, or a Question's text."""
    from .config import registered_program
    from .pull_review import review_checkout
    from .coverage_wait import check
    check()     # a Requirement review step that was abandoned and started again writes nothing
    with review_checkout(binding) as source:
        root=Path(source["root"])
        result=run([*argv_for(registered_program(source,"editIssue")),verb,str(task),str(question)],cwd=root,
                   **(dict(input=text) if text is not None else dict(stdin=subprocess.DEVNULL)),capture_output=True,text=True,timeout=300,
                   env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root),PROCESS_FEATURE_BLOCKERS=features_of(binding),
                            **({"PROCESS_ANSWER_BLOCKER":f"{task}:{question}"} if answer else {})))
    if result.returncode:
        raise Refused(f"issue editor refused {verb} #{task} #{question}: "+" ".join((result.stderr or "").split())[:300])


def change(store,snapshot,enabled,update):
    """Apply one journal change under the snapshot's ownership. True when it was written."""
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,snapshot["epoch"])
        if not enabled() or state["owner"]!=snapshot["owner"]:
            return False
        if not update(state):
            return False
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    return False


def describe(cfg,state,rows):
    from .product_questions import report_for
    return [dict(number=row["number"],title=" ".join(report_for(cfg,row)["title"].split())[:160],
                 url=f"https://github.com/{state['project']}/issues/{row['number']}")
            for row in sorted(rows,key=lambda row:row["number"])]


def end_active(cfg,store,snapshot,enabled,key,*,clock=time.time,run=subprocess.run):
    """End the Task's running worker turn, uncharged and with its work kept. True when a turn was ended."""
    active=snapshot["actions"].get(snapshot["tasks"][key].get("active"))
    if not endable(snapshot,cfg,active):
        return False
    def close(state):
        live=state["actions"][active["id"]]
        if not endable(state,cfg,live) or state["tasks"][key].get("active")!=live["id"]:
            return False
        end_turn(state,live,int(clock()))
        return True
    if not change(store,snapshot,enabled,close):
        return False
    if own_stage(active):
        return True
    # The session closes after the journal says so: a late settle from it is no longer accepted.
    run(["hc","kill",active["terminal"]],text=True,capture_output=True,timeout=15)
    if active["stage"]!="development":
        from .worker_receipts import action_area,release_worker_grant
        release_worker_grant(action_area(cfg,active["id"]),cfg["project"],active["id"])
    return True


def stop_task(cfg,store,snapshot,enabled,issue,rows,*,quiet=False,clock=time.time,run=subprocess.run):
    """End the Task's running worker turn, then hold it. True when the journal changed."""
    key=str(issue)
    filed=[row for row in rows.values() if row["status"]=="filed"]
    if not filed:
        return False
    if endable(snapshot,cfg,snapshot["actions"].get(snapshot["tasks"][key].get("active"))):
        return end_active(cfg,store,snapshot,enabled,key,clock=clock,run=run)
    questions=describe(cfg,snapshot,filed)
    return change(store,snapshot,enabled,lambda state:key in state.get("tasks",{}) and int(key) in waiting(state)
                  and hold(state,issue,state["tasks"][key],questions,int(clock()),quiet=quiet))


def link(store,snapshot,enabled,binding,identity,row,*,write=edit,read=None):
    """Record the Question as the Task's blocker on the tracker, once. The Question first lists the Task it blocks."""
    if row["status"]!="filed" or row.get("linked") or row.get("linkAttempts",0)>=3:
        return False
    if read is None:
        from .tracker import query as read
    try:
        body=declared_body(read(["api",f"repos/{binding['slug']}/issues/{row['number']}"]).get("body") or "",row["issue"])
        if body is not None:
            write(binding,"body",row["number"],"-",text=body)
        write(binding,"blocked-by",row["issue"],row["number"])
        mark=dict(linked=True)
    except Refused as error:
        # A refusal is tried three times in all, then left recorded: the hold itself never depends on the link.
        mark=dict(linkRefused=str(error),linkAttempts=row.get("linkAttempts",0)+1)
    return change(store,snapshot,enabled,lambda state:not state["productQuestions"][identity].update(mark))


def owner_comment(cfg,binding,row,read):
    """The owner's latest own words on the Question, read from the tracker, or None when there are none."""
    from .product_questions import report_for
    owner=binding["project"]["productOwnerLogin"].casefold()
    pages=read(["api","--paginate","--slurp",f"repos/{binding['slug']}/issues/{row['number']}/comments?per_page=100"])
    said=[note for page in pages for note in page if note["user"]["login"].casefold()==owner
          and note["body"].strip() and not note["body"].startswith("<!-- process-")]
    if not said:
        return None
    last=max(said,key=lambda note:(note["updated_at"],note["id"]))
    return dict(number=row["number"],title=" ".join(report_for(cfg,row)["title"].split())[:160],text=last["body"],
                parent=row["parent"],url=last["html_url"])


def realert(state,identity):
    """A Question closed with no answer from the owner keeps its Task held, and the owner is told and asked once more."""
    row=state["productQuestions"][identity]
    task=state.get("tasks",{}).get(str(row["issue"]))
    if row.get("closedUnanswered") or not task or not held(task):
        return False
    row["closedUnanswered"]=True
    own=task["ownerDecision"]
    own.update(receipt=hashlib.sha256(canonical([own["receipt"],"closed",row["number"]])).hexdigest(),closed=True,ask=True)
    for told in ("noticed","question"):
        own.pop(told,None)
    return True


def answer(cfg,store,snapshot,enabled,binding,identity,row,closed,*,write=edit,read=None,clock=time.time):
    """Give the owner's answer to its Task and clear the tracker's blocker. The answer is the one the Question sweep
    published, or for a Question closed without one the owner's own comment; with neither the Task stays held."""
    if read is None:
        from .tracker import query as read
    found=recorded_answer(cfg,snapshot,row)
    if not found and closed:
        found=owner_comment(cfg,binding,row,read)
        if not found:
            return change(store,snapshot,enabled,lambda state:realert(state,identity))
    if not found:
        return False
    from .directions import record_direction
    direction=record_direction(cfg,store,dict(instruction=instruction(found,found["parent"]),source=found["url"],
                                              scope=dict(issue=int(row["issue"]),action=SCOPE),supersedes=None))["id"]
    if row.get("linked") and not row.get("unlinked"):
        write(binding,"unblock",row["issue"],row["number"])
        change(store,snapshot,enabled,lambda state:not state["productQuestions"][identity].update(unlinked=True))
    return change(store,snapshot,enabled,lambda state:apply_answer(state,identity,direction,int(clock())))


def answers_for(cfg,state,issue):
    """The owner's answers that bind this Task, for its lead's brief."""
    from .directions import effective
    return [row["instruction"] for row in effective(cfg,state,issue,SCOPE) if row["scope"]==dict(issue=issue,action=SCOPE)]


class QuestionHolds(OwnerStops):
    """Hold and release Tasks on their Questions on its own thread, and have a newly answered Question assessed at once."""

    def __init__(self,cfg,store,enabled,*,clock=time.monotonic,work=None,read=None,queue=None,report=None):
        super().__init__(cfg,store,enabled,clock=clock,work=work)
        self.read,self.queue,self.report=read,queue,report
        self.looked,self.prompted=0,{}
        self.closed,self.answered,self.blockers,self.recorded=set(),set(),{},{}
        self.answered_at,self.faulted={},{}

    def run(self):
        try:
            self.work()
        except Exception as error:
            print("Question hold sweep pending",fault(error)," ".join(str(error).split())[:300],file=sys.stderr,flush=True)

    def sweep(self):
        from .config import project_binding
        if not self.enabled():
            return
        _,state=self.store.read()
        if state and (state.get("owner") or {}).get("machine")==self.cfg["machine"] and (disputed_edges(state) or cyclic_edges(state)):
            from .config import project_binding as _binding
            release_disputed(self.store,state,self.enabled,_binding(self.cfg["worktree"]))
            _,state=self.store.read()
        if (not state or (state.get("owner") or {}).get("machine")!=self.cfg["machine"]
                or not (waiting(state) or answered_tasks(state))):
            # Nothing waits on a Question and no Task carries an answer: there is nothing to hold, release or adopt.
            return
        binding=project_binding(self.cfg["worktree"])
        if binding["slug"]!=state["project"]:
            raise Refused("Question holds belong to another registered checkout")
        adopt_filed(self.store,state,self.enabled,binding)
        if collapse(json.loads(json.dumps(state))):
            change(self.store,state,self.enabled,collapse)
            _,state=self.store.read()
        for identity in untold(state):
            change(self.store,state,self.enabled,lambda live:identity in untold(live) and retell(live,identity,int(time.time())))
        board=self.look(binding,state)
        question_faults(self.answered_at,self.faulted,time.time(),state)
        if self.looked:
            change(self.store,state,self.enabled,lambda live:await_answer(live,self.answered))
        advance(self.cfg,self.store,binding,state,self.enabled,closed=self.closed,answered=self.answered,read=self.read)
        for issue in answered_tasks(state):
            blockers=self.blockers.get(issue)
            if self.recorded.get(issue,[])!=state["tasks"][str(issue)].get("answerBlockers",[]):
                # A blocker was recorded since the tracker was read: it is read again before anything is released.
                self.looked=0
                continue
            if blockers is None:
                if not scope_pending(state,issue):
                    continue
                blockers=[]
            if (blockers or scope_pending(state,issue)) and end_active(self.cfg,self.store,state,self.enabled,str(issue)):
                # Nothing more of the Task is built until its blocker is delivered.
                continue
            change(self.store,state,self.enabled,lambda live:str(issue) in live.get("tasks",{}) and issue in answered_tasks(live)
                   and hold_on_tasks(live,issue,live["tasks"][str(issue)],blockers,int(time.time())))
        if board:
            # The blocker is recorded before a sweep slot opens, so the Question's text is settled when it is assessed.
            prompt_sweep(self.cfg,self.store,state,board,self.answered,self.prompted,self.clock())

    def look(self,binding,state):
        """Once a minute, read what only the tracker knows: which held Questions are closed or marked Answered, and
        which open Tasks block a Task that carries an answer. Returns the Answered queue when a sweep may be due."""
        if self.clock()-self.looked<60 and self.looked:
            return None
        self.looked=self.clock()
        from .tracker import query
        from .question_sweep import answered_board
        read=self.read or query
        rows=[row for found in waiting(state).values() for row in found.values() if row["status"]=="filed"]
        self.closed={row["number"] for row in rows
                     if read(["api",f"repos/{binding['slug']}/issues/{row['number']}"]).get("state")=="closed"}
        numbers={row["number"] for row in rows}-self.closed
        board=(self.queue or answered_board)(binding,"Answered") if numbers else None
        self.answered={item["issue"] for item in board["items"]}&numbers if board else set()
        self.answered_at={item["issue"]:item["statusUpdatedAt"] for item in board["items"]
                          if item["issue"] in self.answered and item.get("statusUpdatedAt")} if board else {}
        for issue in answered_tasks(state):
            self.recorded[issue]=list(state["tasks"][str(issue)].get("answerBlockers",[]))
            try:
                self.blockers[issue]=open_task_blockers(binding,issue,self.report,read=read,
                                                        recorded=state["tasks"][str(issue)].get("answerBlockers",[]))
            except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError):
                # An unread relationship changes nothing: the Task keeps the state its last reading gave it.
                self.blockers.pop(issue,None)
        busy=any(job["job"]=="question-sweep" and job["state"]!="complete" for job in state.get("jobs",{}).values())
        return board if self.answered and not busy else None


FAULT_AFTER=900
FAULT_EVERY=600


def question_faults(answered_at,said,now,state=None,*,out=None):
    """The invariant of an answered Question: it is assessed and applied by the process within minutes of its answer.
    One that is still on the Answered queue after FAULT_AFTER seconds is a fault of the process, said every ten minutes."""
    say=out or (lambda text:print(text,file=sys.stderr,flush=True))
    held_for=state.get("productQuestions",{}) if state else {}
    for number,stamp in sorted(answered_at.items()):
        try:
            since=datetime.fromisoformat(stamp.replace("Z","+00:00")).timestamp()
        except (ValueError,AttributeError):
            continue
        if any(row.get("number")==number and row.get("applied") for row in held_for.values()):
            continue
        if now-since>=FAULT_AFTER and now-said.get(number,0)>=FAULT_EVERY:
            said[number]=now
            say(f"Question fault: #{number} answered {int((now-since)//60)} minutes ago and not applied")


def open_task_blockers(binding,issue,report=None,*,recorded=(),read=None):
    """The open Tasks that block the Task: those the tracker records, and those filed for its answer that the tracker's
    rule could not link."""
    if report is None:
        from .blockers import blocker_report as report
    found={edge["number"] for edge in report(binding,issue)["relationships"]
           if edge["state"]=="open" and edge["type"]=="Task" and edge["repository"].casefold()==binding["slug"].casefold()}
    for number in set(recorded)-found:
        if read(["api",f"repos/{binding['slug']}/issues/{number}"]).get("state")=="open":
            found.add(number)
    return sorted(found)


def swept(state,number,since):
    """Whether a sweep slot already holds this Question undecided, or decided it after `since`."""
    for slot,job in state.get("jobs",{}).items():
        if job["job"]!="question-sweep" or number not in job.get("issues",[]):
            continue
        if str(number) not in job.get("decisions",{}) or datetime.fromisoformat(slot.rsplit("/",1)[1]).timestamp()>=since:
            return True
    return False


def prompt_sweep(cfg,store,state,board,numbers,prompted,now,*,wall=time.time):
    """Open a Question sweep slot now for the held Questions on the Answered queue, at most once in ten minutes each."""
    from .jobs import collect_delivery_queue
    due=[item for item in board["items"] if item["issue"] in numbers and now-prompted.get(item["issue"],-600)>=600
         and (state.get("questionPublications",{}).get(str(item["issue"])) or {}).get("destination")!="Resolved"
         and not swept(state,item["issue"],wall()-600)]
    if not due:
        return None
    for item in due:
        prompted[item["issue"]]=now
    stamp=datetime.fromtimestamp(int(wall()),timezone.utc).replace(second=0).isoformat()
    slot=f"{state['project']}/question-sweep/{stamp}"
    record=collect_delivery_queue(store,cfg["machine"],state["epoch"],"question-sweep",slot,lambda:dict(board,items=due))
    print("Question assessment started early for "+", ".join(f"#{item['issue']}" for item in due)+
          f" (status Answered, slot {slot}); the hourly sweep stays the fallback",file=sys.stderr,flush=True)
    return record


def advance(cfg,store,binding,snapshot,enabled,*,closed=(),answered=(),write=edit,read=None,clock=time.time,run=subprocess.run):
    """Move every Task with an open Question one step: record its blocker and stop it, then give it its answer. The
    hold always comes first, so an answer that is already there still sends delivered work back to be judged."""
    changed=False
    for issue,rows in waiting(snapshot).items():
        task=snapshot["tasks"][str(issue)]
        filed={identity:row for identity,row in rows.items() if row["status"]=="filed"}
        try:
            for identity,row in filed.items():
                changed|=link(store,snapshot,enabled,binding,identity,row,write=write,read=read)
            if parked(task) and any(answer(cfg,store,snapshot,enabled,binding,identity,row,row["number"] in closed,
                                         write=write,read=read,clock=clock) for identity,row in filed.items()):
                changed=True
                continue
            known=set(answered)|{row["number"] for row in filed.values() if recorded_answer(cfg,snapshot,row)}
            quiet=bool(filed) and all(row["number"] in known for row in filed.values())
            changed|=stop_task(cfg,store,snapshot,enabled,issue,rows,quiet=quiet,clock=clock,run=run)
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Task #{issue} Question hold pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
    return changed


DISPUTES=("await-product-question","await-requirement-correction","await-requirement-review","correct-requirement",
          "resolve-requirement-correction")


UNSUPPORTED=re.compile(r"unsupported dependency #(\d+) -> #(\d+):")
NEGATION=re.compile(r"\bbut\b|\bno input\b|no registered source|not used|unsupported|\bnone\b|no tracked",re.I)


def disputed_by(reason,issue,waits,linked):
    """The blockers of Task #issue that a review's words say are unsupported. The kit writes a finding the reviewer
    reported as an unsupported dependency edge in a fixed form, and that is read first. Findings stored in the
    reviewer's own words are read by their meaning: a sentence that names the Task and a blocker, speaks of a dependency
    or of being blocked, and says something is missing or unused. The review names the whole group of edges it finds
    unsupported in one sentence, so every one of them goes."""
    candidate=lambda n:n!=issue and n in waits and n in linked
    found={int(b) for t,b in UNSUPPORTED.findall(reason) if int(t)==issue and candidate(int(b))}
    sentences=re.split(r"(?<=[.;])\s+",reason)
    for at,sentence in enumerate(sentences):
        numbers={int(n) for n in re.findall(r"#(\d+)",sentence)}
        said=" ".join(sentences[at:at+2])
        if issue in numbers and re.search(r"depend|blocked by",sentence,re.I) and NEGATION.search(said):
            found|={n for n in numbers if candidate(n)}
    return found


def disputed_edges(state):
    """[(Task, blocker)] for each Task parked on a blocker the process itself linked (a filing or a referral) where the
    blocker's Requirement review says that very edge is unsupported: it names the parked Task as blocked by it and finds
    the criterion uses nothing the blocker delivers. The wait has no owner that could end it, so the process ends it."""
    found=[]
    for key,task in state.get("tasks",{}).items():
        if not blocked(task) or key in state.get("landedTasks",{}):
            continue
        issue=int(key)
        for number in task["ownerDecision"].get("waitsOnTasks") or []:
            if number not in task.get("answerBlockers",[]):
                continue
            reason=" ".join(str(text) for text in (
                (state.get("slotLent",{}).get(str(number)) or {}).get("reason"),
                (state.get("taskRecovery",{}).get(str(number)) or {}).get("admissionHold"),
                ((state.get("tasks",{}).get(str(number)) or {}).get("dispatchWait") or {}).get("reason")) if text)
            if not any(name in reason for name in DISPUTES):
                continue
            for other in sorted(disputed_by(reason,issue,task["ownerDecision"]["waitsOnTasks"],task.get("answerBlockers",[]))):
                if (issue,other) not in found:
                    found.append((issue,other))
    return found


def cyclic_edges(state):
    """[(Task, blocker)]: Tasks parked on each other in a ring can never be delivered by waiting. The edge of the Task
    parked last, to the blocker that closes the ring, is the one the process ends (when it linked it itself)."""
    waits={}
    for key,task in state.get("tasks",{}).items():
        if blocked(task) and key not in state.get("landedTasks",{}):
            waits[int(key)]=[n for n in task["ownerDecision"].get("waitsOnTasks") or []]
    found=[]
    def reach(start,goal,seen):
        for nxt in waits.get(start,[]):
            if nxt==goal or (nxt not in seen and not seen.add(nxt) and reach(nxt,goal,seen)):
                return True
        return False
    for issue in sorted(waits):
        for number in waits[issue]:
            task=state["tasks"][str(issue)]
            if number in task.get("answerBlockers",[]) and (number==issue or reach(number,issue,{number})):
                found.append((issue,number))
    if not found:
        return []
    # One edge for each ring: the Task parked last gives its edge up first; the rest are measured again next pass.
    last=max({issue for issue,_ in found},key=lambda n:(state["tasks"][str(n)]["ownerDecision"].get("at",0),n))
    return [(issue,number) for issue,number in found if issue==last]


def release_disputed(store,snapshot,enabled,binding,*,write=None,clock=time.time):
    """Unlink each disputed edge on the tracker, then drop it from the Task's record; a Task left with no blocker
    returns to delivery in the same pass. True when the journal changed."""
    write=write or edit
    changed=False
    for issue,number in [*disputed_edges(snapshot),*(e for e in cyclic_edges(snapshot) if e not in disputed_edges(snapshot))]:
        try:
            write(binding,"unblock",issue,number)
        except Refused as error:
            print(f"Task #{issue} still waits on Task #{number}: the tracker did not drop the unsupported edge: "
                  f"{' '.join(str(error).split())[:200]}",file=sys.stderr,flush=True)
            continue
        def drop(state):
            task=state.get("tasks",{}).get(str(issue))
            if task is None or not blocked(task) or number not in (task["ownerDecision"].get("waitsOnTasks") or []):
                return False
            task["answerBlockers"]=[n for n in task.get("answerBlockers",[]) if n!=number]
            left=[n for n in task["ownerDecision"]["waitsOnTasks"] if n!=number]
            if left:
                task["ownerDecision"].update(waitsOnTasks=left,reason=blocker_reason(left))
                return True
            own=task["ownerDecision"]
            task.pop("ownerDecision")
            if task.get("dependencyWait"):
                task["dependencyWait"]=dict(task["dependencyWait"],waitingOn=[])
            rejoin(state,issue,task,own["resume"],int(clock()))
            return True
        if change(store,snapshot,enabled,drop):
            changed=True
            print(f"Task #{issue} no longer waits on Task #{number}: the link is unsupported or closes a ring of Tasks waiting on each other, "
                  "so the process removed it; no owner is asked",
                  file=sys.stderr,flush=True)
    return changed
