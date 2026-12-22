"""Read a complete GitHub Project issue snapshot through the authenticated GitHub CLI."""
import json
import os
import re
import subprocess
import time
from datetime import date,timedelta
from pathlib import Path

from .dispatch import Refused, Unreadable
from .launch_argv import argv_for


ITEMS = """
query($project:ID!, $field:String!, $cursor:String, $filter:String) {
  node(id:$project) {
    ... on ProjectV2 {
      items(first:100, after:$cursor, query:$filter) {
        totalCount pageInfo { hasNextPage endCursor }
        nodes {
          id isArchived
          content { __typename ... on Issue { id number repository { nameWithOwner } } }
          status: fieldValueByName(name:$field) { ... on ProjectV2ItemFieldSingleSelectValue { name updatedAt } }
        }
      }
    }
  }
}"""

SELECTION = """
query($project:ID!, $field:String!, $iteration:String!, $cursor:String) {
  node(id:$project) { ... on ProjectV2 {
    iterationField: field(name:$iteration) { __typename ... on ProjectV2IterationField {
      configuration { iterations {id title startDate duration} completedIterations {id title startDate duration} }
    } }
    items(first:100,after:$cursor) {
      totalCount pageInfo {hasNextPage endCursor}
      nodes {
        id isArchived
        content { __typename ... on Issue { number state createdAt updatedAt repository {nameWithOwner}
          closedByPullRequestsReferences(first:1,includeClosedPrs:false){totalCount nodes{number updatedAt headRefOid state}}
          labels(first:20) {totalCount nodes {name}}
          issueType {name} parent {number repository {nameWithOwner}} } }
        status: fieldValueByName(name:$field) { ... on ProjectV2ItemFieldSingleSelectValue {name} }
        iteration: fieldValueByName(name:$iteration) { ... on ProjectV2ItemFieldIterationValue {iterationId} }
      }
    }
  } }
}"""


class Answered(Unreadable):
    """GitHub answered with an error about the query's content (a node it cannot resolve), not a transport failure. The text is its answer."""


class Gone(Unreadable):
    """GitHub answered 404: what was read for does not exist (deleted, or no longer in this repository). Unlike a transport failure, this is
    evidence about the item."""


class Deleted(Gone):
    """GitHub answered 410: the issue was deleted. Definite on its own, unlike a 404, which an account without access to the repository also gets."""


def query(argv):
    """One read of GitHub. An answer that does not come, or does not parse into JSON data, is Unreadable: the
    transport failed, which says nothing about the Task read for."""
    begun=time.monotonic()
    try:
        result = subprocess.run(["gh",*argv],capture_output=True,text=True,timeout=60)
    except Exception:
        raise Unreadable("GitHub could not be read") from None
    finally:
        from .step_clock import charge
        charge("GitHub reads",time.monotonic()-begun)
    if result.returncode:
        try:
            said = json.loads(result.stdout)
        except (TypeError,ValueError):
            said = None
        if isinstance(said,dict) and str(said.get("status"))=="410":
            raise Deleted("GitHub says it was deleted")
        if isinstance(said,dict) and str(said.get("status"))=="404":
            raise Gone("GitHub does not have it")
        if isinstance(said,dict) and said.get("errors"):
            raise Answered(json.dumps(said["errors"])[:500])
        raise Unreadable("GitHub Project inventory unavailable")
    try:
        data = json.loads(result.stdout)
    except (TypeError,ValueError):
        raise Unreadable("GitHub returned an unreadable answer") from None
    if not isinstance(data,(dict,list)):
        raise Unreadable("GitHub returned an empty answer")
    return data


def status_names():
    """The kit's one helper for the spelling of a board status (scripts/board.py), shared with the scripts."""
    import runpy
    return runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/board.py"))


def project_spelling(binding, answer):
    """A parsed GitHub answer with every board status spelled as the project's settings spell it. An owner may
    respell an option on the board (In Progress for In progress) and GitHub still means the same status by it."""
    helper = status_names()
    return helper["project_spelling"](answer, helper["names_of"](binding["project"].get("tracker")))


class BoardMoved(Refused):
    """The board gained or lost an item between two pages of one read."""


