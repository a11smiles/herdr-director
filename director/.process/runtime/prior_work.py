"""Verify the source observations behind each proposed Task's delivery assessment."""
import json
from pathlib import Path,PurePosixPath
import subprocess
import time

from .dispatch import Refused,unstarted
from .delivery import SHA
from .requirement_review import description,indexed,verify_source
from .train_source import git
from .undelivered import due,lost,run


BRIEF="""Acknowledge the assignment with /run/process-grant/process-worker ack. Read packet.json in that grant.
Compare only the Task's written criteria with HEAD, its relevant tests, linked merged changes and the open PR refs.
Inspect git diff, git show and git grep in /workspace. All listed open and merged revisions are available offline.
Return one JSON object with a single field, criteria, and exactly one row per criterion. The settlement
command attaches the assigned task, default revision, and packet digest before signing.
Each row has criterion (number), text (copy its written criterion), status, reason, remaining, implementation,
verification, searches, inFlight and merged. Cite current implementation and verification separately as arrays
of {path,blob,quote}, where blob is the Git blob ID and quote occurs verbatim. Searches are arrays of
{path,text,found}, using literal git grep -F at HEAD. Name relevant open contributions with {pr,head,source}.
For each open PR cite a changed line visible in git diff refs/process/prior/base/NUMBER refs/process/prior/open/NUMBER.
A deletion may use side="removed" with source taken from the base ref. Cite historical merged contributions
with {pr,merge,source}. Source is {path,blob,quote} at that revision. Use empty arrays
when appropriate. Distinguish delivered, partial, outstanding and unresolved. Delivered requires evidence of
both the behavior and its verification on the default branch and remaining=null. Partial requires current
implementation or verification evidence. For outstanding, leave implementation and verification empty
and record at least one reproducible literal search of the default branch, including its observed found value.
Use path "." for a whole-tree search. Put code that exists only on an open PR in inFlight. Write partial remaining
work as a complete, single-line, observable acceptance criterion that preserves every undelivered part of the original.
For outstanding or unresolved work state the exact remaining result or decision. A past merge may have been reverted.
Use unresolved when evidence is insufficient. Submit the assessment with process-worker settle approved /tmp/assessment.json.
An approved settlement records the assessment even when a criterion has unresolved work. Leave all tracker and repository state unchanged."""


def review_task(cfg,store,binding,packet,enabled,capacity,*,checkout=None,send=None):
    return planning_review(cfg,store,binding,packet,enabled,capacity,subject="task",stage="prior-work-review",
                           archive_name="prior-work-evidence",brief=BRIEF,report_fields=("criteria",),checkout=checkout,send=send)


def clock():
    return time.time()


