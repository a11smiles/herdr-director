"""Report recorded tracker dependencies through read-only API calls."""
import hashlib
from pathlib import Path
import re
import runpy
import subprocess
import sys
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


STATED=re.compile(r"^[ \t]*(?:[-*][ \t]+)?Blocked by:[ \t]*(.*)$",re.I|re.M)
SAID=set()


def stated_blockers(text):
    """The issue numbers a description's "Blocked by:" line names, in order ("none" and an empty line name nobody)."""
    found=[]
    for line in STATED.findall(text or ""):
        found.extend(n for n in (int(m) for m in re.findall(r"#(\d+)",line)) if n not in found)
    return found


def say(key,text,out=None):
    """A line said once for this key, however often the pass runs."""
    if key not in SAID:
        SAID.add(key)
        print(text,file=out or sys.stderr,flush=True)


def reaches(binding,start,target,*,report=blocker_report,limit=60):
    """Whether the native blockers of `start`, followed through open and closed edges, lead to `target`."""
    seen=set()
    stack=[start]
    while stack and len(seen)<limit:
        number=stack.pop()
        if number==target:
            return True
        if number in seen:
            continue
        seen.add(number)
        stack.extend(edge["number"] for edge in report(binding,number)["relationships"]
                     if edge["repository"].casefold()==binding["slug"].casefold())
    return False


def unrecorded_blockers(binding,issue,body,*,report=blocker_report,read=query):
    """The open issues a Task's "Blocked by:" line names that the tracker does not record as its blockers. Nothing when the
    tracker cannot be read: an unreadable record is no proof of a mismatch."""
    stated=[n for n in stated_blockers(body) if n!=issue]
    if not stated:
        return []
    try:
        recorded={edge["number"] for edge in report(binding,issue)["relationships"]}
        return [n for n in stated if n not in recorded
                and (read(["api",f"repos/{binding['slug']}/issues/{n}"]) or {}).get("state")=="open"]
    except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError):
        return []


TRIED=set()


def judge_stated_blockers(binding,issue,body,*,report=blocker_report,read=query,edit=None,out=None):
    """The step selection takes for a Task whose description names blockers the tracker lacks: the process records them right
    then (once for each body revision of the Task, with the same checks and readback as before a review) and judges what
    is left. Returns dict(recorded=[blockers written now], waits=[open named blockers still unrecorded]): a Task with
    `recorded` is judged on its tracker dependencies in the next pass; one with `waits` waits while those issues are open,
    as for a native dependency, and starts when they are closed. Nothing waits for a number that is no open issue."""
    missing=unrecorded_blockers(binding,issue,body,report=report,read=read)
    if not missing:
        return dict(recorded=[],waits=[])
    key=(binding["slug"],issue,hashlib.sha256((body or "").encode()).hexdigest())
    done=[]
    if key not in TRIED:
        TRIED.add(key)
        try:
            recorded={edge["number"] for edge in report(binding,issue)["relationships"]}
        except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError):
            return dict(recorded=[],waits=missing)
        row=dict(number=issue,state="open",decisionContext=[body or ""],dependencies=[dict(number=n) for n in sorted(recorded)])
        done=[blocker for _,blocker in record_stated_blockers(binding,dict(tasks=[row]),report=report,read=read,edit=edit,out=out)]
        missing=unrecorded_blockers(binding,issue,body,report=report,read=read)
    for blocker in missing:
        say((binding["slug"],issue,blocker,"waits"),f"Task #{issue} waits for Task #{blocker} named in its description: the tracker "
            "does not record the dependency, so it is judged by the description while #%d is open" % blocker,out)
    return dict(recorded=done,waits=missing)


def record_stated_blockers(binding,context,*,report=blocker_report,read=query,edit=None,out=None):
    """Record through the registered issue editor each blocker an open Task of the Requirement states in its "Blocked by:"
    line and the tracker lacks, and read it back. A number that is no issue, a cycle, a refusal or a failed readback is said
    once and left as the review's finding. Returns the (Task, blocker) pairs recorded. No business analyst is asked."""
    if edit is None:
        from .question_hold import edit
    written=[]
    for row in context["tasks"]:
        if row["state"]!="open":
            continue
        number=row["number"]
        recorded={edge["number"] for edge in row.get("dependencies",[])}
        for blocker in stated_blockers("\n".join(row.get("decisionContext",[]))):
            if blocker==number or blocker in recorded:
                continue
            key=(binding["slug"],number,blocker)
            try:
                found=read(["api",f"repos/{binding['slug']}/issues/{blocker}"]) or {}
                if found.get("number")!=blocker or "pull_request" in found:
                    say(key,f"Task #{number}: it names #{blocker} as a blocker, which is no issue of this repository; left as the review's finding",out)
                    continue
                if reaches(binding,blocker,number,report=report):
                    say(key,f"Task #{number}: #{blocker} is already blocked by it, so recording that dependency would make a cycle; left as the review's finding",out)
                    continue
                edit(binding,"blocked-by",number,blocker)
                if blocker not in {edge["number"] for edge in report(binding,number)["relationships"]}:
                    say(key,f"Task #{number}: the dependency on #{blocker} was written but not read back; left as the review's finding",out)
                    continue
            except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError) as error:
                say(key,f"Task #{number}: its dependency on #{blocker} was not recorded: {' '.join(str(error).split())[:200]}; left as the review's finding",out)
                continue
            written.append((number,blocker))
            print(f"Task #{number}: the process recorded its stated dependency on #{blocker} on the tracker and read it back; nobody is asked",
                  file=out or sys.stderr,flush=True)
    return written