def project_items(binding,query_text,read,extra=(),*,status=None,tries=4):
    # The process files and closes issues while it reads the board, so a count that moves between pages is ordinary:
    # the read starts over instead of ending the pass that asked for it.
    for attempt in range(tries):
        try:
            return board_pages(binding,query_text,read,extra,status=status)
        except (KeyError,TypeError,AttributeError):
            raise Unreadable("GitHub Project inventory is not in the expected shape") from None
        except BoardMoved:
            if attempt==tries-1:
                raise


def board_pages(binding,query_text,read,extra=(),*,status=None):
    tracker = binding["project"]["tracker"]
    if tracker["kind"] != "github-project" or type(tracker["number"]) is not int or tracker["number"] < 1:
        raise Refused("invalid GitHub Project registration")
    from .pass_reads import project_view
    metadata = project_view(binding,read)
    project = metadata["id"]
    if not isinstance(project,str) or not project:
        raise Refused("project identity unavailable")
    seen, cursors, matches = set(),set(),[]
    iteration_field = None
    count, cursor = None,None
    while True:
        args = ["api","graphql","-f","query="+query_text,"-f","project="+project,"-f","field="+tracker["statusField"],*extra]
        if status is not None:
            qualifier="-".join(tracker["statusField"].lower().split())
            args.extend(["-f","filter="+qualifier+":"+json.dumps(status,ensure_ascii=False)])
        if cursor is not None:
            args.extend(["-f","cursor="+cursor])
        page = project_spelling(binding, read(args))
        if page.get("errors"):
            raise Refused("GitHub returned a partial Project inventory")
        node = page["data"]["node"]
        if extra:
            if ("iterationField" not in node or (node["iterationField"] is None and "iterationField" in tracker)
                    or (cursor and node["iterationField"] != iteration_field)):
                raise Refused("Project iteration configuration missing or changed")
            iteration_field = node["iterationField"]
        items = node["items"]
        if count is None:
            count = items["totalCount"]
        if type(count) is not int or count < 0 or items["totalCount"] != count or not isinstance(items["nodes"],list):
            raise BoardMoved("Project changed during pagination")
        for row in items["nodes"]:
            item_id = row["id"]
            if not isinstance(item_id,str) or not item_id or item_id in seen:
                raise Refused("duplicate or missing project item identity")
            seen.add(item_id)
            if row["isArchived"] is True:
                continue
            obj = row["content"]
            if obj is None:
                # Content the token cannot read (an item of another repository's private issue, or one just deleted) is
                # nobody's Task here: it is left out, and the count check below still refuses a listing that lost items.
                continue
            if obj["__typename"] != "Issue" or obj["repository"]["nameWithOwner"].casefold() != binding["slug"].casefold():
                continue
            matches.append(row)
        info = items["pageInfo"]
        if info["hasNextPage"] is False:
            break
        cursor = info["endCursor"]
        if info["hasNextPage"] is not True or not cursor or cursor in cursors:
            raise Refused("incomplete project pagination")
        cursors.add(cursor)
    if len(seen) != count:
        raise Refused("Project inventory is incomplete")
    return project,count,matches,iteration_field


def status_queue(binding,status,*,read=query):
    project,count,rows,_ = project_items(binding,ITEMS,read,status=status)
    items = [{"issue":r["content"]["number"],"node":r["content"]["id"],"item":r["id"],
              **({"statusUpdatedAt":r["status"]["updatedAt"]} if r["status"].get("updatedAt") else {})}
             for r in rows if (r["status"] or {}).get("name") == status]
    return {"project":project,"status":status,"scanned":count,"items":items}


def issue_stream_matches(slug, issue, streams, read):
    if not streams:
        return True
    labels = issue["labels"]
    rows = labels["nodes"]
    if len(rows) < labels["totalCount"]:
        pages = read(["api", "--paginate", "--slurp",
                      f"repos/{slug}/issues/{issue['number']}/labels?per_page=100"])
        rows = [label for page in pages for label in page]
    names = {row["name"] for row in rows}
    if len(names) != labels["totalCount"]:
        raise Refused("issue label inventory is incomplete or changed")
    return bool(names.intersection(streams))


