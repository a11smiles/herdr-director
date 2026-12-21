"""The owner's rulings on Resolved Questions are decided inputs: they reach every correction as binding text, a Question
that a ruling already covers is never raised again, and one already filed that cites a ruling is closed as its duplicate.

A Question is Resolved when the sweep's assessment of the owner's answer was published. The assessment's text and the
verbatim words of the owner it rests on are the ruling. A Requirement's rulings are those of the Questions filed under it."""
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from .dispatch import Refused
from .journal import Conflict
from .plans import read_plan
from .tracker import query

NUMBER=re.compile(r"(?<![\w/&#])#([1-9][0-9]{0,6})\b")
APPLY=("The product owner already ruled on this in Question #{number} ({title}): {text} The owner's words: \"{evidence}\". "
       "The ruling is decided: apply it to the written criteria and do not ask it again.")


class RulingCovers(Refused):
    """A Question that an owner ruling already decides. `ruling` is that ruling, for the worker to apply."""
    def __init__(self,ruling):
        self.ruling=ruling
        super().__init__("Question #%d already decided this: %s"%(ruling["number"],APPLY.format(**ruling)))


def numbers(text):
    return {int(n) for n in NUMBER.findall(text or "")}


def ruling_rows(cfg,state,parent):
    """The rulings under this Requirement, oldest Question first: number, title, body, text, evidence, answer comment and
    the conflict key its Question was filed for. Only a Question whose assessment resolved it on the owner's own words."""
    archive=Path(cfg["witness"]).with_suffix(".question-evidence")
    conflicts={row.get("number"):row.get("conflict") for row in state.get("productQuestions",{}).values()}
    found=[]
    for number,published in sorted((state.get("questionPublications") or {}).items(),key=lambda item:int(item[0])):
        if published.get("destination")!="Resolved" or published.get("parent")!=parent:
            continue
        action=state.get("actions",{}).get(published.get("action")) or {}
        if not action.get("assessment") or not action.get("evidence"):
            continue
        report=json.loads(read_plan(archive,action["assessment"]))
        packet=json.loads(read_plan(archive,action["evidence"]))
        if report.get("route")!="resolve" or not str(report.get("evidence") or "").strip():
            continue
        found.append(dict(number=int(number),title=" ".join(str(packet.get("title") or "").split()),body=str(packet.get("body") or ""),
                          text=" ".join(str(report["text"]).split()),evidence=str(report["evidence"]),
                          answer=report.get("answer"),conflict=conflicts.get(int(number))))
    return found


def public(rows):
    """What a worker reads: the ruling without the Question's own body."""
    return [{key:row[key] for key in ("number","title","text","evidence","answer")} for row in rows]


def as_questions(rows,parent):
    """The rulings as answered Questions of a packet, so each attaches with its comments and may source a criterion."""
    return [dict(number=row["number"],answer=dict(number=row["number"],title=row["title"],text=row["text"],parent=parent,
                                                  url=None)) for row in rows]


def covering(rows,title,body,conflict=None):
    """The ruling that decides this Question, or None: the Question cites the ruling's Question number, or is filed for
    the same conflict key. Nothing else counts: an open product Question is never refused on a guess."""
    cites=numbers(f"{title}\n{body}")
    for row in rows:
        if row["number"] in cites or (conflict and row.get("conflict")==conflict):
            return row
    return None


def covering_ruling(cfg,state,parent,title,body,conflict=None):
    return covering(ruling_rows(cfg,state,parent),title,body,conflict)


def refused_by(state,key):
    return sorted((state.get("rulingRefusals") or {}).get(str(key),[]))


def note_refusal(cfg,store,binding,enabled,key,number):
    """Remember that a worker asked what this ruling decided, so its next packet says so and differs from the last."""
    from .task_links import owned_state
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        row=state.setdefault("rulingRefusals",{}).setdefault(str(key),[])
        if number in row:
            return
        row.append(number)
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("ruling refusal needs journal reconciliation")


def duplicate_comment(row):
    return ("Closed as a duplicate by the process. The product owner already decided this in Question #%d (Resolved). "
            "Ruling: %s\n\nThe owner's words: \"%s\"\n\nThe criteria are corrected from that ruling; nobody is asked again."
            %(row["number"],row["text"],row["evidence"]))


