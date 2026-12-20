"""Report recorded tracker dependencies through read-only API calls."""
from pathlib import Path
import runpy
from .dispatch import Refused
from .tracker import query


def blocker_report(binding,issue,*,read=query):
    return blocker_node(binding,issue,read=read)[1]


def blocker_node(binding,issue,*,read=query):
    """(the issue as the tracker returned it, its blocker report): one read of the issue and one of its blockers."""
    if type(issue)!=int or issue<1:
        raise Refused("expected a positive issue number")
    native=runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/ready-check.py"))
    path=f"repos/{binding['slug']}/issues/{issue}"
    task=read(["api",path])
    def location(record):
        if not isinstance(record,dict):
            raise Refused("tracker did not return an issue")
        try:
            return native["location"](record.get("url"))
        except native["BadInput"] as error:
            raise Refused("tracker returned an invalid issue URL") from error
    if location(task)[0].casefold()!=path.casefold() or task.get("number")!=issue:
        raise Refused("tracker returned a different source issue")
    pages=read(["api","--paginate","--slurp",path+"/dependencies/blocked_by?per_page=100"])
    if not isinstance(pages,list) or not pages or not all(isinstance(page,list) for page in pages):
        raise Refused("native dependency listing is incomplete")
    rows={}
    for page in pages:
        for edge in page:
            _,owner,repo,number=location(edge)
            key=(owner.casefold(),repo.casefold(),number)
            if edge.get("number")!=number or key in rows or edge.get("state") not in {"open","closed"}:
                raise Refused("invalid or repeated native dependency")
            rows[key]=dict(repository=f"{owner}/{repo}",number=number,state=edge["state"],
                           type=(edge.get("type") or {}).get("name"),
                           rule=native["relationship_rule"](task,edge,binding["project"].get("labels",{})))
    return task,dict(repository=binding["slug"],issue=issue,relationships=[rows[key] for key in sorted(rows)])


def dependency_graph(binding,issue,*,observe=blocker_report):
    """Follow only open, actionable native edges. Inspect each reachable Task once."""
    slug=binding["slug"].casefold()
    edges={}
    closed={}
    leaves=[]
    cycles=[]
    active={}
    path=[]
    relationships=None
    stack=[(issue,False)]
    while stack:
        number,leaving=stack.pop()
        if leaving:
            path.pop()
            del active[number]
            continue
        if number in active:
            cycle=path[active[number]:]
            start=cycle.index(min(cycle))
            ordered=cycle[start:]+cycle[:start]
            if ordered not in cycles:
                cycles.append(ordered)
            continue
        if str(number) in edges:
            continue
        result=observe(binding,number)
        if result["issue"]!=number or result["repository"].casefold()!=slug:
            raise Refused("dependency graph received another issue's relationships")
        if number==issue:
            relationships=result["relationships"]
        pending=[r for r in result["relationships"] if r["state"]=="open" and r["rule"] in {"question","same-parent-peer"}]
        edges[str(number)]=pending
        closed[str(number)]=[r["number"] for r in result["relationships"] if r["state"]=="closed" and r["repository"].casefold()==slug]
        if not pending:
            leaves.append(number)
        active[number]=len(path)
        path.append(number)
        stack.append((number,True))
        stack.extend((r["number"],False) for r in reversed(pending)
                     if r["rule"]=="same-parent-peer" and r["repository"].casefold()==slug)
    return dict(repository=binding["slug"],issue=issue,relationships=relationships,
                edges=edges,closed=closed,leaves=sorted(leaves),cycles=sorted(cycles))
