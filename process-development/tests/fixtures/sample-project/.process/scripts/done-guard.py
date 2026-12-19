"""List the tracker's Done items whose closing pull request isn't merged, or that have none. Run through the done-guard
wrapper, with no arguments, from anywhere in the project's git worktree.

The tracker is .process/project.json's optional tracker key, read from the current worktree: its owner, number and
statusField, and Done, its optional doneStatus, else the literal "Done" (never the last of its statuses). With the
optional repository key, only that repository's items are read. Without a tracker key the script exits 0 with no output and calls nothing.

It reads the Done items in one batched, read-only call: `gh api graphql --paginate --slurp`, one GraphQL query that
returns each item's status and its issue's closing pull requests, page by page. It never lists the whole project and
never changes a status. An item is kept only when its status is exactly Done, since the project filter is looser.

Each listed item is one line: `<owner>/<name>#<number>: PR #<n> <STATE>, ...` for an issue whose closing pull
requests are none of them MERGED, `...#<number>: no PR` for an issue with none, the pull request itself for a pull
request item that isn't MERGED, and `draft "<title>": no PR` for a draft (the title JSON-quoted, so it stays on one
line). Every control character in what it prints (C0, DEL, C1, U+2028 and U+2029) is escaped as \\uXXXX, so one item
is one line.

A tracker string (owner, statusField, doneStatus) or the slug must be non-empty, at most 512 characters and free of
control characters, else it is refused before gh is called.

Exit codes: 0 nothing listed (or no tracker key); 1 one or more items listed; 2 an argument, not in a git worktree, a
project.json that can't be read or whose tracker lacks a key, a git or gh call that couldn't start, failed or returned
unexpected output (one line, never a traceback), or the output pipe closed; 130, 143 or 129 SIGINT, SIGTERM or SIGHUP
(one line `done-guard: interrupted by <name>`; the gh child it started is terminated and waited for first).
"""
import json
import os
import re
import runpy
import signal
import subprocess
import sys

USAGE = "usage: done-guard"
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
TEXT_LIMIT = 512  # the longest tracker string or slug accepted
CONTROL = re.compile("[\x00-\x1f\x7f-\x9f  ]")  # C0, DEL, C1, and the two Unicode line separators
DONE = "Done"  # the Done status when the tracker has no doneStatus key
SLUG = re.compile(r"[^/\s]+(/[^/\s]+)+")  # project.schema.json's repository.slug pattern, matched in full
# One page of 100 Done items (GitHub's cap), each with its status and its issue's closing pull requests.
QUERY = ("query($owner:String!,$number:Int!,$filter:String!,$field:String!,$endCursor:String){"
         "repositoryOwner(login:$owner){... on ProjectV2Owner{projectV2(number:$number){"
         "items(first:100,after:$endCursor,query:$filter){pageInfo{hasNextPage endCursor} nodes{"
         "fieldValueByName(name:$field){... on ProjectV2ItemFieldSingleSelectValue{name}} "
         "content{__typename ... on DraftIssue{title} "
         "... on PullRequest{number state repository{nameWithOwner}} "
         "... on Issue{number repository{nameWithOwner} "
         "closedByPullRequestsReferences(first:100,includeClosedPrs:true){nodes{number state}}}}}}}}}}")


class Refused(Exception):
    """A refusal: exit 2 with the message."""


class Interrupted(BaseException):
    """SIGINT, SIGTERM or SIGHUP arrived (a BaseException, so no handler for a failed call swallows it)."""

    def __init__(self, number):
        BaseException.__init__(self, number)
        self.number = number


def interrupt(number, frame):
    for other in SIGNALS:
        signal.signal(other, signal.SIG_IGN)  # a second signal must not cut the clean-up short
    raise Interrupted(number)


def plain(text):
    """`text` with each control character escaped as \\uXXXX."""
    return CONTROL.sub(lambda match: "\\u%04x" % ord(match.group()), text)


def one_line(text):
    """`text` as a single line: its whitespace runs become one space and its control characters are escaped."""
    return plain(" ".join(text.split()))


def run_child(argv, what):
    """(exit code, stdout bytes, stderr bytes) of `argv`; a signal that ends the script ends the child first, and
    the script waits for it, so none is left running."""
    try:
        child = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except (OSError, ValueError) as error:
        raise Refused("can't run %s: %s" % (what, error))
    with child:
        try:
            out, err = child.communicate()
        except BaseException:
            child.terminate()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
            raise
    return child.returncode, out, err


def text_ok(value):
    return isinstance(value, str) and 0 < len(value) <= TEXT_LIMIT and not CONTROL.search(value)


def git_top():
    code, out, err = run_child(["git", "rev-parse", "--show-toplevel"], "git")
    if code:
        raise Refused("not in a git worktree: git rev-parse --show-toplevel failed: %s"
                      % err.decode("utf-8", "replace").strip())
    top = os.fsdecode(out)
    # Only the one newline git adds goes: any other trailing character (a space, a tab, an LF, a CR, a Unicode
    # space) is part of the folder's name, and the project.json read must come from that folder.
    return top[:-1] if top.endswith("\n") else top


