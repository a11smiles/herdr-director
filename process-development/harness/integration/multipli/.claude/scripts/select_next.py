"""Select the next issue to work on, on org project 2 (DiscipledChurch, "Multipli"): every Not Ready issue before any
new issue (#2300). Run through select-next.sh.

The project's items are read with one GraphQL query (QUERY). The Not Ready issues are printed first, one line each,
`not-ready #<number> <title>`. `--stream <label>` (repeatable, a label of project.json's labels.stream) limits them to
the issues sharing any of those stream:* labels; with none, every stream's issues are listed. With no Not Ready issue,
every open Todo, Planned or no-Status issue of the current iteration that isn't a Question, oldest first, is printed
as `new #<number> <title>`, so a launch path can take the first one that passes readiness. While any in-scope Not
Ready issue exists no `new` line is printed. Only this repository's issues count: the project is organization-wide.
The items and the iteration are read once, and both lists come from that snapshot.

Exit codes: 0 a selection printed; 1 bad arguments; 2 nothing eligible; 3 a gh call failed or returned unexpected output.
"""
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".process", "scripts"))
import set_status  # noqa: E402  (gh, the project and reported; python3 -I leaves this folder off sys.path)

USAGE = "usage: select-next.sh [--stream <stream:label>]..."
NOT_READY = "Not Ready"
STARTABLE = ("Todo", "Planned", None)  # the Statuses of an issue that may be started
QUERY = """query($owner: String!, $number: Int!, $after: String) {
  organization(login: $owner) { projectV2(number: $number) {
    items(first: 100, after: $after) { totalCount pageInfo { hasNextPage endCursor } nodes {
      status: fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
      iteration: fieldValueByName(name: "Iteration") { ... on ProjectV2ItemFieldIterationValue { title } }
      content { ... on Issue { number title state createdAt repository { nameWithOwner } issueType { name }
        labels(first: 100) { nodes { name } } } }
    } }
  } }
}"""


def read_page(after=None):
    """One page of the project's items, as (nodes, pageInfo, totalCount), after the cursor `after` when given. A reply
    without the items, with nodes that aren't a list, or without pageInfo or an integer totalCount is a Failure."""
    arguments = ["api", "graphql", "-f", "query=" + QUERY, "-f", "owner=" + set_status.OWNER,
                 "-F", "number=" + set_status.PROJECT]
    if after is not None:
        arguments += ["-f", "after=" + after]
    value = set_status.gh(*arguments)
    try:
        items = value["data"]["organization"]["projectV2"]["items"]
        nodes, info, total = items["nodes"], items["pageInfo"], items["totalCount"]
    except (KeyError, TypeError):
        raise set_status.Failure("the project items query returned no items (data.organization.projectV2.items)")
    if not isinstance(nodes, list):
        raise set_status.Failure("the project items query returned nodes that aren't a list")
    if not isinstance(info, dict) or not isinstance(total, int):
        raise set_status.Failure("the project items query returned no pageInfo or totalCount")
    return nodes, info, total


def read_items():
    """The project's items, every page, as the query returns them. A Failure when a page's hasNextPage isn't true or
    false, when a page that says another follows has no endCursor (a nonempty text) or one already used in this read
    (it would never end), or when the totalCount differs from the items read: the read was cut short."""
    nodes, after, seen = [], None, set()
    while True:
        page, info, total = read_page(after)
        nodes += page
        if not isinstance(info.get("hasNextPage"), bool):
            raise set_status.Failure("the project items query's hasNextPage isn't true or false: %r"
                                     % info.get("hasNextPage"))
        if not info["hasNextPage"]:
            break
        after = info.get("endCursor")
        if not isinstance(after, str) or not after:
            raise set_status.Failure("the project items query returned hasNextPage without an endCursor")
        if after in seen:
            raise set_status.Failure("the project items query returned the endCursor %s twice" % after)
        seen.add(after)
    if total != len(nodes):
        raise set_status.Failure("the project items query's totalCount %d differs from the %d items read"
                                 % (total, len(nodes)))
    return nodes


