"""Measure one iteration and its native parent chain without changing tracker placement."""
import hashlib
from .authority import canonical
from .dispatch import Refused
from .delivery import SHA
from .migration import linked_pull_inventory
from .requirement_context import native
from .tracker import project_items,query,task_readiness


SCOPE="""query($project:ID!,$field:String!,$iteration:String!,$cursor:String){node(id:$project){... on ProjectV2{
  iterationField:field(name:$iteration){... on ProjectV2IterationField{configuration{
    iterations{id title} completedIterations{id title}}}}
  items(first:100,after:$cursor){totalCount pageInfo{hasNextPage endCursor} nodes{id isArchived
    content{__typename ... on Issue{number state repository{nameWithOwner} issueType{name} parent{number issueType{name} repository{nameWithOwner}}}}
    status:fieldValueByName(name:$field){... on ProjectV2ItemFieldSingleSelectValue{name}}
    iteration:fieldValueByName(name:$iteration){... on ProjectV2ItemFieldIterationValue{iterationId}}}}}}}"""


def iteration_scope(binding,selected,*,read=query):
    field=binding["project"]["tracker"]["iterationField"]
    project,count,rows,metadata=project_items(binding,SCOPE,read,["-f","iteration="+field])
    config=(metadata or {}).get("configuration") or {}
    choices=[*config.get("iterations",[]),*config.get("completedIterations",[])]
    targets=[r for r in choices if r["id"]==selected] or [r for r in choices if r["title"]==selected]
    if len(targets)!=1:
        raise Refused("selected iteration is missing or ambiguous")
    iteration=targets[0]["id"]
    issues={}
    direct=set()
    slug=binding["slug"].casefold()
    for item in rows:
        row=item["content"]
        n=row["number"]
        if type(n)!=int or n<1 or n in issues:
            raise Refused("inconsistent issue identities in iteration scope")
        parent=row.get("parent")
        same=not parent or parent["repository"]["nameWithOwner"].casefold()==slug
        actual=(item["iteration"] or {}).get("iterationId")
        issues[n]=dict(issue=n,kind=(row["issueType"] or {}).get("name"),state=row["state"],
                       parent=parent["number"] if parent else None,parentType=(parent.get("issueType") or {}).get("name") if parent else None,
                       localParent=same,item=item["id"],
                       iteration=actual,status=(item["status"] or {}).get("name"))
        if actual==iteration:
            direct.add(n)
    included=set(direct)
    gaps=[]
    requirements={"Task":("Requirement","Bug"),"Requirement":("Feature",)}
    def parent_of(n):
        row=issues[n]
        allowed=requirements[row["kind"]]
        parent=row["parent"]
        known=issues.get(parent) if row["localParent"] else None
        if known and row["parentType"] and known["kind"]!=row["parentType"]:
            raise Refused(f"native parent type changed during iteration inventory for #{n}")
        kind=known["kind"] if known else row["parentType"]
        if not row["localParent"] or kind not in allowed:
            gaps.append(dict(issue=n,parent=parent,reason=f"{row['kind']} requires a native {' or '.join(allowed)} parent"))
            return None
        if not known:
            gaps.append(dict(issue=n,parent=parent,reason="native parent is absent from the registered project"))
            return None
        included.add(parent)
        return parent
    for n in sorted(direct):
        row=issues[n]
        if row["kind"]=="Task":
            parent_of(n)
        elif row["kind"] in {"Bug","Feature"} and row["parent"] is not None:
            gaps.append(dict(issue=n,parent=row["parent"],reason=f"{row['kind']} must be top level"))
        elif not row["kind"]:
            gaps.append(dict(issue=n,reason="selected issue has no native type"))
    for n in sorted(included):
        if issues[n]["kind"]=="Requirement":
            parent_of(n)
    parents={n for n in included if issues[n]["kind"] in {"Requirement","Bug"}}
    for n,row in sorted(issues.items()):
        parent=row["parent"]
        if row["kind"]=="Task" and row["localParent"] and parent in parents and row["iteration"]!=issues[parent]["iteration"]:
            gaps.append(dict(issue=n,parent=parent,reason="Task iteration differs from its parent"))
    def numbers(kind):
        return sorted(n for n in included if issues[n]["kind"]==kind)
    done=binding["project"]["tracker"].get("doneStatus","Done")
    historical=[g for g in gaps if issues[g["issue"]]["state"]=="CLOSED" or issues[g["issue"]]["status"]==done]
    return dict(repository=binding["slug"],project=project,iteration=iteration,title=targets[0]["title"],scanned=count,
                features=numbers("Feature"),requirements=numbers("Requirement"),bugs=numbers("Bug"),tasks=numbers("Task"),
                questions=numbers("Question"),direct=sorted(direct),items=[issues[n] for n in sorted(included)],
                gaps=[g for g in gaps if g not in historical],historicalObservations=historical)


