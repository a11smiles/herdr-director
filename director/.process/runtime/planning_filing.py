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
    for key in ("repository","decisionOwner","feature","requirement","questions","filing"):
        if original.get(key)!=fresh.get(key):
            raise FilingScopeChanged("Requirement or its owner decisions changed before Task filing")
    baseline={t["number"]:t for t in original["tasks"]}
    live={t["number"]:t for t in fresh["tasks"]}
    if any(live.get(n)!=task for n,task in baseline.items()) or set(live)-set(baseline)!=set(found):
        raise FilingScopeChanged("native Task ownership changed outside the signed batch")
    size=fresh["size"]
    capacity=fresh.get("capacity")
    if placed:
        # Tasks filed for criteria nobody owns are placed by the new-issue rules: one that the iteration has no room
        # for goes to the backlog, so capacity refuses nothing here. The ten-Task limit on adding Tasks still holds.
        # What is left to file is bounded by the caller to what fits; nothing left to file adds no Task, so a Requirement that
        # already holds more than the limit is not refused for it: its unfiled coverage is recorded for the architect.
        if pending and len(live)+pending>TASK_LIMIT:
            raise Refused(f"Requirement #{fresh['requirement']['number']} would hold {len(live)+pending} Tasks: an agent files no more than {TASK_LIMIT}")
        if (not size["iteration"] or original["size"]["iteration"]!=size["iteration"]
                or set(size["otherIteration"])-{repair}-set(found) or fresh.get("workload",{}).get("cycle")):
            raise Refused("the Requirement's placement changed since its review: its iteration, a Task in another iteration, or a dependency cycle")
        return
    if (not size["iteration"] or original["size"]["iteration"]!=size["iteration"] or set(size["otherIteration"])-{repair}
            or size.get("placementDecision") or len(live)+pending>TASK_LIMIT or fresh.get("workload",{}).get("cycle")
            or (capacity and (capacity["availableSlots"]<len(capacity["additionalTasks"])+pending or
                (fresh.get("workload",{}).get("longestKnownMinutes") or 0)>capacity["durationDays"]*1440))):
        raise Refused("proposed Tasks exceed the measured family or iteration capacity")


def unfiled(cfg,store,binding,enabled,parent,rest,held,*,out=None):
    """Record once, as an incidental finding for the architect, the coverage whose proposed Tasks the Task limit left unfiled.
    The Requirement stays unfinished: the review still finds the criteria without a Task. Returns whether it was newly
    recorded."""
    import hashlib
    import sys
    from .authority import canonical
    from .plans import save_bytes
    pairs=sorted({(ref["criterion"],ref["role"]) for p in rest for ref in p["covers"]})
    words=", ".join(f"criterion {c} {r}" for c,r in pairs)
    line=f"Requirement #{parent}: {len(rest)} proposed Tasks are not filed, an agent files no more than {TASK_LIMIT}: {words}"
    observation=dict(title=f"Requirement #{parent}: criteria have no Task and the Task limit is reached"[:200],
                     observed=(f"Requirement #{parent} holds {held} Tasks and an agent files no more than {TASK_LIMIT}. Its review "
                               f"finds no Task for: {words}. It is not complete until each has a Task. "
                               +" ".join(p["title"] for p in rest))[:8000],
                     outcome=f"Give each criterion named above a Task under Requirement #{parent}, or decide how it is delivered.")
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(observation))
    identity=hashlib.sha256(canonical([parent,digest])).hexdigest()
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        if identity in state.setdefault("incidentalFindings",{}):
            return False
        state["incidentalFindings"][identity]=dict(issue=parent,source=f"requirement-task-limit/{parent}",
                                                   status="awaiting-architect",digest=digest)
        try:
            store.append(tip,state)
        except Conflict:
            continue
        print(line,file=out or sys.stderr,flush=True)
        return True
    return False


def file_missing_tasks(cfg,store,binding,parent,receipt,enabled,**adapters):
    with requirement_lock(cfg,f"planning-{parent}"):
        return run_task_batch(cfg,store,binding,parent,receipt,enabled,**adapters)