# The statuses a Task can start from. An iteration with nothing Planned still starts its Todo backlog.
STARTABLE=("Planned","Todo")


def unfinished_task(binding,row):
    """An open Task that has not reached the done or the merged status."""
    issue=row["content"]
    finished={binding["project"]["tracker"].get("doneStatus"),binding["project"].get("train",{}).get("mergedStatus")}
    return (issue["state"]=="OPEN" and (issue["issueType"] or {}).get("name")=="Task"
            and (row["status"] or {}).get("name") not in finished)


def open_pull_adrift(issue,status):
    """True for an open Task returned as Not Ready that an open pull request already closes."""
    pulls=(issue.get("closedByPullRequestsReferences") or {}).get("nodes") or []
    return (status=="Not Ready" and issue.get("state")=="OPEN" and (issue.get("issueType") or {}).get("name")=="Task"
            and any(pull.get("state")=="OPEN" for pull in pulls))


def working_iterations(binding,config,rows,today,selected=None):
    """The iterations selection draws from, earliest first. The first one is the working iteration.

    An iteration named in the Director's settings is the only one. Otherwise every iteration that has started and
    still has an unfinished Task comes before the iteration whose dates contain today: an earlier iteration is
    finished before work is pulled from a later one, and today's iteration is the fallback when nothing earlier
    is left."""
    choices=[*config["iterations"],*config["completedIterations"]]
    if selected is not None:
        named=[item["id"] for item in choices if item["title"]==selected]
        if len(named) != 1 or not named[0]:
            raise Refused("no unique current Project iteration")
        return named
    holding={(row["iteration"] or {}).get("iterationId") for row in rows if unfinished_task(binding,row)}
    started,current=[],[]
    for item in choices:
        start=date.fromisoformat(item["startDate"])
        if type(item["duration"]) is not int or item["duration"] < 1:
            raise Refused("invalid Project iteration duration")
        if start <= today < start+timedelta(days=item["duration"]):
            current.append(item["id"])
        if start <= today:
            started.append((start,len(started),item["id"]))
    order=[found for _,_,found in sorted(started) if found in holding or found in current]
    if len(current) > 1 or not order or not all(order):
        raise Refused("no unique current Project iteration")
    return order


def earlier_iterations(binding,config,rows,order,today):
    """The earlier iterations that are still open, each with its unfinished Tasks: what keeps selection from
    working only today's iteration."""
    titles={item["id"]:item["title"] for item in [*config["iterations"],*config["completedIterations"]]
            if date.fromisoformat(item["startDate"])+timedelta(days=item["duration"]) <= today}
    report=[]
    for found in order:
        if found in titles:
            tasks=sorted((row["content"]["number"],(row["status"] or {}).get("name")) for row in rows
                         if (row["iteration"] or {}).get("iterationId")==found and unfinished_task(binding,row))
            report.append(dict(iteration=found,title=titles[found],tasks=[dict(issue=n,status=s) for n,s in tasks]))
    return report


def unreached(chosen,result):
    """Why a Task that is ready by its own check was not started: what selection did before it got that far."""
    step=(result or {}).get("next")
    if chosen is not None:
        return f"ready by its own check; selection took #{chosen}"+(f" ({step})" if step else "")+" before reaching it"
    return "ready by its own check; selection ended"+(f" with {step}" if step else "")+" before reaching it"


def open_iteration_report(earlier,chosen,claimed,gaps,*,limit=10,waits=None,result=None):
    """The log lines for earlier iterations that selection moved past: each Task that holds one open and why.
    Empty when the chosen Task belongs to the earliest open iteration, which is then simply being worked.
    `waits` gives the reason selection recorded when it passed a Task over; a Task it never reached says so."""
    lines=[]
    for group in earlier:
        if any(task["issue"]==chosen for task in group["tasks"]):
            break
        reasons=[]
        for task in group["tasks"][:limit]:
            issue,status=task["issue"],task["status"]
            if issue in claimed:
                reason="under work"
            elif status not in STARTABLE:
                reason=f"status {status or 'unset'}"
            else:
                reason=", ".join(gaps(issue)) or (waits or {}).get(issue) or unreached(chosen,result)
            reasons.append(f"#{issue} {reason}")
        more=len(group["tasks"])-limit
        if more > 0:
            reasons.append(f"and {more} more")
        lines.append(f"Iteration {group['title']} still open: "+"; ".join(reasons))
    return lines


