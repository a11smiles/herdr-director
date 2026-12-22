"""File only the atomic Task proposals covered by a settled Requirement assessment."""
import json
from pathlib import Path
import re

from .dispatch import Refused
from .journal import Conflict
from .plans import read_plan
from .issue_ownership import check_ownership
from .requirement_context import native
from .task_links import owned_state,requirement_lock
from .seat_yield import fault
from .launch_argv import argv_for


# The most Tasks an agent files under one Requirement: read only here.
TASK_LIMIT=10


class FilingScopeChanged(Refused):
    """A new native observation invalidated the signed proposal."""


def atomic_item(item):
    if not isinstance(item,dict) or any(not isinstance(item.get(k),str) or not item[k].strip() for k in ("title","body")):
        raise Refused("a proposed issue needs its title and complete native body")
    body=item["body"]
    rows=native("criteria.py")["parse"](body)
    outcome=re.search(r"^### Outcome\s*\n(.*?)(?=^### |\Z)",body,re.MULTILINE|re.DOTALL)
    tail=re.split(r"\bthen\b",rows[0]["text"],flags=re.IGNORECASE)[-1] if len(rows)==1 else ""
    problems=[]
    if len(rows)!=1 or rows[0]["number"]!=1 or rows[0]["ticked"]:
        problems.append(f"the body has {len(rows)} numbered criteria; it needs exactly one, written \"- [ ] 1. <result>\" and unchecked")
    if not outcome or not outcome[1].strip():
        problems.append("the body has no non-empty \"### Outcome\" section")
    if "\n" in item["title"] or len(item["title"])>256:
        problems.append("the title must be one line of at most 256 characters")
    for label,part in (("title",item["title"]),("Outcome",outcome[1] if outcome else ""),("result after \"then\"",tail)):
        if re.search(r"\band\b",part,re.IGNORECASE):
            problems.append(f"the {label} contains the word \"and\", which marks two outcomes: split it out, or name one result without \"and\"")
    if problems:
        raise Refused("proposed issue requires one independent outcome and one unchecked observable criterion: "+"; ".join(problems)
                      +". Accepted shape: title \"Pricing page states per athlete per month\", body \"### Outcome\\nThe built "
                      "Pricing page names its unit.\\n\\n### Acceptance criteria\\n\\n- [ ] 1. Given the built Pricing page, when its text is "
                      "read, then it says \"per athlete per month\".\"")
    return rows[0]["text"]


def verify_tasks(context,report):
    proposals=report.get("newTasks",[])
    if not isinstance(proposals,list):
        raise Refused("new Task proposals must be an array")
    if not proposals:
        return []
    filing=context.get("filing") or {}
    if not filing.get("labels") or not filing.get("milestone"):
        raise Refused("a proposed Task needs the native parent's registered labels and milestone")
    missing={(r["criterion"],role) for r in report["criteria"] for role in ("implementation","verification")
             if not r[role] and not r["existing"][role]}
    covered=set()
    existing={" ".join(t.split()).casefold() for task in context["tasks"] for t in task["criteria"]}
    for p in proposals:
        if not isinstance(p,dict) or set(p)!={"title","body","covers"} or not isinstance(p["covers"],list) or not p["covers"]:
            raise Refused("proposed Task needs explicit missing coverage")
        text=" ".join(atomic_item(p).split()).casefold()
        if text in existing:
            raise Refused("reuse the existing Task criterion instead of proposing it again")
        existing.add(text)
        for ref in p["covers"]:
            if (not isinstance(ref,dict) or set(ref)!={"criterion","role"} or type(ref["criterion"])!=int
                    or ref["role"] not in {"implementation","verification"}):
                raise Refused("proposed Task has invalid coverage")
            target=(ref["criterion"],ref["role"])
            if target not in missing or target in covered:
                open_targets=sorted(missing-covered)
                raise Refused("proposed Task must fill specific unowned Requirement coverage exactly once: coverage still unowned is "
                              +(", ".join(f"criterion {c} {r}" for c,r in open_targets) or "none")
                              +f"; \"covers\" for this proposal named criterion {ref['criterion']} {ref['role']}"
                              +(" again" if target in covered else ", which a Task or the checkout already owns in the assessment's criteria rows")
                              +'. Accepted shape: "covers":[{"criterion":5,"role":"implementation"}] with one entry per unowned (criterion,role) pair, each pair in one proposal only')
            covered.add(target)
    return proposals


