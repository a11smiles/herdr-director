"""Print the In Progress issues of org project 2 with their last activity, for `director-state stalls --activity`.
Run through director-activity.sh.

`gh api graphql` reads the project's In Progress items, a page of ITEMS at a time, each page after the last one's
cursor until one has no next page; then one aliased request reads, for every issue, its own `issue-<n>-` branches,
and one more request for the issues with a next page of branches (each after its own cursor) until none has.
Each issue's three signals come from:
- statusChanged: the Status field value's updatedAt on the issue's project item;
- commit: the newest committedDate among the branches whose name starts exactly `issue-<n>-` (so #23 never reads
  `issue-230-...`), read for that issue alone (REFS branches at a time, every page), so the many branches of
  other issues never push it out and a branch on a later page is read. linkedBranches isn't used, since a branch made with git isn't linked to its issue;
- comment: the newest issue comment's createdAt.

It prints a JSON list, one object for each issue: {"task", "statusChanged", "commit", "comment"}, each time with its
UTC offset and commit and comment null when there is none. An item that isn't an issue, whose content is null (inaccessible) or that is from another repository
(or has no repository) is left out, so another repository's issue number is never matched to this one's. A failed request
or an unexpected answer is exit 1 with one line on stderr and nothing on stdout; a refusal by the gh gate (exit 75)
is exit 75 with `director-activity: refused: ` and the gate's line on stderr.
"""
import datetime
import json
import subprocess
import sys

OWNER, REPOSITORY, PROJECT = "DiscipledChurch", "multipli", 2
ITEMS = 100
REFS = 20
ITEMS_QUERY = ('query($after:String){organization(login:"%s"){projectV2(number:%d){items(first:%d, after:$after, '
               'query:"status:\\"In Progress\\""){pageInfo{hasNextPage endCursor} '
               'nodes{content{... on Issue{number repository{nameWithOwner} comments(last:1){nodes{createdAt}}}} '
               'fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{updatedAt}}}}}}}'
               % (OWNER, PROJECT, ITEMS))
BRANCH_FIELD = ('i%d:refs(refPrefix:"refs/heads/", query:"issue-%d-", first:%d%s, '
                'orderBy:{field:TAG_COMMIT_DATE, direction:DESC}){pageInfo{hasNextPage endCursor} '
                'nodes{name target{... on Commit{committedDate}}}}')
BRANCHES_QUERY = 'query{repository(owner:"%s", name:"%s"){%s}}'


REFUSED = 75  # the gh gate's refusal (EX_TEMPFAIL): a rate-limit hold, not a failed read


class Failure(Exception):
    pass


class Refused(Failure):
    """The gh gate refused a call; the text is the gate's own line."""


def utc(text):
    """GitHub's time `text` (ending in Z) as an ISO 8601 time with its UTC offset."""
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).isoformat()


def request(*arguments):
    """The `data` of one GraphQL request made with the `gh api graphql` arguments."""
    try:
        done = subprocess.run(["gh", "api", "graphql"] + list(arguments), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as error:
        raise Failure("gh can't be run: %s" % error.strerror)
    if done.returncode == REFUSED:
        raise Refused(" ".join(done.stderr.decode("utf-8", "replace").split()))
    if done.returncode != 0:
        raise Failure("gh api graphql failed (exit %d)" % done.returncode)
    try:
        return json.loads(done.stdout.decode("utf-8"))["data"]
    except (ValueError, KeyError, TypeError):
        raise Failure("gh api graphql returned unexpected output")


def issue_nodes():
    """The project's In Progress item nodes, every page."""
    nodes, after = [], None
    while True:
        arguments = ["-f", "query=" + ITEMS_QUERY] + ([] if after is None else ["-f", "after=" + after])
        page = request(*arguments)["organization"]["projectV2"]["items"]
        nodes += page["nodes"]
        if page["pageInfo"]["hasNextPage"] is not True:
            return nodes
        after = str(page["pageInfo"]["endCursor"])


def newest_commit(branches, number):
    """The newest committedDate among the branches named `issue-<number>-...`, else None."""
    prefix = "issue-%d-" % number
    found = [b["target"]["committedDate"] for b in branches if b["name"].startswith(prefix)]
    return utc(max(found)) if found else None


def branches_of(numbers):
    """{issue number: all its branches' nodes} from one aliased request, then one more for the issues that have a next
    page (each after its own cursor) until none has; no request for no issue."""
    found = {number: [] for number in numbers}
    asked = {number: "" for number in numbers}
    while asked:
        fields = " ".join(BRANCH_FIELD % (number, number, REFS, after) for number, after in asked.items())
        data = request("-f", "query=" + BRANCHES_QUERY % (OWNER, REPOSITORY, fields))["repository"]
        pages = {number: data["i%d" % number] for number in asked}
        asked = {number: ", after:%s" % json.dumps(str(page["pageInfo"]["endCursor"]))
                 for number, page in pages.items() if page["pageInfo"]["hasNextPage"] is True}
        for number, page in pages.items():
            found[number] += page["nodes"]
    return found


def is_this_repositorys_issue(node):
    """True for an item whose content is an issue of OWNER/REPOSITORY, exactly as GitHub names it."""
    content = node["content"] or {}
    return content.get("number") is not None and \
        (content.get("repository") or {}).get("nameWithOwner") == "%s/%s" % (OWNER, REPOSITORY)


def activity(nodes):
    """The list of issues as the docstring says, from the project's item nodes."""
    issues = [node for node in nodes if is_this_repositorys_issue(node)]
    branches = branches_of([node["content"]["number"] for node in issues])
    rows = []
    for node in issues:
        number = node["content"]["number"]
        comments = node["content"]["comments"]["nodes"]
        rows.append({"task": number, "statusChanged": utc(node["fieldValueByName"]["updatedAt"]),
                     "commit": newest_commit(branches[number], number),
                     "comment": utc(max(c["createdAt"] for c in comments)) if comments else None})
    return rows


def main():
    try:
        try:
            rows = activity(issue_nodes())
        except (KeyError, TypeError, ValueError, AttributeError):
            raise Failure("gh api graphql returned unexpected output")
    except Refused as error:
        sys.stderr.write("director-activity: refused: %s\n" % error)
        return REFUSED
    except Failure as error:
        sys.stderr.write("director-activity: %s\n" % error)
        return 1
    print(json.dumps(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