def selection_queue(binding,today,*,streams=(),active=(),read=query,include_items=False,tracked=(),selected=None):
    if streams and set(streams).difference(binding["project"]["labels"]["stream"]):
        raise Refused("stream is not registered for this project")
    field = binding["project"]["tracker"].get("iterationField","Iteration")
    project,count,rows,metadata = project_items(binding,SELECTION,read,["-f","iteration="+field])
    if metadata is not None and "configuration" not in metadata:
        raise Refused("invalid Project iteration field")
    config = metadata["configuration"] if metadata is not None else {"iterations":[],"completedIterations":[]}
    # The working iteration comes first; later ones follow so that sessions never idle behind Tasks that cannot start.
    current = working_iterations(binding,config,rows,today,selected) if metadata is not None else [None]
    earlier = earlier_iterations(binding,config,rows,current,today) if selected is None and metadata is not None else []
    candidates = []
    others = []
    existing = []
    finished = []
    active_parents = set()
    stamps = {}
    closed = {item["id"] for item in config["completedIterations"]}
    for row in rows:
        issue,parent = row["content"],row["content"].get("parent")
        parent_number = None
        if parent and parent["repository"]["nameWithOwner"].casefold() == binding["slug"].casefold():
            parent_number = parent["number"]
            if issue["number"] in active:
                active_parents.add(parent_number)
        status = (row["status"] or {}).get("name")
        if include_items:
            # What each issue of the board read like in this scan: what a measurement of another issue that names it depends on.
            stamps[issue["number"]] = [issue.get("state"),issue.get("updatedAt"),status]
        if (issue["number"] in tracked and (issue["issueType"] or {}).get("name")=="Task" and
                status in {binding["project"]["tracker"]["doneStatus"],binding["project"]["train"]["mergedStatus"]}):
            finished.append(issue["number"])
        placed = (row["iteration"] or {}).get("iterationId")
        changes = {}
        if include_items and issue.get("closedByPullRequestsReferences",{}).get("totalCount"):
            changes = dict(issueUpdatedAt=issue["updatedAt"], closingPulls=issue["closedByPullRequestsReferences"])
        if (include_items and issue["state"]=="OPEN" and (issue["issueType"] or {}).get("name")=="Task"
                and placed in current
                and status in set(binding["project"]["tracker"].get("openStatuses",[]))-{"Not Ready",*STARTABLE}
                and issue_stream_matches(binding["slug"],issue,streams,read)):
            existing.append(dict(issue=issue["number"],status=status,parent=parent_number,item=row["id"],
                                 project=project,iteration=placed,**changes))
        # A registered delivery that was returned as Not Ready stays queued after its iteration closes.
        carried = (include_items and issue["number"] in tracked and status == "Not Ready" and placed in closed
                   and bool(changes))
        # So does returned work that already has an open pull request, whichever iteration the board files it under:
        # work under way is finished before new work starts, and an open pull request is never left out of the queue.
        carried = carried or (include_items and selected is None and placed not in current and open_pull_adrift(issue,status))
        if (issue["state"] == "OPEN" and (issue["issueType"] or {}).get("name") == "Task"
                and (placed in current or carried)
                and status in {"Not Ready",*STARTABLE}
                and issue_stream_matches(binding["slug"], issue, streams, read)):
            candidate=dict(issue=issue["number"],status=status,parent=parent_number)
            if include_items:
                candidate.update(item=row["id"],project=project,iteration=placed,**changes)
            candidates.append((current.index(placed) if placed in current else 0,issue["createdAt"],candidate))
        elif (include_items and issue["state"]=="OPEN" and (issue["issueType"] or {}).get("name")=="Task"
                and status in STARTABLE):
            # Outside the working iterations: started only when it blocks a Task that is being selected.
            others.append(dict(issue=issue["number"],status=status,parent=parent_number,item=row["id"],project=project,
                               iteration=placed,**changes))
    def priority(entry):
        rank,created,row=entry
        parent=row["parent"]
        # The earliest open iteration first. Within one: returned work, then what the analyst planned, then the rest.
        order=("Not Ready",*STARTABLE).index(row["status"])
        return (rank,order,parent not in active_parents,parent is None,parent,created,row["issue"])
    candidates.sort(key=priority)
    return dict(project=project,iteration=current[0],scanned=count,issues=[row for _,_,row in candidates],
                **({"earlier":earlier} if earlier else {}),
                **({"titles":titles} if (titles:={item["id"]:item["title"] for item in
                                                  [*config["iterations"],*config["completedIterations"]] if item.get("title")}) else {}),
                **({"starts":starts} if include_items and (starts:={item["id"]:item["startDate"] for item in
                                                  [*config["iterations"],*config["completedIterations"]] if item.get("id")}) else {}),
                **({"existing":existing,"finished":finished,"others":others,"stamps":stamps} if include_items else {}))


