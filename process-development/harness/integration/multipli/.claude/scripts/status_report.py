"""Print the hourly status report. Run through status-report.sh.

The report is the time, STATE.md with its last-write time and age (state.py finds the file), the items on org
project 2 whose Status is Not Ready and those whose Status is Needs Review (each its own section, or "Not Ready:
none." and "Needs Review: none."; every such item, read by filtered GraphQL queries of 100 items a page), the newest
10 open issues, and the issues opened since the last full report. When STATE.md's content, those two lists and the
issue list are all what they were at the last full report, it prints "No change since HH:MM:SS." instead, followed by
the two sections as in the full report when either list has an item (nothing more when both are empty). Times are
local.

After each full report it replaces .plans/.last-report (by rename) with {"hash": <SHA-256 of STATE.md's content, the
issue list and the two lists>, "at": <UTC time>}. A one-line report leaves it as it is, so the time stays that of the
last full report. A missing or unreadable record counts as no earlier report.

After the waiting sections it lists the open PRs against an issue that isn't a Task (#2340), from one `gh pr list` of
200 (as many is an incomplete listing, exit 3): "PRs against non-Tasks:" and `- PR #<pr> -> #<n> (<Type>)` each, or
"PRs against non-Tasks: none."; delivery_check.non_task_references decides it (the closing target, or for a queued PR
the body's closing line, and each Refs issue that isn't a Task or a parent reference). It only reads, and is part of
the fingerprint. An issue type that can't be read exits 3.

Titles are printed with each control character or line separator replaced by a space.

Exit codes: 0 printed; 1 bad arguments; 3 gh can't be run, failed, or returned unexpected output or an incomplete
project listing, or STATE.md exists but can't be read (nothing is printed or recorded), or the record can't be
written (the full report is printed, then the error).
"""
import datetime
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".process", "scripts"))
import state  # noqa: E402  (state.py sits next to this file; python3 -I leaves its folder off sys.path)
import set_status  # noqa: E402  (gh, and the project's owner, number and repository)
import delivery_check  # noqa: E402  (non_task_references: the PRs whose own task isn't a Task, #2340)

USAGE = "usage: status-report.sh"
ISSUE_LIMIT = "10"
ISSUE_FIELDS = "number,title,createdAt"
WAITING = ("Not Ready", "Needs Review")
# #1462: the project's WAITING items only, PAGE at a time (GitHub caps `first` at 100).
PAGE = 100
WAITING_QUERY = ('query%%s{organization(login:"%s"){projectV2(number:%s){items(first:%%d%%s, '
                 'query:"status:\\"Not Ready\\",\\"Needs Review\\""){totalCount pageInfo{hasNextPage endCursor} '
                 'nodes{content{__typename ... on Issue{number title repository{nameWithOwner}} ... on '
                 'PullRequest{number title repository{nameWithOwner}} ... on DraftIssue{title}} '
                 'fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name}}}}}}}'
                 % (set_status.OWNER, set_status.PROJECT))
# #2340: the open PRs, listed to report those whose own task isn't a Task; as many as the limit may be cut off.
PR_LIMIT = "200"
PR_FIELDS = "number,title,body,headRefName,closingIssuesReferences"


class Failure(Exception):
    """gh returned unexpected output, or STATE.md can't be read. (set_status.gh raises set_status.Failure.)"""


def parse_time(text):
    """A UTC datetime from gh's or the record's "2026-10-31T15:15:02Z"."""
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def local(moment, layout="%H:%M:%S"):
    return moment.astimezone().strftime(layout)


def plain(title):
    """The title with each control character or line separator replaced by a space, so it stays on one line
    (delivery_check.plain, also used for an issue type's name)."""
    return delivery_check.plain(title)


def open_issues():
    listed = set_status.gh("issue", "list", "--state", "open", "--limit", ISSUE_LIMIT, "--json", ISSUE_FIELDS,
                           cwd=state.project_dir())
    try:
        issues = [{"number": int(i["number"]), "title": str(i["title"]), "createdAt": parse_time(i["createdAt"])}
                  for i in listed]
    except (ValueError, KeyError, TypeError) as error:
        raise Failure("gh issue list returned unexpected output: %r" % error)
    return issues


def reference(content):
    """'#N title' for an issue in this repository, 'owner/repo#N title' for another, 'draft: title' for a draft."""
    if content["type"] == "DraftIssue":
        return "draft: %s" % plain(content["title"])
    number = int(content["number"])
    if content["repository"] == set_status.REPOSITORY:
        return "#%d %s" % (number, plain(content["title"]))
    return "%s#%d %s" % (content["repository"], number, plain(content["title"]))


def waiting_page(after=None):
    """The items connection of one WAITING_QUERY page of PAGE items, after the cursor `after` when given."""
    if after is None:
        args = ["-f", "query=" + WAITING_QUERY % ("", PAGE, "")]
    else:
        args = ["-f", "query=" + WAITING_QUERY % ("($after:String!)", PAGE, ", after:$after"), "-f", "after=" + after]
    listed = set_status.gh("api", "graphql", *args, cwd=state.project_dir())
    return listed["data"]["organization"]["projectV2"]["items"]


def content(node):
    """A filtered query node's content in the fields reference() reads: a draft's title, or an issue's or pull
    request's number, title and repository."""
    found = node["content"]
    if found["__typename"] == "DraftIssue":
        return {"type": "DraftIssue", "title": found["title"]}
    return {"type": found["__typename"], "number": found["number"], "title": found["title"],
            "repository": found["repository"]["nameWithOwner"]}