def verify_current_task(cfg,state,slug,parent,spec,criteria):
    """Authorize a direct restatement or an independently assessed implementation or verification Task."""
    def normalized(text):
        return " ".join(text.split()).casefold().rstrip(".")
    direct={normalized(text) for text in criteria}
    body=spec["body"].strip()
    # Free-form context can introduce another deliverable. Only the minimal literal form
    # can establish its own scope without consulting the settled assessment.
    literal=re.fullmatch(r"### Outcome\s*\n([^\n]+)\s*\n### Acceptance criteria\s*\n- \[ \] 1\. ([^\n]+)",body,re.I)
    if literal and normalized(spec["title"])==normalized(literal[1])==normalized(literal[2]) in direct:
        atomic_item(spec)
        return
    from .question_hold import answer_task
    if answer_task(cfg,state,parent,spec):
        # Work an owner's answer needs for a criterion of a Task under this Requirement: its filing session settled it.
        return
    receipts=state.get("stages",{}).get(f"{parent}/requirement-review",[])
    if receipts:
        action=state["actions"][receipts[-1]]
        if action.get("issue")==parent and action.get("status")=="settled" and action.get("disposition")=="approved":
            archive=Path(cfg["witness"]).with_suffix(".requirement-evidence")
            context=json.loads(read_plan(archive,action["evidence"]))["context"]
            report=json.loads(read_plan(archive,action["assessment"]))
            if (context["repository"]==slug and context["requirement"]["number"]==parent
                    and context["requirement"]["criteria"]==criteria):
                for proposal in verify_tasks(context,report):
                    if proposal["title"]==spec["title"] and proposal["body"].strip()==body:
                        return
    raise Refused("current-iteration Task needs a written direct parent criterion or its settled Task proposal")


def batch_scope(original,fresh,found,pending,repair=None,*,placed=False):
    # What counts as a change is what the review itself counts as one (requirement_context.same_writing): the process's own
    # comments, budget and size lines and a Task delivered since are no new writing, so they neither send a fresh review nor
    # refuse the filing of a signed batch. A real change of the Requirement, its owner decisions or any Task's criteria does both.
    from .requirement_context import same_writing
    def judged(context,**change):
        # Size, capacity and workload are measured and refused for below; only what people wrote is compared here.
        context={key:value for key,value in dict(context,**change).items() if key not in ("capacity","workload")}
        return dict(context,size=original["size"],**({"capacity":original["capacity"]} if "capacity" in original else {}))
    now=judged(fresh,tasks=original["tasks"])
    if any(original.get(key)!=fresh.get(key) for key in ("repository","decisionOwner","filing")) or not same_writing(original,now):
        raise FilingScopeChanged("Requirement or its owner decisions changed before Task filing")
    baseline={t["number"]:t for t in original["tasks"]}
    live={t["number"]:t for t in fresh["tasks"]}
    kept=judged(original,tasks=[t for t in fresh["tasks"] if t["number"] not in found],delivered=fresh.get("delivered",[]))
    if set(baseline)-set(live) or set(live)-set(baseline)!=set(found) or not same_writing(original,kept):
        raise FilingScopeChanged("native Task ownership changed outside the signed batch")
    size=fresh["size"]
    capacity=fresh.get("capacity")
    if placed:
        # A Task filed for a criterion nobody owns is a coverage gap: the owner's exception to the agent Task limit (task_create.
        # coverage_exempt), as an acceptance gap's Task is, and it takes its Requirement's iteration whatever the room there.
        if (not size["iteration"] or original["size"]["iteration"]!=size["iteration"]
                or set(size["otherIteration"])-{repair}-set(found) or fresh.get("workload",{}).get("cycle")):
            raise Refused("the Requirement's placement changed since its review: its iteration, a Task in another iteration, or a dependency cycle")
        return
    if (not size["iteration"] or original["size"]["iteration"]!=size["iteration"] or set(size["otherIteration"])-{repair}
            or size.get("placementDecision") or len(live)+pending>TASK_LIMIT or fresh.get("workload",{}).get("cycle")
            or (capacity and (capacity["availableSlots"]<len(capacity["additionalTasks"])+pending or
                (fresh.get("workload",{}).get("longestKnownMinutes") or 0)>capacity["durationDays"]*1440))):
        raise Refused("proposed Tasks exceed the measured family or iteration capacity")


