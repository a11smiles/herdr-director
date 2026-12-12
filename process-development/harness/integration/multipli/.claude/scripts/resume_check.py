"""The resume check (#2304): before an agent takes new work, each In Progress Task is reviewed for removed blockers.
Imported by start_task.py, which runs it first, and run alone through resume-check.sh.

Every agent runs as one GitHub identity and GitHub records no per-agent owner, so "its In Progress items" are all the
open issues of issue type Task whose Status on the project is In Progress (one paginated GraphQL query, never
`gh project item-list`). An item with no blockers is neither resumable nor waiting and isn't listed.

Blockers are the native dependencies, `repos/<repository>/issues/<n>/dependencies/blocked_by`, every page. A blocker
is merged into the train when it is closed as completed and one of its closing PRs (`closedByPullRequestsReferences`)
is merged, or when it is open and one of its closing PRs' head commit is contained in the newest train branch (the
prefix is project.json's train.branchPrefix, the newest is the greatest name; contained is the compare API's status
`identical` or `behind`). Any other blocker isn't merged: an open one is "not merged (open)"; a closed one that was not
completed, or has no merged PR, is "not merged (closed without merging)", waiting and never resumable.

An item is resumable when it has a blocker, every blocker is merged and it hasn't been continued. It has been
continued when its last `Resumed:` comment names exactly its current blocker set. start-task.sh posts that comment
once it has set the item up (`resumed`). One line per listed item, in issue number order:
`#N "<title>": resumable|waiting; blockers: #a merged, #b not merged (open)|(closed without merging)`; nothing is
printed when no item is listed.

Exit codes: 0 new work is allowed; 2 refused, an item is resumable (stderr names each resumable item and the
`start-task.sh <item>` to run; start-task.sh refuses only new work, a task whose Status is Todo, Planned or none; any other Status
is existing work, a resumable item included); 3 a read failed or returned something unexpected
(stderr names the item whose read failed; a failed In Progress listing names that); nothing is written then.
"""
import collections
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".process", "scripts"))
import set_status  # noqa: E402  (gh, api_listing, Failure and the repository; python3 -I leaves this folder off sys.path)

Blocker = collections.namedtuple("Blocker", "number merged closed")
Entry = collections.namedtuple("Entry", "number title blockers resumable")
Outcome = collections.namedtuple("Outcome", "code entries")

STATUS = "In Progress"
TASK = "Task"
UNEXPECTED = (set_status.Failure, KeyError, TypeError, ValueError)
IN_PROGRESS_QUERY = (
    'query InProgressTasks($after:String){organization(login:"%s"){projectV2(number:%s){'
    'items(first:100, after:$after, query:"status:\\"In Progress\\""){totalCount pageInfo{hasNextPage endCursor} '
    'nodes{fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name}} '
    'content{__typename ... on Issue{number title state issueType{name} repository{nameWithOwner}}}}}}}}')
CLOSING_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    closedByPullRequestsReferences(first: 100, includeClosedPrs: true) { totalCount nodes { number state headRefOid } }
  } }
}"""
PR_STATES = ("OPEN", "MERGED", "CLOSED")
COMMIT = re.compile(r"[0-9a-f]{40}")
CONTAINED = ("identical", "behind")
NOT_CONTAINED = ("ahead", "diverged")
RESUMED = re.compile(r"Resumed: every blocker \((#[1-9][0-9]*(?:, #[1-9][0-9]*)*)\) is merged into the train\.")


def read(what, call):
    """call()'s value; a failed or malformed read becomes a Failure that names what was being read."""
    try:
        return call()
    except UNEXPECTED as error:
        raise set_status.Failure("resume check: can't read %s: %s" % (what, error)) from error


def in_progress_page(after):
    """One page of the In Progress query: (nodes, totalCount, endCursor or None when it was the last page)."""
    args = ["-f", "query=" + IN_PROGRESS_QUERY % (set_status.OWNER, set_status.PROJECT)]
    items = set_status.gh("api", "graphql", *args, *(["-f", "after=" + after] if after else []))
    items = items["data"]["organization"]["projectV2"]["items"]
    nodes = items["nodes"]
    if not isinstance(nodes, list) or not isinstance(items["pageInfo"]["hasNextPage"], bool):
        raise TypeError("an In Progress page that isn't a list of nodes with a hasNextPage")
    return nodes, items["totalCount"], items["pageInfo"]["endCursor"] if items["pageInfo"]["hasNextPage"] else None