def waiting():
    """[[status, [reference, ...]], ...] for each WAITING status, in project order. Filtered query pages of PAGE
    items, each after the last one's cursor, until one has no next page; fewer items than the total is a Failure."""
    try:
        page = waiting_page()
        nodes = list(page["nodes"])
        while page["pageInfo"]["hasNextPage"] is True:
            page = waiting_page(str(page["pageInfo"]["endCursor"]))
            nodes += page["nodes"]
        total = int(page["totalCount"])
        if len(nodes) < total:
            raise Failure("gh api graphql returned %d of %d items" % (len(nodes), total))
        sections = [[status, [reference(content(n)) for n in nodes if n["fieldValueByName"]["name"] == status]]
                    for status in WAITING]
        return sections
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise Failure("gh api graphql returned unexpected output: %r" % error)


def non_task_prs():
    """["PR #<pr> -> #<n> (<Type>)", ...] for each open PR with an own-task reference that isn't a Task (#2340; one
    line per issue, in PR order), as delivery_check.non_task_references decides it. Read only: nothing is closed or
    edited. As many PRs as the limit may be an incomplete listing, a Failure; an issue type that can't be read is too
    (set_status.Failure)."""
    listed = set_status.gh("pr", "list", "--state", "open", "--limit", PR_LIMIT, "--json", PR_FIELDS,
                           cwd=state.project_dir())
    try:
        if len(listed) >= int(PR_LIMIT):
            raise Failure("gh pr list returned %d open PRs, its limit; the listing may be incomplete" % len(listed))
        return ["PR #%d -> #%d (%s)" % (pr["number"], number, plain(kind) if kind else "no type") for pr in listed
                for number, kind in delivery_check.non_task_references(pr, state.project_dir())]
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise Failure("gh pr list returned unexpected output: %r" % error)


def non_task_lines(rows):
    """The report's PR section: "PRs against non-Tasks:" and a "- row" line each, or "PRs against non-Tasks: none."."""
    return ["PRs against non-Tasks:"] + ["- " + row for row in rows] if rows else ["PRs against non-Tasks: none."]


def read_state(path):
    """(content, last-write time) of STATE.md, or (None, None) without one; one that can't be read is a Failure."""
    try:
        with open(path, "rb") as f:
            content = f.read()
        return content, datetime.datetime.fromtimestamp(os.stat(path).st_mtime, datetime.timezone.utc)
    except FileNotFoundError:
        return None, None
    except OSError as error:
        raise Failure("can't read %s: %s" % (path, error.strerror))


def fingerprint(content, issues, sections, rows):
    listing = json.dumps([[[i["number"], i["title"], i["createdAt"].isoformat()] for i in issues], sections, rows])
    return hashlib.sha256((content or b"") + b"\0" + (b"1" if content is not None else b"0") + b"\0"
                          + listing.encode("utf-8")).hexdigest()


def load_record(path):
    """{"hash", "at" (datetime)} of the last full report, or None."""
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
        return {"hash": str(value["hash"]), "at": parse_time(value["at"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_record(path, digest, at):
    state.replace_file(path, json.dumps({"hash": digest, "at": at.strftime("%Y-%m-%dT%H:%M:%SZ")}))


def new_issues(issues, record):
    if record is None:
        return "New since the last report: no earlier report."
    numbers = ["#%d" % i["number"] for i in issues if i["createdAt"] > record["at"]]
    return "New since %s: %s." % (local(record["at"]), ", ".join(numbers) if numbers else "none")


def waiting_lines(sections):
    """Each WAITING section: "Status:" and a "- reference" line per item, or "Status: none."."""
    lines = []
    for status, references in sections:
        lines += ["%s:" % status if references else "%s: none." % status] + ["- " + r for r in references]
    return lines


def report(at, path, content, written, issues, sections, rows, record):
    lines = ["Status report at %s." % local(at)]
    if content is None:
        lines.append("STATE.md: none at %s." % path)
    else:
        lines += ["STATE.md: last written %s, %s ago." % (local(written), state.age((at - written).total_seconds())),
                  "", content.decode("utf-8", "replace").rstrip("\n")]
    lines += [""] + waiting_lines(sections) + non_task_lines(rows)
    lines += ["", "Open issues (newest %s):" % ISSUE_LIMIT]
    lines += ["- #%d %s (opened %s)" % (i["number"], plain(i["title"]), local(i["createdAt"], "%Y-%m-%d %H:%M"))
              for i in issues]
    lines.append(new_issues(issues, record))
    return "\n".join(lines) + "\n"


def main(args):
    if args:
        print(USAGE, file=sys.stderr)
        return 1
    path = state.state_path()
    record_path = os.path.join(os.path.dirname(path), ".last-report")
    try:
        issues = open_issues()
        sections = waiting()
        content, written = read_state(path)
        rows = non_task_prs()
    except (Failure, set_status.Failure) as error:
        print("status-report: %s" % error, file=sys.stderr)
        return 3
    digest = fingerprint(content, issues, sections, rows)
    record = load_record(record_path)
    if record is not None and record["hash"] == digest:
        print("No change since %s." % local(record["at"]))
        if any(references for _, references in sections):
            print("\n".join(waiting_lines(sections)))
        if rows:
            print("\n".join(non_task_lines(rows)))
        return 0
    at = datetime.datetime.now(datetime.timezone.utc)
    sys.stdout.write(report(at, path, content, written, issues, sections, rows, record))
    try:
        os.makedirs(os.path.dirname(record_path), exist_ok=True)
        save_record(record_path, digest, at)
    except OSError as error:
        print("status-report: %s" % state.unwritable(os.path.dirname(record_path), error), file=sys.stderr)
        return 3
    except state.Failure as error:
        print("status-report: %s" % error, file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
