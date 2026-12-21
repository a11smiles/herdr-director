"""A Task the train merged reads Merged on the board, never the Done the project's own workflow wrote.

The train's merge closes each Task issue, and the project's built-in "Item closed" workflow then writes Done as
`github-project-automation` a moment later. The train's own Merged write is skipped when that Done lands first, and
lost when the Done lands second. This sweep repairs both: a closed Task whose pull request is merged and whose Status
was written Done by that automation is written Merged. A Done written by anyone else is the owner's and is never
touched. A Task is read at most every RECHECK seconds, at most LIMIT of them in a pass, oldest read first, so the Tasks
already on the board are corrected over a few passes and an idle pass after that is one small read or none."""
import subprocess
import sys
import time

from .dispatch import Refused
from .train_tracker import PROJECT_AUTOMATION

EVERY = 120      # seconds between passes
LIMIT = 10       # Tasks read (and corrected) in one pass
RECHECK = 900    # seconds before a Task that needed no correction is read again
FIELD = """query($id:ID!,$name:String!){node(id:$id){... on ProjectV2{field(name:$name){
  ... on ProjectV2SingleSelectField{id options{id name}}}}}}"""
WRITE = """mutation($project:ID!,$item:ID!,$field:ID!,$option:String!){updateProjectV2ItemFieldValue(input:{
  projectId:$project,itemId:$item,fieldId:$field,value:{singleSelectOptionId:$option}}){projectV2Item{id}}}"""
SAID = "Status of #%d corrected to %s: the project's own workflow had set %s when the issue closed"


def candidates(state):
    """{issue: pull request} for each Task the process finished and published: its change is on a train or merged."""
    rows = {}
    for key, task in state.get("tasks", {}).items():
        pr = (task.get("publication") or {}).get("pr") if isinstance(task.get("publication"), dict) else None
        if str(key).isdigit() and task.get("stage") == "complete" and type(pr) is int:
            rows[int(key)] = pr
    return rows


def read_rows(state, rows, field):
    """{issue: (closed and merged, [(project item, project id, project number, status, writer)])}, one request."""
    from .tracker import query
    owner, _, name = str(state["project"]).partition("/")
    fields = " ".join(
        f"i{n}: issue(number:{n}){{ state projectItems(first:20){{ nodes{{ id isArchived project{{id number}} "
        f"value:fieldValueByName(name:$field){{ ... on ProjectV2ItemFieldSingleSelectValue{{ name creator{{login}} }} }} }} }} }} "
        f"p{n}: pullRequest(number:{rows[n]}){{ merged }}" for n in rows)
    found = query(["api", "graphql", "-f", "query=query($o:String!,$r:String!,$field:String!){ repository(owner:$o,name:$r){ "
                   + fields + " } }", "-f", f"o={owner}", "-f", f"r={name}", "-f", f"field={field}"])["data"]["repository"]
    result = {}
    for n in rows:
        issue, pull = found.get(f"i{n}") or {}, found.get(f"p{n}") or {}
        items = [(i["id"], i["project"]["id"], i["project"]["number"], (i.get("value") or {}).get("name"),
                  ((i.get("value") or {}).get("creator") or {}).get("login"))
                 for i in (issue.get("projectItems") or {}).get("nodes") or [] if i and not i.get("isArchived")]
        result[n] = (issue.get("state") == "CLOSED" and pull.get("merged") is True, items)
    return result


def write_merged(project, item, field, option, field_name):
    """Write the Merged option on one project item and read the status back."""
    from .tracker import query
    query(["api", "graphql", "-f", "query=" + WRITE, "-f", "project=" + project, "-f", "item=" + item,
           "-f", "field=" + field, "-f", "option=" + option])
    back = query(["api", "graphql", "-f", "query=query($item:ID!,$name:String!){node(id:$item){... on ProjectV2Item{"
                  "value:fieldValueByName(name:$name){... on ProjectV2ItemFieldSingleSelectValue{name}}}}}",
                  "-f", "item=" + item, "-f", "name=" + field_name])["data"]["node"]
    return (back.get("value") or {}).get("name")


def read_field(project, field_name):
    """(the status field's id, {option name: option id}) of the project."""
    from .tracker import query
    field = query(["api", "graphql", "-f", "query=" + FIELD, "-f", "id=" + project, "-f", "name=" + field_name]
                  )["data"]["node"]["field"]
    return field["id"], {option["name"]: option["id"] for option in field["options"]}


def sweep(channel, memory, *, clock=time.time, out=None, read=read_rows, write=write_merged, fields=read_field, binding=None):
    """One pass. Returns the issues written Merged. Idle passes print and write nothing."""
    if not channel.enabled():
        return []
    now = clock()
    if now < memory.get("due", 0):
        return []
    memory["due"] = now + EVERY
    _, state = channel.store.read()
    if not state:
        return []
    last = memory.setdefault("read", {})
    rows = candidates(state)
    due = sorted((n for n in rows if now - last.get(n, -RECHECK) >= RECHECK), key=lambda n: (last.get(n, 0), n))[:LIMIT]
    if not due:
        return []
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    if binding is None:
        from .config import project_binding
        binding = project_binding(channel.cfg["worktree"])
    tracker, merged = binding["project"]["tracker"], binding["project"]["train"]["mergedStatus"]
    done = tracker["doneStatus"]
    for n in due:
        last[n] = now
    try:
        reads = read(state, {n: rows[n] for n in due}, tracker["statusField"])
    except BaseException:
        for n in due:
            last.pop(n, None)  # a read that failed is made again on the next pass
        raise
    written = []
    for n in due:
        landed, items = reads.get(n, (False, []))
        mine = [item for item in items if item[2] == tracker["number"]]
        if not landed or len(mine) != 1:
            continue
        item, project, _, status, writer = mine[0]
        if status != done or writer != PROJECT_AUTOMATION:
            continue
        try:
            if project not in memory.setdefault("fields", {}):
                memory["fields"][project] = fields(project, tracker["statusField"])
            field, options = memory["fields"][project]
            if merged not in options:
                raise Refused("the project has no %s status" % merged)
            if write(project, item, field, options[merged], tracker["statusField"]) != merged:
                raise Refused("read back another status after writing %s" % merged)
        except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
            say(f"Status of #{n} could not be corrected to {merged}: {str(error)[:200]}")
            continue
        written.append(n)
        say(SAID % (n, merged, done))
    return written
