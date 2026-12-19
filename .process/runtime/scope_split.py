"""Transfer a stopped review to existing registered Tasks with verified scope."""
from pathlib import Path
from graphlib import CycleError, TopologicalSorter
import json
import runpy
from .blockers import blocker_report
from .dispatch import Refused,check_epoch
from .journal import Conflict, turns
from .requirement_size import task_sizing
from .scope_intake import check_registration_target
from .worker_receipts import load_review
from .reviews import finding_references,split_reviews
from .tracker import ready_in_checkout,query
from .workflow import restore_inherited_stop


def open_task_criteria(binding,issue,*,read=query):
    row=read(["api",f"repos/{binding['slug']}/issues/{issue}"])
    if (row.get("number")!=issue or row.get("state")!="open" or (row.get("type") or {}).get("name")!="Task"
            or not isinstance(row.get("body"),str)):
        raise Refused("split recipient must be an open Task")
    parser=runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/criteria.py"))
    parsed=parser["parse"](row["body"])
    if not parsed or [item["number"] for item in parsed]!=list(range(1,len(parsed)+1)):
        raise Refused("split Task must have its own numbered acceptance criteria")
    return [item["text"] for item in parsed]


def map_split(criteria,history,targets):
    """A verbatim partition can be routed mechanically. Other splits need an authored mapping."""
    coverage={}
    if len(targets)<2 or len(set(criteria))!=len(criteria):
        raise Refused("a split requires distinct written results and independent Tasks")
    for issue,parts in targets.items():
        if not parts or len(parts)>=len(criteria):
            raise Refused("a delivery Task cannot copy the aggregate scope")
        for part in parts:
            if part not in criteria or part in coverage:
                raise Refused("split scope is outside the original or has more than one owner")
            coverage[part]=issue
    if set(coverage)!=set(criteria):
        raise Refused("a written criterion lacks a delivery Task")
    findings={}
    exclusions={}
    cleared=set()
    lineage={}
    for row in history:
        verdict=row["finding"]
        cleared.update(lineage.get(item["reference"],item["reference"]) for item in verdict.get("resolutions",[]))
        entries=verdict["findings"] if verdict.get("kind")=="plan-findings" else [verdict]
        references=row.get("references") or finding_references(row["receipt"],verdict)
        if len(references)!=len(entries):
            raise Refused("split findings differ from their original references")
        origins=verdict.get("origins",references)
        for ref,entry,origin in zip(references,entries,origins):
            lineage[ref]=lineage.get(origin,ref)
            cleared.discard(lineage[ref])
            if entry["kind"]=="extra-step":
                exclusions[ref]=entry["step"]
            elif entry["kind"]=="criterion-gap" and entry["criterion"] in coverage:
                findings[ref]=coverage[entry["criterion"]]
            else:
                raise Refused("unassigned review finding")
    result=dict(coverage=coverage,findings=findings,excludedSteps=exclusions)
    if cleared:
        result["resolvedFindings"]=sorted(ref for ref,original in lineage.items() if original in cleared)
    return result


def assessed_prerequisite(cfg,state,binding,parent,scopes,consumer,producer):
    """Reuse the latest independent Requirement assessment only while its source still verifies."""
    from .plans import read_plan
    from .pull_review import review_checkout
    from .requirement_review import verify_source
    from .train_source import git
    sequence=state["stages"].get(f"{parent}/requirement-review",[])
    if not sequence:
        return None
    row=state["actions"][sequence[-1]]
    if row.get("disposition")!="approved" or row.get("status")!="settled" or not row.get("assessment"):
        return None
    archive=Path(cfg["witness"]).with_suffix(".requirement-evidence")
    report=json.loads(read_plan(archive,row["assessment"]))
    for proof in report.get("prerequisites",[]):
        if proof["consumer"]!=consumer or proof["producer"]!=producer or proof["needs"] not in scopes[consumer]:
            continue
        producer_scope=scopes[producer] if producer in scopes else open_task_criteria(binding,producer)
        if proof["delivers"] in producer_scope:
            with review_checkout(binding) as checkout:
                verify_source(checkout["root"],git(checkout["root"],"rev-parse","HEAD"),proof["source"])
            return dict(assessment=row["assessment"],**proof)
    return None


