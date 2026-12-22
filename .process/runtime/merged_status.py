"""A Task the process closed after its change merged reads Merged on the board; a Done is never rewritten.

Done is the owner's status. The board's `creator` of a status value names whoever FIRST gave the item a status (the
project's "item added" workflow, for nearly every item), not whoever wrote the current one, so it cannot tell the
owner's Done from any other: no status that reads Done is ever changed by the process."""
import subprocess
from .dispatch import Refused

FIELD = """query($id:ID!,$name:String!){node(id:$id){... on ProjectV2{field(name:$name){
  ... on ProjectV2SingleSelectField{id options{id name}}}}}}"""
WRITE = """mutation($project:ID!,$item:ID!,$field:ID!,$option:String!){updateProjectV2ItemFieldValue(input:{
  projectId:$project,itemId:$item,fieldId:$field,value:{singleSelectOptionId:$option}}){projectV2Item{id}}}"""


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


def correct(n, row, binding, memory, say, write=write_merged, fields=read_field, *, also=()):
    """Write Merged on one project item of a closed Task whose pull request merged, when its status is one of `also`
    (which the process itself put there: Ready). Done is the owner's and is never changed. True when written; a refusal
    or failure is said and left."""
    tracker, train = binding["project"]["tracker"], binding["project"]["train"]
    item, project, _, status, _ = row
    merged = train["mergedStatus"]
    if status not in also or status in (merged, tracker["doneStatus"]):
        return False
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
        return False
    say(f"Status of #{n} set to {merged}: its change merged")
    return True


def settle_closed(binding, state, n, pr, memory, say, *, read=read_rows, write=write_merged, fields=read_field):
    """After the process closed a merged Task's issue (the project no longer writes a status when an issue closes): the
    status is written Merged when it still reads Ready, with the same rules as the train's own write."""
    tracker = binding["project"]["tracker"]
    landed, items = read(state, {n: pr}, tracker["statusField"])[n]
    mine = [item for item in items if item[2] == tracker["number"]]
    if landed and len(mine) == 1:
        correct(n, mine[0], binding, memory, say, write, fields, also=(binding["project"]["train"]["readyStatus"],))
