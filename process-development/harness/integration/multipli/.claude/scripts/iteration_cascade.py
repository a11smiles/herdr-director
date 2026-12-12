"""Preview the iteration moves issue n's parent chain needs on org project 2 (#2475), from read-only GraphQL queries.
Run through iteration-cascade.sh <n> --dry-run; apply mode belongs to #2832, so without --dry-run it exits 2.

Reads (each issue's query at most once): n and its open non-Question descendants, breadth-first; each ancestor up the
parent chain; and, for each ancestor that is a Bug, Requirement or Task, its other open non-Question children and their
open non-Question descendants. Each query answers the issue's number, state, type, parent, its iteration on the
configured project (owner login and number both match) and its sub-issues with theirs. Sub-issues and project items
are read 100 at a time, following the cursor until every child, and the configured project's item, is found.

Targets (.process/workflows/issue-lifecycle.md status rule 3 and .process/workflows/questions.md), iterations ordered
by startDate and the backlog before every iteration; closed non-Question children never count and never move:
1. An issue with open non-Question children takes the latest target among them (bottom-up, so the whole chain does).
2. Every open non-Question child of a Bug, Requirement or Task whose target differs takes its parent's target, with
   its own open non-Question descendants. A Feature's or Epic's children are never pulled.
3. Every Question child, open or closed, takes its parent's final target.
Each closed non-Question link of n's parent chain is settled as its own root, bottom-up before the chain's top.

Prints, child first and parents bottom-up (each issue's open non-Question children's subtrees, n's branch first, then
by number; then its Questions by number; then the issue), one line per issue whose target differs from its iteration:
`move #<k> <Type>: <old> -> <new>`, an iteration as `<title> <startDate>` and none as `none (backlog)`, then
`dry run: <count> move(s), nothing changed`; with no move, `no move`. It makes no write.

Exit codes: 0 printed; 2 not one positive decimal number and --dry-run, or apply mode (no gh call); 3 an issue doesn't
exist, or a gh call failed or returned unexpected output (naming the issue); 75 gh was rate-limited or the gate refused
the call.
"""
import collections
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".process", "scripts"))
import set_status  # noqa: E402  (gh and its Failure classes; python3 -I leaves this folder off sys.path)
import issue_iteration  # noqa: E402  (on_project: the configured project's owner and number)

NAME = "iteration-cascade"
USAGE = "usage: iteration-cascade.sh <issue-number> --dry-run"
APPLY = "iteration-cascade: apply mode is not available yet (#2832); run with --dry-run"
RATE_LIMITED = 75
MOVERS = ("Bug", "Requirement", "Task")
QUESTION = "Question"
ITEMS = """pageInfo { hasNextPage endCursor } nodes {
      project { number owner { ... on Organization { login } ... on User { login } } }
      iteration: fieldValueByName(name: "Iteration") { ... on ProjectV2ItemFieldIterationValue { title startDate } } }"""
SUMMARY = "number state issueType { name } projectItems(first: 100) { %s }" % ITEMS
SUBS = "pageInfo { hasNextPage endCursor } nodes { %s }" % SUMMARY
ISSUE_QUERY = """query CascadeIssue($owner: String!, $name: String!, $n: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $n) { %s parent { number }
    subIssues(first: 100) { %s } } }
}""" % (SUMMARY, SUBS)
SUB_QUERY = """query CascadeSubIssues($owner: String!, $name: String!, $n: Int!, $after: String!) {
  repository(owner: $owner, name: $name) { issue(number: $n) { subIssues(first: 100, after: $after) { %s } } }
}""" % SUBS
ITEMS_QUERY = """query CascadeProjectItems($owner: String!, $name: String!, $n: Int!, $after: String!) {
  repository(owner: $owner, name: $name) { issue(number: $n) { projectItems(first: 100, after: $after) { %s } } }
}""" % ITEMS