def split_prerequisites(binding,source,scopes,observe,prove):
    """Check the native graph before transferring the aggregate's outstanding work."""
    edges={}
    graph={}
    questions={}
    for number in (source,*scopes):
        report=observe(binding,number)
        if report["issue"]!=number or report["repository"].casefold()!=binding["slug"].casefold():
            raise Refused("split prerequisite readback belongs to another Task")
        pending={(row["repository"].casefold(),row["number"]) for row in report["relationships"]
                 if row["state"]=="open" and row["rule"] in {"same-parent-peer","question"}}
        edges[number]=pending
        questions[number]={(row["repository"].casefold(),row["number"]) for row in report["relationships"]
                           if row["state"]=="open" and row["rule"]=="question"}
        graph[number]=[n for repo,n in pending if repo==binding["slug"].casefold() and n in {source,*scopes}]
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        raise Refused("split prerequisites form a cycle: "+" -> ".join(f"#{n}" for n in error.args[1])) from error
    original=edges.pop(source)
    retained=set()
    evidence={}
    for number,required in edges.items():
        evidence[str(number)]=[]
        for repo,upstream in sorted(required):
            if upstream==source and repo==binding["slug"].casefold():
                raise Refused(f"delivery Task #{number} cannot wait for its own aggregate #{source}")
            inherited=(repo,upstream) in original
            local=repo==binding["slug"].casefold()
            question=(repo,upstream) in questions[number]
            cited=prove(scopes,number,upstream) if local and not inherited and not question else None
            if not inherited and not cited and not question:
                raise Refused(f"unverified split prerequisite {repo}#{upstream} for Task #{number}: "
                              "confirm the required input against both Tasks' criteria and its source in the Requirement assessment")
            retained.add((repo,upstream))
            evidence[str(number)].append(dict(repository=repo,number=upstream,inherited=inherited,
                                              rule="question" if question else "same-parent-peer",evidence=cited))
    missing=original-retained
    if missing:
        repo,n=min(missing)
        raise Refused(f"original prerequisite {repo}#{n} has no delivery Task")
    return evidence


