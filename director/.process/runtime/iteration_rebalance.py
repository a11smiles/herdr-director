"""Pour the open work of an overfull iteration into the iterations after it, like cups that overflow into the next.

`process-broker rebalance-iterations --chain A,B,C [--chain D,E,F] [--apply]` is a one-off, re-runnable operator
command for a project whose iterations hold more open work than the limits of runtime/iteration_limits allow. It
reads the whole board once, plans, prints the plan and changes nothing; with --apply it then performs exactly that
plan. A chain names an iteration (its first) to drain and the iterations after it that take the overflow, in order.

For each chain, in the order given:

* the units are the open Requirements and Bugs (a Bug counts as a Requirement) currently in the chain's first
  iteration, each with all of its open child Tasks. A unit moves whole: its Requirement and every open Task end in the
  same iteration. Done and closed work never moves, and neither does a Feature or a Question. An open Task of the first
  iteration whose Requirement is not a unit of it (the Requirement is elsewhere, closed or missing) is left alone and
  reported;
* a unit that is started stays in the first iteration whatever the limits: its Requirement or any of its Tasks has a
  status other than Todo or Planned (or none), an open pull request, or a seat in the journal;
* the other units are ordered so that a unit never lands in an earlier iteration than a Requirement it is blocked by
  (dependency order), then work that is not `debt` before `debt`, with `stream:security` first within each, then by
  ascending issue number (the board's own order is not readable through the API);
* they are poured in that order into the first iteration until the next unit would take it past either limit (open
  Requirements, open Tasks; started units and other open work already in the iteration count first), then into the
  second, then the third; a cup is never revisited and nothing is spread evenly. What does not fit in the last
  iteration stays there and is reported as over the limit. Nothing goes to the backlog and no iteration outside the
  chain is touched except a stray open Task of a moved Requirement, which joins its Requirement.

The plan is a pure function of the board and the journal, units are written in plan order (a unit's Tasks first, its
Requirement last), and an item already in its iteration is not written again: an interrupted run, started again,
plans the same final state and finishes it. After the writes the board is read again and every moved item must show
its planned iteration."""
import heapq
import json
import sys
from collections import Counter

from .dispatch import Refused
from .iteration_limits import REQUIREMENTS,TASKS

QUERY="""query($project:ID!,$field:String!,$iteration:String!,$cursor:String){node(id:$project){... on ProjectV2{
  iterationField:field(name:$iteration){__typename ... on ProjectV2IterationField{id configuration{
    iterations{id title startDate duration} completedIterations{id title startDate duration}}}}
  items(first:100,after:$cursor){totalCount pageInfo{hasNextPage endCursor} nodes{
    id isArchived
    content{__typename ... on Issue{number state repository{nameWithOwner} issueType{name}
      labels(first:30){totalCount nodes{name}}
      parent{number repository{nameWithOwner}}
      blockedBy(first:30){totalCount nodes{number repository{nameWithOwner}}}
      closedByPullRequestsReferences(first:5,includeClosedPrs:false){totalCount nodes{state}}}}
    status:fieldValueByName(name:$field){... on ProjectV2ItemFieldSingleSelectValue{name}}
    iteration:fieldValueByName(name:$iteration){... on ProjectV2ItemFieldIterationValue{iterationId title}}
  }}}}}"""
SET_ITERATION="""mutation($project:ID!,$item:ID!,$field:ID!,$iteration:String!){updateProjectV2ItemFieldValue(input:{
  projectId:$project,itemId:$item,fieldId:$field,value:{iterationId:$iteration}}){projectV2Item{id}}}"""
UNIT_KINDS=("Requirement","Bug")
NOT_STARTED=("todo","planned")  # the statuses of work nobody has begun (tracker.py STARTABLE); none is not started either
FINISHED_STAGES={"complete","done"}


def nodes_of(connection):
    """The nodes of a GraphQL connection, which must have been read whole."""
    nodes=(connection or {}).get("nodes")
    if not isinstance(nodes,list) or (connection or {}).get("totalCount")!=len(nodes):
        raise Refused("incomplete relation inventory on the board")
    return nodes


