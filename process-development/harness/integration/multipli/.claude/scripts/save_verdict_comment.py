"""Save the reviewer's latest Not Ready comment on an item word for word. Run through save-verdict-comment.sh.

Usage: save-verdict-comment.sh <n>

<n> is a whole number from 1: the issue or PR whose comments are read. The one GitHub call is the read
`gh api repos/<repository>/issues/<n>/comments --paginate --slurp` (set_status.gh, as delivery_check.read_comments
makes it), which returns every page, so any number of comments is read; the pages are flattened oldest first. Nothing
is written on GitHub.

A marked comment is one whose body has a whole line (a final \\r ignored) matching the marker
.process/adapters/codex/scripts/set-verdict writes, `<!-- review-verdict head=<40 hex> verdict=<status> at=<time> -->`;
a marker quoted mid-line doesn't count. The newest marked comment is the last one in that order, and when its body
holds more than one marker line, its last marker line names the verdict and the head.

When that verdict is Not Ready, the comment's body, the JSON string as GitHub returns it encoded as UTF-8 and otherwise
unchanged, is piped to `state.sh verdict <n>` (the state.sh beside this script), which saves it to a new 0600 file in
the scratch area ($PROCESS_SCRATCH_DIR/reports, else <project>/.plans/reports) and records the path in STATE.md's
Pointers and the event log. state.sh's reply is checked, not passed on: stdout is exactly three lines, the file's
absolute path, `head <40 hex>` from the marker, and `sha256 <64 hex>` of the bytes sent. No comment text is printed.

Exit codes: 0 saved; 1 bad arguments (the usage line); 2 refused, on one stderr line naming the item, with nothing
written: no marked comment, or the latest verdict isn't Not Ready (named with its head), or state.sh refuses the save;
3 the gh read failed or returned another shape, a body isn't encodable as UTF-8, state.sh failed or printed an
unexpected reply.
"""
import hashlib
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import set_status  # noqa: E402  (gh, Failure and REPOSITORY; python3 -I leaves this folder off sys.path)

USAGE = "usage: save-verdict-comment.sh <n>"
NUMBER = re.compile(r"[1-9][0-9]*")
MARKER = re.compile(r"<!-- review-verdict head=([0-9a-f]{40}) verdict=(.+?) at=(\S+) -->")
DIGEST_LINE = re.compile(r"sha256 [0-9a-f]{64}")
NOT_READY = "Not Ready"
PREFIX = "save-verdict-comment: "


class Exit(Exception):
    """The script ends with this code after printing the message (when there is one) on one stderr line."""

    def __init__(self, code, message=None):
        super().__init__(message)
        self.code, self.message = code, message


def parse(args):
    """The item number, or Exit(1)."""
    if len(args) != 1 or not NUMBER.fullmatch(args[0]):
        raise Exit(1, USAGE)
    return int(args[0])


def read_comments(number):
    """Every comment body of item number, oldest first (None for a null body)."""
    try:
        pages = set_status.gh("api", "repos/%s/issues/%d/comments" % (set_status.REPOSITORY, number), "--paginate",
                              "--slurp")
    except set_status.Failure as error:
        raise Exit(3, "%s#%d: can't read the comments: %s" % (PREFIX, number, error))
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        raise Exit(3, "%s#%d: gh api returned the comments in an unexpected shape" % (PREFIX, number))
    comments = [comment for page in pages for comment in page]
    if not all(isinstance(comment, dict) and isinstance(comment.get("body"), (str, type(None)))
               for comment in comments):
        raise Exit(3, "%s#%d: gh api returned a comment in an unexpected shape" % (PREFIX, number))
    return [comment.get("body") for comment in comments]


def markers(body):
    """The marker matches of the body's whole lines, in order."""
    return [m for m in (MARKER.fullmatch(line.rstrip("\r")) for line in (body or "").split("\n")) if m]


def latest(bodies, number):
    """(body, head) of the newest marked comment, or Exit(2) when there is none or its verdict isn't Not Ready."""
    marked = [(body, markers(body)[-1]) for body in bodies if markers(body)]
    if not marked:
        raise Exit(2, "%s#%d has no review-verdict comment; nothing was written" % (PREFIX, number))
    body, match = marked[-1]
    head, verdict = match.group(1), match.group(2)
    if verdict != NOT_READY:
        raise Exit(2, "%s#%d's latest verdict is %s at %s; nothing was written" % (PREFIX, number, verdict, head))
    return body, head


def record(number, data):
    """Run state.sh verdict with the bytes on stdin; the checked path, or Exit with its code."""
    state = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.sh")
    try:
        done = subprocess.run([state, "verdict", str(number)], input=data, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE)
    except OSError as error:
        raise Exit(3, "%s#%d: can't run state.sh: %s" % (PREFIX, number, error.strerror))
    if done.returncode != 0:
        first = done.stderr.decode("utf-8", "replace").splitlines()[:1]
        raise Exit(done.returncode if done.returncode in (2, 3) else 3,
                   "%s#%d: %s" % (PREFIX, number, first[0] if first else "state.sh verdict failed"))
    lines = done.stdout.decode("utf-8", "replace").split("\n")
    if (len(lines) != 3 or lines[2] != "" or not os.path.isabs(lines[0])
            or lines[1] != "sha256 " + hashlib.sha256(data).hexdigest() or not DIGEST_LINE.fullmatch(lines[1])):
        raise Exit(3, "%s#%d: state.sh verdict printed an unexpected reply" % (PREFIX, number))
    return lines[0], lines[1]


def main(args):
    try:
        number = parse(args)
        body, head = latest(read_comments(number), number)
        try:
            data = body.encode("utf-8")
        except UnicodeEncodeError:
            raise Exit(3, "%s#%d: the verdict comment isn't valid Unicode text" % (PREFIX, number))
        path, digest = record(number, data)
    except Exit as stop:
        if stop.message:
            print(stop.message, file=sys.stderr)
        return stop.code
    # UTF-8 bytes, as state.py writes the path, whatever the locale of stdout.
    sys.stdout.buffer.write(("%s\nhead %s\n%s\n" % (path, head, digest)).encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
