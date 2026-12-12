"""Select the next Requirement for an agent by a fixed rule, or validate one (#2317). Run through
select-requirement.sh. No agent judgment is involved: the same project state gives the same answer every run.

    select-requirement.sh next --agent <name> [--ledger <path>]
    select-requirement.sh adopt <issue-number> --agent <name> [--ledger <path>]
    select-requirement.sh validate <issue-number>

Reads (GraphQL through `gh api graphql`, never `gh project item-list`): the project's Iteration field once, and every
open issue of type Requirement (an issue search for `type:Requirement`, so a Feature, Task, Bug or Question is never a
candidate) with its project Iteration and Status, its blockers and its sub-issues, open and closed. The search and each
issue's `blockedBy` and `subIssues` are read to their last page (`pageInfo`, then `node(id:)` for the rest of an
issue's connection); no decision is made on a partly read list, and a page that can't be read is exit 3.

Today is the machine's local calendar date; only a caller of main() in code (the tests) may give `day`, the command
line and the environment can't. An iteration is eligible when its start date is on or before today.

Each open Requirement is classified, first match wins, with one named reason:
  1. no iteration (backlog); backlog iteration <title> (an iteration titled Backlog, in any case, whatever its dates;
     the tracker's backlog is an unset Iteration); next iteration <title> (starts <date>)
  2. spans iterations <A>, <B> (its own and its sub-issues' iterations, none counting as one, hold more than one value)
  3. Status <S> is finished (tracker.completion.finished)
  4. blocked by open #a, #b (open blockers only; a blocker that is a Feature is ignored)
  5. claimed by <other agent> (in the ledger)
The eligible Requirements are ordered by their iteration's start date, oldest first, and the tie-break (two in one
iteration) is the lowest issue number, so the order is the same on every run. The first is selected; each later one is
skipped with `after #N in order`. Output: `Selected #N <title> (iteration <T>)`, the order line, then one
`Skipped #M: <reason>` line per other open Requirement in issue-number order.

The claims ledger is one JSON object {agent: issue number}, by default `.plans/requirement-claims.json` in the main
checkout (the parent of `git rev-parse --git-common-dir`, shared by every worktree); --ledger overrides the path. It is
the only record of who holds which Requirement. A missing file is an empty ledger. `next` refuses an agent whose claim
is an open Requirement whose Status isn't finished; a claim on a closed or finished one is released. `adopt` records a
holding that predates the script. Every read-check-write runs under an exclusive flock on `<ledger>.lock`, held from
the ledger read to the atomic write (a temporary file and os.replace), so two callers never get one Requirement.

`validate` refuses (exit 2) a Requirement whose own iteration and sub-issues' iterations hold more than one value, and
accepts a Feature whatever its children's iterations.

Exit codes: 0 selected, adopted or valid; 1 bad arguments, a wrong issue type, or adopting what isn't an open
Requirement; 2 refused (an unfinished claim, or an adopt that clashes with a claim) or invalid; 3 a gh call failed or
returned unexpected output, or the ledger is unreadable; 4 no Requirement is eligible.
"""
import collections
import contextlib
import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".process", "scripts"))
import new_issue  # noqa: E402  (the Iteration field read; python3 -I leaves this folder off sys.path)
import set_status  # noqa: E402  (gh, Failure, reported, the repository, the project and its finished Statuses)

USAGE = "usage: select-requirement.sh next --agent <name> | adopt <n> --agent <name> | validate <n> [--ledger <path>]"
ORDER = "Order: oldest iteration first, then lowest issue number."
REQUIREMENT, FEATURE, BACKLOG = "Requirement", "Feature", "backlog"
SEARCH_CAP = 1000  # the most matches a GitHub search returns across all its pages
UNEXPECTED = (KeyError, IndexError, TypeError, ValueError, OSError)
OPTIONS = {"next": ("--agent", "--ledger"), "adopt": ("--agent", "--ledger"), "validate": ()}
ITEMS = """projectItems(first: 100) { nodes { project { number owner { ... on Organization { login } } }
      status: fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
      iteration: fieldValueByName(name: "Iteration") { ... on ProjectV2ItemFieldIterationValue { title } } } }"""