def in_progress_nodes():
    """Every node of the In Progress query, page by page; fewer or more nodes than totalCount is a failure."""
    found, after = [], None
    while True:
        nodes, total, after = in_progress_page(after)
        found.extend(nodes)
        if after is None:
            break
    if len(found) != total:
        raise set_status.Failure("%d of %d In Progress items" % (len(found), total))
    return found


def is_task(node):
    """Whether the node is an open issue, of any repository, whose issue type is Task and whose Status is In Progress."""
    content = node["content"]
    if content["__typename"] != "Issue":
        return False
    kind = content["issueType"]
    return (content["state"] == "OPEN" and kind is not None and kind["name"] == TASK
            and node["fieldValueByName"]["name"] == STATUS)


def in_progress_items():
    """[(number, title)] of the In Progress Tasks, in issue number order. A Task of another repository is a failure:
    its blockers are read from this repository, so it can't be judged, and it must not be skipped."""
    nodes = read("the In Progress items", lambda: [n["content"] for n in in_progress_nodes() if is_task(n)])
    for content in nodes:
        if (repository := content["repository"]["nameWithOwner"]) != set_status.REPOSITORY:
            raise set_status.Failure("resume check: the In Progress Task %s#%d is outside %s"
                                     % (repository, content["number"], set_status.REPOSITORY))
    return sorted((c["number"], c["title"]) for c in nodes)


def blocked_by(number):
    """The issue's blockers, every page, as REST records; each needs an integer number, a state of open or closed and
    a repository_url naming this repository (a closed one's state_reason is a required key, null allowed, read by
    `merged`). A blocker in another repository is a failure: its number would be judged
    by this repository's issue of the same number."""
    found = set_status.api_listing("repos/%s/issues/%d/dependencies/blocked_by" % (set_status.REPOSITORY, number))
    for record in found:
        if not isinstance(record["number"], int) or record["state"] not in ("open", "closed"):
            raise TypeError("a blocker record without an integer number and an open or closed state: %r" % record)
        if (repository := set_status.issue_repository(record)) != set_status.REPOSITORY:
            raise set_status.Failure("blocker #%d is in %s, outside %s" % (record["number"], repository,
                                                                           set_status.REPOSITORY))
    return sorted(found, key=lambda record: record["number"])


def closing_prs(number):
    """Every PR, open, merged or closed, that closes the issue: {"number", "state", "headRefOid"} nodes; nodes that
    aren't a list, a state other than OPEN, MERGED or CLOSED, a head that isn't a commit, or a different count than
    totalCount is a failure."""
    owner, _, name = set_status.REPOSITORY.partition("/")
    value = set_status.gh("api", "graphql", "-f", "query=" + CLOSING_QUERY, "-f", "owner=" + owner, "-f", "name=" + name,
                          "-F", "number=%d" % number)["data"]["repository"]["issue"]["closedByPullRequestsReferences"]
    nodes = value["nodes"]
    if not isinstance(nodes, list) or any(
            node["state"] not in PR_STATES or not COMMIT.fullmatch(node["headRefOid"]) for node in nodes):
        raise TypeError("closing PRs that aren't a list of PRs with a state and a head commit")
    if len(nodes) != value["totalCount"]:
        raise set_status.Failure("%d of %d closing PRs" % (len(nodes), value["totalCount"]))
    return nodes


def train_prefix():
    with open(set_status.PROJECT_FILE, encoding="utf-8") as f:
        prefix = json.load(f)["train"]["branchPrefix"]
    if not isinstance(prefix, str) or not prefix:
        raise ValueError("project.json's train.branchPrefix isn't a non-empty string")
    return prefix


def newest_train():
    """The newest train branch, the greatest name (train/<date>-<time>) under the prefix, or None when there is none.
    The matching-refs endpoint isn't paginated: its one answer lists every ref, so it is read once."""
    prefix = train_prefix()
    refs = set_status.gh("api", "repos/%s/git/matching-refs/heads/%s" % (set_status.REPOSITORY, prefix))
    if not isinstance(refs, list):
        raise TypeError("matching-refs answered %r, not a list of refs" % (refs,))
    names = [ref["ref"][len("refs/heads/"):] for ref in refs]
    if not all(name.startswith(prefix) for name in names):
        raise ValueError("a matching ref outside %s: %r" % (prefix, names))
    return max(names, default=None)