def recommend(queue, claimed, ready):
    for row in queue["issues"]:
        if row["issue"] in claimed:
            continue
        if ready(row["issue"]):
            return dict(iteration=queue["iteration"], **row, next="register-scope")
    return dict(iteration=queue["iteration"], next="no-eligible-task")


MEASURED={}  # (checkout, Task) -> the conditions its last readiness check failed, in the check's own words


ANCESTOR_ONLY=set()  # (checkout, Task) whose last readiness check failed only on an ancestor's blocker


def ready_in_checkout(root, issue):
    """Whether selection may start the Task. Only here, and in the reports of why a Task waits, does the Task's
    Requirement or Feature count (runtime/ancestor_blockers): a Task already under work is never stopped by it."""
    key=(str(root),int(issue))
    MEASURED.pop(key,None)
    ANCESTOR_ONLY.discard(key)
    found=task_readiness(root,issue,ancestors=True)
    MEASURED[key]=[gap["reason"] for gap in found["gaps"]]
    if found["gaps"] and all(gap.get("ancestor") for gap in found["gaps"]):
        ANCESTOR_ONLY.add(key)
    return found["ready"]


def unready_words(root, issue):
    """Why selection passes a Task over whose readiness check failed: each failed condition as the check wrote it,
    with the issues it names, and in plain words what the Task waits on when that is an open Question."""
    reasons=[" ".join(str(reason).split()).rstrip(".") for reason in MEASURED.get((str(root),int(issue)),[])]
    if not reasons:
        return "its readiness check failed and named no condition"
    asked=[found.group(1) for found in (re.match(r"Condition 2 failed: open Questions?: (.+)$",reason) for reason in reasons) if found]
    waits=f"it waits on the owner's answer to open Question {', '.join(asked)}; " if asked else ""
    return waits+"its readiness check failed: "+"; ".join(reasons)


def started_gaps(root, issue):
    """What still holds a Task that is already under work. A Question asked along the way is not a readiness
    gap: the Question hold stops the Task that raised it until the owner answers (workflows/questions.md, rule 9)."""
    return [gap["reason"] for gap in task_readiness(root,issue)["gaps"]
            if not gap["reason"].startswith(("Condition 2 failed: open Questions","open question dependency"))]


DEFAULT_LANE="Standard"
LANE_NOTE=("The process set `Lane: %s` on this Task because it had no Lane line, so that work could start. "
           "Program manager: change the line if another lane applies.")


def assign_default_lane(root,issue,*,run=subprocess.run,lane=DEFAULT_LANE):
    """Give a Task with no Lane line the default lane and leave a note for the program manager."""
    options=dict(cwd=root,capture_output=True,text=True,stdin=subprocess.DEVNULL,timeout=120)
    read=run(["gh","issue","view",str(issue),"--json","body"],**options)
    if read.returncode:
        return False
    lines=(json.loads(read.stdout).get("body") or "").split("\n")
    if any(re.match(r"[ \t]*(?:[-*][ \t]+)?Lane:",line) for line in lines):
        return False
    anchors=[index for index,line in enumerate(lines) if re.match(r"[ \t]*[-*][ \t]+(Blocked by|Budget|Parent|Stream)\b",line)]
    if anchors:
        lines.insert(anchors[-1]+1,f"- Lane: {lane}")
    else:
        lines+=["",f"- Lane: {lane}"]
    options.pop("stdin")
    from .coverage_wait import check
    check()     # a Requirement review step that was abandoned and started again writes nothing
    if run(["gh","issue","edit",str(issue),"--body-file","-"],input="\n".join(lines),**options).returncode:
        return False
    check()
    run(["gh","issue","comment",str(issue),"--body",LANE_NOTE % lane],stdin=subprocess.DEVNULL,**options)
    return True


