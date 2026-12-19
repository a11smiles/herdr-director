"""Check a proposed sibling hierarchy against the complete observed Requirement."""
import json
from pathlib import Path

from .dispatch import Refused
from .iteration_fit import dependency_fit
from .journal import Conflict, turns
from .plans import read_plan
from .requirement_context import requirement_context,written_scope
from .task_links import owned_state,requirement_lock


def check_partition(context,report,criteria,outcomes,oversized):
    if len(outcomes)<2 and not oversized:
        raise Refused("no measured reason to split this Requirement")
    groups=report["requirementSplit"]
    if not isinstance(groups,list) or len(groups)<2:
        raise Refused("a Requirement split needs at least two sibling outcomes")
    tasks={r["number"]:r for r in context["tasks"]}
    criterion_owner={}
    task_owner={}
    supporting=set()
    names=set()
    for index,row in enumerate(groups):
        if not isinstance(row,dict) or set(row)-{"supports"}!={"outcome","criteria","tasks"}:
            raise Refused("each split sibling needs an outcome, criteria and direct Tasks")
        name=row["outcome"]
        if (not isinstance(name,str) or not name.strip() or len(name.splitlines())!=1
                or name.strip().casefold() in names):
            raise Refused("each split sibling needs a distinct observable outcome")
        names.add(name.strip().casefold())
        for field,inventory,owners,label in (("criteria",criteria,criterion_owner,"criterion"),("tasks",tasks,task_owner,"Task")):
            members=row[field]
            if not isinstance(members,list) or (field=="criteria" and not members and not row.get("supports")):
                raise Refused(f"invalid {label} assignment in Requirement split")
            for n in members:
                if type(n)!=int or n not in inventory or n in owners:
                    raise Refused(f"unknown or repeated {label} in Requirement split")
                owners[n]=index
        if len(row["tasks"])>10:
            raise Refused("a proposed sibling exceeds ten direct Tasks")
        if "supports" in row:
            refs=row["supports"]
            if row["criteria"] or not isinstance(refs,list) or not refs:
                raise Refused("a supporting sibling needs existing Task criteria for its distinct outcome")
            for ref in refs:
                if not isinstance(ref,dict) or set(ref)!={"original","task","criterion"} or any(type(v)!=int for v in ref.values()):
                    raise Refused("supporting scope must cite a written Task criterion and its original Requirement criterion")
                n,t,k=ref["original"],ref["task"],ref["criterion"]
                if (n not in criteria or t not in row["tasks"] or not 1<=k<=len(tasks[t]["criteria"]) or
                        (n,t,k) in supporting or not any((r["task"],r["criterion"])==(t,k)
                        for r in criteria[n]["implementation"]+criteria[n]["verification"])):
                    raise Refused("a supporting sibling cited an unowned or unrelated Task criterion")
                if tasks[t]["criteria"][k-1] in context["requirement"]["criteria"]:
                    raise Refused("supporting work cannot duplicate an original delivery criterion")
                supporting.add((n,t,k))
    if criterion_owner.keys()!=criteria.keys() or task_owner.keys()!=tasks.keys():
        raise Refused("assign every original criterion and every direct Task exactly once")
    if len(outcomes)>1 and names!={s.strip().casefold() for s in outcomes}:
        raise Refused("each independently observed outcome needs its named sibling")
    for n,row in criteria.items():
        for role in ("implementation","verification"):
            refs=row[role]
            if refs and not any(task_owner[r["task"]]==criterion_owner[n] for r in refs) and not row.get("existing",{}).get(role):
                raise Refused("a criterion must keep its direct implementation and verification Tasks")
            for ref in refs:
                if task_owner[ref["task"]]!=criterion_owner[n] and (n,ref["task"],ref.get("criterion")) not in supporting:
                    raise Refused("a criterion lost its supporting Task scope in the proposed split")
    for n,task in tasks.items():
        for edge in task.get("dependencies",[]):
            if edge["rule"]=="same-parent-peer" and edge["repository"].casefold()==context["repository"].casefold():
                if task_owner.get(edge["number"])!=task_owner[n]:
                    raise Refused("the proposed hierarchy would invalidate a native Task prerequisite")
    capacity=context.get("capacity")
    if capacity:
        retained=ordered_groups(context,groups)[0]
        workload=dependency_fit(context["repository"],[tasks[n] for n in retained["tasks"]])
        if (workload["longestKnownMinutes"] or 0)>capacity["durationDays"]*24*60:
            raise Refused("the retained sibling exceeds its measured iteration duration")
    return dict(feature=context["feature"]["number"],source=context["requirement"]["number"],
                digest=context["digest"],groups=groups)