OPEN_WORK="""query($owner:String!,$repo:String!,$cursor:String){repository(owner:$owner,name:$repo){
 nameWithOwner defaultBranchRef{name target{oid}}
 pullRequests(first:100,states:[OPEN],after:$cursor,orderBy:{field:CREATED_AT,direction:ASC}){
 totalCount pageInfo{hasNextPage endCursor} nodes{number title headRefOid baseRefOid baseRefName isDraft}}}}"""


def open_work(binding,read):
    owner,repo=binding["slug"].split("/")
    args=["api","graphql","-f","query="+OPEN_WORK,"-f","owner="+owner,"-f","repo="+repo]
    seen=set()
    pulls={}
    revision=count=cursor=None
    while True:
        response=read(args+(["-f","cursor="+cursor] if cursor else []))
        repository=(response.get("data") or {}).get("repository") or {}
        branch=repository.get("defaultBranchRef") or {}
        head=(branch.get("target") or {}).get("oid","")
        if (response.get("errors") or repository.get("nameWithOwner","").casefold()!=binding["slug"].casefold()
                or branch.get("name")!=binding["branch"] or not SHA.fullmatch(head)):
            raise Refused("cannot pin open work and the registered default branch for iteration preparation")
        page=repository["pullRequests"]
        if (type(page["totalCount"])!=int or page["totalCount"]<0 or
                (revision and (revision!=head or count!=page["totalCount"]))):
            raise Refused("open work changed during iteration preparation")
        revision,count=head,page["totalCount"]
        for row in page["nodes"]:
            n=row["number"]
            if (type(n)!=int or n<1 or n in pulls or not SHA.fullmatch(row["headRefOid"])
                    or not SHA.fullmatch(row["baseRefOid"])):
                raise Refused("inconsistent open PR evidence")
            pulls[n]=row
        info=page["pageInfo"]
        if info["hasNextPage"] is False:
            break
        cursor=info["endCursor"]
        if info["hasNextPage"] is not True or not cursor or cursor in seen:
            raise Refused("incomplete open PR pagination")
        seen.add(cursor)
    if len(pulls)!=count:
        raise Refused("incomplete open PR inventory")
    return revision,[pulls[n] for n in sorted(pulls)]


def preparation_task(binding,scope,number,*,read=query,work=None):
    """Collect source revisions and the written criteria for one selected Task."""
    if number not in scope["tasks"] or scope["repository"]!=binding["slug"]:
        raise Refused("Task is outside the selected iteration")
    slug=binding["slug"]
    history=linked_pull_inventory(binding,number,read=read)
    task=read(["api",f"repos/{slug}/issues/{number}"])
    if task.get("node_id")!=history["node"] or task.get("number")!=number:
        raise Refused("Task identity changed during iteration preparation")
    expected=next(i for i in scope["items"] if i["issue"]==number)
    if task.get("state","").upper()!=history["state"] or history["state"]!=expected["state"]:
        raise Refused("Task state changed during iteration preparation")
    revision,open_pulls=work if work is not None else open_work(binding,read)
    heads={row["number"]:row["headRefOid"] for row in open_pulls}
    for pr in history["pulls"]:
        if (pr["state"]=="OPEN" and heads.get(pr["pr"])!=pr["head"]) or (pr["state"]!="OPEN" and pr["pr"] in heads):
            raise Refused("linked PR changed during iteration preparation")
    criteria=native("criteria.py")["parse"](task.get("body") or "")
    packet=dict(repository=slug,iteration=scope["iteration"],task=number,parent=expected["parent"],
                defaultBranch=binding["branch"],revision=revision,
                criteria=[dict(number=c["number"],text=c["text"]) for c in criteria],linkedPulls=history["pulls"],
                openPulls=open_pulls)
    return dict(packet,digest=hashlib.sha256(canonical(packet)).hexdigest())