def task_readiness(root,issue,*,assign=assign_default_lane,ancestors=False,ancestor_reason=None):
    executable = Path(__file__).resolve().parents[1] / "scripts/ready-check"
    def measure():
        from .step_clock import charge
        begun=time.monotonic()
        try:
            return subprocess.run([*argv_for(executable), str(issue)], cwd=root,
                                  env=dict(os.environ, PROCESS_PROJECT_ROOT=str(root)),
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
        finally:
            charge("programs",time.monotonic()-begun)
    # The check of one Task is shared by the steps of one selection pass that ask for it (ready, coverage): the same reads of
    # GitHub, a few seconds apart, are made once. A default lane written below changes the answer, so that one is measured anew.
    from .pass_reads import once,remember
    # Only an answer of the check itself (ready or not ready) is kept: a measurement that failed is asked again.
    result = once("ready-check",dict(slug=str(root)),int(issue),query,measure,keep=lambda found:found.returncode in (0,1))
    if (result.returncode==1 and any(re.match(rb"Condition 6 failed: .*found 0\.?$",line) for line in result.stdout.splitlines())
            and assign(root,issue)):
        # A missing lane never holds work back: the default is written and the program manager is told.
        result = measure()
        remember("ready-check",dict(slug=str(root)),int(issue),result)
    lines = result.stdout.splitlines()
    sizing=None
    gaps=[]
    notes=[]
    if lines and result.returncode == 0 and lines[-1] == b"Ready: every checked condition holds.":
        file=Path(root)/".process/project.json"
        from .settings import project_settings
        config=project_settings(json.loads(file.read_bytes())).get("tracker",{}) if file.is_file() else {}
        if config.get("requirementSizing") or config.get("requirementCoverage"):
            from .config import project_binding
            from .blockers import blocker_report
            from .requirement_size import task_sizing
            binding=project_binding(root)
            sizing=task_sizing(binding,issue)
            if sizing:
                parent=sizing["requirement"]
                if not sizing["ready"]:
                    # The shape of an existing Requirement is the analyst's to tidy. It never holds its Tasks back.
                    notes.append(dict(issue=parent,reason=f"Requirement sizing failed ({sizing['proposedCount']} Tasks; other iteration {sizing['otherIteration']})"))
                from .pass_reads import once
                dependencies=once("blockers",binding,parent,query,lambda:blocker_report(binding,parent))["relationships"]
                for edge in dependencies:
                    if edge["state"]=="open":
                        if edge["rule"] in {"question","same-parent-peer"}:
                            target=f" #{edge['number']}" if "number" in edge else ""
                            gaps.append(dict(issue=parent,reason=f"open {edge['rule']} dependency{target}"))
                        if edge["rule"] in {"unverified-type","unverified-parent","untyped-source"}:
                            raise Refused("could not verify the Requirement's native dependency")
    elif lines and result.returncode == 1 and re.fullmatch(rb"Not ready: conditions? [0-9]+(, [0-9]+)* failed\.", lines[-1]):
        reasons=[line for line in lines if re.match(rb"Condition [0-9]+ failed:",line)]
        gaps=[dict(issue=issue,reason=line.decode(errors="replace")) for line in reasons or lines[-1:]]
    else:
        raise Refused(f"readiness measurement unavailable for Task #{issue}")
    if ancestors:
        # Starting only: started_gaps and every caller that judges work under way leave `ancestors` False.
        from .ancestor_blockers import task_reason
        held=(ancestor_reason or task_reason)(root,issue)
        if held:
            gaps.append(dict(issue=issue,reason=held,ancestor=True))
    return dict(issue=issue,ready=not gaps,gaps=gaps,notes=notes,size=sizing)