def still_current(live,parent,receipt):
    """Whether `receipt` is still the review whose signed batch is being filed. Filing a proposed Task changes the Requirement, so the
    process reserves the next review while the batch is still being filed: a successor that has not settled, found after the batch
    was begun, is the filing's own and does not take the approval away. A settled successor (a verdict of its own) does, and a change
    anyone else makes to the Requirement is refused where the batch is measured (batch_scope)."""
    history=live["stages"].get(f"{parent}/requirement-review",[])
    if receipt not in history:
        return False
    later=history[history.index(receipt)+1:]
    begun=live.get("plannedTaskBatches",{}).get(str(parent),{}).get("receipt")==receipt
    return not later or (begun and all(live["actions"].get(r,{}).get("status")!="settled" for r in later))


def file_missing_tasks(cfg,store,binding,parent,receipt,enabled,**adapters):
    with requirement_lock(cfg,f"planning-{parent}"):
        return run_task_batch(cfg,store,binding,parent,receipt,enabled,**adapters)


def edit_issue(source,verb,issue,value=None,*,text=None,run=None):
    """One call of the registered issue editor from the review checkout: a value, or text on standard input, or neither
    (close and reopen take only the number)."""
    import os
    import subprocess
    from .config import registered_program
    from .coverage_wait import check
    check()     # a Requirement review step that was abandoned and started again writes nothing
    root=Path(source["root"])
    result=(run or subprocess.run)([*argv_for(registered_program(source,"editIssue")),verb,str(issue),*([value if text is None else "-"] if value is not None or text is not None else [])],cwd=root,
                                   **(dict(input=text) if text is not None else dict(stdin=subprocess.DEVNULL)),
                                   capture_output=True,text=True,timeout=300,env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)))
    if result.returncode:
        raise Refused(f"issue editor refused {verb} #{issue}: "+" ".join((result.stderr or "").split())[:300])


UNFILED={}
RETRY=120


def file_proposed(cfg,store,binding,parent,verdict,enabled,*,run=None,out=None,clock=None,**adapters):
    """File the Tasks a settled review proposes for criteria nobody owns, though the review found more than that.
    The Tasks filed, or None while they cannot be: the reason is said once, and tried again two minutes later."""
    import subprocess
    import sys
    import time
    receipt=verdict.get("receipt")
    if not receipt or not verdict.get("proposedTasks"):
        return None
    out=out or sys.stderr
    now=(clock or time.time)()
    _,state=store.read()
    previous=state.get("plannedTaskBatches",{}).get(str(parent),{})
    if previous.get("receipt")==receipt and previous.get("status")=="complete":
        return previous["numbers"]
    key=(cfg.get("project"),parent,receipt)
    reason,at=UNFILED.get(key,(None,0))
    if reason and now-at<RETRY:
        return None
    try:
        with requirement_lock(cfg,f"planning-{parent}"):
            return run_task_batch(cfg,store,binding,parent,receipt,enabled,placed=True,out=out,**adapters)
    except (Refused,Conflict,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError) as error:
        said=str(error) or fault(error)
        if said!=reason:
            print(f"Requirement #{parent}: the Tasks proposed for its unowned criteria are not filed yet: {said}",file=out,flush=True)
        UNFILED[key]=(said,now)
        return None


