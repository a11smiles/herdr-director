"""Print an issue's iteration on org project 2 (DiscipledChurch, "Multipli"), from one read. Run through
issue-iteration.sh.

Prints `#<n> Iteration: <title> <start> <days>d (current|past|future)`, the state against the machine's local date
(current when start <= today < start + days, past from the end day on, future before the start), or
`#<n> Iteration: none (backlog)` when the issue isn't on the project or has no iteration. Only the configured project
counts: its owner login and its number must both match. The read lists the issue's first 100 project items (GitHub's
largest page); a full page that doesn't hold the project is an incomplete read, never backlog.

It makes one `api graphql` query and no write.

Exit codes: 0 printed; 2 not exactly one positive decimal number (no gh call); 3 the issue doesn't exist, the
membership read is incomplete, or a gh call failed or returned unexpected output; 75 gh was rate-limited or the gate
refused the call.
"""
import datetime
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".process", "scripts"))
import set_status  # noqa: E402  (gh and its Failure classes; python3 -I leaves this folder off sys.path)

NAME = "issue-iteration"
USAGE = "usage: issue-iteration.sh <issue-number>"
RATE_LIMITED = 75
QUERY = """query($owner: String!, $name: String!, $n: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $n) {
    projectItems(first: 100) { pageInfo { hasNextPage } nodes {
      project { number owner { ... on Organization { login } ... on User { login } } }
      iteration: fieldValueByName(name: "Iteration") {
        ... on ProjectV2ItemFieldIterationValue { title startDate duration } }
    } }
  } }
}"""


def state(iteration, today):
    start = datetime.date.fromisoformat(iteration["startDate"])
    if today < start:
        return "future"
    return "current" if today < start + datetime.timedelta(days=iteration["duration"]) else "past"


def on_project(node):
    login = node["project"]["owner"].get("login")
    return (login is not None and login.casefold() == set_status.OWNER.casefold()
            and str(node["project"]["number"]) == set_status.PROJECT)


def read_line(number, today):
    owner, _, name = set_status.REPOSITORY.partition("/")
    missing = set_status.NotFound("#%d does not exist in %s" % (number, set_status.REPOSITORY))
    try:
        value = set_status.gh("api", "graphql", "-f", "query=" + QUERY, "-f", "owner=" + owner, "-f", "name=" + name,
                              "-F", "n=%d" % number)
    except set_status.RateLimited:
        raise
    except set_status.NotFound:
        raise missing
    issue = value["data"]["repository"]["issue"]
    if issue is None:
        raise missing
    items = issue["projectItems"]
    found = [node for node in items["nodes"] if on_project(node)]
    if not found:
        if items["pageInfo"]["hasNextPage"]:
            raise set_status.Failure("#%d is on more than 100 projects; the membership read is incomplete" % number)
        return "#%d Iteration: none (backlog)" % number
    iteration = found[0]["iteration"]
    if iteration is None:
        return "#%d Iteration: none (backlog)" % number
    return "#%d Iteration: %s %s %dd (%s)" % (number, iteration["title"], iteration["startDate"],
                                               iteration["duration"], state(iteration, today))


def main(args):
    if len(args) != 1 or not re.fullmatch(r"[1-9][0-9]*", args[0]):
        print("%s (one positive number; got %r)" % (USAGE, args), file=sys.stderr)
        return 2
    try:
        print(read_line(int(args[0]), datetime.date.today()))
        return 0
    except set_status.RateLimited as error:
        print("%s: %s" % (NAME, error), file=sys.stderr)
        return RATE_LIMITED
    except set_status.Failure as error:
        print("%s: %s" % (NAME, error), file=sys.stderr)
    except (KeyError, TypeError, ValueError) as error:
        print("%s: unexpected gh output: %r" % (NAME, error), file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