def snapshot(binding,read):
    """(the Project's id, the board's issues of this repository as {number: item}, the Iteration field) from one
    complete read: a page that is partial, a count that moves or a duplicate is Refused (tracker.project_items)."""
    from .tracker import project_items
    field=binding["project"]["tracker"].get("iterationField","Iteration")
    project,_,rows,metadata=project_items(binding,QUERY,read,["-f","iteration="+field])
    if not isinstance(metadata,dict) or metadata.get("__typename")!="ProjectV2IterationField":
        raise Refused("Project iteration field missing")
    items={}
    for row in rows:
        issue=row["content"]
        number=issue["number"]
        if number in items:
            raise Refused("duplicate issue in the Project inventory")
        parent=issue.get("parent")
        slug=binding["slug"].casefold()
        items[number]=dict(
            number=number,item=row["id"],kind=(issue.get("issueType") or {}).get("name"),state=issue["state"],
            status=(row["status"] or {}).get("name"),iteration=(row["iteration"] or {}).get("title"),
            labels={node["name"] for node in nodes_of(issue.get("labels"))},
            parent=parent["number"] if parent and parent["repository"]["nameWithOwner"].casefold()==slug else None,
            blockers=sorted(node["number"] for node in nodes_of(issue.get("blockedBy"))
                            if node["repository"]["nameWithOwner"].casefold()==slug),
            pull=any(node["state"]=="OPEN" for node in nodes_of(issue.get("closedByPullRequestsReferences"))))
    return project,items,metadata


def claimed_issues(state):
    """The issue numbers the journal holds a seat for: a registered Task of this epoch that is not finished, and the
    issue of any action not yet settled."""
    found=set()
    for key,task in (state.get("tasks") or {}).items():
        if "slotEpoch" in task and task.get("stage") not in FINISHED_STAGES and str(key).isdigit():
            found.add(int(key))
    for action in (state.get("actions") or {}).values():
        if type(action.get("issue")) is int and action.get("status") not in {"settled","released","failed"}:
            found.add(action["issue"])
    return found


def is_open(item,done):
    return item["state"]!="CLOSED" and str(item["status"] or "").casefold()!=done.casefold()


def order_of(field):
    """{title: (rank, iteration id)}: the project's iterations, completed ones included, by start date."""
    config=field["configuration"]
    every=sorted([*config["iterations"],*config["completedIterations"]],key=lambda row:(row["startDate"],row["title"]))
    titles=[row["title"] for row in every]
    if len(set(titles))!=len(titles):
        raise Refused("the Iteration field has two iterations with one title")
    return {row["title"]:(rank,row["id"]) for rank,row in enumerate(every)}


def parse_chains(chains,ranks):
    """The chains as lists of titles. Each has at least two iterations that exist, in project order, and no
    iteration is in two chains."""
    seen,result=set(),[]
    for text in chains:
        titles=[part.strip() for part in text.split(",")]
        if len(titles)<2 or not all(titles) or len(set(titles))!=len(titles):
            raise Refused("a chain names two or more different iterations: "+text)
        missing=[title for title in titles if title not in ranks]
        if missing:
            raise Refused("no such iteration: "+", ".join(missing))
        if [ranks[title][0] for title in titles]!=sorted(ranks[title][0] for title in titles):
            raise Refused("a chain lists its iterations in project order: "+text)
        if seen & set(titles):
            raise Refused("an iteration is in two chains: "+", ".join(sorted(seen & set(titles))))
        seen|=set(titles)
        result.append(titles)
    if not result:
        raise Refused("rebalance-iterations needs at least one --chain")
    return result


def priority(item):
    """The tiebreak of the order: work that is not debt first, security first within each, then the lowest number."""
    return ("debt" in item["labels"],"stream:security" not in item["labels"],item["number"])


def started(unit,items,claimed):
    return any(items[n]["pull"] or n in claimed or (items[n]["status"] is not None and
               str(items[n]["status"]).casefold() not in NOT_STARTED) for n in [unit["number"],*unit["tasks"]])


def load_of(items,done):
    """Counter keys (title, "requirements"|"tasks"): the open work each iteration holds (the cap's own count)."""
    load=Counter()
    for item in items.values():
        if item["iteration"] is not None and is_open(item,done):
            if item["kind"] in UNIT_KINDS:
                load[item["iteration"],REQUIREMENTS]+=1
            elif item["kind"]=="Task":
                load[item["iteration"],TASKS]+=1
    return load