def route_split(cfg,store,binding,owner,epoch,receipt,targets,*,size=task_sizing,verify=check_registration_target,
                ready=ready_in_checkout,read_finding=load_review,read_scope=open_task_criteria,dependencies=blocker_report):
    if (not 2<=len(targets)<=10 or any(type(n)!=int or n<1 for n in targets)
            or len(set(targets))!=len(targets)):
        raise Refused("name distinct existing delivery Tasks")
    targets=sorted(targets)
    for _ in turns(store, 8):
        tip,state=store.read()
        check_epoch(state,epoch)
        issue=state["actions"].get(receipt,{}).get("issue")
        task=state.get("tasks",{}).get(str(issue),{})
        assignment=task.get("scopeReview",{})
        if (state["project"]!=binding["slug"] or state["owner"]!=owner or owner["machine"]!=cfg["machine"]
                or assignment.get("receipt")!=receipt or not assignment.get("acceptedBy") or issue in targets):
            raise Refused("split requires the accepted Director assignment in this project")
        prior=task.get("splitDelivery")
        if prior and prior["targets"]!=targets:
            raise Refused("a different split already owns this review")
        if task["stage"]!=("await-split-delivery" if prior else "adjudicate-review-scope"):
            raise Refused("review is not awaiting scope adjudication")
        family=size(binding,issue)
        if (not family or not family["iteration"] or set(targets)-set(family["tasks"])
                or set([issue,*targets]).intersection(family["otherIteration"])):
            raise Refused("delivery Tasks must belong to the same Requirement and iteration")
        scoped={}
        for number in [issue,*targets]:
            registered=state["tasks"].get(str(number),{})
            if str(number) in state.get("landedTasks",{}):
                if prior and number!=issue:
                    continue
                raise Refused("a landed Task cannot receive a new split assignment")
            if not registered and number!=issue:
                scoped[number]=read_scope(binding,number)
                continue
            if not registered.get("scope_evidence"):
                raise Refused("the original scope registration is missing")
            if number!=issue and registered.get("stage") in {"adjudicate-review-scope","await-split-delivery"}:
                raise Refused("an aggregate cannot own another aggregate's delivery")
            observed=registered.get("publication") or state.get("migrationInventory",{}).get(str(number),{})
            verify(binding,number,observed,registered["criteria"])
            if number!=issue:
                scoped[number]=registered["criteria"]
        if prior:
            for number,parts in scoped.items():
                if set(parts)!={part for part,child in prior["coverage"].items() if child==number}:
                    raise Refused("a split recipient's scope changed after assignment")
            split_prerequisites(binding,issue,{child:[c for c,n in prior["coverage"].items() if n==child]
                                               for child in targets},dependencies,
                               lambda scopes,n,p:assessed_prerequisite(cfg,state,binding,family["requirement"],scopes,n,p))
            return split_next(state,prior,binding,ready)
        records=[]
        inherited=state.get("splitReviewStops",{}).get(str(issue))
        if inherited and inherited["stage"]==assignment["stage"]:
            records.extend(split_reviews(inherited,lambda key:read_finding(cfg,state["actions"][key])))
        for key in state["stages"][f"{issue}/{assignment['stage']}"]:
            action=state["actions"][key]
            if action.get("finding"):
                records.append(dict(receipt=key,finding=read_finding(cfg,action)))
        partition=map_split(task["criteria"],records,scoped)
        prerequisites=split_prerequisites(binding,issue,scoped,dependencies,
                         lambda scopes,n,p:assessed_prerequisite(cfg,state,binding,family["requirement"],scopes,n,p))
        route=dict(receipt=receipt,targets=targets,requirement=family["requirement"],iteration=family["iteration"],
                   prerequisites=prerequisites,**partition)
        for child in targets:
            refs=[ref for ref,number in partition["findings"].items() if number==child and ref not in partition.get("resolvedFindings",[])]
            if not refs:
                continue
            registered=state["tasks"].get(str(child),{})
            if (registered.get("active") or registered.get("reviewStop") or str(child) in state.get("splitReviewStops",{}) or
                    (assignment["stage"]=="plan" and registered.get("stage","plan")!="plan")):
                raise Refused("the affected Task already has an active or decided review; its Director must reconcile it")
            latest=refs[-1].rsplit("/",1)[0]
            stop=dict(stage=assignment["stage"],receipt=latest,finding=state["actions"][latest]["finding"],
                      sourceIssue=state["actions"][latest].get("issue",issue),references=refs)
            state.setdefault("splitReviewStops",{})[str(child)]=stop
            if registered:
                restore_inherited_stop(state,child)
        task.update(stage="await-split-delivery",splitDelivery=route)
        try:
            store.append(tip,state)
        except Conflict:
            continue
        return split_next(state,route,binding,ready)
    raise Conflict("split assignments changed during routing")


def split_next(state,route,binding,ready):
    for issue in route["targets"]:
        task=state["tasks"].get(str(issue),{})
        lead=state["actions"].get(state.get("issueTeams",{}).get(str(issue)),{})
        if lead.get("epoch")==state["epoch"] and lead.get("status")!="settled":
            continue
        if (task.get("reviewStop") or state.get("splitReviewStops",{}).get(str(issue))) and not task.get("reviewPermit"):
            continue
        if str(issue) not in state.get("landedTasks",{}) and not task.get("active") and task.get("stage","plan")=="plan":
            if ready(binding["root"],issue):
                return dict(next="dispatch" if task else "register-split-task",issue=issue,
                            sourceReview=route["receipt"],targets=route["targets"])
    return dict(next="follow-split-delivery",sourceReview=route["receipt"],targets=route["targets"])
