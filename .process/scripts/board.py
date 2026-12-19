"""The project-2 item-Status read: ITEM_QUERY and project_item(). ../../scripts/set_status.py loads it through
library.load("board") and passes in its gh caller, the project's owner and number and its Status field's name (the
tracker's statusField, never a literal here); its docstring holds the exit codes. Output of the wrong shape raises
KeyError or TypeError, which set_status.py reports as exit 3.
"""
ITEM_QUERY = """query($owner: String!, $name: String!, $number: Int!, $statusField: String!) {
  repository(owner: $owner, name: $name) { issue(number: $number) { projectItems(first: 100) { nodes {
    id
    project { number owner { ... on Organization { login } ... on User { login } } }
    fieldValueByName(name: $statusField) { ... on ProjectV2ItemFieldSingleSelectValue { name } }
  } } } }
}"""


def project_item(gh, owner, project, repository, number, status_field):
    """{"id", "status"} of the issue's item on the owner's project (status None when unset), or None when the issue
    isn't on it. One GraphQL query about the one issue through gh, with every value a GraphQL variable (the Status
    field's name `status_field` included); items on other projects are skipped."""
    repository_owner, _, name = repository.partition("/")
    value = gh("api", "graphql", "-f", "query=" + ITEM_QUERY, "-f", "owner=" + repository_owner, "-f", "name=" + name,
               "-F", "number=%d" % number, "-f", "statusField=" + status_field)
    for node in value["data"]["repository"]["issue"]["projectItems"]["nodes"]:
        found = node["project"]
        if str(found["number"]) == project and found["owner"] == {"login": owner}:
            status = node["fieldValueByName"]
            return {"id": node["id"], "status": status["name"] if status is not None else None}
    return None


# One spelling for the board's statuses. GitHub compares a status option's name without regard to case and an owner
# may respell an option at any time, while the project's settings (tracker.statuses) name each status once. Everything
# read from GitHub is put into the project's own spelling here, a status is found among a field's options whatever
# its case, and a write names the option by its id. This file imports nothing of the kit and goes wherever
# set_status.py goes: the scripts import it and the runtime loads it by its path.
# The keys under which a GraphQL answer of the kit carries an item's single-select value.
VALUE_KEYS = ("fieldValueByName", "status", "value")


def names_of(tracker):
    """The status names of a tracker's settings, in whichever of its shapes: a list of {"name"} or of names."""
    statuses = tracker.get("statuses") if isinstance(tracker, dict) else None
    found = []
    for entry in statuses if isinstance(statuses, (list, tuple)) else ():
        name = entry.get("name") if isinstance(entry, dict) else entry
        if isinstance(name, str):
            found.append(name)
    return found


def same(first, second):
    """Whether two status names are the same status."""
    return isinstance(first, str) and isinstance(second, str) and first.casefold() == second.casefold()


def spelled(name, names):
    """`name` as the project spells it: the one of `names` it equals without regard to case, else itself."""
    if isinstance(name, str):
        for known in names:
            if same(known, name):
                return known
    return name


def project_spelling(answer, names):
    """Put every status in a parsed GitHub answer into the project's spelling, in place, and return the answer: the
    name of an item's single-select value and the names of a field's options. Nothing else is changed, and a name
    that is no status of the project stays as GitHub gave it."""
    if not names:
        return answer
    def walk(node, key):
        if isinstance(node, dict):
            if key in VALUE_KEYS and isinstance(node.get("name"), str):
                node["name"] = spelled(node["name"], names)
            options = node.get("options")
            for option in options if isinstance(options, list) else ():
                if isinstance(option, dict) and isinstance(option.get("name"), str):
                    option["name"] = spelled(option["name"], names)
            for below, value in node.items():
                walk(value, below)
        elif isinstance(node, list):
            for value in node:
                walk(value, key)
    walk(answer, None)
    return answer


def option(field, status):
    """The option of a single-select field ({"name", "options": [{"id", "name"}]}) that is `status`, whatever the
    case of either. A status the field does not have is a ValueError that names it and the options found."""
    options = field.get("options") if isinstance(field, dict) else None
    options = [row for row in options if isinstance(row, dict)] if isinstance(options, list) else []
    for row in options:
        if same(row.get("name"), status):
            return row
    found = ", ".join(str(row.get("name")) for row in options) or "none"
    raise ValueError("the project's %s field has no option %s (its options: %s)"
                     % ((field or {}).get("name") or "Status", status, found))
