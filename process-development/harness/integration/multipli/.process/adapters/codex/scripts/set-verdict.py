"""Write the reviewer's verdict on an issue: post its marker comment, set the Status, read it back. Run through the
extensionless wrapper `set-verdict`, which is `exec python3 -I -B` on this file. This docstring is the script's only
definition.

Usage: set-verdict <issue> <verdict> --head <40 hex> [--comment-file <path>] [--json]

The scheduled publisher also supplies --expected-pr <number> to verify the closing PR's identity before any write.

A verdict is a status of tracker.statuses in ../../../project.json whose setBy holds codex.reviewer (the only owner of
these statuses; set-status.sh keeps refusing them). The first such status is the approving verdict, which takes no
--comment-file and posts "<verdict> at <head>."; every other one requires --comment-file, a readable UTF-8 file that
isn't blank and holds no marker, whose text is posted byte for byte. Ready with a --comment-file is exit 1: the
approving comment is fixed, and a file ignored in silence would lose the reviewer's words. --head is the head the review
covered, either case, 40 hex digits, lower-cased before it is compared or written. A relative path resolves from the
current folder.

Inputs, all from ../../../project.json (read beside this file's real path; no project value is written in this
script): repository.slug; tracker.owner, number, statusField, statuses (each name and setBy) and completion.status;
codex.reviewer. With no codex.reviewer, tracker or repository.slug the script prints
`set-verdict: off: project.json has no <key>, so set-verdict is off` and exits 0, before it reads its arguments. A key
that is present and of the wrong shape, or a project.json that can't be read, is exit 1.

Checks, from one aliased GraphQL read (the issue's project items, its closing PRs with their head commits, its last
100 comments, and the project's id and Status field with its options). Nothing is written, exit 2, and each wrong value
is named, when: the issue isn't on the project; its Status isn't tracker.completion.status; no open PR closes it, or
more than one open PR does (the head of "its PR" assumes one); or the open PR's head isn't --head. "Needs Review"
dependencies are not this script's check. The Status option is looked up by name in that read, once per run.

Steps: (1) the read; (2) the comment, posted with `gh issue comment <issue> -R <repository> --body-file <file>`: the
text, then a line `<!-- review-verdict head=<head> verdict=<verdict> at=<ISO UTC, seconds, Z> -->`; (3) the Status,
set with updateProjectV2ItemFieldValue by the shared status_write.write_status (../../../scripts/status_write.py); (4) the
read-back, one node query on the item. The comment comes first, so a verdict is never set without its marker. Step 2 is
skipped when a read comment has a line that begins `<!-- review-verdict head=<head> verdict=<verdict> at=`: the marker
is how a rerun finds the comment, so it posts nothing twice. A marker quoted mid-line doesn't count.

Already set (a deviation from criterion 3, which would refuse it): a Status already equal to the verdict, with this
head's marker for the same verdict and the PR and head checks passing, is exit 0 `already set`, after the read alone. A
rate limit or failure after the Status was written leaves it at the verdict, and the rerun must resume. Without the
marker, or with another verdict set, it stays exit 2.

Resume: by the marker and the Status, never from state.json. A rerun with the same arguments reads both and does the
steps still missing. The run folder keeps what happened for a person or agent to read; nothing reads it back.

Output: at most 40 lines of stdout, each line starting `set-verdict: `: `read:` (the Status and the PR head),
`comment:` (posted, or already posted), `status:` (set to the verdict), `read-back:` (the name read), `run folder:`,
`gh log:` and `state:` (their paths), then the summary line `#<issue> <verdict> at <head>`, or `already set`. A refusal
prints one `refused:` line per wrong value and a summary. A rate limit, a mismatch or a failure prints what happened
and the command that finishes it (the same arguments, and --comment-file for a verdict that needs one). --json prints
one JSON object with the full detail instead of the lines. Every gh call and its whole output go to gh.log in the run
folder, $TMPDIR/process/set-verdict/<run id>/ (the run id is the UTC time and the process number), beside state.json
(the steps done) and comment.md (the comment posted, removed when a signal ends the run); none of that is printed.

gh use: every call is set_status.gh, the one call path of set-status.sh, through the batched read above; the project
listing commands are never called. One run makes at most 4 gh calls: the read, the comment, the status mutation and the
read-back; 3 on a rerun that finds the marker, 1 on already set and on every exit 2.

Exit codes:
  0    done (read back equal), already set, or off
  1    bad arguments or project data (usage on stderr)
  2    refused: the Status, the PR or the head is wrong now; nothing written; each is named
  3    a gh call failed, a GraphQL `errors` response that isn't a rate limit, output of the wrong shape, or the
       read-back differs (it prints the command that finishes it)
  75   rate limited (RATE_LIMITED, an API or secondary rate limit, abuse detection, retry-after or HTTP 429): state.json
       is written, its path and the rerun command printed
  130  SIGINT or SIGTERM: one line on stderr, no traceback, a running gh stopped, comment.md removed, state.json's path
       named when it exists
"""
import os
import signal
import sys