def contained(train, commit):
    """Whether the commit is in the train branch: the compare API's status is identical or behind."""
    status = set_status.gh("api", "repos/%s/compare/%s...%s?per_page=1" % (set_status.REPOSITORY, train, commit))["status"]
    if status not in CONTAINED + NOT_CONTAINED:
        raise ValueError("a compare status that isn't one of %s: %r" % (", ".join(CONTAINED + NOT_CONTAINED), status))
    return status in CONTAINED


class Train:
    """The newest train branch, read once, and only when an open blocker's PRs need it."""

    def __init__(self):
        self.read = False
        self.branch = None

    def holds(self, commit):
        if not self.read:
            self.branch, self.read = newest_train(), True
        return self.branch is not None and contained(self.branch, commit)


def merged(record, train):
    """Whether the blocker's REST record is merged into the train (see the module docstring). A closed blocker's PRs
    are read only when it was closed as completed."""
    if record["state"] == "closed":
        return record["state_reason"] == "completed" and any(
            pr["state"] == "MERGED" for pr in closing_prs(record["number"]))
    return any(train.holds(pr["headRefOid"]) for pr in closing_prs(record["number"]))


def continued(number, blockers):
    """Whether the item's last `Resumed:` comment, every page, names exactly the blockers (a list of Blocker)."""
    comments = set_status.api_listing("repos/%s/issues/%d/comments" % (set_status.REPOSITORY, number))
    last = [c["body"].strip() for c in comments if isinstance(c["body"], str) and c["body"].strip().startswith("Resumed:")]
    named = RESUMED.fullmatch(last[-1]) if last else None
    return named is not None and set(named.group(1).split(", ")) == {"#%d" % b.number for b in blockers}


def entry(number, title, train):
    """The Entry of an In Progress item, or None when it has no blockers."""
    def blockers():
        return [Blocker(record["number"], merged(record, train), record["state"] == "closed") for record in blocked_by(number)]
    found = read("#%d's blockers" % number, blockers)
    if not found:
        return None
    ready = all(b.merged for b in found) and not read("#%d's comments" % number, lambda: continued(number, found))
    return Entry(number, title, found, ready)


def entries():
    """The listed items, in issue number order."""
    train = Train()
    return [found for number, title in in_progress_items() if (found := entry(number, title, train)) is not None]


def describe(blocker):
    if blocker.merged:
        return "#%d merged" % blocker.number
    return "#%d not merged (%s)" % (blocker.number, "closed without merging" if blocker.closed else "open")


def listing(found):
    """One line per entry."""
    return ['#%d "%s": %s; blockers: %s' % (e.number, e.title, "resumable" if e.resumable else "waiting",
                                          ", ".join(describe(b) for b in e.blockers)) for e in found]


def check():
    """Run the check: print the listing. The code is 2 while an item is resumable (the caller prints `refusal`, or
    lets a task that isn't new work go on: start_task), otherwise 0. Returns the Outcome."""
    found = entries()
    for line in listing(found):
        print(line)
    return Outcome(2 if any(e.resumable for e in found) else 0, found)


def refusal(outcome):
    """The refusal line of an Outcome with code 2: each resumable item and the command to run."""
    return ("Refused: resume your In Progress items before new work: %s; run start-task.sh <item> for each; nothing "
            "was changed." % ", ".join('#%d "%s"' % (e.number, e.title) for e in outcome.entries if e.resumable))


def resumed(number, outcome):
    """Post the `Resumed:` comment on the item `number` when it is one of the outcome's resumable items."""
    for e in outcome.entries:
        if e.number == number and e.resumable:
            body = "Resumed: every blocker (%s) is merged into the train." % ", ".join("#%d" % b.number for b in e.blockers)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md") as f:
                f.write(body)
                f.flush()
                set_status.gh("issue", "comment", str(number), "--repo", set_status.REPOSITORY, "--body-file", f.name,
                              parse=False)


def main(args):
    if args:
        print("usage: resume-check.sh", file=sys.stderr)
        return 1
    return set_status.reported("resume-check", run_alone)


def run_alone():
    outcome = check()
    if outcome.code != 0:
        print(refusal(outcome), file=sys.stderr)
    return outcome.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
