"""Preserve an observed compound Task's original scope across native tracker edits."""
import json

from .dispatch import Refused
from .plans import read_plan
from .tracker import query


def task_sources(state,history,archive):
    sources={}
    for receipt in history:
        action=state["actions"][receipt]
        if not action.get("assessment"):
            continue
        report=json.loads(read_plan(archive,action["assessment"]))
        original=json.loads(read_plan(archive,action["evidence"]))["context"]
        tasks={row["number"]:row for row in original["tasks"]}
        for row in report["outcomes"]:
            issue=row["issue"]
            if issue not in tasks or issue in sources or len(row["results"])<2:
                continue
            task=tasks[issue]
            sources[issue]=dict(receipt=receipt,issue=issue,criteria=task["criteria"],outcomes=row["results"],
                                dependencies=task.get("dependencies",[]),
                                siblingDependencies={str(n):r.get("dependencies",[]) for n,r in tasks.items() if n!=issue})
    return list(sources.values())


def current_sources(sources,context,binding,read=query):
    present={row["number"] for row in context["tasks"]}
    current=[]
    for source in sources:
        if source["issue"] in present:
            current.append(source)
            continue
        n=source["issue"]
        path=f"repos/{binding['slug']}/issues/{n}"
        row=read(["api",path])
        if (row.get("number")!=n or row.get("url","").casefold()!=("https://api.github.com/"+path).casefold()
                or (row.get("type") or {}).get("name")!="Task" or row.get("state") not in {"open","closed"}):
            raise Refused(f"cannot verify the former aggregate Task #{n}")
        current.append(dict(source,retired=row["state"]=="closed"))
    return current


def peers(edges,slug):
    return {row["number"] for row in edges if row["repository"].casefold()==slug.casefold()
            and row["rule"] in {"question","same-parent-peer"}}


SINGLE="each original outcome needs a distinct single-outcome delivery Task and verification evidence"


def assignment_gap(source,row,tasks,outcomes,slug):
    issue=source["issue"]
    if not isinstance(row,dict) or set(row)!={"issue","receipt","owners"} or row["receipt"]!=source["receipt"]:
        return "missing split assignment for the original assessment"
    owners=row["owners"]
    count=len(source["outcomes"])
    if not isinstance(owners,list) or len(owners)!=count:
        return "each original outcome needs one delivery Task"
    used=set()
    results=set()
    covered=set()
    transferred=set()
    original=peers(source["dependencies"],slug)
    for owner in owners:
        if not isinstance(owner,dict) or set(owner)!={"outcome","task","criteria","evidence"}:
            return "split owner needs an original outcome, delivery Task, criteria and evidence"
        n,index=owner["task"],owner["outcome"]
        if (type(n)!=int or n not in tasks or n in used or type(index)!=int or not 1<=index<=count
                or index in results or len(outcomes[n]["results"])!=1 or not isinstance(owner["evidence"],str)
                or not owner["evidence"].strip()):
            return SINGLE
        used.add(n)
        results.add(index)
        if not isinstance(owner["criteria"],list) or not owner["criteria"]:
            return f"delivery Task #{n} needs a written criterion for its assigned outcome"
        for ref in owner["criteria"]:
            if not isinstance(ref,dict) or set(ref)!={"original","target"}:
                return f"invalid written criterion mapping on Task #{n}"
            old,new=ref["original"],ref["target"]
            if (type(old)!=int or type(new)!=int or not 1<=old<=len(source["criteria"])
                    or not 1<=new<=len(tasks[n]["criteria"])):
                return f"criterion mapping on Task #{n} refers to a missing criterion"
            covered.add(old)
        prior=peers(source.get("siblingDependencies",{}).get(str(n),[]),slug)
        current=peers(tasks[n]["dependencies"],slug)
        added=current-original-prior
        if added:
            return f"Task #{n} gained an unverified prerequisite #{min(added)} during the split"
        transferred.update(current & original)
    if covered!=set(range(1,len(source["criteria"])+1)):
        return "an original written criterion has no delivery owner"
    missing=original-set(transferred)
    if missing:
        return f"original prerequisite #{min(missing)} has no delivery owner"
    if issue not in tasks and source.get("retired") is not True:
        return f"former aggregate Task #{issue} has moved while open; verify its native placement before treating it as retired"
    return None


def split_gaps(sources,assignments,tasks,outcomes,slug):
    if not isinstance(assignments,list):
        raise Refused("invalid split assignment list")
    indexed={}
    expected={s["issue"] for s in sources}
    for row in assignments:
        n=row.get("issue") if isinstance(row,dict) else None
        if type(n)!=int or n in indexed or n not in expected:
            raise Refused("split assignment must identify one observed compound Task")
        indexed[n]=row
    gaps=[]
    for source in sources:
        held=tasks.get(source["issue"])
        if (source["issue"] not in indexed and held and held.get("state")!="closed"
                and held.get("criteria")==source["criteria"]):
            # The compound Task is still there as it was written: an existing Task keeps its shape, so no split
            # happened and none needs an assignment. A split that did happen is assigned by the analyst's report.
            continue
        reason=assignment_gap(source,indexed.get(source["issue"]),tasks,outcomes,slug)
        if reason:
            gaps.append(dict(issue=source["issue"],reason=reason))
    return gaps