RUN = {"state": None, "body": None}


def interrupt(number, frame):
    """The SIGINT and SIGTERM handler: one stderr line (naming state.json when it exists), exit 130. A second signal is
    ignored, so the cleanup that follows can't be cut short. A gh child that set_status.gh is waiting for is killed as
    the SystemExit passes through it."""
    for other in (signal.SIGINT, signal.SIGTERM):
        signal.signal(other, signal.SIG_IGN)
    state = RUN["state"]
    note = "; state: %s" % state if state and os.path.exists(state) else ""
    print("set-verdict: interrupted by %s%s" % (signal.Signals(number).name, note), file=sys.stderr)
    raise SystemExit(130)


def install_interrupt():
    """Install interrupt for SIGINT and SIGTERM (SIGINT too when it started ignored)."""
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, interrupt)


if __name__ == "__main__":  # first, before the imports below
    install_interrupt()

import collections
import contextlib
import datetime
import json
import re
import shlex
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
PROCESS = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.join(PROCESS, "scripts"))
import status_write
import tracker_project
from train_project import effective_project, project_file
set_status = status_write.set_status
Failure, RateLimited, Mismatch = set_status.Failure, status_write.RateLimited, status_write.Mismatch
ProjectError = tracker_project.ProjectError

MAX_LINES = 40  # stdout lines
MAX_LINE = 300  # characters of one line
HEAD = re.compile(r"[0-9a-fA-F]{40}")
ISSUE = re.compile(r"[0-9]{1,9}")
MARKER_START = "<!-- review-verdict "
OFF = "set-verdict: off: project.json has no %s, so set-verdict is off"
Config = collections.namedtuple("Config", "slug owner number field complete verdicts")
Args = collections.namedtuple("Args", "issue verdict head file text expected_pr",defaults=[None])
Facts = collections.namedtuple("Facts", "item status prs comments project field")
QUERY = """query($owner: String!, $name: String!, $number: Int!, $projectOwner: String!, $projectNumber: Int!,
    $field: String!) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    projectItems(first: 100) { nodes {
      id
      project { number owner { ... on Organization { login } ... on User { login } } }
      fieldValueByName(name: $field) { ... on ProjectV2ItemFieldSingleSelectValue { name } }
    } }
    closedByPullRequestsReferences(first: 100, includeClosedPrs: true) { totalCount nodes { number state headRefOid } }
    comments(last: 100) { nodes { body } }
  } }
  board: repositoryOwner(login: $projectOwner) { ... on ProjectV2Owner { projectV2(number: $projectNumber) {
    id
    field(name: $field) { ... on ProjectV2SingleSelectField { id name options { id name } } }
  } } }
}"""


class UsageError(Exception):
    """The arguments are wrong; the message says how."""