def check_state_and_status(content, status):
    """A Failure unless the issue's state is OPEN or CLOSED and a Status that isn't null is an object with a string
    name: a state or Status that can't be read can't be filtered on, and going on anyway would skip an issue (a null
    state) or make it a new one (a Status with no name)."""
    number = content["number"]
    if content["state"] not in ("OPEN", "CLOSED"):
        raise set_status.Failure("#%d's state isn't OPEN or CLOSED: %r" % (number, content["state"]))
    if status is not None and not (isinstance(status, dict) and isinstance(status.get("name"), str)):
        raise set_status.Failure("#%d's Status has no name: %r" % (number, status))


def check_iteration(number, iteration):
    """A Failure unless an Iteration that isn't null is an object with a string title: an untitled one would match no
    iteration, so the issue would be skipped as if it were in the backlog."""
    if iteration is not None and not (isinstance(iteration, dict) and isinstance(iteration.get("title"), str)):
        raise set_status.Failure("#%d's Iteration has no title: %r" % (number, iteration))


def check_text_fields(content):
    """A Failure unless the issue's title is text, its issue type (when it has one) has a name and its labels are a list
    of objects with a name: the title is printed, the type decides whether it is a Question and the labels decide its
    stream, so a field that can't be read can't be left out."""
    number = content["number"]
    if not isinstance(content["title"], str):
        raise set_status.Failure("#%d's title isn't text: %r" % (number, content["title"]))
    if content["issueType"] is not None and not (isinstance(content["issueType"], dict)
                                                 and isinstance(content["issueType"].get("name"), str)):
        raise set_status.Failure("#%d's issue type has no name: %r" % (number, content["issueType"]))
    labels = content["labels"].get("nodes") if isinstance(content["labels"], dict) else None
    if not isinstance(labels, list):
        raise set_status.Failure("#%d's labels aren't a list: %r" % (number, content["labels"]))
    for label in labels:
        if not (isinstance(label, dict) and isinstance(label.get("name"), str)):
            raise set_status.Failure("#%d's label has no name: %r" % (number, label))