def planning_review(cfg,store,binding,packet,enabled,capacity,*,subject,stage,archive_name,brief,report_fields,checkout=None,send=None):
    from .authority import canonical
    from .broker import require_capacity
    from .dispatch import reserve,BudgetExhausted
    from .effects import deliver,send_reserved
    from .harness import launch_argv
    from .plans import save_bytes,read_plan
    from .pull_review import review_checkout
    from .reviewer_launch import send_reviewer
    from .task_links import owned_state
    checkout=checkout or review_checkout
    send=send or send_reviewer
    issue=packet[subject]
    archive=Path(cfg["witness"]).with_suffix("."+archive_name)
    kind={"task":"prior-work","feature":"feature-coverage","anchor":"iteration-conflicts","description":"task-description",
          "correction":"requirement-correction","text":"task-text"}[subject]
    tip,state=owned_state(cfg,store,binding,enabled)
    iteration_key=packet["iterationKey"] if subject=="anchor" else None
    stage_key=f"iteration/{iteration_key}/{stage}" if iteration_key else f"{issue}/{stage}"
    history=state["stages"].get(stage_key,[])
    last=state["actions"][history[-1]] if history else None
    def result(next_step,action,**fields):
        return {subject:issue,"next":next_step,"receipt":action["id"] if action else None,**fields}
    def prepare(source):
        if subject=="task":
            return dict(source,priorWorkRefs=prime_sources(source["root"],packet))
        if git(source["root"],"rev-parse","HEAD")!=packet["revision"]:
            raise Refused("default branch moved before scope review")
        return source
    def launch(source,row):
        spec=cfg["targets"][stage]
        from .issue_text import PLANNING,PLANNING_NOTE
        argv=launch_argv(spec["harness"],spec["role"],brief+(PLANNING_NOTE if stage in PLANNING else ""),spec.get("model"))
        return send(cfg,store,enabled,source,packet["revision"],spec,argv,
                    {"packet.json":canonical(packet)},row,writable=False)
    if last and last["status"]!="settled":
        if last["status"]=="reserved" and last.get("transport")=="not-sent" and last["epoch"]==state["epoch"]:
            if last["contextDigest"]!=packet["digest"]:
                last.update(status="settled",disposition="superseded-before-delivery")
                store.append(tip,state)
                return result("refresh-"+kind,last)
            with checkout(binding) as source:
                source=prepare(source)
                send_reserved(store,last["id"],state["epoch"],lambda row:launch(source,row))
        return result("await-"+kind+"-review",last)
    if last and last["contextDigest"]==packet["digest"] and last.get("assessment"):
        report=json.loads(read_plan(archive,last["assessment"]))
        return result("reviewed",last,digest=packet["digest"],**{k:report[k] for k in report_fields if k in report})
    own=subject in ("correction","description")
    # The turns no worker delivered are no turns of the stage's five: they never bound it and never spend its budget.
    # A turn ended as moot delivered nothing and is not undelivered either: it counts for neither. A text correction shares its
    # stage with the Task's description turns; it counts its own delivered turns, never the ordinal a stopped description turn raised.
    kept=sum(1 for key in history if not lost(state["actions"][key]) and not unstarted(state["actions"][key])
             and not state["actions"][key].get("moot") and (subject!="text" or state["actions"][key].get("planningSubject")=="text"))
    # Turns that delivered nothing (undelivered or moot) take nothing from the budget of the turns that did: `kept` bounds them.
    again=(own or subject=="text") and any(lost(state["actions"][key]) or state["actions"][key].get("moot") for key in history)
    if own and lost(last):
        # No worker delivered the last turn: nothing was said, so nothing is released, filed or counted as a try. A fresh turn
        # follows the wait for the turns in a row that were not delivered (the first at once), whatever the text was in each.
        found=run(state,history)
        if clock()<due(found):
            return result("await-"+kind+"-review",last,undelivered=len(found),next_at=due(found))
        again=True
    elif last and (((kept if own or subject=="text" else last["ordinal"])>=5 and not unstarted(last)) or (last["contextDigest"]==packet["digest"] and last["disposition"]!="not-delivered"
                                                                    and not (own and last.get("lastRefusal") and not last.get("assessment")))):
        return result("resolve-"+kind+"-review",last)
    require_capacity(state,capacity,issue)
    proof=save_bytes(archive,canonical(packet))
    cause=kind+"/"+packet["digest"]+("/after/"+last["id"] if last else "")
    def admit(live,*args):
        if (not enabled() or live["owner"]!=state["owner"] or live["epoch"]!=state["epoch"] or live.get("retirement")
                or live["stages"].get(stage_key,[])!=history):
            raise Refused("planning review lost its current assignment")
        require_capacity(live,capacity,issue)
        row=reserve(live,*args,verified_delivery_head=True,iteration_key=iteration_key,reassessment=again)
        row.update(evidence=proof,inputHead=packet["revision"],contextDigest=packet["digest"],planningSubject=subject)
        return row
    with checkout(binding) as source:
        source=prepare(source)
        try:
            row=deliver(store,issue,stage,cause,state["epoch"],lambda row:launch(source,row),admit=admit)
        except BudgetExhausted:
            return result("resolve-"+kind+"-review",last)
    return result("await-"+kind+"-review",row)


def prime_sources(root,context):
    """Expose measured PR revisions through private refs in a disposable reviewer checkout."""
    if git(root,"rev-parse","HEAD")!=context["revision"]:
        raise Refused("default branch moved before prior-work review")
    refs={}
    for row in context["openPulls"]:
        n=row["number"]
        dest=f"refs/process/prior/open/{n}"
        refs[dest]=(f"refs/pull/{n}/head",row["headRefOid"])
    for row in context["linkedPulls"]:
        if row["state"]=="MERGED" and row.get("merge"):
            dest=f"refs/process/prior/merged/{row['pr']}"
            refs[dest]=(row["merge"],row["merge"])
    if refs:
        git(root,"fetch","--no-tags","origin",*(src+":"+dest for dest,(src,_) in refs.items()))
    for dest,(_,oid) in refs.items():
        if git(root,"rev-parse",dest+"^{commit}")!=oid:
            raise Refused("PR evidence moved before prior-work review")
    bases=[]
    for row in context["openPulls"]:
        base=row["baseRefOid"]
        if subprocess.run(["git","--no-replace-objects","-C",root,"cat-file","-e",base+"^{commit}"],
                          capture_output=True,timeout=60).returncode:
            git(root,"fetch","--no-tags","origin",base)
        common=git(root,"merge-base",base,row["headRefOid"])
        dest=f"refs/process/prior/base/{row['number']}"
        git(root,"update-ref",dest,common)
        bases.append(dest)
    return [*refs,*bases]