def now():
    """The current UTC time (a function so a test can fix it)."""
    return datetime.datetime.now(datetime.timezone.utc)


def stamp():
    return now().strftime("%Y-%m-%dT%H:%M:%SZ")


def marker(verdict, head):
    """The marker line for the verdict at the head, timed now."""
    return "%shead=%s verdict=%s at=%s -->" % (MARKER_START, head, verdict, stamp())


def marker_start(verdict, head):
    """What the first characters of a marker line for this verdict and head are, whatever its time."""
    return "%shead=%s verdict=%s at=" % (MARKER_START, head, verdict)


def write_body(path, data):
    """Write the comment's bytes to path."""
    with open(path, "wb") as f:
        f.write(data)


def read_config(path):
    """A Config, or the name of the first key project.json lacks (the script is off); a ProjectError when the file
    can't be read or a key is of the wrong shape. The shapes are set_status's."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as error:
        raise ProjectError("can't read %s: %s" % (os.path.basename(path), error))
    data = effective_project(tracker_project.section(data, "project.json"))
    codex = tracker_project.section(data["codex"], "codex") if "codex" in data else {}
    if "reviewer" not in codex:
        return "codex.reviewer"
    if "tracker" not in data:
        return "tracker"
    repository = tracker_project.section(data["repository"], "repository") if "repository" in data else {}
    if "slug" not in repository:
        return "repository.slug"
    owners = data.get("owners")
    reviewer = tracker_project.text(codex["reviewer"], "codex.reviewer", list(owners) if isinstance(owners, dict) else None,
                               "owners")
    values = tracker_project.read_project(path)
    tracker = values["tracker"]
    verdicts = [status["name"] for status in tracker["statuses"] if reviewer in status["setBy"]]
    if not verdicts:
        raise ProjectError("no tracker.statuses entry is set by %s" % reviewer)
    return Config(values["repository"], tracker["owner"], tracker["number"], tracker["field"], tracker["complete"],
                  verdicts)


def usage(config):
    return "usage: set-verdict <issue> <%s> --head <40 hex> [--comment-file <path>] [--json]" % "|".join(
        '"%s"' % name if " " in name else name for name in config.verdicts)


def parse(argv, config):
    """The Args, and whether --json was given; a UsageError for anything wrong, with no gh call made."""
    flags, positional, index = {}, [], 0
    while index < len(argv):
        word = argv[index]
        if word == "--json":
            flags["json"] = True
        elif word in ("--head", "--comment-file", "--expected-pr"):
            if word in flags or index + 1 >= len(argv):
                raise UsageError("%s needs one value, given once" % word)
            flags[word] = argv[index + 1]
            index += 1
        elif word.startswith("--"):
            raise UsageError("unknown option %s" % word)
        else:
            positional.append(word)
        index += 1
    if len(positional) != 2:
        raise UsageError("needs an issue and a verdict")
    issue, verdict = positional
    if not ISSUE.fullmatch(issue) or int(issue) < 1:
        raise UsageError("the issue must be a positive number, not %s" % issue)
    if verdict not in config.verdicts:
        raise UsageError("the verdict must be one of %s, not %s" % (", ".join(config.verdicts), verdict))
    head = flags.get("--head")
    if head is None or not HEAD.fullmatch(head):
        raise UsageError("--head must be 40 hex digits")
    file, text = flags.get("--comment-file"), None
    if verdict == config.verdicts[0] and file is not None:
        raise UsageError("%s takes no --comment-file: its comment is fixed" % verdict)
    if verdict != config.verdicts[0]:
        if file is None:
            raise UsageError("%s needs --comment-file" % verdict)
        text = read_comment(file)
    expected_pr = flags.get("--expected-pr")
    if expected_pr is not None and not re.fullmatch(r"[1-9][0-9]*",expected_pr):
        raise UsageError("--expected-pr must identify a positive PR number")
    return Args(int(issue), verdict, head.lower(), file, text,int(expected_pr) if expected_pr else None), bool(flags.get("json"))


def read_comment(path):
    """The comment file's bytes; a UsageError when it can't be read, isn't UTF-8, is blank or holds a marker."""
    try:
        with open(path, "rb") as f:
            data = f.read()
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise UsageError("can't read %s as UTF-8: %s" % (path, error))
    if not text.strip():
        raise UsageError("%s is blank" % path)
    if MARKER_START in text:
        raise UsageError("%s already holds a review-verdict marker" % path)
    return data