def close_duplicates(cfg,store,binding,enabled,*,read=query,queue=None,edit=None,out=None,clock=time.time):
    """Close each open, unanswered Question that cites a Resolved Question's ruling (or was filed for its conflict) as a
    duplicate, with a comment naming the ruling. Its Alert is withdrawn by the Alert sweep once it is closed, and the
    Requirement's correction is given its turn back to be dispatched again with the ruling. Returns the numbers closed."""
    from .question_hold import change
    from .task_links import owned_state
    from .tracker import status_queue
    out=out or sys.stderr
    _,state=owned_state(cfg,store,binding,enabled)
    pending=[(key,row) for key,row in sorted(state.get("productQuestions",{}).items())
             if row.get("status")=="filed" and row.get("number") and not row.get("applied") and not row.get("duplicateOf")
             and row.get("parent")]
    if not pending:
        return []
    asked={item["issue"] for item in (queue or status_queue)(binding,"Asked")["items"]}
    closed=[]
    for key,row in pending:
        number=row["number"]
        if number not in asked or (state.get("questionPublications") or {}).get(str(number)):
            continue
        rows=[r for r in ruling_rows(cfg,state,row["parent"]) if r["number"]!=number]
        if not rows:
            continue
        live=read(["api",f"repos/{binding['slug']}/issues/{number}"])
        if live.get("number")!=number or live.get("state")!="open":
            continue
        ruling=covering(rows,live.get("title") or "",live.get("body") or "",row.get("conflict"))
        if not ruling:
            continue
        edit=edit or _edit
        if not contained(f"Question #{number} duplicate close",lambda:edit(binding,number,duplicate_comment(ruling)),out=out,clock=clock):
            continue
        def mark(live_state,key=key,ruling=ruling):
            held=live_state["productQuestions"][key]
            if held.get("applied") or held.get("duplicateOf"):
                return False
            # Not applied here: a Task held on it takes the ruling as the answer (question_hold.recorded_answer follows
            # duplicateOf), and a Question closed with no Task is applied by the correction's own wait on it.
            held.update(duplicateOf=ruling["number"])
            correction=live_state.get("requirementCorrections",{}).get(str(held["parent"]))
            if correction and correction.get("status") in {"question","dispatched","written"} and correction.get("anchor")==held["issue"]:
                # The turn that raised the duplicate was spent on a ruling it was never given.
                correction.update(status="closed",turns=max(0,correction.get("turns",0)-1))
            return True
        change(store,state,enabled,mark)
        closed.append(number)
        print(f"Question #{number} closed as a duplicate of Question #{ruling['number']}: the owner's ruling there decides it "
              "and is applied by the process; its Alert is withdrawn and the correction is dispatched again with the ruling",
              file=out,flush=True)
    return closed


COMMENTED=set()


def _edit(binding,number,text):
    from .planning_filing import edit_issue
    from .pull_review import review_checkout
    with review_checkout(binding) as source:
        if number not in COMMENTED:
            edit_issue(source,"comment",number,text=text)
            COMMENTED.add(number)
        edit_issue(source,"close",number)


FAULT_AFTER=900
FAULT_EVERY=600


def unamended(cfg,state,parent):
    """The rulings under this Requirement that its latest review lists as applying to criteria and finds written into none,
    each with the time the Question was resolved. Nothing is said before the Requirement has been reviewed."""
    archive=Path(cfg["witness"]).with_suffix(".requirement-evidence")
    reviews=[state["actions"][key] for key in state.get("stages",{}).get(f"{parent}/requirement-review",[])]
    last=next((row for row in reversed(reviews) if row.get("assessment") and not row.get("planningSubject")),None)
    if not last:
        return []
    report=json.loads(read_plan(archive,last["assessment"]))
    listed={q.get("issue"):q for q in report.get("questions",[])}
    # The review names the Question in a finding it still holds against the criteria: a review that passes over it is no fault.
    named=set()
    for gap in report.get("gaps",[]):
        named|=numbers(str(gap.get("reason") or ""))|{gap.get("issue")}
    found=[]
    for row in ruling_rows(cfg,state,parent):
        entry=listed.get(row["number"])
        # A Question whose quotes cover none, or only some, of the criteria its review lists for it is unamended.
        cited={c.get("criterion") for c in ((entry or {}).get("answer") or {}).get("incorporated") or [] if isinstance(c,dict)}
        if entry and entry.get("criteria") and entry["issue"] in named and not set(entry["criteria"])<=cited:
            published=state["actions"][state["questionPublications"][str(row["number"])]["action"]]
            found.append((row,published.get("settledAt") or 0))
    return found