def plan_chain(chain,items,ranks,caps,done,claimed,load,final):
    """The plan of one chain: its iterations' counts, its moves and what it reports. `load` is updated to the state
    after the plan and `final` ({number: iteration title}) with where each moved Requirement ends."""
    first,last=chain[0],chain[-1]
    children={}
    for item in items.values():
        if item["kind"]=="Task" and is_open(item,done) and item["parent"] is not None:
            children.setdefault(item["parent"],[]).append(item["number"])
    units={}
    for item in items.values():
        if item["kind"] in UNIT_KINDS and is_open(item,done) and item["iteration"]==first:
            units[item["number"]]=dict(number=item["number"],kind=item["kind"],tasks=sorted(
                n for n in children.get(item["number"],[]) if items[n]["parent"]==item["number"]))
    owned={n for unit in units.values() for n in unit["tasks"]}
    alone=sorted((n,items[n]["parent"],(items.get(items[n]["parent"]) or {}).get("iteration")) for n in items
                 if items[n]["kind"]=="Task" and is_open(items[n],done) and items[n]["iteration"]==first and n not in owned)
    before={title:(load[title,REQUIREMENTS],load[title,TASKS]) for title in chain}
    stay=[unit for unit in units.values() if started(unit,items,claimed)]
    free=sorted((unit for unit in units.values() if unit not in stay),key=lambda unit:unit["number"])
    for unit in free:
        for number in [unit["number"],*unit["tasks"]]:
            holder=items[number]["iteration"]
            if holder is not None:
                load[holder,REQUIREMENTS if number==unit["number"] else TASKS]-=1
    here={unit["number"] for unit in free}
    ordered,waiting,ready=[],{unit["number"]:{b for b in items[unit["number"]]["blockers"] if b in here and b!=unit["number"]}
                             for unit in free},[]
    for unit in free:
        if not waiting[unit["number"]]:
            heapq.heappush(ready,(priority(items[unit["number"]]),unit["number"]))
    while len(ordered)<len(free):
        if not ready:
            cyclic=sorted(n for n in waiting if n not in {u["number"] for u in ordered})
            for n in cyclic:
                heapq.heappush(ready,(priority(items[n]),n))
            waiting={n:set() for n in waiting}
        _,number=heapq.heappop(ready)
        if any(unit["number"]==number for unit in ordered):
            continue
        ordered.append(units[number])
        for other in waiting:
            if number in waiting[other]:
                waiting[other].discard(number)
                if not waiting[other]:
                    heapq.heappush(ready,(priority(items[other]),other))
    chain_ranks=[ranks[title][0] for title in chain]
    placed={}
    def floor(unit):
        index=0
        for blocker in items[unit["number"]]["blockers"]:
            there=items.get(blocker)
            if there is None or not is_open(there,done):
                continue
            where=placed.get(blocker) or final.get(blocker) or there["iteration"]
            if where is None or where not in ranks:
                continue
            rank=ranks[where][0]
            index=max(index,next((i for i,r in enumerate(chain_ranks) if r>=rank),len(chain)-1))
        return index
    def add(unit,target):
        load[target,REQUIREMENTS]+=1
        for number in unit["tasks"]:
            load[(target if target!=first else items[number]["iteration"]) or target,TASKS]+=1
    for unit in stay:
        placed[unit["number"]]=first  # a started unit is still in the load it was read with
    moves,over,cup=[],[],0
    for unit in ordered:
        start=max(cup,floor(unit))
        index,count=start,len(unit["tasks"])
        while index<len(chain)-1 and not (load[chain[index],REQUIREMENTS]+1<=caps[REQUIREMENTS]
                                          and load[chain[index],TASKS]+count<=caps[TASKS]):
            index+=1
        fits=(load[chain[index],REQUIREMENTS]+1<=caps[REQUIREMENTS] and load[chain[index],TASKS]+count<=caps[TASKS])
        if start==cup:
            cup=index
        target=chain[index]
        if not fits:
            over.append(unit["number"])
        add(unit,target)
        placed[unit["number"]]=target
        if target!=first:
            final[unit["number"]]=target
            moves.append(dict(requirement=unit["number"],kind=unit["kind"],tasks=unit["tasks"],source=first,target=target,
                              writes=[n for n in [*unit["tasks"],unit["number"]] if items[n]["iteration"]!=target]))
    after={title:(load[title,REQUIREMENTS],load[title,TASKS]) for title in chain}
    return dict(chain=chain,before=before,after=after,started=sorted(unit["number"] for unit in stay),
                units=len(units),moves=moves,over=sorted(over),alone=alone)