def rerun_command(args):
    """The command that finishes the run: the same arguments, with the comment file a verdict that needs one requires."""
    command = "set-verdict %d %s --head %s" % (args.issue, shlex.quote(args.verdict), args.head)
    if args.expected_pr:
        command += " --expected-pr %d" % args.expected_pr
    return command + (" --comment-file " + shlex.quote(os.path.abspath(args.file)) if args.file else "")


class Run:
    """One run's folder, gh.log, state.json, gh call count and output."""

    def __init__(self, args):
        base = os.path.join(os.environ.get("TMPDIR") or tempfile.gettempdir(), "process", "set-verdict")
        self.folder = os.path.join(base, "%s-%d" % (now().strftime("%Y%m%dT%H%M%SZ"), os.getpid()))
        os.makedirs(self.folder)
        self.log, self.state_path = os.path.join(self.folder, "gh.log"), os.path.join(self.folder, "state.json")
        self.body_path = os.path.join(self.folder, "comment.md")
        self.state = {"issue": args.issue, "verdict": args.verdict, "head": args.head, "steps": [],
                      "rerun": rerun_command(args)}
        self.calls, self.lines, self.detail = 0, [], {}

    def write_state(self, **more):
        self.state.update(more)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=1)
        RUN["state"] = self.state_path

    def step(self, name):
        self.state["steps"].append(name)
        self.write_state()

    def record(self, text):
        with open(self.log, "ab") as f:
            f.write(text if isinstance(text, bytes) else text.encode("utf-8", "replace"))

    def gh(self, *args, parse=True):
        """set_status.gh, logged: every call and its whole output go to gh.log, and a finished call is a step of
        state.json. Parsing is this method's, so the raw output can be logged first."""
        self.calls += 1
        self.record("$ gh %s\n" % " ".join(args))
        try:
            raw = set_status.gh(*args, parse=False)
        except Failure as error:
            self.record("! %s\n" % error)
            raise
        self.record(raw + b"\n")
        self.step(self.label(args))
        if not parse:
            return raw
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise Failure("gh %s returned output that isn't UTF-8 JSON" % " ".join(args[:2]))

    @staticmethod
    def label(args):
        """The step a finished call is."""
        if args[:2] == ("issue", "comment"):
            return "comment posted"
        for text, name in ((status_write.MUTATION, "status written"), (status_write.READ_BACK, "read back")):
            if "query=" + text in args:
                return name
        return "read"

    def say(self, text):
        self.lines.append("set-verdict: " + text)

    def finish(self, code, result, as_json, **detail):
        """Print the lines (or, with as_json, the one object), at most MAX_LINES of at most MAX_LINE characters; the
        exit code."""
        paths = {"run_folder": self.folder, "gh_log": self.log, "state": self.state_path}
        if as_json:
            print(json.dumps({"issue": self.state["issue"], "verdict": self.state["verdict"],
                              "head": self.state["head"], "result": result, **detail, **paths,
                              "gh_calls": self.calls}, indent=1))
            return code
        where = ["set-verdict: %s: %s" % (name, path)
                 for name, path in (("run folder", self.folder), ("gh log", self.log), ("state", self.state_path))
                 if name == "run folder" or os.path.exists(path)]
        lines = [line if len(line) <= MAX_LINE else line[:MAX_LINE - 3] + "..." for line in self.lines]
        room = MAX_LINES - len(where)
        if len(lines) > room:
            lines = lines[:room - 1] + ["set-verdict: %d more lines not shown" % (len(lines) - room + 1)]
        print("\n".join(lines + where))
        return code