def run_task_batch(cfg,store,binding,parent,receipt,enabled,*,observe=None,find=None,write=None,checkout=None,ownership=check_ownership,
                   placed=False,out=None):
    from .debt_filing import filing_child,file_native
    from .requirement_context import requirement_context
    from .pull_review import review_checkout
    from .requirement_review import evaluate,verify_source
    from .split_coverage import current_sources
    from .train_source import git
    observe=observe or requirement_context
    find=find or filing_child
    write=write or file_native
    checkout=checkout or review_checkout
    archive=Path(cfg["witness"]).with_suffix(".requirement-evidence")
    _,state=owned_state(cfg,store,binding,enabled)
    epoch=state["epoch"]
    def current():
        tip,live=owned_state(cfg,store,binding,enabled)
        action=live["actions"].get(receipt,{})
        if (live["epoch"]!=epoch or live.get("retirement") or not still_current(live,parent,receipt)
                or action.get("disposition")!="approved" or action.get("status")!="settled" or action.get("issue")!=parent):
            raise Refused("missing Task filing requires the current signed Requirement assessment")
        return tip,live,action
    _,_,action=current()
    packet=json.loads(read_plan(archive,action["evidence"]))
    context=packet["context"]
    report=json.loads(read_plan(archive,action["assessment"]))
    proposals=verify_tasks(context,report)
    if not proposals:
        return []
    spec=context["filing"]
    whole=proposals
    def record(status,numbers,writing=None):
        for _ in range(8):
            tip,live,_=current()
            batches=live.setdefault("plannedTaskBatches",{})
            previous=batches.get(str(parent),{})
            if previous.get("receipt")==receipt:
                if previous["status"]=="complete":
                    return previous
                if set(previous["numbers"])-set(numbers):
                    raise Refused("a previously filed Task needs native readback")
            row=dict(receipt=receipt,status=status,numbers=numbers,writing=writing)
            if row==previous:
                return row
            batches[str(parent)]=row
            try:
                store.append(tip,live)
                return row
            except Conflict:
                continue
        raise Conflict("missing Task filing needs journal reconciliation")
    with checkout(binding) as source:
        head=git(source["root"],"rev-parse","HEAD")
        sources=current_sources(packet.get("splitSources",[]),context,binding)
        ruling=evaluate(context,report,lambda ref:verify_source(source["root"],head,ref),split_sources=sources)
        if ruling.get("proposedTasks" if placed else "taskProposals")!=len(whole):
            raise Refused("settled assessment has unresolved scope outside the proposed Tasks")
        where="its Requirement's iteration"
        _,state,_=current()
        prior=state.get("plannedTaskBatches",{}).get(str(parent),{})
        interrupted=prior.get("writing") if prior.get("receipt")==receipt else None
        def inspect():
            fresh=observe(binding,parent)
            matches=[find(binding,parent,p["body"]) for p in proposals]
            found=[n for n in matches if n is not None]
            repair=matches[interrupted] if interrupted is not None else None
            batch_scope(context,fresh,found,len(proposals)-len(found),repair,placed=placed)
            return matches,found
        matches,found=inspect()
        for p,n in zip(proposals,matches):
            if n is None:
                ownership(binding,"Task",parent,p)
                write(source,receipt,spec,"Task",parent,p,check_only=True,planning=True)
        if record("pending",found,interrupted)["status"]=="complete":
            return found
        for i,p in enumerate(proposals):
            matches,found=inspect()
            if matches[i] is None or i==interrupted:
                record("pending",found,i)
                current()
                gap=dict(identity=receipt,criterion=min(ref["criterion"] for ref in p["covers"])) if placed else None
                number=write(source,receipt,spec,"Task",parent,p,planning=True,recover=i==interrupted,**(dict(gap=gap) if gap else {}))
                if find(binding,parent,p["body"])!=number:
                    raise Refused("new Task has no matching native criterion and parent readback")
                record("pending",sorted(set(found)|{number}))
                if i==interrupted:
                    interrupted=None
        matches,found=inspect()
        if None in matches:
            raise Refused("missing native Task after filing the signed batch")
        numbers=record("complete",found)["numbers"]
        if placed:
            import sys
            lines=[]
            for p,number in zip(proposals,matches):
                covered=sorted({ref["criterion"] for ref in p["covers"]})
                words="criterion "+str(covered[0]) if len(covered)==1 else "criteria "+", ".join(map(str,covered))
                lines.append(f"Requirement #{parent}: {words} has no owning Task; Task #{number} filed in {where}")
            for line in lines:
                print(line,file=out or sys.stderr,flush=True)
        return numbers