def preparation_reviews(cfg,store,binding,selected,enabled,capacity,*,task=None,read=query,review=None,assess=None,
                        ready=task_readiness,feature_review=None,ownership=None,filing=None,feature_filing=None,conflict_review=None,publish=None,
                        split_filing=None):
    from .analyst import assess as assess_requirement
    from .broker import CapacityFull
    from .feature_review import feature_packet,review_feature
    from .feature_filing import file_feature_scope,FeatureScopeChanged
    from .prior_work import review_task
    from .planning_filing import file_missing_tasks,FilingScopeChanged
    from .iteration_conflicts import iteration_packet,review_iteration
    from .scope_reconciliation import reconcile_task,link_existing_owners
    from .task_links import owned_state
    from .sibling_hierarchy import transfer
    owned_state(cfg,store,binding,enabled)
    scope=iteration_scope(binding,selected,read=read)
    items={row["issue"]:row for row in scope["items"]}
    if task is not None and task not in scope["tasks"]:
        raise Refused("Task is outside the selected iteration")
    numbers=[task] if task is not None else scope["tasks"]
    done=binding["project"]["tracker"].get("doneStatus","Done")
    active=[n for n in numbers if items[n]["state"]!="CLOSED" and items[n]["status"]!=done]
    families=sorted({items[n]["parent"] for n in active if items[n]["parent"] in scope["requirements"]})
    if task is None:
        families=sorted(set(families)|{n for n in scope["requirements"] if items[n]["state"]!="CLOSED" and items[n]["status"]!=done})
    features={items[n]["parent"] for n in families if items[n]["parent"] in scope["features"]}
    if task is None:
        features.update(n for n in scope["features"] if n in scope["direct"] and items[n]["state"]!="CLOSED" and items[n]["status"]!=done)
    feature_results=[]
    coverage=[]
    evidence=[]
    waiting=[]
    errors=[]
    readiness=[]
    amendments=[]
    owner_links=[]
    packets=[]
    _,state=owned_state(cfg,store,binding,enabled)
    pending={r["task"]:key for key,r in state.get("scopeReconciliations",{}).items() if r["status"]=="pending"}
    recovering=set()
    for n in active:
        if n in pending:
            recovering.add(n)
            try:
                amendments.append(reconcile_task(cfg,store,binding,n,pending[n],enabled,read=read))
            except Exception as error:  # one malformed item never aborts the iteration
                errors.append(dict(issue=n,stage="scope-reconciliation",reason=str(error)))
    for n in families:
        try:
            split=state.get("requirementSplits",{}).get(str(n),{})
            if split.get("status") in {"filing","siblings-filed","transferring"}:
                groups=(split_filing or transfer)(cfg,store,binding,n,split["receipt"],enabled)
                coverage.append(dict(requirement=n,ready=False,next="verify-sibling-hierarchy",siblings=groups))
                continue
            previous=state.get("plannedTaskBatches",{}).get(str(n),{})
            if (previous.get("status")=="pending" and
                    state["stages"].get(f"{n}/requirement-review",[])[-1:]==[previous["receipt"]]):
                try:
                    filed=(filing or file_missing_tasks)(cfg,store,binding,n,previous["receipt"],enabled)
                except FilingScopeChanged:
                    pass  # Measure changed native scope before authorizing any further writes.
                else:
                    coverage.append(dict(requirement=n,ready=False,next="verify-filed-coverage",filedTasks=filed))
                    continue
            row=(assess or assess_requirement)(cfg,store,binding,n,enabled,capacity)
            compact={k:row[k] for k in ("requirement","ready","next","receipt","gaps","questionRoutes") if k in row}
            # A Requirement that exists is never split: a partition an assessment offers is not filed. One whose
            # siblings were already being filed when this rule came is finished above.
            if row.get("notes"):
                compact["notes"]=row["notes"]
            if row.get("taskProposals"):
                compact["filedTasks"]=(filing or file_missing_tasks)(cfg,store,binding,n,row["receipt"],enabled)
                compact["next"]="verify-filed-coverage"
            coverage.append(compact)
        except CapacityFull:
            waiting.append(dict(issue=n,stage="requirement-review"))
        except Exception as error:  # one malformed item never aborts the iteration
            errors.append(dict(issue=n,stage="requirement-review",reason=str(error)))
    work=None
    if active or features:
        try:
            work=open_work(binding,read)
        except Exception as error:  # a record that cannot be read is a gap, not an abort
            errors.extend(dict(issue=n,stage="prior-work-review",reason=str(error)) for n in active)
            errors.extend(dict(issue=n,stage="feature-coverage",reason=str(error)) for n in sorted(features))
    for n in sorted(features):
        if work is None:
            break
        try:
            previous=state.get("featureFilings",{}).get(str(n),{})
            if (previous.get("status")=="pending" and
                    state["stages"].get(f"{n}/requirement-review",[])[-1:]==[previous["receipt"]]):
                try:
                    filed=(feature_filing or file_feature_scope)(cfg,store,binding,previous["receipt"],enabled)
                except FeatureScopeChanged:
                    pass
                else:
                    feature_results.append(dict(feature=n,next="verify-filed-coverage",filedRequirements=filed))
                    continue
            packet=feature_packet(binding,n,work[0],read=read)
            row=(feature_review or review_feature)(cfg,store,binding,packet,enabled,capacity)
            measured={k:v for k,v in row.items() if k not in {"mappings","newRequirements"}}
            if row.get("newRequirements"):
                measured["filedRequirements"]=(feature_filing or file_feature_scope)(cfg,store,binding,row["receipt"],enabled)
                measured["next"]="verify-filed-coverage"
            if "mappings" in row:
                measured["coverage"]=[dict(statement=m["number"],owners=sorted({o["requirement"] for o in m["owners"]}),
                                           missing=m["missing"]) for m in row["mappings"]]
                if not measured["coverage"]:
                    errors.append(dict(issue=n,stage="feature-coverage",reason="Feature has no written outcome"))
            feature_results.append(measured)
        except CapacityFull:
            waiting.append(dict(issue=n,stage="feature-coverage"))
        except Exception as error:  # one malformed item never aborts the iteration
            errors.append(dict(issue=n,stage="feature-coverage",reason=str(error)))
    for n in active:
        if n in recovering:
            continue
        try:
            measured=ready(binding["root"],n)
            if measured["issue"]!=n or type(measured["ready"])!=bool or not isinstance(measured["gaps"],list):
                raise Refused("Task readiness evidence belongs to a different Task or is incomplete")
            readiness.append({k:measured[k] for k in ("issue","ready","gaps")})
        except Exception as error:  # a record that cannot be read is a gap, not an abort
            errors.append(dict(issue=n,stage="readiness",reason=str(error)))
        if work is None:
            continue
        try:
            packet=preparation_task(binding,scope,n,read=read,work=work)
            packets.append(packet)
            row=(review or review_task)(cfg,store,binding,packet,enabled,capacity)
        except CapacityFull:
            waiting.append(dict(issue=n,stage="prior-work-review"))
            continue
        except Exception as error:  # a record that cannot be read is a gap, not an abort
            errors.append(dict(issue=n,stage="prior-work-review",reason=str(error)))
            continue
        compact={k:v for k,v in row.items() if k!="criteria"}
        if "criteria" in row:
            criteria=[]
            for c in row["criteria"]:
                pulls=sorted({p["pr"] for p in c["inFlight"]})
                step={"delivered":"exclude-delivered-criterion","partial":"narrow-to-remaining-work",
                      "outstanding":"continue-existing-pr" if pulls else "retain-written-work",
                      "unresolved":"resolve-evidence-gap"}[c["status"]]
                criteria.append(dict(criterion=c["criterion"],status=c["status"],remaining=c["remaining"],next=step,pulls=pulls))
            compact["criteria"]=criteria
            statuses={c["status"] for c in criteria}
            if statuses=={"delivered"}:
                compact["next"]="verify-task-closure"
            elif "unresolved" in statuses:
                compact["next"]="resolve-evidence-gap"
            elif "delivered" in statuses or "partial" in statuses:
                compact["next"]="narrow-to-remaining-work"
            elif any(c["pulls"] for c in criteria):
                compact["next"]="reconcile-in-flight-ownership"
            else:
                compact["next"]="check-task-readiness"
            parent=items[n]["parent"]
            parent_clear=(parent in scope["bugs"] or any(r["requirement"]==parent and r["ready"] for r in coverage))
            previous_link=any(r["task"]==n for r in state.get("existingOwnerLinks",{}).values())
            if (previous_link or statuses.intersection({"partial","delivered"}) or any(c["pulls"] for c in criteria)) and items[n]["status"] in {"Todo","Planned"}:
                try:
                    owner_links.append((ownership or link_existing_owners)(cfg,store,binding,n,row["receipt"],enabled,read=read))
                except Exception as error:  # one malformed item never aborts the iteration
                    errors.append(dict(issue=n,stage="existing-ownership",reason=str(error)))
            if (compact["next"]=="narrow-to-remaining-work" and items[n]["status"] in {"Todo","Planned"} and parent_clear
                    and not any(g["issue"] in {n,parent} for g in scope["gaps"]) and not any(c["pulls"] for c in criteria)):
                try:
                    amendments.append(reconcile_task(cfg,store,binding,n,row["receipt"],enabled,read=read))
                except Exception as error:  # one malformed item never aborts the iteration
                    errors.append(dict(issue=n,stage="scope-reconciliation",reason=str(error)))
        evidence.append(compact)
    gaps=scope["gaps"] if task is None else [g for g in scope["gaps"] if g["issue"] in {*families,task}]
    delivered={r["task"] for r in evidence if r.get("next")=="verify-task-closure"}
    remaining=[p for p in packets if p.get("task") not in delivered]
    conflicts=dict(ready=False,next="await-task-scope")
    if task is None:
        if len(set(active)-delivered)<2:
            conflicts=dict(ready=True,gaps=[])
        elif (work and not gaps and len(packets)==len(active) and len(evidence)==len(active)
              and all("criteria" in r and r["next"] not in {"resolve-evidence-gap","narrow-to-remaining-work"} for r in evidence)):
            try:
                packet=iteration_packet(binding,scope,remaining,work[0],read=read)
                conflicts=(conflict_review or review_iteration)(cfg,store,binding,packet,enabled,capacity)
            except CapacityFull:
                waiting.append(dict(iteration=scope["iteration"],stage="iteration-conflict-review"))
            except Exception as error:  # a record that cannot be read is a gap, not an abort
                errors.append(dict(iteration=scope["iteration"],stage="iteration-conflict-review",reason=str(error)))
    else:
        conflicts=dict(ready=False,next="run-full-iteration-before-publication")
    result=dict(iteration=scope["iteration"],scopeGaps=gaps,features=feature_results,requirements=coverage,
                priorWork=evidence,taskReadiness=readiness,amendments=amendments,existingOwners=owner_links,
                evidenceGaps=errors,awaitingCapacity=waiting,conflicts=conflicts,excludedDelivered=sorted(delivered),
                finishedTasks=sorted(set(numbers)-set(active)))
    if task is None:
        from .iteration_publication import publish_iteration
        try:
            result["publication"]=(publish or publish_iteration)(cfg,store,binding,scope,result,packets,enabled,read=read)
        except Exception as error:  # one malformed item never aborts the iteration
            result["publication"]=dict(ready=False,next="reconcile-planned-publication",reason=str(error))
    return result