def edit_issue(source,verb,issue,value=None,*,text=None,run=None):
    """One call of the registered issue editor from the review checkout: a value, or text on standard input, or neither
    (close and reopen take only the number)."""
    import os
    import subprocess
    from .config import registered_program
    root=Path(source["root"])
    result=(run or subprocess.run)([*argv_for(registered_program(source,"editIssue")),verb,str(issue),*([value if text is None else "-"] if value is not None or text is not None else [])],cwd=root,
                                   **(dict(input=text) if text is not None else dict(stdin=subprocess.DEVNULL)),
                                   capture_output=True,text=True,timeout=300,env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)))
    if result.returncode:
        raise Refused(f"issue editor refused {verb} #{issue}: "+" ".join((result.stderr or "").split())[:300])


def placement(context,count):
    """Where Tasks filed for unowned criteria go: the Requirement's iteration while it has room for them all, else
    the backlog. Returns (in the backlog, the words for it)."""
    capacity=context.get("capacity")
    if capacity and capacity["availableSlots"]<count:
        return True,(f"the backlog (its Requirement's iteration has {capacity['availableSlots']} free Task slots: "
                     f"{capacity['assigned']} assigned against a limit of {capacity['limit']})")
    return False,"its Requirement's iteration"


UNFILED={}
RETRY=600


def file_proposed(cfg,store,binding,parent,verdict,enabled,*,run=None,out=None,clock=None,**adapters):
    """File the Tasks a settled review proposes for criteria nobody owns, though the review found more than that.
    The Tasks filed, or None while they cannot be: the reason is said once, and tried again ten minutes later."""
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
                   placed=False,move=None,note=None,out=None):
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
        if (live["epoch"]!=epoch or live.get("retirement") or live["stages"].get(f"{parent}/requirement-review",[])[-1:]!=[receipt]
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
    if placed:
        # An agent files no more than the limit under one Requirement: those that fit are filed in the reviewer's order,
        # and the rest is recorded once for the architect (see unfiled), never split, restructured or asked.
        proposals=proposals[:max(0,TASK_LIMIT-len(context["tasks"]))]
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
        backlog,where=placement(context,len(proposals)) if placed else (False,None)
        move=move or (lambda number:edit_issue(source,"iteration",number,"none"))
        note=note or (lambda text:edit_issue(source,"comment",parent,text=text))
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
                number=write(source,receipt,spec,"Task",parent,p,planning=True,recover=i==interrupted)
                if find(binding,parent,p["body"])!=number:
                    raise Refused("new Task has no matching native criterion and parent readback")
                record("pending",sorted(set(found)|{number}))
                if i==interrupted:
                    interrupted=None
        matches,found=inspect()
        if None in matches:
            raise Refused("missing native Task after filing the signed batch")
        if placed and backlog:
            for number in matches:
                move(number)  # no room in the iteration: the new-issue rules send it to the backlog
        numbers=record("complete",found)["numbers"]
        if placed and len(whole)>len(proposals):
            unfiled(cfg,store,binding,enabled,parent,whole[len(proposals):],len(context["tasks"])+len(proposals),out=out)
        if placed:
            import sys
            lines=[]
            for p,number in zip(proposals,matches):
                covered=sorted({ref["criterion"] for ref in p["covers"]})
                words="criterion "+str(covered[0]) if len(covered)==1 else "criteria "+", ".join(map(str,covered))
                lines.append(f"Requirement #{parent}: {words} has no owning Task; Task #{number} filed in {where}")
            for line in lines:
                print(line,file=out or sys.stderr,flush=True)
            if backlog:
                note("Program manager: "+"; ".join(line.split(": ",1)[1] for line in lines)+". These Tasks have no iteration: "
                     "assign one when there is room. The Requirement's other Tasks go on meanwhile, and the Requirement is "
                     "complete only once these are delivered.")
        return numbers