def overdue(cfg,state,now):
    """The Requirements that hold a ruling FAULT_AFTER seconds old whose criterion is still not amended, each with the
    Question numbers: what the correction must be started or restarted for."""
    found={}
    for parent in sorted({pub.get("parent") for pub in (state.get("questionPublications") or {}).values()
                          if pub.get("destination")=="Resolved"} - {None}):
        numbers=[row["number"] for row,at in unamended(cfg,state,parent) if at and now-at>=FAULT_AFTER]
        if numbers:
            found[parent]=numbers
    return found


def ruling_faults(cfg,state,said,now,*,out=None):
    """The invariant of a ruling: the criterion it decides is amended by the process soon after the Question is Resolved.
    One that is not, FAULT_AFTER seconds on, is a fault of the process, said every ten minutes until it is. Returns the
    Question numbers named."""
    say=out or (lambda text:print(text,file=sys.stderr,flush=True))
    named=[]
    for parent in sorted({pub.get("parent") for pub in (state.get("questionPublications") or {}).values()
                          if pub.get("destination")=="Resolved"} - {None}):
        for row,at in unamended(cfg,state,parent):
            number=row["number"]
            if at and now-at>=FAULT_AFTER and now-said.get(number,0)>=FAULT_EVERY:
                said[number]=now
                named.append(number)
                say(f"Ruling fault: Question #{number} resolved {int((now-at)//60)} minutes ago and criterion not amended")
    return named


def close_resolved(cfg,store,binding,enabled,seen,*,read=query,edit=None,out=None):
    """Close the issue of each Question whose assessment resolved it. The sweep's own note on it says "Closed <date>.": a
    Resolved Question that stays open keeps blocking the Task it blocks, because readiness counts every open blocking
    Question. Each is read once by this process and closed through the registered issue editor. Returns the numbers closed."""
    from .task_links import owned_state
    out=out or sys.stderr
    _,state=owned_state(cfg,store,binding,enabled)
    closed=[]
    for number,published in sorted((state.get("questionPublications") or {}).items(),key=lambda item:int(item[0])):
        if published.get("destination")!="Resolved" or number in seen:
            continue
        live=read(["api",f"repos/{binding['slug']}/issues/{number}"])
        if live.get("state")=="open" and (live.get("type") or {}).get("name")==binding["project"]["tracker"]["questions"]["type"]:
            if not contained(f"Question #{number} close",lambda:(edit or _close)(binding,int(number)),out=out):
                continue
            closed.append(int(number))
            print(f"Question #{number} closed: its answer is applied and it is Resolved, so it blocks nothing",file=out,flush=True)
        seen.add(number)
    return closed


def _close(binding,number):
    from .planning_filing import edit_issue
    from .pull_review import review_checkout
    with review_checkout(binding) as source:
        edit_issue(source,"close",number)


FAULTS={}
BACKOFF=(60,120,300,600)


def contained(key,act,*,memory=None,out=None,clock=time.time):
    """Run one issue's write. A failure is said once as a Ruling fault, the issue is retried on a growing backoff, and it never
    reaches the pass that called it. Returns whether the write was made."""
    from .seat_yield import fault
    memory=FAULTS if memory is None else memory
    now=clock()
    failed,due,said=memory.get(key,(0,0,None))
    if now<due:
        return False
    try:
        act()
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
        reason=fault(error)+" "+" ".join(str(error).split())[:300]
        memory[key]=(failed+1,now+BACKOFF[min(failed,len(BACKOFF)-1)],reason)
        if reason!=said:
            print(f"Ruling fault: {key} not written: {reason}",file=out or sys.stderr,flush=True)
        return False
    memory.pop(key,None)
    return True
