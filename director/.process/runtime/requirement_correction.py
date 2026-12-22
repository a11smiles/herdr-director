"""Have the business analyst write the criteria a Requirement review found missing or wrong, so that the review's
verdict is worked instead of only recorded.

A review that answers correct-requirement names what is wrong with the written criteria of the Requirement and of
its Tasks that have not started. Criteria that are only unnumbered the process numbers itself. The rest goes to the
registered business analyst in one session beside the issue teams: it rewrites the descriptions from the recorded
owner answers, the process writes them through the registered issue editor, and the changed text is reviewed again.
Only descriptions of issues that already exist are written: nothing is filed, closed, split, merged or moved. A
criterion that needs a product decision nobody recorded becomes a Question, and the Requirement waits on it. Missing
data the process can state itself (a Task's budget, recorded as explicitly unmeasured) is recorded by the process before
a review is sent, never asked of the analyst or the owner. Three corrections are tried at once; after them a
"Requirement correction fault" line is logged once, nobody is asked, the clerical gaps stop holding the Tasks, and the
correction is tried again, after a growing wait, whenever its items change."""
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
from .tracker import Deleted,Gone,query
from .rulings import RulingCovers,as_questions as rulings_as,note_refusal,public as rulings_public,refused_by,ruling_rows

ATTEMPTS=3
RULING_TRIES=3
HOURLY=6
HOUR=3600
DAY=24*HOUR
CEILING=3  # times ROUNDS: the most analyst turns one Requirement has in a day across every set of gaps
ROUNDS=5  # the review's own bound (five turns of one written state), applied to the correction turns of one Requirement in a day
SUBJECT="correction"
STAGE="requirement-review"
ARCHIVE="requirement-evidence"
ALERT="requirement-correction/"
SPENT_REVIEW="requirement-review/"
BUDGET_GAP="Recorded budget is missing"
BACKOFF=600
BUDGET_LINE="- Budget: unmeasured"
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
product Questions that govern it, each with the numbers of the criteria it governs (its "criteria") and the owner's own words
(its "text"): every one of those criteria must state that answer in words the reviewer can quote verbatim, and packet.questions the Questions already raised with any recorded answer: a
recorded answer is binding, and a recommended default that the owner did not choose is not an answer. packet.rulings
holds the owner's decided rulings on the Questions under this Requirement, each with its text and the owner's own words:
a ruling is decided, never ask it again, and apply it to the criteria it concerns, naming its Question in "added" for a
criterion you add. When packet.refused is present, a Question you raised before was refused because a ruling already
decides it. Correct the
descriptions so every item is met: write each missing criterion from the recorded answer, the Requirement, its
Feature and the default-branch checkout, and state the observable expected result where a criterion is vague.
Change nothing else. These issues already exist and keep their shape: never split, merge, move, retitle, close or
replace a Requirement or a Task, never propose a new issue, keep every section, keep every criterion that still
holds under its number, and add a new criterion after the last one. Add a criterion only when a recorded owner
answer, or the text the Requirement, its Feature or the Task already has, states that result: a review finding
alone is no source, and an item that asks for more than those say is left as it is. For each criterion you add,
name its source in "added": {"issue":<number>,"criterion":<its number>,"question":<the answered Question>} or
{"issue":<number>,"criterion":<its number>,"quote":"<the verbatim existing text that states it>"}. Each description
ends its "### Acceptance criteria" section with one line per criterion in the form "- [ ] 1. <observable result>", numbered from 1 in order.
An item the current text already meets needs no change. Invent no scope the Requirement, the Feature and the
recorded answers do not contain. Write {"requirement":<number>,"bodies":[{"issue":<number>,"body":"<the complete
new description>"}],"added":[...]} to /tmp/correction.json, with one entry for each description you changed. If a criterion
cannot be written without a product decision that nobody recorded, do not guess and do not write that criterion:
add "question":{"title":"<the decision in one line>","body":"<what must be decided, the options, and what each
changes>"} beside the bodies you could correct, or in place of them. Submit with process-worker settle approved
/tmp/correction.json. The worker has no network. Nobody answers questions in this terminal, so never wait for an
answer. Never write a Task budget: the process records it. Accepted shape, exactly: {"requirement":<number>,"bodies":
[{"issue":<number>,"body":"<complete description>"}],"added":[{"issue":<n>,"criterion":<n>,"quote":"<verbatim text>"}]};
every body differs from its original, keeps every section and criterion, and each added criterion is in "added"."""
RETRY=" The previous attempt was refused: %s Correct exactly that and submit the accepted shape."


def untouched(state,number):
    """Whether this registered Task is registered and nothing more: no team, no plan and no turn of any stage."""
    task=state.get("tasks",{}).get(str(number))
    if (not task or task.get("stage")!="plan" or task.get("active")
            or any(task.get(key) for key in ("candidatePlan","approvedPlan","artifact","started","ownerDecision","slotWait"))):
        return False
    # A lead is recorded on the team, not on a stage: a Task whose lead is out, or that has any other turn out, is
    # taken up.
    if any(row.get("issue")==int(number) and row.get("status")!="settled" and row.get("planningSubject")!=SUBJECT
           for row in state.get("actions",{}).values()):
        return False
    return not any(rows and key!=f"{number}/{STAGE}" for key,rows in state.get("stages",{}).items()
                   if key.startswith(f"{number}/"))


def unstarted_tasks(state,context):
    """The Requirement's open Tasks that no team has taken up: only their descriptions may still be corrected. A
    Task that was registered and never handed to a team is one of them."""
    taken=set(state.get("migrationInventory",{}))|set(state.get("landedTasks",{}))
    return sorted(row["number"] for row in context["tasks"] if row["state"]=="open" and str(row["number"]) not in taken
                  and (str(row["number"]) not in state.get("tasks",{}) or untouched(state,row["number"])))


def finished(state,number):
    """Whether this Task is complete: merged and landed, or past its last stage. Its text is registered and ledgered: no analyst turn
    rewrites it, and a finding about it is the architect's, filed once."""
    return (str(number) in state.get("landedTasks",{})
            or (state.get("tasks",{}).get(str(number)) or {}).get("stage") in ("complete","done"))


def withdraw(cfg,store,binding,enabled,numbers,*,out=None):
    """Take back the registration of each Task that is registered and nothing more, before its criteria are
    rewritten. Its registered criteria would no longer be the written ones, and a registered Task is never selected
    again: withdrawn, it is selected and registered as corrected, a blocker first."""
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        gone=[number for number in sorted(numbers) if untouched(state,number)]
        if not gone:
            return []
        for number in gone:
            state["tasks"].pop(str(number))
            state.get("taskRecovery",{}).pop(str(number),None)
        try:
            store.append(tip,state)
        except Conflict:
            continue
        for number in gone:
            print(f"Task #{number}: its registration is withdrawn while the business analyst corrects its written "
                  "criteria; selection registers it again as corrected",file=out or sys.stderr,flush=True)
        return gone
    return []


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
            answers.append(dict(question=route["issue"],title=question.get("title"),comment=comment["id"],text=comment["body"],
                                criteria=route.get("criteria") or []))
    seen=set()
    for gap in result.get("gaps",[]):
        how=gap.get("resolution")
        if gap.get("conflict")!="contradiction" or not how:
            continue
        reason=" ".join(str(gap.get("reason","")).split())
        if how=="task-text":
            targets=[i for i in gap.get("affected",[]) if i!=number and i in open_tasks]
            order=(f"{reason} The Requirement's written criteria win: correct this Task's criterion to match the Requirement's. "
                   "Nobody is asked.")
        elif gap.get("requirementMatches") and any(i!=number for i in gap.get("affected",[])):
            # The Requirement already carries the owner's answer: what contradicts it is the Task's text.
            targets=[i for i in gap.get("affected",[]) if i!=number and i in open_tasks]
            order=(f"{reason} The Requirement already carries the owner's answer (owner comment {gap.get('answerComment')}): correct this "
                   "Task's criterion to match it. Nobody is asked.")
        else:
            latest=dict(id=gap.get("answerComment"))
            targets=[number]
            order=(f"{reason} The later recorded owner statement wins over the older written text"
                   +f" (owner comment {latest['id']})"+": rewrite the criterion from that answer, quoting its comment id. "
                   "Nobody is asked.")
        for target in targets:
            if (target,order) not in seen:
                seen.add((target,order))
                items.append(dict(issue=target,reason=order))
    # A review that proposes Tasks found criteria nobody owns: what it says about the Requirement is then about the
    # missing Tasks, which a rewritten description cannot supply.
    proposed=bool(result.get("proposedTasks"))
    items.extend(dict(issue=gap["issue"],reason=gap["reason"]) for gap in findings
                 if ((gap["issue"]==number and not proposed) or gap["issue"] in open_tasks)
                 and not str(gap["reason"]).startswith(BUDGET_GAP))
    return items,answers


def add_budget(body):
    """The description with an explicit unmeasured budget on its Context list, or the description itself when it
    already carries a Budget line."""
    if re.search(r"^[ \t]*(?:[-*][ \t]+)?Budget:",body,re.I|re.M):
        return body
    lines=body.split("\n")
    start=next((i for i,line in enumerate(lines) if re.match(r"^###\s+Context\s*$",line.rstrip("\r"))),None)
    if start is None:
        return body.rstrip("\n")+"\n\n### Context\n\n"+BUDGET_LINE+"\n"
    end=next((i for i in range(start+1,len(lines)) if lines[i].startswith("### ")),len(lines))
    last=max((i for i in range(start+1,end) if lines[i].strip()),default=start)
    return "\n".join(lines[:last+1]+[BUDGET_LINE]+lines[last+1:])


def record_budgets(cfg,store,binding,enabled,context,*,read=query,write=None,head=None,out=None):
    """Record "Budget: unmeasured" on each open Task of the Requirement whose description holds
    no Budget line, before the Requirement is reviewed. Returns the Tasks written."""
    if write is None:
        from .scope_reconciliation import edit_body as write
    if head is None:
        from .base_merge import default_head as head
    _,state=owned_state(cfg,store,binding,enabled)
    prefix=f"repos/{binding['slug']}/issues/"
    done=[]
    # A Budget line is no criterion: a Task a team has taken up needs it as much as one no team has.
    taken=set(state.get("migrationInventory",{}))|set(state.get("landedTasks",{}))
    for number in sorted(r["number"] for r in context["tasks"] if r["state"]=="open" and str(r["number"]) not in taken):
        row=next((r for r in context["tasks"] if r["number"]==number),{})
        if (row.get("budget") or {}).get("status")!="missing":
            continue
        live=read(["api",prefix+str(number)])
        body=live.get("body") or ""
        if live.get("number")!=number or live.get("state")!="open" or "<!-- criteria-ledger" in body or add_budget(body)==body:
            continue
        def fence(number=number,before=body):
            if (read(["api",prefix+str(number)]).get("body") or "")!=before:
                raise Refused(f"#{number} changed before its budget was recorded")
        write(binding,number,add_budget(body),head(binding),fence)
        done.append(number)
        print(f"Task #{number}: the process recorded an explicitly unmeasured budget in its description; nobody is asked",
              file=out or sys.stderr,flush=True)
    return done


def clerical_pairs(result,items):
    """The review's own wording gaps (not contradictions) that this correction was asked to fix."""
    named={(row["issue"],row["reason"]) for row in items}
    incorporate={route["issue"] for route in result.get("questionRoutes",[]) if route.get("next")==INCORPORATE}
    return sorted({(gap["issue"],gap["reason"]) for gap in [*result.get("gaps",[]),*result.get("findings",[])]
                   if not gap.get("conflict") and ((gap["issue"],gap["reason"]) in named or gap["issue"] in incorporate)})


def fault_pairs(state,requirement):
    row=state.get("requirementCorrections",{}).get(str(requirement)) or {}
    seals=row.get("sealedItems",[]) if row.get("sealedReview") is not None and row.get("sealedReview")==latest_verdict(state,requirement) else []
    return {(issue,reason) for issue,reason in [*row.get("faultItems",[]),*row.get("mootItems",[]),*seals]}


def latest_verdict(state,requirement):
    """The receipt of the Requirement's latest settled and approved review: the verdict a seal belongs to."""
    for receipt in reversed(state.get("stages",{}).get(f"{requirement}/{STAGE}",[])):
        action=state.get("actions",{}).get(receipt) or {}
        if action.get("status")=="settled" and action.get("disposition")=="approved":
            return receipt
    return None


SEALS=("sealedItems","sealedTasks","unreadable")


def seal_kind(live,task):
    """How a Task read from the tracker stands: "sealed" when its body can no longer be corrected whatever the journal says (a criteria
    ledger, a closed issue, or no longer this Task: transferred), "dropped" when it was closed as not planned (nobody is told, nothing is
    filed), else None."""
    if live.get("number")!=task:
        return "sealed"
    if live.get("state")!="open":
        return "dropped" if live.get("state_reason")=="not_planned" else "sealed"
    return "sealed" if "<!-- criteria-ledger" in (live.get("body") or "") else None


def known_seals(row,receipt):
    """{Task: kind} sealed for this review's verdict. A seal belongs to one verdict: a new review reads the Tasks again."""
    return dict(row.get("sealedTasks") or {}) if row.get("sealedReview")==receipt else {}


def clear_seals(cfg,store,binding,enabled,requirement,row,receipt):
    """Forget the seals of an earlier verdict (and the read failures counted for it): a reopened Task goes back to the analyst and is
    held again like any Task with an open text gap."""
    if row.get("sealedReview")!=receipt and any(row.get(key) for key in SEALS):
        update(cfg,store,binding,enabled,requirement,lambda r:r.update(sealedItems=[],sealedTasks={},unreadable={},sealedReview=None))
        for key in SEALS:
            row.pop(key,None)
        row["sealedReview"]=None


def file_sealed(cfg,store,binding,enabled,requirement,gone,*,out=None):
    """File the items of sealed Tasks once for the architect (idempotent, no read); they hold nothing."""
    if not gone:
        return
    from .correction_release import file_texts
    try:
        file_texts(cfg,store,binding,enabled,requirement,gone)
        note_filing(cfg,store,binding,enabled,requirement,"sealed",None,out=out)
    except (Conflict,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        note_filing(cfg,store,binding,enabled,requirement,"sealed",error,out=out)


def unread_wait(n):
    """Seconds a Task that could not be read waits before it is read again: the correction's own back-off (10, 20, then 40 minutes)."""
    return backoff(ATTEMPTS+max(n,1)-1)


def sealing(cfg,store,binding,enabled,requirement,items,anchor,receipt,checked=frozenset(),*,read=query,clock=time.time,out=None):
    """Read, just before a turn is sent, the Tasks it would carry (those of the items and the anchor) and seal what a DEFINITE answer says can
    no longer be corrected: a criteria ledger, a closed issue, a deleted (410) or transferred Task, and a 404 only while the repository itself
    can be read. A Task that cannot be read (timeout, 5xx, rate limit, no proof the repository is readable) is never sealed and never unheld:
    its items stay held, it is left out of the turns until its back-off is over, and the fault line names it once per streak. A Task already
    checked in this pass (`checked`) or sealed for this verdict is not read. Returns (changed, unread, checked)."""
    out=out or sys.stderr
    prefix=f"repos/{binding['slug']}/issues/"
    _,state=owned_state(cfg,store,binding,enabled)
    row=state.get("requirementCorrections",{}).get(str(requirement)) or {}
    bad={k:dict(v) for k,v in (row.get("unreadable") or {}).items()} if row.get("sealedReview")==receipt else {}
    before=dict(bad)
    found,failed,absent,ok={},{},[],set()
    for task in sorted(({row_["issue"] for row_ in items}|{anchor})-{requirement}-set(checked)):
        try:
            kind=seal_kind(read(["api",prefix+str(task)]),task)
        except Deleted:
            kind="sealed"
        except Gone:
            absent.append(task)
            continue
        except FAILURES as error:
            failed[task]=error
            continue
        ok.add(task)
        if kind:
            found[task]=kind
    if absent:
        proof=bool(ok)
        if not proof:
            try:
                read(["api",f"repos/{binding['slug']}"])
                proof=True
            except FAILURES as error:
                failed.update({task:error for task in absent})
        if proof:
            found.update({task:"sealed" for task in absent})
    now=int(clock())
    for task,error in failed.items():
        old=bad.get(str(task)) or {}
        n=min(old.get("n",0)+1,ATTEMPTS+2)
        announce=n>=ATTEMPTS and not old.get("said")
        bad[str(task)]=dict(n=n,at=now,said=bool(old.get("said")) or announce)
        if announce:
            print(f"Requirement correction fault: Requirement #{requirement} cannot read Task #{task} ({' '.join(str(error).split())[:120]}): its items "
                  "stay held, are left out of the business analyst's turns, and are read again after a wait; it clears when the read succeeds. "
                  "Nobody is asked",file=out,flush=True)
    for task in ok|set(found):
        bad.pop(str(task),None)
    def record(r):
        old=known_seals(r,receipt)
        r.update(sealedReview=receipt,unreadable=bad,sealedTasks={**old,**{str(t):k for t,k in found.items()}},
                 sealedItems=[*([] if r.get("sealedReview")!=receipt else r.get("sealedItems") or []),
                              *([x["issue"],x["reason"]] for x in items if x["issue"] in found)])
    if found or bad!=before:
        update(cfg,store,binding,enabled,requirement,record)
    return bool(found),bool(failed),frozenset(checked)|ok


def note_filing(cfg,store,binding,enabled,requirement,filer,error,*,out=None):
    """Count consecutive failures of one filer for the architect. After ATTEMPTS in a row the Requirement correction fault line names the
    failure, once for the streak; a success of that filer ends its streak. The journal is written only when the count or the announced
    state changes. Nothing is asked of anyone: the filing is tried again on every pass."""
    out=out or sys.stderr
    _,state=owned_state(cfg,store,binding,enabled)
    row=state.get("requirementCorrections",{}).get(str(requirement)) or {}
    fails=row.get("filingStreaks") if isinstance(row.get("filingStreaks"),dict) else {}
    said=row.get("filingFaulted") if isinstance(row.get("filingFaulted"),dict) else {}
    if error is None:
        if fails.get(filer) or said.get(filer):
            streaks={**fails,filer:0}
            update(cfg,store,binding,enabled,requirement,lambda r:r.update(filingStreaks=streaks,filingFailures=sum(streaks.values()),
                                                                         filingFaulted={**said,filer:False}))
        return
    count=min(fails.get(filer,0)+1,ATTEMPTS)
    announce=count>=ATTEMPTS and not said.get(filer)
    if count!=fails.get(filer,0) or announce:
        streaks={**fails,filer:count}
        update(cfg,store,binding,enabled,requirement,lambda r:r.update(filingStreaks=streaks,filingFailures=sum(streaks.values()),
                                                                     filingFaulted={**said,filer:said.get(filer) or announce}))
    if announce:
        print(f"Requirement correction fault: Requirement #{requirement} could not file a gap for the architect ({filer}) {count} passes in a row: "
              f"{' '.join(str(error).split())[:200]}. Nobody is asked: the filing is tried again on every pass and the gap holds no Task",
              file=out,flush=True)


def stale(state,rec,details):
    """An Alert of the Requirement correction or review is never asked of the owner any more: one left from an earlier
    release is withdrawn by the process."""
    return details["action"].startswith((ALERT,SPENT_REVIEW))


def observe(binding,anchor,context,items,answers,receipt,state=None,*,read=query,head=None,answer=None,rulings=(),refused=()):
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
    if rulings:
        known={row["number"] for row in questions}
        packet.update(rulings=rulings_public(rulings),questions=[*questions,*(q for q in rulings_as(rulings,number)
                                                                             if q["number"] not in known)])
    if refused:
        packet["refused"]=list(refused)
    return dict(packet,digest=hashlib.sha256(canonical(packet)).hexdigest(),revision=head(binding))


def criteria_texts(body):
    """The written criteria in order, as their text."""
    lines=[line.rstrip("\r") for line in body.split("\n")]
    start=next((i for i,line in enumerate(lines) if re.match(r"^###\s+Acceptance criteria\s*$",line)),None)
    found=[]
    for line in lines[start+1:] if start is not None else []:
        if line.startswith("### "):
            break
        if CRITERION.match(line):
            found.append(line.split(". ",1)[1].strip())
    return found


def criteria_count(body):
    return len(criteria_texts(body))


def added_criteria(before,after):
    """The numbers of the criteria a corrected description has beyond the ones it had."""
    return list(range(criteria_count(before)+1,criteria_count(after)+1))


def sourced(packet,report):
    """Each added criterion with the source the analyst named for it, checked: an answered Question of the packet, or
    text that the Requirement, its Feature, a Task of the packet or a recorded answer already holds word for word."""
    answered=({row["question"] for row in packet.get("answers",[])}|
              {row["number"] for row in packet.get("questions",[]) if row.get("answer")})
    texts=[packet["requirement"]["body"],(packet.get("feature") or {}).get("body") or "",*(row["body"] for row in packet["tasks"]),
           *(row["text"] for row in packet.get("answers",[])),
           *((row.get("answer") or {}).get("text") or "" for row in packet.get("questions",[]))]
    found=set()
    rows=report.get("added",[])
    if not isinstance(rows,list):
        raise Refused("added names each added criterion and its source")
    for row in rows:
        if (not isinstance(row,dict) or type(row.get("issue"))!=int or type(row.get("criterion"))!=int
                or set(row)-{"issue","criterion"} not in ({"question"},{"quote"}) or (row["issue"],row["criterion"]) in found):
            raise Refused("each added criterion names once its answered Question or the existing text that states it")
        if "question" in row and row["question"] not in answered:
            raise Refused(f"criterion {row['criterion']} of #{row['issue']} names a Question with no recorded answer")
        if "quote" in row and (not isinstance(row["quote"],str) or len(row["quote"].strip())<12
                                or not any(row["quote"].strip() in text for text in texts)):
            raise Refused(f"criterion {row['criterion']} of #{row['issue']} quotes text that the existing descriptions do not hold")
        found.add((row["issue"],row["criterion"]))
    return found


def headings(body):
    return {line.strip() for line in body.replace("\r","").split("\n") if line.startswith("### ")}


def verify_correction(packet,assigned,report,disposition):
    """Validate the analyst's signed report against the descriptions it was given. A corrected description keeps
    every section and at least as many criteria as it had: an existing issue is never emptied into another."""
    if (disposition!="approved" or assigned["issue"]!=packet["correction"] or assigned["contextDigest"]!=packet["digest"]
            or assigned["inputHead"]!=packet["revision"]):
        raise Refused("criteria correction differs from its measured Requirement or assignment")
    if (not isinstance(report,dict) or report.get("requirement")!=packet["requirement"]["number"]
            or not {"requirement"}<set(report)<={"requirement","bodies","question","added"}
            or not {"bodies","question"}&set(report)):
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
        # A criterion is added only from a recorded owner answer or from text that was already there: a review
        # finding alone invents scope, and such a report is refused.
        named=sourced(packet,report)
        new={(row["issue"],number) for row in bodies for number in added_criteria(originals[row["issue"]],row["body"])}
        if named!=new:
            unsourced=sorted(new-named)
            raise Refused("an added criterion needs the owner answer or the existing text that states it"+
                          (": "+", ".join(f"#{issue} criterion {number}" for issue,number in unsourced) if unsourced
                           else ": added names a criterion that was not added"))
    elif "added" in report:
        raise Refused("added belongs to corrected descriptions")
    if "question" in report:
        question=report["question"]
        if (not isinstance(question,dict) or set(question)!={"title","body"}
                or not all(isinstance(question[k],str) and question[k].strip() for k in question)):
            raise Refused("a product Question needs its title and body")


def about(row):
    """What one item is about, not how it is worded: its issue, its kind and the Questions, issues and criteria it names."""
    reason=" ".join(str(row["reason"]).split())
    if reason==UNWRITTEN:
        return [row["issue"],"unwritten"]
    ruling=re.match(r"the owner's answer to Question #(\d+) is in no written criterion",reason)
    if ruling:
        return [row["issue"],"ruling",int(ruling[1])]
    names=sorted({int(n) for n in re.findall(r"#(\d+)",reason)}|{-int(n) for n in re.findall(r"(?i)criteri(?:on|a)s? (\d+)",reason)})
    kind="dependency" if re.search(r"(?i)blocked by|native dependenc",reason) else "finding"
    return [row["issue"],kind,*names]


def items_key(items):
    """The identity of a set of items: rewording the same findings is the same set."""
    return hashlib.sha256(canonical(sorted(about(row) for row in items))).hexdigest()


TYPED=re.compile(r"unsupported dependency #(\d+) -> #(\d+): ")


def typed_edge(row):
    """(Task, blocker) when the item is structurally a dependency item: the kit's own finding of an unsupported native edge
    (requirement_review.unsupported_edge) about the item's own Task, saying nothing else (no other issue, no criterion). A text
    that merely says "blocked by", or mixes anything with an edge, is no dependency item and is the analyst's."""
    reason=" ".join(str(row["reason"]).split())
    found=TYPED.match(reason)
    if not found or int(found[1])!=row["issue"]:
        return None
    rest=reason[found.end():]
    if re.search(r"(?i)criteri(?:on|a)s? \d",rest) or {int(n) for n in re.findall(r"#(\d+)",rest)}-{int(found[1]),int(found[2])}:
        return None
    return int(found[1]),int(found[2])


def dependency_split(items,recorded):
    """(items the analyst can write, moot items, routed items). An item that is structurally about one dependency edge is moot when that edge is
    no longer recorded: the project manager already ended it, and no description would change that. The tracker is read once for
    each Task. An edge that is still recorded (or cannot be read) is routed: it is the architect's to end (architect_gaps), never the
    analyst's, and it counts against no turn. Every other item is the analyst's as it was."""
    moot,read=[],{}
    kept,routed=[],[]
    for row in items:
        edge=typed_edge(row)
        if edge is None:
            kept.append(row)
            continue
        try:
            if edge[0] not in read:
                read[edge[0]]=recorded(edge[0])
        except FAILURES:
            routed.append(row)  # an unreadable tracker decides nothing: the edge is the architect's, never the analyst's
            continue
        (routed if edge[1] in read[edge[0]] else moot).append(row)
    return kept,moot,routed


def next_steps(verdict,state=None):
    """Who holds the next step for each open gap of the verdict, in words: the business analyst (a description it writes, in a turn),
    the architect (a dependency edge it ends, filed once) and the reviewer (a missing Task it must supply as newTasks, which the
    process then files). Empty when no gap is open."""
    analyst,architect,reviewer=[],[],[]
    for gap in verdict.get("gaps",[]):
        edge=typed_edge(gap)
        if edge is not None:
            architect.append(f"#{edge[0]} -> #{edge[1]}")
        elif state is not None and complete_text(state,gap,verdict.get("requirement")):
            architect.append(f"the text of complete Task #{gap['issue']}")
        elif gap.get("kind")=="missing-task" and not verdict.get("proposedTasks"):
            reviewer.append(f"#{gap.get('issue')}")
        elif not gap.get("conflict"):
            analyst.append(f"#{gap.get('issue')}")
    parts=[]
    if analyst:
        parts.append("the business analyst rewrites the criteria of "+", ".join(sorted(set(analyst))))
    if architect:
        parts.append("the architect (filed once) takes "+", ".join(sorted(set(architect))))
    if reviewer:
        parts.append("the reviewer must supply newTasks for the missing Task(s) of "+", ".join(sorted(set(reviewer)))
                     +" so the process can file them")
    return "; ".join(parts)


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


def unsourced_origins(cfg,state,requirement):
    """Criteria that an earlier correction added to the Requirement without naming a source, by correction."""
    row=state.get("requirementCorrections",{}).get(str(requirement)) or {}
    archive=Path(cfg["witness"]).with_suffix("."+ARCHIVE)
    found={}
    answered=set()
    reviews=[state["actions"][key] for key in state.get("stages",{}).get(f"{requirement}/{STAGE}",[])]
    last=next((action for action in reversed(reviews) if action.get("assessment") and not action.get("planningSubject")),None)
    if last:
        # What the latest review cites as carrying an owner's answer has its source.
        for question in json.loads(read_plan(archive,last["assessment"])).get("questions",[]):
            answered|={cite["criterion"] for cite in ((question.get("answer") or {}).get("incorporated") or [])}
    for key in state.get("stages",{}).get(f"{row.get('anchor')}/{STAGE}",[]):
        action=state["actions"][key]
        if (action.get("planningSubject")!=SUBJECT or action.get("status")!="settled" or action.get("disposition")!="approved"
                or not action.get("assessment") or key in row.get("originNoted",[]) or key==row.get("action") and row.get("status")=="dispatched"):
            continue
        packet=json.loads(read_plan(archive,action["evidence"]))
        report=json.loads(read_plan(archive,action["assessment"]))
        if packet["requirement"]["number"]!=requirement:
            continue
        named={entry["criterion"] for entry in report.get("added",[]) if entry.get("issue")==requirement}
        body=next((entry["body"] for entry in report.get("bodies",[]) if entry["issue"]==requirement),None)
        texts=criteria_texts(body) if body else []
        found[key]=[(n,texts[n-1]) for n in (added_criteria(packet["requirement"]["body"],body) if body else [])
                    if n not in named and n not in answered]
    return found


def note_origins(cfg,store,binding,requirement,enabled,*,comment=None,out=None):
    """Tell the program manager once, on the Requirement, which criteria a correction added without a source. The
    criteria stay as written: removing one is the program manager's decision, never the process's."""
    _,state=owned_state(cfg,store,binding,enabled)
    row=state.get("requirementCorrections",{}).get(str(requirement)) or {}
    if not row.get("anchor"):
        return
    found=unsourced_origins(cfg,state,requirement)
    for key,criteria in sorted(found.items()):
        if criteria:
            text=("Program manager: "+"; ".join(f'criterion {n} ("{words}")' for n,words in criteria)+
                  f" of this Requirement was added by the business analyst's criteria correction {key[:12]} from a review "
                  "finding, not from an owner answer or from the text the Requirement already had. The process leaves it as "
                  "written and files the Task proposed for it. Confirm it or remove it.\n\n"
                  f"<!-- process-criterion-origin:{key} -->")
            if comment is None:
                from .planning_filing import edit_issue
                from .pull_review import review_checkout
                with review_checkout(binding) as source:
                    edit_issue(source,"comment",requirement,text=text)
            else:
                comment(requirement,text)
            print(f"Requirement #{requirement}: "+"; ".join(f"criterion {n}" for n,_ in criteria)+
                  " came from a review finding, not an owner answer; noted for the program manager",file=out or sys.stderr,flush=True)
        update(cfg,store,binding,enabled,requirement,lambda r,key=key:r.update(originNoted=sorted({*r.get("originNoted",[]),key})))


def refusal(state,requirement):
    """What the broker last refused of this Requirement's correction, worded for the next turn's brief."""
    row=state.get("requirementCorrections",{}).get(str(requirement)) or {}
    reason=(state.get("actions",{}).get(row.get("action")) or {}).get("lastRefusal")
    return RETRY%reason if reason else ""


SAID={}


def idle(requirement,why,receipt,out):
    """Say once for each reason and review why a correction step ended with nothing to do, so that no step is silent."""
    key=(requirement,why,receipt)
    if SAID.get(requirement)!=key:
        SAID[requirement]=key
        print(f"Requirement #{requirement} correction: nothing sent to the business analyst: {why}",file=out or sys.stderr,flush=True)
    return None


def advance(cfg,store,binding,requirement,enabled,result=None,*,read=query,review=None,write=None,number=None,
            waits=None,head=None,answer=None,raise_question=None,out=None,clock=time.time,comment=None,recorded=None,_sealed=frozenset()):
    """Move the Requirement's correction one step. Without a verdict it only carries a correction already under way.
    Returns what its Tasks wait for, or None when there is nothing the analyst can correct."""
    out=out or sys.stderr
    archive=Path(cfg["witness"]).with_suffix("."+ARCHIVE)
    if review is None:
        from .prior_work import planning_review
        # The analyst works beside the issue teams: no team slot is asked for.
        review=lambda packet:planning_review(cfg,store,binding,packet,enabled,None,subject=SUBJECT,stage=STAGE,
                                             archive_name=ARCHIVE,brief=BRIEF+refusal(state_of(),requirement),
                                             report_fields=("bodies","question"))
    if write is None:
        from .scope_reconciliation import edit_body as write
    if head is None:
        from .base_merge import default_head as head
    state_of=lambda:owned_state(cfg,store,binding,enabled)[1]
    note_origins(cfg,store,binding,requirement,enabled,comment=comment,out=out)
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
        source=state["actions"].get(packet.get("review")) or {}
        proposed=bool(source.get("assessment") and json.loads(read_plan(archive,source["assessment"])).get("newTasks"))
        if "question" in report and proposed:
            # Its review proposed the missing Tasks: the process files them and the program manager schedules them.
            # A Question about that is no product decision, so the turn ends here and nobody is asked.
            title=report["question"]["title"].strip()
            report={key:value for key,value in report.items() if key!="question"}
            print(f"Requirement #{requirement} correction ended: its question (\"{title}\") is about the Tasks its review "
                  "proposed, which the process files and the program manager schedules; nobody is asked",file=out,flush=True)
        if "question" in report:
            if raise_question is None:
                from .description_rewrite import raise_question as file
            else:
                file=raise_question
            try:
                file(cfg,store,binding,enabled,packet["correction"],receipt,packet,report["question"])
            except RulingCovers as covered:
                # The owner already ruled on it: the question is dropped, what the analyst corrected stands, and the
                # next turn is given the ruling again, marked as one it had to apply.
                note_refusal(cfg,store,binding,enabled,packet["correction"],covered.ruling["number"])
                report={key:value for key,value in report.items() if key!="question"}
                print(f"Requirement #{requirement} correction's question was refused: {covered}",file=out,flush=True)
                if not written:
                    update(cfg,store,binding,enabled,requirement,lambda r:r.update(status="closed",written=[]))
                    return CORRECTING
        withdraw(cfg,store,binding,enabled,set(written)-{requirement},out=out)
        update(cfg,store,binding,enabled,requirement,lambda r:r.update(
            status="written" if written else "question" if "question" in report else "closed",written=written,undelivered=0))
        if written:
            print(f"Requirement #{requirement} corrected: "+", ".join(f"#{n}" for n in written)+
                  " rewritten by the business analyst; the Requirement is reviewed again",file=out,flush=True)
        if "question" in report:
            print(f"Requirement #{requirement} correction raised a product Question: {report['question']['title'].strip()}",
                  file=out,flush=True)
        return REVIEWING if written else QUESTION if "question" in report else None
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
        from .undelivered import lost,run
        count=len(run(state,state["stages"].get(f"{action['issue']}/{STAGE}",[])))
        def failed(r):
            r.update(status="failed")
            if lost(action) and r.get("action")==action["id"]:
                # A turn no worker delivered is no try at the items and no answer given to the analyst: the try count, the
                # hourly and daily bounds and the tries at an owner's answer do not count it. Its dispatch stays recorded (the
                # stall reader measures from the first of the standing review) and is marked, so the bounds can leave it out.
                tries=dict(r.get("rulingTries") or {})
                for question in r.get("rulingTried",[]):
                    tries[question]=max(tries.get(question,0)-1,0)
                from .undelivered import kept
                delivered_at=[at for at,_ in kept(r)[:-1]]
                r.update(turns=max(r.get("turns",0)-1,0),undelivered=count,rulingTries=tries,rulingTried=[],
                         lostActions=[*r.get("lostActions",[]),action["id"]],at=max(delivered_at,default=0))
            else:
                r.update(undelivered=0)
        update(cfg,store,binding,enabled,requirement,failed)
        return CORRECTING
    if not result or result.get("next")!="correct-requirement" or not result.get("receipt"):
        return idle(requirement,"no review verdict asks for a correction" if result else "no verdict was given to it",
                    (result or {}).get("receipt"),out) if result else None
    if row.get("status")=="written" and row.get("review")==result["receipt"]:
        return REVIEWING  # the corrected text has not been reviewed yet
    source=state["actions"].get(result["receipt"]) or {}
    if source.get("stage")!=STAGE or source.get("issue")!=requirement or not source.get("evidence"):
        return idle(requirement,"the review the verdict names is not a review of this Requirement",result["receipt"],out)
    context=json.loads(read_plan(archive,source["evidence"]))["context"]
    items,answers=correction_items(state,context,result)
    if not items:
        return idle(requirement,"the review's gaps are none the analyst can write (conflicts, other Tasks' or started Tasks' criteria)",
                    result["receipt"],out)
    clear_seals(cfg,store,binding,enabled,requirement,row,result["receipt"])
    held=known_seals(row,result["receipt"])
    bad=row.get("unreadable") if row.get("sealedReview")==result["receipt"] else {}
    waiting={int(t) for t,v in (bad or {}).items() if clock()-v.get("at",0)<unread_wait(v.get("n",1))}
    # A Task sealed for this verdict (a criteria ledger, a closed issue, transferred) is no candidate and no item of the analyst: its items
    # are filed once for the architect and hold nothing; one closed as not planned is dropped without a filing.
    gone=[item for item in items if held.get(str(item["issue"]))=="sealed"]
    blocked=[item for item in items if item["issue"] in waiting and str(item["issue"]) not in held]
    items=[item for item in items if str(item["issue"]) not in held and item["issue"] not in waiting]
    file_sealed(cfg,store,binding,enabled,requirement,gone,out=out)
    candidates=[n for n in unstarted_tasks(state,context) if str(n) not in held and n not in waiting]
    if blocked and not gone and (not items or not candidates):
        return idle(requirement,"Task(s) "+", ".join(f"#{n}" for n in sorted(waiting))+" cannot be read now: their items stay held and are read "
                    "again after a wait",result["receipt"],out) or CORRECTING
    if not candidates or (not items and not gone):
        return idle(requirement,"no open Task of it is left whose criteria may still be corrected" if not candidates else
                    "its only gaps are the text of Tasks whose body is sealed (a criteria ledger, a closed issue), which are filed once for the architect "
                    "(they hold no Task and are no turn of the business analyst)",result["receipt"],out)
    # The turn is recorded on a Task nobody registered when there is one, else on a registered Task the review
    # names: a registered Task that only waits for its seat is not withdrawn to carry somebody else's correction.
    unregistered=[number for number in candidates if str(number) not in state.get("tasks",{})]
    named=[item["issue"] for item in items if item["issue"] in candidates]
    anchor=row.get("anchor") if row.get("anchor") in candidates else (unregistered or named or candidates)[0]
    if waits is None:
        from .description_rewrite import waits_on_question as waits
    if waits(store,binding,enabled,state,anchor):
        return QUESTION
    if recorded is None:
        from .blockers import blocker_report
        recorded=lambda issue:{r["number"] for r in blocker_report(binding,issue,read=read)["relationships"] if r["state"]=="open"}
    items,moot,routed=dependency_split(items,recorded)
    if routed and not items and not moot:
        return idle(requirement,"its only gap is an unsupported dependency edge, which is filed once for the architect (it holds no Task and "
                    "is no turn of the business analyst)",result["receipt"],out)
    if moot:
        lines=[[row["issue"],row["reason"]] for row in moot]
        said="; ".join(f"#{i} {' '.join(str(t).split())[:110]}" for i,t in lines)
        if row.get("mootItems",[])!=lines:
            def noted(r):
                r.update(mootItems=lines)
                if not items:
                    r.update(status="written",review=result["receipt"],anchor=anchor,written=[],reviewAfresh=result["receipt"])
            update(cfg,store,binding,enabled,requirement,noted)
            print(f"Requirement #{requirement} correction: {said} is about a dependency edge that is no longer recorded: dropped, "
                  "nothing is sent to the business analyst, and a fresh review is due",file=out,flush=True)
        elif not items and row.get("review")!=result["receipt"]:
            # The fresh review found the same thing again: the finding cannot be cleared by a description or a review, so its gaps are
            # released and filed once, as at the bound, and the Task it named no longer holds.
            problem=brief(moot)
            if row.get("faulted")!=hashlib.sha256(problem.encode()).hexdigest():
                print(f"Requirement correction fault: Requirement #{requirement} is reviewed afresh and the review repeats a finding about "
                      f"a dependency edge that is no longer recorded: {problem}. Nobody is asked: its clerical gaps no longer hold its "
                      "Tasks, and no further turn is sent for these items",file=out,flush=True)
                update(cfg,store,binding,enabled,requirement,lambda r:r.update(faulted=hashlib.sha256(problem.encode()).hexdigest()))
                from .correction_release import release
                release(cfg,store,binding,enabled,requirement,anchor,moot,[g for g in result.get("gaps",[]) if not g.get("conflict") and not own_route(state,g,requirement)],problem)
            return OWNER
    if not items:
        return REVIEWING if moot else None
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
    holders=next_steps(result,state)
    def fault(why,tail="the correction is tried again when its items change"):
        """Log the fault once for these items and remember which gaps are clerical: nobody is asked."""
        key=hashlib.sha256(problem.encode()).hexdigest()
        if row.get("faulted")!=key:
            print(f"Requirement correction fault: Requirement #{requirement} {why}: {problem}. Nobody is asked: its "
                  f"clerical gaps no longer hold its Tasks, a product decision is asked as a Question, and {tail}"
                  +(f". Next step: {holders}" if holders else ""),file=out,flush=True)
            update(cfg,store,binding,enabled,requirement,lambda r:r.update(
                faulted=key,faultItems=[[i,reason] for i,reason in clerical_pairs(result,items)]))
            from .correction_release import release
            release(cfg,store,binding,enabled,requirement,anchor,items,[g for g in result.get("gaps",[]) if not g.get("conflict") and not own_route(state,g,requirement)],problem)
    # The try count belongs to one set of items: a different set starts at zero and is sent to the analyst at once.
    key=items_key(items)
    fresh=row.get("turnsFor")!=key
    spent=0 if fresh else row.get("turns",0)
    # An owner's recorded answer that is in no criterion is its own obligation, never refused for the tries spent on other
    # findings: it has its own turns, bounded apart.
    owed=[a["question"] for a in answers if (row.get("rulingTries") or {}).get(str(a["question"]),0)<RULING_TRIES]
    if answers and not owed:
        said=sorted(a["question"] for a in answers)
        if row.get("rulingDefect")!=said:
            print("Process defect: Requirement #%d: the owner's answer to Question%s %s is in no written criterion after %d "
                  "correction turns each: the reviewer's finding and the business analyst's rewrite disagree. Nobody is asked: the "
                  "owner already answered" % (requirement,"s" if len(said)>1 else "",", ".join(f"#{n}" for n in said),RULING_TRIES),
                  file=out,flush=True)
            update(cfg,store,binding,enabled,requirement,lambda r:r.update(rulingDefect=said))
    if row.get("turnsFor")==key and not owed and refused_twice(state,row):
        # Two turns in a row were refused for the identical words: the analyst was told the same thing twice and cannot clear it,
        # so a third would be refused again. The gaps are released and filed once, as at the bound, and a fresh review is due.
        new=row.get("faulted")!=hashlib.sha256(problem.encode()).hexdigest()
        fault("had two correction turns in a row refused with the identical refusal","no further turn is sent for these items")
        if new:
            update(cfg,store,binding,enabled,requirement,lambda r:r.update(reviewAfresh=result["receipt"]))
        return OWNER
    from .undelivered import counted,kept
    daily=counted(row,clock(),DAY)
    # The bound counts one set of items at a time: turns spent on another set never starve this one. The ceiling below bounds all sets.
    sets=row.get("turnKeys") or {}
    # A turn recorded before sets were named belongs to the set the row was last sent for (pinned once, as "legacySet").
    of=lambda turn:sets[turn] if turn in sets else row.get("legacySet") or row.get("turnsFor")
    per={}
    for at,turn in kept(row):
        if clock()-at<DAY:
            per[of(turn)]=per.get(of(turn),0)+1
    daily=[None]*per.get(key,0)
    ceiling=sum(1 for at,_ in kept(row) if clock()-at<DAY)
    if ceiling>=CEILING*ROUNDS and not owed:
        # Whatever the sets, a Requirement never has more than CEILING times the bound in analyst turns in a day.
        fault(f"had {ceiling} correction turns in the last day over several sets of gaps (the daily ceiling of {CEILING*ROUNDS})",
              "no further turn is sent for a day")
        return OWNER
    if len(daily)>=ROUNDS and not owed:
        # Turns of one Requirement are bounded whatever the reviewer words next: the items of a reviewer that finds something
        # new each time are a new set each time, and no set would ever be spent. The gaps are released and filed once.
        fault(f"had {len(daily)} correction turns in the last day and its review still finds it wrong",
              "no further turn is sent for a day")
        return OWNER
    recent=counted(row,clock(),HOUR)
    if len(recent)>=HOURLY and not owed:
        # A reviewer whose findings keep changing never spins the analyst: the next try waits for the hour.
        if row.get("churn")!=recent[0]:
            print(f"Process defect: Requirement #{requirement} had {len(recent)} correction dispatches in the last hour and its items "
                  f"keep changing: {problem}. Nobody is asked: the next try waits for the hour",file=out,flush=True)
            update(cfg,store,binding,enabled,requirement,lambda r:r.update(churn=recent[0]))
        return OWNER
    if spent>=ATTEMPTS and not owed:
        wait=backoff(spent)
        if clock()-row.get("at",0)<wait:
            fault(f"was tried {spent} times and its review still finds it wrong",f"the next turn is sent in {int(wait-(clock()-row.get('at',0)))//60+1} min, "
                  "or when its items change")
            return OWNER
    if answer is None:
        from .question_hold import recorded_answer
        answer=lambda question:recorded_answer(cfg,state,question)
    changed,unread,seen=sealing(cfg,store,binding,enabled,requirement,items,anchor,result["receipt"],_sealed,read=read,clock=clock,out=out)
    if changed or unread:
        # What was found is recorded: the step is taken again without those Tasks (a newly chosen anchor is checked in its turn).
        return advance(cfg,store,binding,requirement,enabled,result,read=read,review=review,write=write,number=number,waits=waits,head=head,
                       answer=answer,raise_question=raise_question,out=out,clock=clock,comment=comment,recorded=recorded,_sealed=seen)
    packet=observe(binding,anchor,context,items,answers,result["receipt"],state,read=read,head=head,answer=answer,
                   rulings=ruling_rows(cfg,state,requirement),refused=refused_by(state,anchor))
    # A Task that is registered and nothing more is corrected like one never registered: its turn is the analyst's.
    withdraw(cfg,store,binding,enabled,{anchor,*(task["number"] for task in packet["tasks"])},out=out)
    reviewed=review(packet)
    receipt=reviewed.get("receipt")
    if reviewed["next"]=="reviewed":
        return apply(packet,{k:reviewed[k] for k in ("bodies","question") if k in reviewed},receipt)
    if reviewed.get("undelivered") and receipt:
        # No worker delivered a correction in the turns sent: nothing was said, so no gap is released. The Tasks stay held
        # and the next turn goes to a fresh worker when its wait is up; the fault is raised from the third turn in a row.
        return idle(requirement,"no worker delivered a correction in the last %d turns in a row (their sessions stopped or their "
                    "receipts never came); its gaps stay held, nobody is asked, and the next turn is sent at %s UTC"%(
                        reviewed["undelivered"],time.strftime("%H:%M:%S",time.gmtime(reviewed["next_at"]))),receipt,out) or CORRECTING
    if not reviewed["next"].startswith("await-") or not receipt:
        fault("could not be sent to the business analyst")
        return OWNER
    if row.get("action")!=receipt:
        def dispatched(r):
            tries=dict(r.get("rulingTries") or {})
            for a in answers:
                tries[str(a["question"])]=tries.get(str(a["question"]),0)+1
            from .undelivered import paired
            recent=[(at,turn) for at,turn in paired(r) if clock()-at<DAY]
            r.update(status="dispatched",action=receipt,review=result["receipt"],anchor=anchor,items=problem,
                     turns=(0 if r.get("turnsFor")!=key else r.get("turns",0))+1,turnsFor=key,at=int(clock()),rulingTries=tries,
                     dispatches=[*(at for at,_ in recent),int(clock())],dispatchActions=[*(turn for _,turn in recent),receipt],
                     lost=[at for at in r.get("lost",[]) if clock()-at<DAY],
                     lostActions=[turn for turn in r.get("lostActions",[]) if turn in {t for _,t in recent}],
                     rulingTried=[str(a["question"]) for a in answers],
                     legacySet=r.get("legacySet") or r.get("turnsFor") if not r.get("turnKeys") else r.get("legacySet"),
                     turnKeys={**{t:k for t,k in (r.get("turnKeys") or {}).items() if t in {t for _,t in recent}},receipt:key})
        update(cfg,store,binding,enabled,requirement,dispatched)
        print(f"Requirement #{requirement} correction dispatched: {problem}",file=out,flush=True)
    return CORRECTING


def standing(cfg,state,requirement):
    """The context and the verdict of the last settled review of the Requirement, read again from what it signed: what the
    review says about each Task while a newer review of the corrected text is out. None when it has no such review."""
    from .requirement_review import evaluate
    archive=Path(cfg["witness"]).with_suffix("."+ARCHIVE)
    for key in reversed(state.get("stages",{}).get(f"{requirement}/{STAGE}",[])):
        row=state.get("actions",{}).get(key) or {}
        if row.get("status")=="settled" and row.get("disposition")=="approved" and row.get("assessment") and row.get("evidence"):
            packet=json.loads(read_plan(archive,row["evidence"]))
            return packet["context"],evaluate(packet["context"],json.loads(read_plan(archive,row["assessment"])),lambda ref:None,
                                              split_sources=packet.get("splitSources",[]))
    return None


def unheld(cfg,state,requirement,issue,digest):
    """Whether the last settled verdict leaves this Task unheld, while a newer review of its Requirement is out: its own
    written criteria are the ones that review read (their digest), no correction under way may rewrite it, and no open gap
    names it, a criterion it delivers or a Question that governs one. The newer review answers for the rest."""
    from .correction_release import holds_nothing
    try:
        found=standing(cfg,state,requirement)
        if not found:
            return False
        context,result=found
        row=next((r for r in context["tasks"] if r["number"]==issue),None)
        if (row is None or hashlib.sha256(canonical(row["criteria"])).hexdigest()!=digest
                or issue in rewriting(cfg,state,requirement)):
            return False
        verdict=blocking(result,issue,{str(r["number"]):1 for r in context["tasks"]},
                         fault_pairs(state,requirement)|holds_nothing(state,requirement,result))
        return bool(verdict["ready"])
    except (Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        return False


PLACEMENT=("Iteration has ","Recorded sequential work on ","Requirement sizing failed (")


# A contradiction the review found between written sources (criteria, or a criterion and the product's own content) is a
# product decision only the owner can make: it is asked of him as a Question, never guessed by the analyst.
def conflicts(result):
    """The contradictions the review cites against the Requirement or its Tasks, one entry for each distinct reason."""
    routed={route["issue"] for route in result.get("questionRoutes",[])}
    found={}
    for gap in result.get("gaps",[]):
        # A contradiction the written record decides (gap["resolution"]) is the analyst's to write, never a Question.
        if gap.get("conflict")=="contradiction" and gap.get("issue") not in routed and not gap.get("resolution"):
            reason=" ".join(str(gap.get("reason","")).split())
            # One Question for the contradiction, naming the criterion no recorded answer decides.
            if reason not in found or (gap.get("undecided") and not found[reason].get("undecided")):
                found[reason]=gap
    return list(found.values())


def refused_twice(state,row):
    """Whether the Requirement's last two correction turns were both delivered and refused, with the identical refusal."""
    from .repeated_refusal import told,twice
    actions=state.get("actions",{})
    turns=[actions[key] for key in row.get("dispatchActions",[]) if key in actions][-2:]
    return len(turns)==2 and all(t.get("status")=="settled" and t.get("disposition")!="approved" and told(t) for t in turns) and twice(turns)


def backoff(spent):
    """Seconds the same unmet items wait after ATTEMPTS turns: 10, 20, then 40 minutes at most, never longer."""
    return BACKOFF*2**min(max(spent-ATTEMPTS,0),2)


def started(state,number):
    """Whether a team has taken this Task up: its description is registered and approved, so no analyst turn may rewrite it."""
    taken=set(state.get("migrationInventory",{}))|set(state.get("landedTasks",{}))
    return str(number) in taken or (str(number) in state.get("tasks",{}) and not untouched(state,number))


def complete_text(state,gap,requirement):
    """Whether the gap is about the text of a complete Task (never the Requirement's own criteria): its text is registered and
    ledgered, so it is not rewritten; the gap is the architect's, filed once, and it holds no Task."""
    return (not gap.get("conflict") and type(gap.get("issue"))==int and gap["issue"]!=requirement
            and finished(state,gap["issue"]))


def own_route(state,gap,requirement):
    """Whether a gap has its own once-filed route to the architect (an unsupported edge, or the text of a complete Task) and so
    belongs to no bulk finding."""
    return typed_edge(gap) is not None or complete_text(state,gap,requirement)


def text_gaps(state,verdict):
    """The review's gaps about the text of complete Tasks, each worded by what it is about (issue and the criteria and issues it names),
    never by how the reviewer worded it."""
    requirement=verdict.get("requirement")
    return [dict(gap,origin=gap["reason"]) for gap in verdict.get("gaps",[]) if complete_text(state,gap,requirement)]


def edge_gaps(verdict):
    """The review's unsupported dependency edges, each worded by its edge alone (a rewording of the same edge is the same gap): the
    architect ends the edge, and the native link already orders its two Tasks."""
    found=[]
    for gap in verdict.get("gaps",[]):
        edge=typed_edge(gap)
        if edge is not None:
            found.append(dict(gap,origin=gap["reason"],reason=f"unsupported dependency #{edge[0]} -> #{edge[1]}: the architect ends the "
                                                              "edge; the native link already orders the two Tasks"))
    return found


def architect_gaps(state,verdict):
    """The gaps no analyst turn can write, which go to the architect in the first pass: a dependency or duplicate-owner conflict,
    and a contradiction of Task text against its Requirement (`task-text`) whose Tasks have all started. The finding names the
    Tasks, the Requirement criterion that wins and the text change owed; the started Task's own lead applies it inside that Task."""
    from .correction_release import unsupported
    number=verdict.get("requirement")
    owed=[gap for gap in verdict.get("gaps",[]) if gap.get("conflict")=="contradiction"
          and (gap.get("resolution")=="task-text" or (gap.get("resolution")=="owner-answer" and gap.get("requirementMatches")))
          and any(i!=number for i in gap.get("affected",[]))
          and not any(i!=number and not started(state,i) for i in gap.get("affected",[]))]
    return unsupported(verdict)+edge_gaps(verdict)+[dict(gap,origin=gap["reason"],reason=f"{gap['reason']} The Requirement's written criteria win: the started Task(s) "
                                      +", ".join(f"#{i}" for i in gap.get("affected",[]) if i!=number)
                                      +" must be corrected to match it, and the Task's own lead applies that text change inside the Task.")
                                 for gap in owed]


OWNED={}


def say_owner(requirement,issue,verdict,held,step,*,out=None,routed=()):
    """One line, once for each review and Task, that names who owns the next move on what holds the Task: the business analyst
    (a criterion it writes), the architect (a dependency or duplicate owner no description settles) or the owner (a product
    contradiction, asked as a Question). Nothing waits on a step nobody is told about."""
    from .correction_release import KINDS
    who={}
    for gap in held.get("gaps",[]):
        kind=gap.get("conflict")
        name=("the architect, who decides the dependency or duplicate owner (filed once)" if kind in KINDS else
              "the architect, whose finding has the started Task's own lead correct its text to match the Requirement"
              if kind=="contradiction" and " ".join(str(gap.get("reason","")).split()) in routed else
              "the business analyst, who resolves it from the written record (the Requirement's criteria, the owner's recorded answer)"
              if kind=="contradiction" and gap.get("resolution") else
              "the owner, who answers its one product Question (no recorded statement decides it)" if kind=="contradiction" else
              "the business analyst, who rewrites the written criteria"+(" (turn under way)" if step==CORRECTING else "")
              if step in (CORRECTING,REVIEWING) else
              "the owner, who answers the Question the correction raised" if step==QUESTION else
              "the process, which files the Tasks the review proposes for criteria nobody owns" if verdict.get("proposedTasks") else
              "the architect, who decides what no description settles (filed once)")
        who.setdefault(name,[]).append(f"#{gap.get('issue')}")
    key=(requirement,issue,verdict.get("receipt"),tuple(sorted(who)))
    if who and OWNED.get((requirement,issue))!=key:
        OWNED[(requirement,issue)]=key
        decided=sum(1 for gap in verdict.get("gaps",[]) if gap.get("resolution"))
        asked=len(conflicts(verdict))
        if decided or asked:
            print(f"Requirement #{requirement}: {decided} gap(s) resolved from the record, {asked} Question(s) for the owner",
                  file=out or sys.stderr,flush=True)
        print(f"Requirement #{requirement} holds Task #{issue}; next move: "+"; ".join(f"{name} (gaps on {', '.join(sorted(set(nums)))})" for name,nums in sorted(who.items())),
              file=out or sys.stderr,flush=True)


def conflict_key(requirement,gap):
    """One conflict stays one Question however many of its criteria the review cites: the Requirement and its reason."""
    return hashlib.sha256(canonical([requirement," ".join(str(gap["reason"]).split())])).hexdigest()


def conflict_question(requirement,issue,gap):
    """The Question for one conflict: the review's own words, and the two ways it can go with an open answer."""
    reason=" ".join(gap["reason"].split())
    number=gap.get("criterion")
    where=f"Criterion {number} of #{gap['issue']}" if number else f"The written criterion of #{gap['issue']}"
    who=f"Task #{issue} cannot start" if issue!=requirement else "its Tasks that deliver them cannot start"
    title=f"Requirement #{requirement}: "+(re.split(r"(?<=[.])\s",reason)[0] if len(reason)>110 else reason)
    options=(f"A. {where} stands as written, and the other source it conflicts with is changed to match it.",
             f"B. The other source wins, and {where[0].lower()+where[1:]} is amended to match it.",
             "C. Other: answer in your own words.")
    return dict(title=title[:200].rstrip(),
                body=f"### Question\n{reason}\n\n### Why it matters\nThe review of Requirement #{requirement} found its written "
                     f"criteria in conflict, and {who} until the owner rules.\n\n### Options\n"+"\n".join(options))


def file_conflicts(cfg,store,binding,enabled,requirement,issue,verdict,*,raise_question=None):
    """Queue one Question under the Requirement for each product conflict the review found that has none, for the Task
    that waits on it. The Question writer files it; the Question's own Alert asks the owner. Returns the conflicts whose
    Question the owner has not answered yet, each with its Question's number (None until the writer has filed it): the Task
    waits on those, and an answered one is written into the criteria."""
    if raise_question is None:
        from .description_rewrite import raise_question
    found={}
    for gap in conflicts(verdict):
        key=conflict_key(requirement,gap)
        # The Question belongs to the Task(s) the contradiction names, never to the Task that happened to be under review: a Task
        # a Question is filed for is held and taken off the train, so one the gap does not name is left alone. A contradiction
        # among the Requirement's own criteria names no Task and is filed under the Requirement.
        owner=next((i for i in gap.get("affected",[]) if i!=requirement),requirement)
        try:
            found[key]=(gap,raise_question(cfg,store,binding,enabled,owner,verdict.get("receipt"),dict(requirement=dict(number=requirement)),
                                           conflict_question(requirement,owner,gap),conflict=key))
        except RulingCovers as covered:
            # The owner already ruled on this conflict: no Question is filed, the correction applies the ruling.
            print(f"Requirement #{requirement}: no Question is raised for a conflict that Question #{covered.ruling['number']} "
                  "already decided; the owner's ruling is applied to its criteria by the process",file=sys.stderr,flush=True)
    _,state=owned_state(cfg,store,binding,enabled)
    unanswered=[]
    for gap,identity in found.values():
        row=state.get("productQuestions",{}).get(identity) or {}
        published=state.get("questionPublications",{}).get(str(row.get("number"))) or {}
        if not row.get("applied") and published.get("destination")!="Resolved":
            unanswered.append((gap,row.get("number")))
    return unanswered


def answered_wording(gap,result):
    """A gap about the wording of a criterion against an owner's answer to a Question that is now closed and resolved:
    the answer is recorded and applied, so what is left is clerical and holds no Task."""
    reason=str(gap.get("reason",""))
    return bool(re.search(r"\bowner(?:'s)? (?:answer|ruling|decision|response)",reason,re.I)
                and any(f"#{n}" in reason for n in result.get("resolvedQuestions",[])))


def blocking(result,issue,tasks,clerical=()):
    """The verdict as it holds this Task. A Task is held for what is wrong with itself, with the Requirement
    criteria it delivers, with a Question that governs them, and by a Requirement that has no usable criteria at
    all. A criterion nobody owns, a finding about another Task, and work that does not fit the iteration hold the
    Requirement from being complete, never a Task that delivers something else."""
    findings=result.get("findings",[])
    requirement=result.get("requirement")
    others={int(n) for n in tasks}-{issue}
    mine=set(result.get("delivers",{}).get(str(issue),[]))
    routes={route["issue"]:route for route in result.get("questionRoutes",[])}
    def holds(gap):
        number=gap.get("issue")
        # A clerical gap (a missing budget, wording the correction could not land) is carried and holds no Task.
        if (str(gap.get("reason","")).startswith(BUDGET_GAP) or (number,gap.get("reason")) in clerical or gap.get("clerical")
                or answered_wording(gap,result)):
            return False
        if gap.get("conflict")=="contradiction" and (gap.get("resolution")=="task-text"
                                                      or (gap.get("requirementMatches") and any(i!=requirement for i in gap.get("affected",[])))):
            # The Requirement's criterion is right and a Task's text contradicts it: only that Task is held. A sibling builds to the
            # Requirement's criteria and its own text, which this gap does not say are wrong.
            return issue in gap.get("affected",()) and issue!=requirement
        if number==issue or issue in gap.get("affected",()):
            return True
        if number in others:
            return False
        if number==requirement:
            if gap in findings:
                return False
            if "criterion" in gap:
                return gap["criterion"] in mine
            return not str(gap.get("reason","")).startswith(PLACEMENT)
        applies=routes.get(number,{}).get("criteria") or []
        return not applies or bool(set(applies)&mine)
    gaps=[gap for gap in result.get("gaps",[]) if holds(gap)]
    if gaps:
        return dict(result,gaps=gaps)
    return dict(result,ready=True,next="ready",gaps=[])


def rewriting(cfg,state,requirement):
    """The Tasks whose descriptions the correction under way may still rewrite: only they wait for it."""
    row=state.get("requirementCorrections",{}).get(str(requirement)) or {}
    action=state.get("actions",{}).get(row.get("action")) or {}
    if row.get("status")!="dispatched" or not action.get("evidence"):
        return set()
    packet=json.loads(read_plan(Path(cfg["witness"]).with_suffix("."+ARCHIVE),action["evidence"]))
    return {task["number"] for task in packet["tasks"]}