BLOCKER, SUB = "number state issueType { name }", "number state " + ITEMS
ISSUE = """id number title state issueType { name } %s
    blockedBy(first: 50) { pageInfo { hasNextPage endCursor } nodes { %s } }
    subIssues(first: 50) { pageInfo { hasNextPage endCursor } nodes { %s } }""" % (ITEMS, BLOCKER, SUB)
SEARCH_QUERY = """query($q: String!, $after: String) {
  search(query: $q, type: ISSUE, first: 50, after: $after) {
    pageInfo { hasNextPage endCursor }
    issueCount
    nodes { ... on Issue { %s } }
  }
}""" % ISSUE
ISSUE_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $number) { %s } }
}""" % ISSUE
PAGE_QUERY = """query($id: ID!, $after: String) {
  node(id: $id) { ... on Issue { %s(first: 50, after: $after) { pageInfo { hasNextPage endCursor } nodes { %s } } } }
}"""
FIELDS = {"blockedBy": BLOCKER, "subIssues": SUB}

# blockers: (number, state, issue type); subs: (number, project Iteration title or None).
Issue = collections.namedtuple("Issue", "number title kind status iteration blockers subs")
# What each reason check needs: the iterations' start dates, today, the claims and the asking agent.
Context = collections.namedtuple("Context", "starts day claims agent")


class Usage(Exception):
    """A malformed command line: the usage is printed and the exit code is 1."""


def parse(args):
    """(command, issue number or None, agent or None, ledger path or None) of a command line, or a Usage."""
    if not args or args[0] not in OPTIONS:
        raise Usage()
    command, rest, number = args[0], args[1:], None
    if command != "next":
        if not rest or not re.fullmatch(r"[1-9][0-9]{0,8}", rest[0]):
            raise Usage()
        number, rest = int(rest[0]), rest[1:]
    found = {}
    for index in range(0, len(rest), 2):
        if rest[index] not in OPTIONS[command] or rest[index] in found or index + 1 >= len(rest):
            raise Usage()
        found[rest[index]] = rest[index + 1]
    agent = found.get("--agent")
    if command != "validate" and (agent is None or not re.fullmatch(r"\S+", agent)):
        raise Usage()
    return command, number, agent, found.get("--ledger")


def graphql(query, **variables):
    """The `data` of a GraphQL call; an integer variable is sent as a number (-F), any other as a string (-f)."""
    args = ["api", "graphql", "-f", "query=" + query]
    for name, value in variables.items():
        args += ["-F" if isinstance(value, int) else "-f", "%s=%s" % (name, value)]
    answer = set_status.gh(*args)
    if answer.get("errors"):
        raise set_status.Failure("gh api graphql returned errors: %s" % answer["errors"])
    return answer["data"]


def whole(connection, node_id, field):
    """Every node of an issue's blockedBy or subIssues connection: the first page it came with, then each next page
    until pageInfo says there is none. A next page with no cursor, or one that can't be read, is a Failure."""
    nodes, info = list(connection["nodes"]), connection["pageInfo"]
    while info["hasNextPage"]:
        if not info["endCursor"]:
            raise set_status.Failure("%s of %s has a next page and no cursor" % (field, node_id))
        page = graphql(PAGE_QUERY % (field, FIELDS[field]), id=node_id, after=info["endCursor"])["node"][field]
        nodes += page["nodes"]
        info = page["pageInfo"]
    return nodes


def project_values(node):
    """(Status, Iteration title) of the node's item on the tracker's project, each None when unset or off the project;
    items of other projects (or another owner's) are skipped."""
    for item in node["projectItems"]["nodes"]:
        project = item["project"]
        if str(project["number"]) == set_status.PROJECT and (project["owner"] or {}).get("login") == set_status.OWNER:
            return (item["status"] or {}).get("name"), (item["iteration"] or {}).get("title")
    return None, None


def read_issue(node):
    """The Issue of a GraphQL issue node, its blockers and sub-issues read to their last page."""
    status, iteration = project_values(node)
    blockers = [(each["number"], each["state"], (each["issueType"] or {}).get("name"))
                for each in whole(node["blockedBy"], node["id"], "blockedBy")]
    subs = [(each["number"], project_values(each)[1]) for each in whole(node["subIssues"], node["id"], "subIssues")]
    kind = (node["issueType"] or {}).get("name")
    return Issue(node["number"], node["title"], kind, status, iteration, blockers, subs)