def issue(node):
    """The node's issue as a dict: number, title, state, creation time, Status and Iteration (None when it has none),
    issue type name (None when it has none) and the names of its labels. An issue without a number, or whose createdAt
    isn't a date, or whose state, Status, Iteration, title, issue type or labels can't be read (check_state_and_status,
    check_iteration, check_text_fields), is a Failure."""
    content = node["content"]
    if not isinstance(content.get("number"), int):
        raise set_status.Failure("an item's issue has no number: %r" % content)
    try:
        created = datetime.datetime.fromisoformat(content["createdAt"].replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        raise set_status.Failure("#%d's createdAt isn't a date: %r" % (content["number"], content["createdAt"]))
    kind, status, iteration = content["issueType"], node["status"], node["iteration"]
    check_state_and_status(content, status)
    check_iteration(content["number"], iteration)
    check_text_fields(content)
    return {"number": content["number"], "title": content["title"], "state": content["state"],
            "created": created,
            "status": None if status is None else status["name"],
            "iteration": None if iteration is None else iteration["title"],
            "type": None if kind is None else kind["name"],
            "labels": [label["name"] for label in content["labels"]["nodes"]]}


def oldest_first(found):
    """The issues oldest first by creation time; issues created at the same time by issue number, lowest first. The
    order the query returns them in is never relied on, so it is the same on every run."""
    return sorted(found, key=lambda one: (one["created"], one["number"]))


def in_repository(node):
    """Whether the item's issue belongs to this repository: the project is organization-wide, and an issue number
    means nothing without its repository. A repository without a nameWithOwner (text) is a Failure."""
    repository = node["content"]["repository"]
    if not (isinstance(repository, dict) and isinstance(repository.get("nameWithOwner"), str)):
        raise set_status.Failure("#%s's repository has no nameWithOwner: %r" % (node["content"].get("number"), repository))
    return repository["nameWithOwner"] == set_status.REPOSITORY


def issues():
    """The project's issues of this repository, oldest first; an item that isn't an issue (a draft, empty content) and
    one of another repository are skipped."""
    return oldest_first(issue(node) for node in read_items() if node["content"] and in_repository(node))


def is_open(found):
    return found["state"] == "OPEN"


def in_iteration(found, iteration):
    return found["iteration"] == iteration


def startable(found):
    """Whether the issue's Status is one a start accepts and it isn't a Question (set_status.is_question, applied to the
    issue as a record of its number, type and labels)."""
    record = {"number": found["number"], "type": None if found["type"] is None else {"name": found["type"]},
              "labels": [{"name": name} for name in found["labels"]]}
    return found["status"] in STARTABLE and not set_status.is_question(record)


def scope(found, iteration, streams=()):
    """The issues in the selection scope (#2300): open, in the current iteration `iteration`, and sharing a stream:*
    label with `streams` (every stream when it is empty). A closed issue, one in another iteration or the backlog and
    another stream's are out of scope."""
    return [one for one in found if is_open(one) and in_iteration(one, iteration) and in_streams(one, streams)]


def check_iterations(field):
    """A Failure unless every iteration of the Iteration field (completed ones included) has a nonempty text title, a
    startDate that is a date and an integer duration."""
    configuration = field["configuration"]
    for found in configuration["iterations"] + configuration["completedIterations"]:
        if not (isinstance(found, dict) and isinstance(found.get("title"), str) and found["title"]):
            raise set_status.Failure("an iteration title isn't a nonempty text: %r" % (found,))
        try:
            datetime.date.fromisoformat(found["startDate"])
        except (ValueError, TypeError):
            raise set_status.Failure("an iteration startDate isn't a date: %r" % (found,))
        if not isinstance(found.get("duration"), int) or isinstance(found["duration"], bool):
            raise set_status.Failure("an iteration duration isn't a number: %r" % (found,))


def current_iteration():
    """The title of the project's current iteration, from new_issue (#2312). Imported here: new_issue pulls in more
    modules than the Not Ready check start_task makes needs. Every iteration of the field must have a nonempty text
    title, a startDate that is a date and a whole number of days as its duration, or it is a Failure: the title is the
    scope, and a title that can't be read would drop the current iteration's issues out of it."""
    import new_issue
    field = new_issue.iteration_field()
    check_iterations(field)
    ordered = new_issue.iterations(field)
    try:
        return ordered[new_issue.current_iteration(ordered, new_issue.today())]["title"]
    except new_issue.Refusal as error:  # today is in no iteration
        raise set_status.Failure(str(error))


def snapshot():
    """The project's issues of this repository, oldest first, and the current iteration, each read once: the one
    snapshot both the Not Ready and the new issues are derived from."""
    return issues(), current_iteration()


def not_ready_in(found, iteration, streams=()):
    """The Not Ready issues of the snapshot in scope (see scope)."""
    return scope([one for one in found if one["status"] == NOT_READY], iteration, streams)


def new_in(found, iteration, streams=()):
    """The startable, non-Question issues of the snapshot in scope, oldest first."""
    return [one for one in scope(found, iteration, streams) if startable(one)]


def in_streams(found, streams):
    """Whether the issue shares any stream:* label with `streams`; every issue does when `streams` is empty (a caller
    with no stream has no other stream to exclude)."""
    return not streams or bool(set(found["labels"]) & set(streams))


def not_ready(streams=()):
    """The Not Ready issues in scope (see scope): open, of the current iteration, sharing a stream:* label with
    `streams` (every stream's when it is empty)."""
    found, iteration = snapshot()
    return not_ready_in(found, iteration, streams)


def select(streams=()):
    """Print the snapshot's Not Ready issues, or, when it holds none, every eligible new issue, oldest first."""
    found, iteration = snapshot()
    waiting = not_ready_in(found, iteration, streams)
    for one in waiting:
        print("not-ready #%d %s" % (one["number"], one["title"]))
    if waiting:
        return 0
    eligible = new_in(found, iteration, streams)
    for one in eligible:
        print("new #%d %s" % (one["number"], one["title"]))
    return 0 if eligible else 2


def stream_labels():
    """The stream:* labels project.json allows (labels.stream)."""
    with open(set_status.PROJECT_FILE, encoding="utf-8") as f:
        return json.load(f)["labels"]["stream"]


def parse(args):
    """The stream labels the arguments give, or None when they aren't `[--stream <label>]...` of allowed labels (the
    reason is printed)."""
    streams, allowed = [], stream_labels()
    while args:
        if args[0] != "--stream" or len(args) < 2:
            print(USAGE, file=sys.stderr)
            return None
        if args[1] not in allowed:
            print("select-next: %s isn't a stream label of project.json" % args[1], file=sys.stderr)
            return None
        streams.append(args[1])
        args = args[2:]
    return streams


def main(args):
    streams = parse(args)
    if streams is None:
        return 1
    return set_status.reported("select-next", lambda: select(streams))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