def read_facts(run, config, args):
    """One aliased read as Facts; wrong-shaped output raises KeyError or TypeError, a Failure for a project or field
    the read doesn't find."""
    owner, _, name = config.slug.partition("/")
    data = status_write.call(run.gh, "api", "graphql", "-f", "query=" + QUERY, "-f", "owner=" + owner,
                             "-f", "name=" + name, "-F", "number=%d" % args.issue,
                             "-f", "projectOwner=" + config.owner, "-F", "projectNumber=%d" % config.number,
                             "-f", "field=" + config.field)["data"]
    issue = data["repository"]["issue"]
    items = [node for node in issue["projectItems"]["nodes"]
             if node["project"]["number"] == config.number and node["project"]["owner"] == {"login": config.owner}]
    status = None
    if items and items[0]["fieldValueByName"] is not None:
        status = items[0]["fieldValueByName"]["name"]
    closing = issue["closedByPullRequestsReferences"]
    if len(closing["nodes"]) != closing["totalCount"]:
        raise Failure("gh returned %d of %d closing PRs" % (len(closing["nodes"]), closing["totalCount"]))
    prs = [(node["number"], node["headRefOid"]) for node in closing["nodes"] if node["state"] == "OPEN"]
    comments = [node["body"] for node in issue["comments"]["nodes"]]
    project = data["board"]["projectV2"]
    if not isinstance(project, dict) or not isinstance(project["field"], dict):
        raise Failure("project %d of %s or its %s field wasn't found" % (config.number, config.owner, config.field))
    return Facts(items[0]["id"] if items else None, status, prs, comments, project["id"], project["field"])


def problems(config, args, facts):
    """[(kind, text)] for each value that is wrong now; kind is project, status, pr or head."""
    found = []
    if facts.item is None:
        found.append(("project", "#%d isn't on project %d of %s" % (args.issue, config.number, config.owner)))
    elif facts.status != config.complete:
        found.append(("status", "#%d has %s, not %s" % (args.issue, "Status %s" % facts.status if facts.status
                                                          else "no Status", config.complete)))
    if not facts.prs:
        found.append(("pr", "no open PR closes #%d" % args.issue))
    elif len(facts.prs) > 1:
        found.append(("pr", "%d open PRs close #%d: %s" % (len(facts.prs), args.issue,
                                                          ", ".join("#%d" % number for number, _ in facts.prs))))
    elif args.expected_pr is not None and facts.prs[0][0] != args.expected_pr:
        found.append(("pr","closing PR #%d differs from reviewed PR #%d" % (facts.prs[0][0],args.expected_pr)))
    elif facts.prs[0][1] != args.head:
        found.append(("head", "PR #%d head is %s, not %s" % (facts.prs[0][0], facts.prs[0][1], args.head)))
    return found


def has_marker(args, facts):
    """Whether a read comment has a line that begins with this head's marker for this verdict."""
    start = re.compile("^" + re.escape(marker_start(args.verdict, args.head)), re.MULTILINE)
    return any(start.search(body) for body in facts.comments)


def comment_bytes(args, config):
    """The comment to post: the file's bytes then a newline, or the approving text, then the marker line."""
    text = args.text if args.text is not None else ("%s at %s." % (args.verdict, args.head)).encode("utf-8")
    return text + b"\n" + marker(args.verdict, args.head).encode("utf-8")