def ordered_groups(context,groups):
    misplaced=set(context.get("size",{}).get("otherIteration",[]))
    return sorted(groups,key=lambda g:(not g["criteria"],bool(misplaced.intersection(g["tasks"])),
                                        min(g["criteria"]) if g["criteria"] else min(g["tasks"])))


def sibling_scopes(context,partition):
    """Retain an already aligned group where possible; copy each sibling's original criteria."""
    source=context["requirement"]
    result=[]
    for group in ordered_groups(context,partition["groups"]):
        indices=sorted(group["criteria"])
        original=[source["criteria"][n-1] for n in indices]
        references=", ".join(map(str,indices))
        if not indices:
            tasks={r["number"]:r for r in context["tasks"]}
            refs=group["supports"]
            original=[tasks[r["task"]]["criteria"][r["criterion"]-1] for r in refs]
            references=", ".join(f"{r['original']} (Task #{r['task']} criterion {r['criterion']})" for r in refs)
        title=group["outcome"].strip()
        acceptance="\n".join(f"- [ ] {i}. {text}" for i,text in enumerate(original,1))
        scope=(f"### Outcome\n\n{title}\n\n### Acceptance criteria\n\n{acceptance}\n\n### Context\n\n"
               f"- Parent: #{partition['feature']}\n- Source: Requirement #{source['number']}, "
               f"original criteria {references}.\n")
        parsed=written_scope(dict(number=source["number"],state="open",title=title,body=scope))
        if parsed["criteria"]!=original or parsed["outcomes"]!=[title]:
            raise Refused("a proposed sibling body changed the original acceptance text")
        result.append(dict(existing=source["number"] if not result else None,title=title,body=scope,
                           originalCriteria=indices,tasks=sorted(group["tasks"]),
                           **({"supports":group["supports"]} if not indices else {})))
    return result


def signed_siblings(cfg,store,binding,receipt,enabled,observe=requirement_context):
    from .requirement_review import evaluate
    _,state=owned_state(cfg,store,binding,enabled)
    action=state["actions"].get(receipt,{})
    source=action.get("issue")
    def guard(live):
        if (action.get("stage")!="requirement-review" or action.get("planningSubject") or
                action.get("status")!="settled" or action.get("disposition")!="approved" or
                live["epoch"]!=state["epoch"] or live.get("retirement") or
                live["stages"].get(f"{source}/requirement-review",[])[-1:]!=[receipt]):
            raise Refused("sibling filing requires the current settled Requirement assessment")
    guard(state)
    archive=Path(cfg["witness"]).with_suffix(".requirement-evidence")
    packet=json.loads(read_plan(archive,action["evidence"]))
    context=packet["context"]
    report=json.loads(read_plan(archive,action["assessment"]))
    if (context["repository"]!=binding["slug"] or context["requirement"]["number"]!=source or
            action["contextDigest"]!=context["digest"] or packet["head"]!=action["inputHead"] or
            observe(binding,source)["digest"]!=context["digest"]):
        raise Refused("native Requirement changed before filing its siblings")
    # Source citations were verified at settlement against the recorded default branch revision.
    result=evaluate(context,report,lambda ref:None,split_sources=packet.get("splitSources",[]))
    partition=result.get("requirementSplit")
    if not partition or result.get("questionRoutes") or any(g["issue"]!=source for g in result["gaps"]):
        raise Refused("the signed assessment has no actionable sibling partition")
    for gap in result["gaps"]:
        if not (gap["reason"]=="split independent outcomes" or gap["reason"].startswith(
                ("Requirement sizing failed (","Iteration has ","Recorded sequential work on "))):
            raise Refused("the signed assessment has unresolved coverage outside the Requirement split")
    return context,partition["siblings"],guard