def open_requirements():
    """Every open issue of type Requirement, search page by search page, in the order the search lists them."""
    found, after, count = [], None, None
    while True:
        page = graphql(SEARCH_QUERY, q="repo:%s is:issue is:open type:%s" % (set_status.REPOSITORY, REQUIREMENT),
                       **({} if after is None else {"after": after}))["search"]
        if count is None:
            count = page["issueCount"]
            if count > SEARCH_CAP:
                raise set_status.Failure("the issue search found %d open Requirements, more than the %d a search "
                                         "returns; not every Requirement could be read" % (count, SEARCH_CAP))
        found += [read_issue(node) for node in page["nodes"]]
        if not page["pageInfo"]["hasNextPage"]:
            if len(found) != count:
                raise set_status.Failure("the issue search found %d open Requirements but %d were read; not every "
                                         "Requirement could be read" % (count, len(found)))
            return found
        after = page["pageInfo"]["endCursor"]
        if not after:
            raise set_status.Failure("the issue search has a next page and no cursor")


def iteration_starts():
    """{iteration title: start date} of every iteration of the project's Iteration field, completed ones too."""
    return {found["title"]: datetime.date.fromisoformat(found["startDate"])
            for found in new_issue.iterations(new_issue.iteration_field())}


def label(iteration):
    return "none" if iteration is None else iteration


def span(issue):
    """{iteration: the number of the first sub-issue in it (None for the Requirement's own)} when the Requirement's
    own iteration and its sub-issues' (open and closed; none counts as one) hold more than one value, own first; else
    None."""
    values = {issue.iteration: None}
    for number, iteration in issue.subs:
        values.setdefault(iteration, number)
    return values if len(values) > 1 else None


def backlog_reason(issue, context):
    if issue.iteration is None:
        return "no iteration (backlog)"
    if issue.iteration.strip().casefold() == BACKLOG:
        return "backlog iteration %s" % issue.iteration
    if issue.iteration not in context.starts:
        raise set_status.Failure("the Iteration field has no iteration %r (#%d's)" % (issue.iteration, issue.number))
    if context.starts[issue.iteration] > context.day:
        return "next iteration %s (starts %s)" % (issue.iteration, context.starts[issue.iteration].isoformat())
    return None


def span_reason(issue, context):
    values = span(issue)
    return None if values is None else "spans iterations %s" % ", ".join(label(each) for each in values)


def finished_reason(issue, context):
    return "Status %s is finished" % issue.status if issue.status in set_status.FINISHED else None


def blocked_reason(issue, context):
    """Open blockers only; a blocker that is a Feature never blocks (#2317 criterion 8)."""
    open_blockers = sorted(number for number, state, kind in issue.blockers if state == "OPEN" and kind != FEATURE)
    return "blocked by open %s" % ", ".join("#%d" % number for number in open_blockers) if open_blockers else None


def claimed_reason(issue, context):
    holders = sorted(agent for agent, number in context.claims.items()
                     if number == issue.number and agent != context.agent)
    return "claimed by %s" % ", ".join(holders) if holders else None


CHECKS = (backlog_reason, span_reason, finished_reason, blocked_reason, claimed_reason)


def skip_reason(issue, context):
    """Why the Requirement can't be selected (the first CHECKS match), or None when it is eligible."""
    for check in CHECKS:
        found = check(issue, context)
        if found:
            return found
    return None


def unfinished(claims, agent, issues):
    """The Issue of the Requirement the agent holds when it is open and its Status isn't finished; else None."""
    held = [issue for issue in issues if issue.number == claims.get(agent)]
    return held[0] if held and held[0].status not in set_status.FINISHED else None


def read_ledger(path):
    """{agent: issue number} from the ledger file; a missing file is an empty ledger, an unreadable or malformed one a
    Failure."""
    try:
        with open(path, encoding="utf-8") as f:
            claims = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise set_status.Failure("can't read the ledger %s: %s" % (path, error))
    if not isinstance(claims, dict) or any(type(number) is not int for number in claims.values()):
        raise set_status.Failure("the ledger %s isn't an object of agent: issue number" % path)
    return claims