def execute(run, config, args, as_json):
    """The run after the arguments: read, check, comment, write, read back; the exit code."""
    facts = read_facts(run, config, args)
    found = problems(config, args, facts)
    marked = has_marker(args, facts)
    pr = "PR #%d head %s" % facts.prs[0] if len(facts.prs) == 1 else "%d open PRs" % len(facts.prs)
    detail = {"status_before": facts.status, "pr": [{"number": n, "head": h} for n, h in facts.prs],
              "problems": [text for _, text in found]}
    run.say("read: #%d %s, %s" % (args.issue, "Status %s" % facts.status if facts.status else "no Status", pr))
    if facts.status == args.verdict and marked and all(kind == "status" for kind, _ in found):
        run.say("#%d %s at %s: already set" % (args.issue, args.verdict, args.head))
        return run.finish(0, "already set", as_json, **detail)
    if found:
        for _, text in found:
            run.say("refused: " + text)
        run.say("#%d not written: %d wrong" % (args.issue, len(found)))
        return run.finish(2, "refused", as_json, **detail)
    status_write.option_id(facts.field, args.verdict)
    if marked:
        run.say("comment: already posted (marker found)")
    else:
        RUN["body"] = run.body_path
        write_body(run.body_path, comment_bytes(args, config))
        run.step("comment file written")
        status_write.call(run.gh, "issue", "comment", str(args.issue), "-R", config.slug, "--body-file", run.body_path,
                          parse=False)
        run.say("comment: posted")
    try:
        read = status_write.write_status(run.gh, facts.project, facts.item, facts.field, args.verdict)
    except Mismatch as error:
        run.say("status: set to %s but read back %s; finish with: %s" % (args.verdict, error.read, run.state["rerun"]))
        return run.finish(3, "mismatch", as_json, read_back=error.read, rerun=run.state["rerun"], **detail)
    run.say("status: set to %s" % args.verdict)
    run.say("read-back: %s" % read)
    run.say("#%d %s at %s" % (args.issue, args.verdict, args.head))
    return run.finish(0, "done", as_json, read_back=read, comment="already posted" if marked else "posted", **detail)


def run_verdict(config, args, as_json):
    """execute, with each way a run ends but an interrupt turned into its exit code and output."""
    run = Run(args)
    run.write_state()
    try:
        return execute(run, config, args, as_json)
    except RateLimited as error:
        run.write_state(error=str(error)[:500])
        run.say("rate limited: %s" % str(error).splitlines()[0])
        run.say("rerun: %s" % run.state["rerun"])
        return run.finish(75, "rate limited", as_json, message=str(error)[:500], rerun=run.state["rerun"])
    except Failure as error:
        run.write_state(error=str(error)[:500])
        run.say("failed: %s" % str(error).splitlines()[0])
        run.say("rerun: %s" % run.state["rerun"])
        return run.finish(3, "failed", as_json, message=str(error)[:500], rerun=run.state["rerun"])
    except (KeyError, TypeError, IndexError, AttributeError) as error:
        run.write_state(error=repr(error)[:500])
        run.say("failed: output of the wrong shape: %r" % (error,))
        return run.finish(3, "wrong shape", as_json, message=repr(error)[:500])


def main(argv):
    """The exit code of one run; an interrupt is a SystemExit(130), after the temporary comment file is removed."""
    RUN.update(state=None, body=None)
    try:
        config = read_config(project_file(os.path.join(PROCESS, "scripts")))
        if isinstance(config, str):
            print(OFF % config)
            return 0
        if argv in (["--help"], ["-h"]):
            print(__doc__)
            return 0
        args, as_json = parse(argv, config)
    except (ProjectError, ValueError) as error:
        print("set-verdict: %s" % error, file=sys.stderr)
        return 1
    except UsageError as error:
        print("set-verdict: %s\n%s" % (error, usage(config)), file=sys.stderr)
        return 1
    try:
        return run_verdict(config, args, as_json)
    except SystemExit:
        if RUN["body"]:
            # Best-effort cleanup: the file may already be gone, and an error here must never replace the
            # SystemExit (130) that is passing through.
            with contextlib.suppress(OSError):
                os.unlink(RUN["body"])
        raise


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