def settings(top):
    """(owner, number, field, done, filter) from project.json's tracker and repository keys, or None without a
    tracker key; project.schema.json gives their shape."""
    path = os.path.join(top, ".process", "project.json")
    try:
        with open(path, encoding="utf-8") as f:
            project = json.load(f)
        scripts = os.path.dirname(os.path.realpath(__file__))
        if isinstance(project.get("repository"), dict) and os.path.isfile(os.path.join(scripts, "..", "config.json")):
            project = runpy.run_path(os.path.join(scripts, "train_project.py"))["effective_project"](project)
        tracker = project.get("tracker")
        if tracker is None and "tracker" not in project:
            return None
        owner, field, done = tracker["owner"], tracker["statusField"], tracker.get("doneStatus", DONE)
        number = tracker["number"]
        for key, value in (("owner", owner), ("statusField", field), ("doneStatus", done)):
            if not text_ok(value):
                raise Refused("can't read %s: tracker.%s must be a string of 1 to %d characters with no control "
                              "character" % (path, key, TEXT_LIMIT))
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise Refused("can't read %s: tracker.number must be an integer of at least 1" % path)
        status = '"%s":"%s"' % (field, done)
        repository = project.get("repository")
        if repository is None and "repository" not in project:
            query = status
        else:
            slug = repository["slug"]
            if not text_ok(slug) or not SLUG.fullmatch(slug):
                raise Refused("can't read %s: repository.slug must be a path such as owner/name" % path)
            query = "repo:%s %s" % (slug, status)
        return owner, number, field, done, query
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as error:  # RecursionError
        raise Refused("can't read %s: %s" % (path, error))


def read_pages(owner, number, field, query):
    """gh's output for every page, from one call, as text."""
    code, out, err = run_child(["gh", "api", "graphql", "--paginate", "--slurp", "-f", "query=" + QUERY,
                                "-f", "owner=" + owner, "-F", "number=%d" % number, "-f", "filter=" + query,
                                "-f", "field=" + field], "gh")
    if code:
        raise Refused("gh api graphql failed: %s" % err.decode("utf-8", "replace").strip())
    try:
        return out.decode("utf-8")
    except ValueError as error:  # UnicodeDecodeError
        raise Refused("gh api graphql returned unexpected output: %r" % error)


def listed(pages, done):
    """The line of each item on the pages whose status is exactly `done` and whose pull request isn't merged."""
    try:
        lines = []
        for page in json.loads(pages):
            for node in page["data"]["repositoryOwner"]["projectV2"]["items"]["nodes"]:
                if str((node["fieldValueByName"] or {}).get("name")).casefold() == done.casefold():
                    lines.append(line(node["content"]))
        return [text for text in lines if text is not None]
    except (ValueError, KeyError, TypeError, AttributeError, RuntimeError) as error:  # RecursionError
        raise Refused("gh api graphql returned unexpected output: %r" % error)


def line(content):
    """The item's line, or None when its pull request is merged."""
    kind = content["__typename"]
    if kind == "DraftIssue":
        return "draft %s: no PR" % json.dumps(content["title"], ensure_ascii=False)
    name = "%s#%d" % (content["repository"]["nameWithOwner"], content["number"])
    if kind == "PullRequest":
        pulls = [content]
    else:
        pulls = content["closedByPullRequestsReferences"]["nodes"]
    if any(p["state"] == "MERGED" for p in pulls):
        return None
    if not pulls:
        return "%s: no PR" % name
    return "%s: %s" % (name, ", ".join("PR #%d %s" % (p["number"], p["state"]) for p in pulls))


def run():
    found = settings(git_top())
    if found is None:
        return []
    owner, number, field, done, query = found
    return listed(read_pages(owner, number, field, query), done)


def say(message):
    """One line on stderr, unless stderr is gone."""
    try:
        sys.stderr.write("done-guard: %s\n" % one_line(message))
        sys.stderr.flush()
    except OSError:
        # Reporting must not raise when stderr is closed or broken.
        pass


def discard_output():
    """Point stdout at /dev/null so that what is still buffered can't block or fail at exit."""
    try:
        descriptor = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(descriptor, sys.stdout.fileno())
        finally:
            os.close(descriptor)
    except (OSError, ValueError):
        # Best effort during shutdown: ignore failures redirecting stdout.
        pass


def main(argv):
    sys.stdout.reconfigure(errors="backslashreplace")  # a title with a lone surrogate must not crash the write
    for number in SIGNALS:
        signal.signal(number, interrupt)
    if argv:
        sys.stderr.write(USAGE + "\n")
        return 2
    try:
        try:
            lines = run()
            for text in lines:
                sys.stdout.write(plain(text) + "\n")
            sys.stdout.flush()
            return 1 if lines else 0
        except Refused as refusal:
            say(str(refusal))
            return 2
    except Interrupted as stop:
        discard_output()
        say("interrupted by %s" % signal.Signals(stop.number).name)
        return 128 + stop.number
    except BrokenPipeError:
        discard_output()
        say("output closed")
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