def write_ledger(path, claims):
    """Write the claims atomically: a temporary file beside the ledger, then os.replace."""
    with tempfile.NamedTemporaryFile("w", dir=os.path.dirname(path), delete=False, encoding="utf-8") as f:
        json.dump(claims, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(f.name, path)


@contextlib.contextmanager
def locked(path):
    """An exclusive flock on <ledger>.lock, held until the block ends."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def default_ledger():
    """.plans/requirement-claims.json in the main checkout, the parent of git's common dir, so every worktree shares
    one ledger."""
    done = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True,
                          text=True)
    if done.returncode != 0:
        raise set_status.Failure("can't find the main checkout: %s" % done.stderr.strip())
    return os.path.join(os.path.dirname(done.stdout.strip()), ".plans", "requirement-claims.json")


def refusal(agent, issue):
    return "Refused: %s has #%d %s (Status %s) not yet complete." % (agent, issue.number, issue.title,
                                                                    issue.status or "none")


def select(agent, ledger, day):
    """`next`: the exit code. Under the ledger's lock: refuse an agent with an unfinished claim, else release its old
    claim, classify every open Requirement, record the first eligible one for the agent and print the outcome."""
    with locked(ledger):
        claims = read_ledger(ledger)
        starts, issues = iteration_starts(), open_requirements()
        held = unfinished(claims, agent, issues)
        if held is not None:
            print(refusal(agent, held), file=sys.stderr)
            return 2
        before = dict(claims)
        claims.pop(agent, None)
        context = Context(starts, day, claims, agent)
        reasons = {issue.number: skip_reason(issue, context) for issue in issues}
        eligible = sorted((issue for issue in issues if reasons[issue.number] is None),
                          key=lambda issue: (starts[issue.iteration], issue.number))
        if eligible:
            claims[agent] = eligible[0].number
        if claims != before:
            write_ledger(ledger, claims)
    chosen = eligible[0] if eligible else None
    print("Selected #%d %s (iteration %s)\n%s" % (chosen.number, chosen.title, chosen.iteration, ORDER) if chosen
          else "No Requirement is eligible.")
    for issue in sorted(issues, key=lambda issue: issue.number):
        if issue is not chosen:
            print("Skipped #%d: %s" % (issue.number, reasons[issue.number] or "after #%d in order" % chosen.number))
    return 0 if chosen else 4


def adopt(number, agent, ledger):
    """`adopt`: record that the agent already holds open Requirement #number; the exit code."""
    with locked(ledger):
        claims = read_ledger(ledger)
        issues = open_requirements()
        if number not in [issue.number for issue in issues]:
            print("adopt: #%d isn't an open Requirement" % number, file=sys.stderr)
            return 1
        held = unfinished(claims, agent, issues)
        if held is not None:
            print("%s Adopt refused." % refusal(agent, held), file=sys.stderr)
            return 2
        holders = [other for other, claimed in claims.items() if claimed == number]
        if holders:
            print("Refused: #%d is held by %s." % (number, ", ".join(holders)), file=sys.stderr)
            return 2
        write_ledger(ledger, {**claims, agent: number})
    print("Adopted #%d for %s." % (number, agent))
    return 0


def validate(number):
    """`validate`: the exit code of the span check of issue #number."""
    owner, _, name = set_status.REPOSITORY.partition("/")
    issue = read_issue(graphql(ISSUE_QUERY, owner=owner, name=name, number=number)["repository"]["issue"])
    if issue.kind == FEATURE:
        print("Valid: a Feature may span iterations.")
        return 0
    if issue.kind != REQUIREMENT:
        print("validate: #%d is a %s, not a Requirement or a Feature" % (number, issue.kind or "issue with no type"),
              file=sys.stderr)
        return 1
    values = span(issue)
    if values is None:
        print("Valid: Requirement #%d and its sub-issues are all in iteration %s." % (number, label(issue.iteration)))
        return 0
    others = list(values.items())[1:]
    print("Invalid: Requirement #%d spans iterations %s (%s)." % (
        number, ", ".join(label(each) for each in values),
        ", ".join("#%d in %s" % (first, label(each)) for each, first in others)), file=sys.stderr)
    return 2


def run(command, number, agent, ledger, day):
    if command == "validate":
        return validate(number)
    ledger = os.path.abspath(ledger) if ledger else default_ledger()
    return select(agent, ledger, day) if command == "next" else adopt(number, agent, ledger)


def main(args, day=None):
    try:
        command, number, agent, ledger = parse(args)
    except Usage:
        print(USAGE, file=sys.stderr)
        return 1
    day = day or datetime.date.today()
    return set_status.reported("select-requirement", lambda: run(command, number, agent, ledger, day), UNEXPECTED)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
