"""Review written Task commitments once for the whole selected iteration."""
import hashlib
from graphlib import CycleError,TopologicalSorter

from .authority import canonical
from .blockers import blocker_report
from .dispatch import Refused
from .prior_work import planning_review
from .requirement_review import scope_conflicts
from .tracker import query


BRIEF="""Acknowledge with process-worker ack. Inspect the iteration's packet.json in your read-only grant.
Compare the written Task criteria including Tasks under different parents. Report only actual contradictions,
duplicate delivery ownership, or conflicting ordering commitments. A verification Task checking a developer's
result is complementary. A different-type or different-parent relationship cannot block a Task. An open PR
or a later iteration alone establishes no dependency. Only native permitted edges can establish a tracker
prerequisite. Do not propose new work or modify issues. Submit process-worker settle approved with a JSON
file containing exactly digest (copied from the packet) and conflicts. An empty array means no conflict.
Each conflict is {kind,reason,citations}, kind one of contradiction, duplicate-owner, dependency-conflict.
Identify both affected Tasks using {issue,criterion,quote} for each, quoting exact current written criteria.
Keep transport status out of the assessment."""


def iteration_packet(binding,scope,tasks,revision,*,read=query):
    rows=[]
    for task in tasks:
        n=task["task"]
        edges=blocker_report(binding,n,read=read)["relationships"]
        rows.append(dict(number=n,parent=task["parent"],criteria=[r["text"] for r in task["criteria"]],
                         prerequisites=sorted(r["number"] for r in edges if r["rule"]=="same-parent-peer"
                         and r["repository"].casefold()==binding["slug"].casefold() and r["state"]=="open")))
    rows.sort(key=lambda r:r["number"])
    if len(rows)<2 or len({r["number"] for r in rows})!=len(rows):
        raise Refused("iteration conflict assessment needs distinct active Tasks")
    identity=hashlib.sha256(canonical([binding["slug"],scope["project"],scope["iteration"]])).hexdigest()
    packet=dict(repository=binding["slug"],iteration=scope["iteration"],iterationKey=identity,tasks=rows)
    return dict(packet,anchor=min(r["parent"] for r in rows),revision=revision,digest=hashlib.sha256(canonical(packet)).hexdigest())


def ordered_gaps(packet):
    tasks={r["number"]:r for r in packet["tasks"]}
    graph={n:set(r["prerequisites"]).intersection(tasks) for n,r in tasks.items()}
    gaps=[]
    def reachable(edges,start):
        seen=set()
        pending=[start]
        while pending:
            n=pending.pop()
            if n not in seen:
                seen.add(n)
                pending.extend(edges[n]-seen)
        return seen
    while graph:
        try:
            list(TopologicalSorter(graph).static_order())
            break
        except CycleError as error:
            cycle=error.args[1]
            reverse={n:set() for n in graph}
            for n,parents in graph.items():
                for parent in parents:
                    reverse[parent].add(n)
            members=sorted(reachable(graph,cycle[0])&reachable(reverse,cycle[0]))
            gaps.append(dict(issues=members,reason="Native prerequisite cycle",path=cycle))
            graph={n:edges-set(members) for n,edges in graph.items() if n not in members}
    return gaps


def verified_conflicts(packet,action,report,disposition):
    if (disposition!="approved" or not isinstance(report,dict) or set(report)!={"digest","conflicts"}
            or report["digest"]!=packet["digest"] or action["issue"]!=packet["anchor"]
            or action.get("planningSubject")!="anchor" or action["contextDigest"]!=packet["digest"]
            or action["inputHead"]!=packet["revision"]):
        raise Refused("iteration conflict assessment differs from its signed assignment")
    tasks={r["number"]:r for r in packet["tasks"]}
    gaps=scope_conflicts(tasks,report["conflicts"],tasks)
    if any(len(r["affected"])<2 for r in gaps):
        raise Refused("iteration conflict must identify distinct affected Tasks")
    return gaps


def review_iteration(cfg,store,binding,packet,enabled,capacity,**options):
    gaps=ordered_gaps(packet)
    if gaps:
        return dict(ready=False,next="resolve-native-cycle",gaps=gaps)
    result=planning_review(cfg,store,binding,packet,enabled,capacity,subject="anchor",stage="iteration-conflict-review",
                           archive_name="requirement-evidence",brief=BRIEF,report_fields=("conflicts",),**options)
    if "conflicts" not in result:
        return dict(result,ready=False)
    tasks={r["number"]:r for r in packet["tasks"]}
    found=scope_conflicts(tasks,result.pop("conflicts"),tasks)
    return dict(result,ready=not found,gaps=found)
