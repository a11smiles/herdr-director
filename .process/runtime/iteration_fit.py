"""Measure iteration room in the project's configured unit, one open assigned Task per slot (a closed or Done Task holds none)."""
import re
import threading
from graphlib import CycleError,TopologicalSorter

from .dispatch import Refused
from .iteration_limits import TASKS,LimitError,for_project
from .requirement_size import collection
from .tracker import query


CAPACITY="""query($project:ID!,$field:String!,$status:String!,$after:String){node(id:$project){... on ProjectV2{
  id schedule:field(name:$field){... on ProjectV2IterationField{configuration{
    iterations{id duration} completedIterations{id duration}}}}
  items(first:100,after:$after){totalCount pageInfo{hasNextPage endCursor} nodes{
    id iteration:fieldValueByName(name:$field){... on ProjectV2ItemFieldIterationValue{iterationId}}
    status:fieldValueByName(name:$status){... on ProjectV2ItemFieldSingleSelectValue{name}}
    content{__typename ... on Issue{number state repository{nameWithOwner} issueType{name}}}}}}}}"""


def shared(binding,read):
    """`read` that gives the board's pages to every Requirement measured in one selection pass after the first to read them."""
    from .pass_reads import once
    def ask(argv):
        return once("board",binding,tuple(argv),read,lambda:read(argv))
    return ask


def page_arguments(tracker,project,after):
    args=["api","graphql","-f","query="+CAPACITY,"-f","project="+project,"-f","field="+tracker["iterationField"],
          "-f","status="+tracker["statusField"]]
    return args+(["-f","after="+after] if after else [])


def warm_board(binding,read):
    """Start reading the board's pages for the Requirements of this selection pass, beside whatever the first Requirement
    measures meanwhile; its pages are the ones iteration_capacity asks for, so it finds them in hand. Once for each pass."""
    from .pass_reads import ACTIVE,once
    if not ACTIVE[0] or read is not query:
        return
    def scan():
        try:
            reader=shared(binding,read)
            tracker=binding["project"]["tracker"]
            project=reader(["project","view",str(tracker["number"]),"--owner",tracker["owner"],"--format","json"])["id"]
            after=None
            while True:
                response=reader(page_arguments(tracker,project,after))
                items=response["data"]["node"]["items"]["pageInfo"]
                if not items["hasNextPage"]:
                    break
                after=items["endCursor"]
        except Exception:
            pass   # iteration_capacity reads what is missing, and meets what failed
    once("board-warm",binding,0,query,lambda:threading.Thread(target=scan,daemon=True).start())


def iteration_capacity(binding,iteration,tasks,read):
    read=shared(binding,read)
    tracker=binding["project"]["tracker"]
    try:
        limit=for_project(binding)[TASKS]
    except LimitError as error:
        raise Refused(error.reason) from None
    if type(limit)!=int or limit<1:
        raise Refused("invalid registered iteration Task cap")
    done=str(tracker.get("doneStatus","Done")).casefold()
    project=read(["project","view",str(tracker["number"]),"--owner",tracker["owner"],"--format","json"])["id"]
    durations=set()
    def page(after=None):
        response=read(page_arguments(tracker,project,after))
        node=(response.get("data") or {}).get("node") or {}
        if response.get("errors") or node.get("id")!=project:
            raise Refused("incomplete iteration capacity inventory")
        config=(node.get("schedule") or {}).get("configuration") or {}
        matches=[r["duration"] for r in [*config.get("iterations",[]),*config.get("completedIterations",[])] if r["id"]==iteration]
        if len(matches)!=1 or type(matches[0])!=int or matches[0]<1:
            raise Refused("cannot verify the duration of the assigned iteration")
        durations.add(matches[0])
        if len(durations)!=1:
            raise Refused("iteration duration changed during capacity measurement")
        return node["items"]
    assigned,finished_keys=set(),set()
    for row in collection(page(),page):
        if (row["iteration"] or {}).get("iterationId")!=iteration:
            continue
        issue=row["content"]
        if issue is None:
            # A draft or an item the token cannot read is no Task to count: dirty board data never stops a review.
            continue
        finished=issue.get("state")=="CLOSED" or str((row.get("status") or {}).get("name") or "").casefold()==done
        if issue["__typename"]=="Issue" and (issue["issueType"] or {}).get("name")=="Task":
            key=(issue["repository"]["nameWithOwner"].casefold(),issue["number"])
            if finished:
                finished_keys.add(key)
                continue
            # A Task listed twice on the board counts once.
            assigned.add(key)
    additional=sorted(n for n in tasks if (binding["slug"].casefold(),n) not in assigned|finished_keys)
    room=max(0,limit-len(assigned))
    return dict(iteration=iteration,durationDays=durations.pop(),limit=limit,assigned=len(assigned),availableSlots=room,
                additionalTasks=additional,fits=len(additional)<=room)


def task_budget(sections):
    rows=[m.group(1).strip() for text in sections for m in re.finditer(
        r"^[ \t]*(?:[-*][ \t]+)?Budget:[ \t]*(.*)$",text,re.I|re.M)]
    if len(rows)!=1:
        return dict(status="missing" if not rows else "ambiguous",observations=rows)
    value=rows[0]
    if re.search(r"\bunmeasured\b",value,re.I):
        return dict(status="unmeasured",observation=value)
    match=re.match(r"^(\d+)[ \t]*(?:minutes?|mins?|m)\b",value,re.I)
    if match and int(match[1])>0:
        return dict(status="reported",minutes=int(match[1]),observation=value)
    return dict(status="described",observation=value)


def dependency_fit(slug,tasks):
    open_tasks={row["number"]:row for row in tasks if row["state"]=="open"}
    graph={}
    minutes={}
    for n,task in sorted(open_tasks.items()):
        graph[n]=sorted({r["number"] for r in task["dependencies"] if r["rule"]=="same-parent-peer"
                         and r["state"]=="open" and r["repository"].casefold()==slug.casefold() and r["number"] in open_tasks})
        minutes[n]=task["budget"].get("minutes")
    unknown=sorted(n for n in minutes if minutes[n] is None)
    result=dict(unknown=unknown,totalMinutes=None if unknown else sum(minutes.values()))
    try:
        order=list(TopologicalSorter(graph).static_order())
    except CycleError as error:
        return dict(result,cycle=error.args[1],longestKnownChain=[],longestKnownMinutes=None)
    paths={}
    for n in order:
        if minutes[n] is not None:
            duration,path=max((paths[p] for p in graph[n] if p in paths),default=(0,[]))
            paths[n]=(duration+minutes[n],path+[n])
    duration,path=max(paths.values(),default=(None if unknown else 0,[]))
    return dict(result,cycle=[],longestKnownChain=path,longestKnownMinutes=duration)