def observe_search(root,revision,search):
    if not isinstance(search,dict) or set(search)!={"path","text","found"}:
        raise Refused("a prior-work search requires a path, literal text and observed result")
    path=search["path"]
    literal=search["text"]
    if (not isinstance(path,str) or not path or PurePosixPath(path).is_absolute() or
            any(p in {".git",".."} for p in PurePosixPath(path).parts) or str(PurePosixPath(path))!=path
            or not description(literal) or "\n" in literal or "\0" in literal or type(search["found"])!=bool):
        raise Refused("invalid prior-work search")
    result=subprocess.run(["git","--no-replace-objects","--literal-pathspecs","-C",root,"grep","-F","-q",
                           "-e",literal,revision,"--",path],capture_output=True,timeout=90)
    if result.returncode not in (0,1) or (result.returncode==0)!=search["found"]:
        raise Refused("prior-work search differs from the pinned source observation")


def compare_task(root,context,report):
    """Validate an analyst's assessment. The caller supplies a private checkout of the registered origin."""
    if (not isinstance(report,dict) or set(report)!={"task","revision","digest","criteria"}
            or report["digest"]!=context["digest"]
            or type(report["task"])!=int or report["task"]!=context["task"] or report["revision"]!=context["revision"]
            or git(root,"rev-parse","HEAD")!=context["revision"]):
        raise Refused("prior-work assessment differs from the measured Task or default branch")
    written={r["number"]:r["text"] for r in context["criteria"]}
    if not written or list(written)!=list(range(1,len(context["criteria"])+1)):
        raise Refused("Task requires numbered written criteria before comparing prior work")
    rows=indexed(report["criteria"],"criterion",written,"Task criterion")
    heads={r["number"]:r["headRefOid"] for r in context["openPulls"]}
    merges={r["pr"]:r["merge"] for r in context["linkedPulls"] if r["state"]=="MERGED"}
    results=[]
    for n,row in sorted(rows.items()):
        fields={"criterion","text","status","reason","remaining","implementation","verification","searches","inFlight","merged"}
        if (set(row)!=fields or row["text"]!=written[n] or not description(row["reason"])
                or row["status"] not in {"delivered","partial","outstanding","unresolved"}
                or any(not isinstance(row[k],list) for k in ("implementation","verification","searches","inFlight","merged"))):
            raise Refused(f"invalid prior-work assessment for criterion {n}")
        for ref in row["implementation"]+row["verification"]:
            verify_source(root,context["revision"],ref)
        for search in row["searches"]:
            observe_search(root,context["revision"],search)
        for item in row["merged"]:
            if (not isinstance(item,dict) or set(item)!={"pr","merge","source"} or type(item["pr"])!=int
                    or not isinstance(item["merge"],str) or not SHA.fullmatch(item["merge"])
                    or merges.get(item["pr"])!=item["merge"]):
                raise Refused("historical evidence must name a measured merged PR and its exact merge revision")
            verify_source(root,item["merge"],item["source"])
        for item in row["inFlight"]:
            if (not isinstance(item,dict) or set(item)-{"side"}!={"pr","head","source"} or type(item["pr"])!=int
                    or item.get("side","added") not in {"added","removed"}
                    or item["pr"] not in heads or item["head"]!=heads[item["pr"]]):
                raise Refused("in-flight evidence requires the measured open PR head")
            common=git(root,"rev-parse",f"refs/process/prior/base/{item['pr']}^{{commit}}")
            removed=item.get("side")=="removed"
            ref=item["source"]
            verify_source(root,common if removed else item["head"],ref)
            diff=git(root,"--literal-pathspecs","diff","--no-ext-diff","--no-textconv","--no-color","--unified=0",
                     common,item["head"],"--",ref["path"])
            marker="-" if removed else "+"
            changed=[line[1:] for line in diff.partition("\n@@")[2].splitlines() if line.startswith(marker)]
            if not any(ref["quote"] in line for line in changed):
                raise Refused("open PR citation must identify a changed line for the claimed contribution")
        status=row["status"]
        if status=="delivered":
            if not row["implementation"] or not row["verification"] or row["remaining"] is not None:
                raise Refused("delivered work requires default-branch implementation and verification evidence")
        else:
            if not description(row["remaining"]):
                raise Refused("unfinished work must identify the outstanding result or decision")
            if status=="partial" and not (row["implementation"] or row["verification"]):
                raise Refused("partially delivered work needs pinned evidence on the default branch")
            if status=="outstanding" and (row["implementation"] or row["verification"] or not row["searches"]):
                raise Refused("outstanding work needs a reproducible default-branch search without delivered evidence")
        results.append(dict(criterion=n,status=status,remaining=row["remaining"],reason=row["reason"],
                            inFlight=sorted({item["pr"] for item in row["inFlight"]}),
                            merged=sorted({item["pr"] for item in row["merged"]})))
    return dict(task=context["task"],revision=context["revision"],criteria=results)