def file_siblings(cfg,store,binding,parent,receipt,enabled,*,observe=requirement_context,checkout=None,write=None,
                  children=None,ownership=None):
    from .debt_filing import file_native,requirement_children,sibling_criteria
    from .issue_ownership import check_ownership
    from .pull_review import review_checkout
    from .train_source import git
    checkout=checkout or review_checkout
    write=write or file_native
    children=children or requirement_children
    ownership=ownership or check_ownership
    with requirement_lock(cfg,f"planning-{parent}"):
        context,scopes,guard=signed_siblings(cfg,store,binding,receipt,enabled,observe)
        feature=context["feature"]["number"]
        if context["requirement"]["number"]!=parent:
            raise Refused("sibling filing belongs to a different source Requirement")
        def live():
            tip,state=owned_state(cfg,store,binding,enabled)
            guard(state)
            return tip,state
        def checkpoint(status,numbers):
            for _ in turns(store, 8):
                tip,state=live()
                entries=state.setdefault("requirementSplits",{})
                previous=entries.get(str(parent),{})
                if previous and previous["receipt"]!=receipt and previous["status"]!="complete":
                    raise Refused("reconcile the earlier sibling filing before replacing its hierarchy")
                entry=dict(receipt=receipt,status=status,numbers=numbers,tasks=sorted(t["number"] for t in context["tasks"]))
                if entry==previous:
                    return
                entries[str(parent)]=entry
                try:
                    store.append(tip,state)
                    return
                except Conflict:
                    continue
            raise Conflict("sibling filing needs journal reconciliation")
        with checkout(binding) as source:
            _,state=live()
            action=state["actions"][receipt]
            source=pinned_writer(source,action["inputHead"],git)
            previous=state.get("requirementSplits",{}).get(str(parent),{})
            known=previous.get("numbers",[]) if previous.get("receipt")==receipt else []
            def matches(row):
                criteria=sibling_criteria(row["body"])
                found=[r for r in children(binding,feature) if r["number"]!=parent and sibling_criteria(r["body"])==criteria]
                if "debt" in context["filing"]["labels"] and any(
                        "debt" not in {label["name"] for label in r.get("labels",[])} for r in found):
                    raise Refused("matching sibling lacks the debt classification required for placement")
                return found
            for row in scopes[1:]:
                spec=dict(context["filing"],tasks=row["tasks"])
                current=matches(row)
                if len(current)>1 or current and current[0]["title"]!=row["title"]:
                    raise Refused("sibling acceptance criteria already have a different delivery owner")
                ownership(binding,"Requirement",feature,row)
                write(source,receipt,spec,"Requirement",feature,row,planning=True,check_only=True)
            numbers=[]
            for i,row in enumerate(scopes[1:]):
                current=matches(row)
                if i<len(known):
                    if [r["number"] for r in current]!=[known[i]]:
                        raise Refused("a previously filed sibling needs native scope readback")
                    numbers.append(known[i])
                    continue
                checkpoint("filing",numbers)
                if observe(binding,parent)["digest"]!=context["digest"]:
                    raise Refused("source Requirement changed during sibling filing")
                spec=dict(context["filing"],tasks=row["tasks"])
                n=write(source,receipt,spec,"Requirement",feature,row,planning=True)
                if [r["number"] for r in matches(row)]!=[n]:
                    raise Refused("sibling creation requires native parent and acceptance readback")
                numbers.append(n)
                checkpoint("filing",numbers)
            checkpoint("siblings-filed",numbers)
            return [dict(requirement=n,tasks=r["tasks"],originalCriteria=r["originalCriteria"],
                         **({"supports":r["supports"]} if "supports" in r else {}))
                    for n,r in zip([parent]+numbers,scopes)]


def pinned_writer(source,revision,git):
    """Recover the already reviewed writer in its disposable default-branch clone."""
    if git(source["root"],"rev-parse","HEAD")==revision:
        return source
    from .config import project_binding
    git(source["root"],"merge-base","--is-ancestor",revision,"HEAD")
    git(source["root"],"checkout","--detach",revision)
    pinned=project_binding(source["root"])
    if (pinned["slug"],pinned["branch"])!=(source["slug"],source["branch"]):
        raise Refused("pinned split writer belongs to a different project")
    return pinned