class Reader:
    """The issues read: nodes {number: {open, kind, iteration}} for every issue seen (read or listed as a child), and
    read {number: {parent, children}} for every issue queried, its children by number."""

    def __init__(self):
        self.owner, _, self.name = set_status.REPOSITORY.partition("/")
        self.nodes, self.read = {}, {}

    def ask(self, number, query, after=None):
        """Issue <number> from one query (with the cursor `after` when given); a failure names the issue."""
        args = ["api", "graphql", "-f", "query=" + query, "-f", "owner=" + self.owner, "-f", "name=" + self.name,
                "-F", "n=%d" % number]
        if after is not None:
            args += ["-f", "after=" + after]
        try:
            value = set_status.gh(*args)
        except set_status.RateLimited:
            raise
        except set_status.Failure as error:
            raise set_status.Failure("#%d: %s" % (number, error))
        issue = value["data"]["repository"]["issue"]
        if issue is None:
            raise set_status.Failure("#%d does not exist in %s" % (number, set_status.REPOSITORY))
        return issue

    def iteration(self, number, items):
        """The iteration of issue <number>'s item on the configured project, reading later pages until it's found;
        None (the backlog) when it isn't on the project or has no iteration."""
        while True:
            found = [node for node in items["nodes"] if issue_iteration.on_project(node)]
            if found:
                return found[0]["iteration"] or None
            if not items["pageInfo"]["hasNextPage"]:
                return None
            items = self.ask(number, ITEMS_QUERY, items["pageInfo"]["endCursor"])["projectItems"]

    def note(self, summary):
        number = summary["number"]
        if number not in self.nodes:
            kind = summary["issueType"]["name"] if summary["issueType"] else None
            self.nodes[number] = {"open": summary["state"] == "OPEN", "kind": kind,
                                  "iteration": self.iteration(number, summary["projectItems"])}

    def load(self, number):
        """Query issue <number> once, with every page of its sub-issues."""
        if number in self.read:
            return
        try:
            issue = self.ask(number, ISSUE_QUERY)
            self.note(issue)
            subs, children = issue["subIssues"], []
            while True:
                for child in subs["nodes"]:
                    self.note(child)
                    children.append(child["number"])
                if not subs["pageInfo"]["hasNextPage"]:
                    break
                subs = self.ask(number, SUB_QUERY, subs["pageInfo"]["endCursor"])["subIssues"]
            parent = issue["parent"]["number"] if issue["parent"] else None
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise set_status.Failure("#%d: unexpected gh output: %r" % (number, error))
        self.read[number] = {"parent": parent, "children": sorted(children)}

    def counted(self, number):
        """Issue <number>'s open non-Question children, by number."""
        return [k for k in self.read[number]["children"] if self.nodes[k]["open"] and self.nodes[k]["kind"] != QUESTION]

    def questions(self, number):
        return [k for k in self.read[number]["children"] if self.nodes[k]["kind"] == QUESTION]

    def descend(self, number):
        """Query <number> and its open non-Question descendants, breadth-first."""
        queue = collections.deque([number])
        while queue:
            found = queue.popleft()
            self.load(found)
            queue.extend(k for k in self.counted(found) if k not in self.read)

    def gather(self, number):
        """Read everything the preview of <number> needs; the parent chain, <number> first."""
        self.descend(number)
        chain = [number]
        while self.read[chain[-1]]["parent"] is not None:
            parent = self.read[chain[-1]]["parent"]
            if parent in chain:
                raise set_status.Failure("#%d: the parent chain loops" % parent)
            self.load(parent)
            chain.append(parent)
            if self.nodes[parent]["kind"] in MOVERS:
                for child in self.counted(parent):
                    self.descend(child)
        return chain


def order(iteration):
    return (0,) if iteration is None else (1, iteration["startDate"], iteration["title"])


def targets(reader, roots):
    """Every read issue's, counted child's and Question's target, from rules 1 to 3, settling each root's tree."""
    target = {}

    def pull(number, value):
        target[number] = value
        if number in reader.read:
            for child in reader.counted(number):
                pull(child, value)

    def settle(number):
        children = reader.counted(number)
        for child in children:
            if child in reader.read:
                settle(child)
            else:
                target[child] = reader.nodes[child]["iteration"]
        own = reader.nodes[number]["iteration"]
        target[number] = max((target[k] for k in children), key=order) if children else own
        if reader.nodes[number]["kind"] in MOVERS:
            for child in children:
                if order(target[child]) != order(target[number]):
                    pull(child, target[number])

    for root in roots:
        settle(root)
    for number in reader.read:
        for question in reader.questions(number):
            target[question] = target[number]
    return target


def label(iteration):
    return "none (backlog)" if iteration is None else "%s %s" % (iteration["title"], iteration["startDate"])


def moves(reader, roots, via, target):
    """The move lines, child first and parents bottom-up; `via` maps an ancestor to the chain's child under it."""
    lines = []

    def line(number):
        node = reader.nodes[number]
        if order(node["iteration"]) != order(target[number]):
            lines.append("move #%d %s: %s -> %s" % (number, node["kind"] or "Issue", label(node["iteration"]),
                                                     label(target[number])))

    def walk(number):
        children = reader.counted(number)
        first = [via[number]] if via.get(number) in children else []
        for child in first + [k for k in children if k not in first]:
            if child in reader.read:
                walk(child)
        for question in reader.questions(number):
            line(question)
        line(number)

    for root in roots:
        walk(root)
    return lines


def preview(number):
    reader = Reader()
    chain = reader.gather(number)
    via = {parent: child for child, parent in zip(chain, chain[1:])}
    # A closed non-Question link of the chain doesn't count toward its parent; its own subtree is still previewed.
    roots = [child for child, parent in zip(chain, chain[1:])
             if child not in reader.counted(parent) and reader.nodes[child]["kind"] != QUESTION] + [chain[-1]]
    lines = moves(reader, roots, via, targets(reader, roots))
    if not lines:
        return ["no move"]
    return lines + ["dry run: %d move(s), nothing changed" % len(lines)]


def parse(args):
    """The issue number, or an exit code (2) after printing the refusal."""
    numbers = [a for a in args if not a.startswith("--")]
    flags = [a for a in args if a.startswith("--")]
    if len(numbers) != 1 or not re.fullmatch(r"[1-9][0-9]*", numbers[0]) or flags not in ([], ["--dry-run"]):
        print("%s (one positive number and --dry-run; got %r)" % (USAGE, args), file=sys.stderr)
        return None
    if not flags:
        print(APPLY, file=sys.stderr)
        return None
    return int(numbers[0])


def main(args):
    number = parse(args)
    if number is None:
        return 2
    try:
        print("\n".join(preview(number)))
        return 0
    except set_status.RateLimited as error:
        print("%s: %s" % (NAME, error), file=sys.stderr)
        return RATE_LIMITED
    except set_status.Failure as error:
        print("%s: %s" % (NAME, error), file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