def build_plan(items,field,chains,caps,done,claimed):
    """The whole plan for `chains` (lists of iteration titles): a pure function of the board, the limits and the
    journal's claimed issues."""
    ranks=order_of(field)
    load=load_of(items,done)
    final={}
    plans=[plan_chain(chain,items,ranks,caps,done,claimed,load,final) for chain in parse_chains(chains,ranks)]
    return dict(caps={"requirements":caps[REQUIREMENTS],"tasks":caps[TASKS]},chains=plans)


def hops(plan):
    """{"A -> B": units moved} across every chain."""
    count=Counter()
    for chain in plan["chains"]:
        for move in chain["moves"]:
            count[move["source"]+" -> "+move["target"]]+=1
    return dict(count)


def lines_of(plan,*,detail=True):
    caps=plan["caps"]
    lines=["Open-work limits per iteration: %d Requirements, %d Tasks"%(caps["requirements"],caps["tasks"])]
    for chain in plan["chains"]:
        lines.append("Chain "+" -> ".join(chain["chain"])+": %d units in %s, %d started and kept there"%(
            chain["units"],chain["chain"][0],len(chain["started"])))
        for title in chain["chain"]:
            (br,bt),(ar,at)=chain["before"][title],chain["after"][title]
            lines.append("  %s: Requirements %d -> %d (limit %d%s), Tasks %d -> %d (limit %d%s)"%(
                title,br,ar,caps["requirements"]," OVER" if ar>caps["requirements"] else "",bt,at,caps["tasks"],
                " OVER" if at>caps["tasks"] else ""))
        if detail:
            for move in chain["moves"]:
                lines.append("  move #%d (%s, %d Task%s): %s -> %s"%(move["requirement"],move["kind"],len(move["tasks"]),
                                                                    "" if len(move["tasks"])==1 else "s",move["source"],move["target"]))
        for number in chain["over"]:
            lines.append("  over the limit: #%d stays in %s although it does not fit"%(number,chain["chain"][-1]))
        for number,parent,where in chain["alone"]:
            lines.append("  left alone: Task #%d is open in %s but its Requirement is %s"%(
                number,chain["chain"][0],"#%d in %s"%(parent,where or "no iteration") if parent else "not recorded"))
    moved=hops(plan)
    lines.append("Units moved: "+(", ".join("%s %d"%(hop,count) for hop,count in sorted(moved.items())) or "none"))
    return lines


def write(binding,field,read,project,item,target):
    read(["api","graphql","-f","query="+SET_ITERATION,"-f","project="+project,"-f","item="+item,
          "-f","field="+field["id"],"-f","iteration="+target])


def apply_plan(binding,plan,items,field,project,read,out):
    """Perform the plan: each unit's Tasks, then its Requirement; an item already in place is not written."""
    ranks=order_of(field)
    done=0
    for chain in plan["chains"]:
        for move in chain["moves"]:
            for number in move["writes"]:
                write(binding,field,read,project,items[number]["item"],ranks[move["target"]][1])
                done+=1
            print("moved #%d with %d Task%s to %s"%(move["requirement"],len(move["tasks"]),
                                                    "" if len(move["tasks"])==1 else "s",move["target"]),file=out,flush=True)
    return done


def verify(plan,items):
    wrong=[]
    for chain in plan["chains"]:
        for move in chain["moves"]:
            for number in [move["requirement"],*move["tasks"]]:
                if items.get(number,{}).get("iteration")!=move["target"]:
                    wrong.append("#%d is in %s, planned %s"%(number,items.get(number,{}).get("iteration"),move["target"]))
    if wrong:
        raise Refused("read-back differs from the plan: "+"; ".join(wrong[:10]))


def rebalance(binding,chains,caps,claimed,read,*,apply=False,out=None,reader=snapshot):
    """Plan, print, and with `apply` perform and verify. Returns the summary (the plan, hops and the writes made)."""
    out=out or sys.stderr
    done=binding["project"]["tracker"].get("doneStatus","Done")
    project,items,field=reader(binding,read)
    plan=build_plan(items,field,chains,caps,done,claimed)
    for line in lines_of(plan):
        print(line,file=out,flush=True)
    written=0
    if apply:
        written=apply_plan(binding,plan,items,field,project,read,out)
        _,again,_=reader(binding,read)
        verify(plan,again)
        print("applied: %d writes, read back and verified"%written,file=out,flush=True)
    else:
        print("dry run: nothing was changed",file=out,flush=True)
    return dict(plan=plan,hops=hops(plan),written=written,applied=apply)
