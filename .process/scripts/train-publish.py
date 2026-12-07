"""Push the merge train's branch, write its draft PR's description and report each dropped PR on its closing issue.
Run through train-publish. This docstring is the script's one definition.

Usage:
  train-publish <record.json> --repo <clone> --run <run id> [--rebuilt-from <40 hex>] [--build-evidence <pr>=<file>]...
                [--json]

With --empty-drops-only, the record must have no included PRs. Only the selected issues'
existing drop comment and status procedure runs. The train branch and draft PR are untouched.

Inputs: <record.json> is the train record train-assemble prints (checked by train-record's checker, the schema in
train-record.schema.json); --repo is the clone that holds the train branch; --run selects the record's `dropped`
entries whose `run` is this value and whose reason is `conflict` or `build` (others are ignored); --rebuilt-from is
the head fetched before train-assemble rebuilt the train, given only when it did; --build-evidence names, for one
build drop, a JSON file {"check": <text>, "log": <path of a log file>} (the caller that ran the build knows which
check failed for which PR; the record can't say); --json prints one JSON object instead of the lines. No option
repeats but --build-evidence, which is given once per PR.

Project values come only from ../project.json beside this folder: repository.slug and repository.defaultBranch;
tracker.owner, tracker.number and tracker.statusField; tracker.statuses (the names); train.branchPrefix; train.dropStatus
(the Status a dropped PR's issue gets, one of tracker.statuses); and train.messages, the texts of the comments:
`conflict` and `build`, with the placeholders {train}, {files}, {against_pr}, {check} and {excerpt} (a text with another
placeholder is bad config). The project, field and option IDs are looked up by name, once per run, in the one read.
This script runs no test and leases no pool, so it uses no pool key. A project.json with no `train` object, or a `train`
with no `messages`, `dropStatus` or `branchPrefix` key (checked in that order, before any argument's file is read or git
or gh is called), prints `train-publish: project.json has no train.<key>; train-publish is off.` and exits 0.

Steps, in this order; a later one never starts after an earlier one fails (a stop keeps what the lines printed so far
say was done):
  1. Push. The destination is refs/heads/<record's train>. It is refused, before git runs, when the train is the default
     branch (or names it as heads/ or refs/heads/) or doesn't start with train.branchPrefix: `train-publish:
     refusing to push <train>: ...`, exit 1. The record's head must be the local branch's head (else exit 2, nothing pushed). A
     remote head (git ls-remote) that already equals the local head means the push is done: no git push runs and the
     line reads `pushed <new 12>..<new 12>`. Otherwise `git push origin <ref>:<ref>`, or with --rebuilt-from
     `git push --force-with-lease=<ref>:<that head> origin <ref>:<ref>`; a rejected push is exit 3.
  2. The description. One aliased GraphQL read finds the open PR whose head is the train, each selected dropped PR's
     closing issue (comments, project item and Status) and the project's Status field and options. No open PR: `gh pr
     create -R <slug> --draft --base <default branch> --head <train> --title "[train] <train>"` with the description
     train-record's render builds. One: train-record's write (its own read, edit and read-back; `already written` is
     `unchanged`). Two: `train-publish: <k> open PRs have head <train>: #<a>, #<b>; nothing written`, exit 2.
  3. Dropped PRs, in record order. The issue must be the one closing issue (`<k> closing issues, need 1; nothing posted`
     for any other count, exit 2 for that PR; the others continue), in this repository (else `in <repo>, not <slug>;
     nothing posted`, exit 2) and on the project. Dropped entries repeating a run, PR and head count once, and PRs
     closing one issue share its one comment list. A comment line that starts
     with `<!-- train-drop train=<name> pr=<n> head=<sha> -->` (this train, PR and head; every comment page is read, 100 at
     a time, newest first) means no comment and no status write, whatever the Status is: `already done` when the Status is
     the drop status, else the exit 2 line `marker present, Status is <name>, not changed`, for a person to look at. With
     no marker, the comment (the train.messages text, a blank line and that marker as the last line) is posted with `gh
     issue comment <issue> -R <slug> --body-file`, then the drop status is written and read back by the shared
     status_write (a read-back that differs is exit 3). A build drop's check is its --build-evidence check and its
     excerpt the last 20 lines, at most 2,000 characters, of that file's log; a build drop with no evidence argument, or a
     log that can't be read, gets `no build evidence; nothing posted` (exit 2) and no comment or status write.
Bad arguments are checked before any git or gh call (exit 1): a usage error, a --build-evidence given twice for one PR, or
for a PR that isn't a build drop of this run, or a file that isn't a JSON object with text `check` and `log`.

Output (stdout, each line starting `train-publish: `, at most 40 lines):
  pushed <old 12>..<new 12>
  PR #<n> <draft|ready> description <written|unchanged>
  #<pr> <reason> issue #<i>: commented, <status> set        (one line per dropped PR, or:)
  #<pr> <reason> issue #<i>: already done
  #<pr> <reason> issue #<i>: already done; marker present, Status is <name>, not changed
  #<pr> <reason> issue #<i>: no build evidence; nothing posted
  #<pr> <reason> issue #<i>: in <repo>, not <slug>; nothing posted
  #<pr> <reason> issue #<i>: Status read back <name>, not <status>
  #<pr> <reason>: <k> closing issues, need 1; nothing posted
  train <name> published at <12>; dropped <k>: commented <a>, already done <b>
  run folder: <path>
  state: <path>
Error and diagnostic lines take the dropped PRs' places. After the 5 fixed lines (pushed, PR, the summary, the run folder
and the state) 35 remain; with more than 35 the first 34 print and `... <n> more in <path>` (dropped.json) follows. With
--json one JSON object (train, head, pushed, pr, dropped (every PR's detail), summary, exit, run_folder, state, gh_calls)
is printed instead. Nothing prints a log, a diff or a gh or git reply; a gh message shows as its first line, cut to 200
characters.

Files: $TMPDIR/process/train-publish/<UTC yyyymmddThhmmssZ>-<pid>/ holds gh.log and git.log (each call, arguments cut),
comment-<pr>.md, description.md (when a PR is created), dropped.json, state.json (the steps done, for a person: nothing
reads it back) and a train-record folder for the reused write's own files. A rerun with the same arguments resumes from
git and GitHub alone: the remote head, the PR found by its head, `already written` and the marker.

gh: every call goes through set_status.gh (wrapped to turn a rate limit into exit 75), through the reused train-record
and status_write functions too; `gh project item-list`, `view` and `field-list` are never called. Most gh calls one run
makes: 1 + P + 3 + 3*D, where P is the number of extra comment-page rounds (ceil((C - 100) / 100) for the dropped issue
with the most comments C; 0 when every issue has at most 100), 3 is train-record's write (read, edit, read-back; or 1
create) and D is the number of dropped PRs this run (a comment, a status mutation and its read-back each).

Exit codes:
  0    done, nothing wrong (or the capability is off, or everything was already done)
  1    bad arguments or config, a refused push
  2    done, but something needs an agent: the lines say what (two open PRs, a head that isn't the local head, a PR with no
       or two closing issues, a missing build evidence, a marker with another Status)
  3    a gh, git or command call failed or returned output of the wrong shape, a rejected push, a read-back that differs
  75   rate limited (the typed exit-75 refusal, a GraphQL RATE_LIMITED error, or train-record's rate-limit texts): state.json
       is written, and the same command resumes
  130  interrupted (SIGINT or SIGTERM): one line on stderr, no traceback, the run folder removed
"""
import os
import shutil
import signal
import sys

STATE = {"folder": None}


def interrupt(number, frame):
    """The SIGINT and SIGTERM handler: a second signal is ignored, the run folder (with every file the reused functions
    wrote) is removed, one line goes to stderr and the run ends with exit 130. A gh or git child that subprocess.run is
    waiting for is killed as the SystemExit passes through it."""
    for other in (signal.SIGINT, signal.SIGTERM):
        signal.signal(other, signal.SIG_IGN)
    if STATE["folder"]:
        shutil.rmtree(STATE["folder"], ignore_errors=True)
    print("train-publish: interrupted by %s" % signal.Signals(number).name, file=sys.stderr)
    raise SystemExit(130)


def install_interrupt():
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, interrupt)


if __name__ == "__main__":  # first, before the imports below (SIGINT too when it started ignored)
    install_interrupt()

import collections
import datetime
import importlib.util
import json
import re
import shlex
import stat
import string
import subprocess
import tempfile
import types

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
from train_project import effective_project, project_file

OK, BAD, AGENT, FAILED, RATE, INTERRUPTED = 0, 1, 2, 3, 75, 130
LIMIT = 40  # stdout lines
FIXED = 5  # pushed, PR, the summary, the run folder, the state
ITEMS = LIMIT - FIXED  # the lines a run's dropped PRs and errors share
SHOWN = 200  # characters of one text from outside in a line
EXCERPT_LINES, EXCERPT_CHARS, TAIL_BYTES, READ_LIMIT = 20, 2000, 1 << 16, 1 << 20
PAGE = 100
ZEROS = "0" * 40
PLACEHOLDERS = ("train", "files", "against_pr", "check", "excerpt")
SLUG = re.compile(r"[^/\s]+/[^/\s]+")
HEX40 = re.compile(r"[0-9a-f]{40}")
PR_URL = re.compile(r"/pull/([1-9][0-9]*)$")
EVIDENCE = re.compile(r"([1-9][0-9]{0,8})=(.+)", re.DOTALL)
USAGE = ("usage: train-publish <record.json> --repo <clone> --run <run id> [--rebuilt-from <40 hex>] "
         "[--build-evidence <pr>=<file>]... [--json]")
OFF = "project.json has no train.%s; train-publish is off."
VALUE_OPTIONS = ("--repo", "--run", "--rebuilt-from", "--build-evidence","--promotion-drops")
Config = collections.namedtuple("Config", "slug default prefix owner number field drop messages data")
Args = collections.namedtuple("Args", "record repo run rebuilt evidence as_json empty_only promotion_drops",defaults=[False,None])
BATCH = """query($owner: String!, $name: String!, $train: String!, $projectOwner: String!, $projectNumber: Int!,
    $field: String!) {
  repository(owner: $owner, name: $name) {
    train: pullRequests(headRefName: $train, states: OPEN, first: 2) { nodes { number isDraft body } }
%s  }
  board: repositoryOwner(login: $projectOwner) { ... on ProjectV2Owner { projectV2(number: $projectNumber) {
    id
    field(name: $field) { ... on ProjectV2SingleSelectField { id name options { id name } } }
  } } }
}"""
DROPPED_ALIAS = """    d%(pr)d: pullRequest(number: %(pr)d) { closingIssuesReferences(first: 2) { totalCount nodes {
      id number repository { nameWithOwner }
      projectItems(first: 100) { nodes { id project { number owner { ... on Organization { login } ... on User { login } } }
        fieldValueByName(name: $field) { ... on ProjectV2ItemFieldSingleSelectValue { name } } } }
      comments(last: 100) { pageInfo { hasPreviousPage startCursor } nodes { body } }
    } } }
"""
PAGE_ALIAS = ("i%d: node(id: %s) { ... on Issue { comments(last: 100, before: %s) { pageInfo { hasPreviousPage "
              "startCursor } nodes { body } } } }")


class Stop(Exception):
    """The run ends with this exit code; `lines` are its diagnostic lines (without the prefix)."""

    def __init__(self, code, lines):
        Exception.__init__(self, lines)
        self.code, self.lines = code, lines


def shown(value):
    """One text from outside in a line: whitespace runs made one space, cut to SHOWN characters."""
    return re.sub(r"\s+", " ", str(value)).strip()[:SHOWN]


def load(path, name):
    """The module at path, loaded by name (a script run as `python3 -I` has no import path of its own)."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- the project's values ----

def need(value, key, where):
    if not isinstance(value, dict) or key not in value:
        raise Stop(BAD, ["project.json has no %s.%s" % (where, key)])
    return value[key]


def need_text(value, key, where):
    found = need(value, key, where)
    if not (isinstance(found, str) and found.strip()):
        raise Stop(BAD, ["%s.%s in project.json isn't a non-empty text" % (where, key)])
    return found


def check_template(key, text):
    """Exit 1 when the message template holds a placeholder other than PLACEHOLDERS, or isn't a valid template."""
    try:
        names = [name for _, name, _, _ in string.Formatter().parse(text) if name is not None]
    except ValueError as error:
        raise Stop(BAD, ["train.messages.%s isn't a valid template: %s" % (key, shown(error))])
    for name in names:
        if name not in PLACEHOLDERS:
            raise Stop(BAD, ["train.messages.%s uses {%s}, which isn't one of %s or %s" % (
                key, shown(name), ", ".join("{%s}" % item for item in PLACEHOLDERS[:-1]),
                "{%s}" % PLACEHOLDERS[-1])])
    try:  # nested fields and format specs: the values a run gives are all text
        text.format_map(dict.fromkeys(PLACEHOLDERS, "x"))
    except (KeyError, IndexError, ValueError, AttributeError, TypeError) as error:
        raise Stop(BAD, ["train.messages.%s isn't a valid template: %s" % (key, shown(repr(error)))])


def read_config():
    """The Config, or a Stop(OK, ...) when the capability is off, or a Stop(BAD, ...)."""
    try:
        with open(project_file(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as error:
        raise Stop(BAD, ["can't read project.json: %s" % shown(error)])
    if not isinstance(data, dict):
        raise Stop(BAD, ["project.json isn't a JSON object"])
    data = effective_project(data)
    train = data.get("train")
    if train is not None and not isinstance(train, dict):
        raise Stop(BAD, ["train in project.json isn't an object"])
    for key in ("messages", "dropStatus", "branchPrefix"):
        if train is None or key not in train:
            raise Stop(OK, [OFF % key])
    messages = train["messages"]
    if not isinstance(messages, dict):
        raise Stop(BAD, ["train.messages in project.json isn't an object"])
    for key in ("conflict", "build"):
        check_template(key, need_text(messages, key, "train.messages"))
    drop, prefix = need_text(train, "dropStatus", "train"), need_text(train, "branchPrefix", "train")
    repository, tracker = need(data, "repository", "project.json's top level"), need(data, "tracker", "project.json's top level")
    slug = need_text(repository, "slug", "repository")
    if not SLUG.fullmatch(slug):
        raise Stop(BAD, ["repository.slug in project.json isn't <owner>/<name>"])
    number = need(tracker, "number", "tracker")
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise Stop(BAD, ["tracker.number in project.json isn't a positive whole number"])
    statuses = need(tracker, "statuses", "tracker")
    names = [status.get("name") for status in statuses if isinstance(status, dict)] if isinstance(statuses, list) else []
    if drop not in names:
        raise Stop(BAD, ["train.dropStatus %s isn't one of tracker.statuses" % shown(drop)])
    return Config(slug, need_text(repository, "defaultBranch", "repository"), prefix,
                  need_text(tracker, "owner", "tracker"), number, need_text(tracker, "statusField", "tracker"), drop,
                  messages, data)


# ---- arguments ----

def parse_args(argv):
    options, evidence, positional, rest = {}, [], [], list(argv)
    while rest:
        item = rest.pop(0)
        if not item.startswith("--"):
            positional.append(item)
        elif item in {"--json","--empty-drops-only"} and item not in options:
            options[item] = True
        elif item in VALUE_OPTIONS and rest and (item == "--build-evidence" or item not in options):
            value = rest.pop(0)
            if item == "--build-evidence":
                found = EVIDENCE.fullmatch(value)
                if not found:
                    raise Stop(BAD, [USAGE])
                evidence.append((int(found.group(1)), found.group(2)))
            else:
                options[item] = value
        else:
            raise Stop(BAD, [USAGE])
    rebuilt = options.get("--rebuilt-from")
    if len(positional) != 1 or "--repo" not in options or not options.get("--run", "").strip() or (
            rebuilt is not None and not HEX40.fullmatch(rebuilt)):
        raise Stop(BAD, [USAGE])
    return Args(positional[0], options["--repo"], options["--run"], rebuilt, evidence, "--json" in options,
                "--empty-drops-only" in options,options.get("--promotion-drops"))


def read_json_file(path, what):
    """The JSON value of the regular file at `path` (read to READ_LIMIT bytes, never waiting on a FIFO), or exit 1."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise OSError("not a regular file")
            data = f.read(READ_LIMIT + 1)
        if len(data) > READ_LIMIT:
            raise OSError("over %d bytes" % READ_LIMIT)
        return json.loads(data.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise Stop(BAD, ["%s %s: %s" % (what, shown(path), shown(error))])


def build_evidence(args, selected):
    """{pr: (check, log path)} from the --build-evidence arguments, or exit 1 (before any git or gh call)."""
    builds = {item["pr"] for item in selected if item["reason"] == "build"}
    found = {}
    for pr, path in args.evidence:
        if pr in found:
            raise Stop(BAD, ["build evidence for #%d given twice" % pr])
        if pr not in builds:
            raise Stop(BAD, ["build evidence for #%d, which isn't a build drop of run %s" % (pr, shown(args.run))])
        value = read_json_file(path, "build evidence")
        check, log = (value.get("check"), value.get("log")) if isinstance(value, dict) else (None, None)
        if not (isinstance(check, str) and check.strip() and isinstance(log, str) and log):
            raise Stop(BAD, ["build evidence %s: not a JSON object with text check and log" % shown(path)])
        found[pr] = (" ".join(check.split()), log)
    return found


def excerpt(path):
    """The last EXCERPT_LINES lines of the log, at most EXCERPT_CHARS characters, or None when it can't be read."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return None
            f.seek(max(0, os.fstat(f.fileno()).st_size - TAIL_BYTES))
            data = f.read()
    except OSError:
        return None
    return "\n".join(data.decode("utf-8", "replace").splitlines()[-EXCERPT_LINES:])[-EXCERPT_CHARS:]


# ---- gh and git ----

class Run:
    """One run: the loaded modules, the run folder, the gh and git call paths, the lines to print."""

    def __init__(self, config, args):
        self.config, self.args = config, args
        self.tr = load(os.path.join(HERE, "train-record.py"), "train_record")
        self.status_write = load(os.path.join(HERE, "status_write.py"), "status_write")
        self.set_status = self.status_write.set_status
        failure = self.set_status.Failure
        self.Limited = type("Limited", (failure,), {})
        self.rate = (self.Limited, self.status_write.RateLimited, self.set_status.RateLimited)
        self.folder = None
        self.calls = 0
        self.pushed = self.pr_line = None
        self.items = []  # [(line, detail or None)]
        self.details = []
        self.state = {"steps": []}
        self.counts = {"commented": 0, "done": 0}
        self.code = OK
        self.head = None

    # -- the run folder --

    def make_folder(self):
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.run_id = "%s-%d" % (stamp, os.getpid())
        self.folder = os.path.join(tempfile.gettempdir(), "process", "train-publish", self.run_id)
        try:
            os.makedirs(self.folder, exist_ok=True)
            for name in ("gh.log", "git.log"):
                self.put(name, "")
        except OSError as error:
            raise Stop(BAD, ["can't make %s: %s" % (shown(self.folder), shown(error))])
        STATE["folder"] = self.folder
        self.state.update({"run": self.run_id, "train": self.record["train"], "steps": []})
        self.write_state()

    def path(self, name):
        return os.path.join(self.folder, name)

    def put(self, name, content, append=False):
        with open(self.path(name), "a" if append else "w", encoding="utf-8", newline="") as f:
            f.write(content)
        return self.path(name)

    def write_state(self):
        self.put("state.json", json.dumps(self.state, indent=2) + "\n")

    def step(self, name):
        self.state["steps"].append(name)
        self.write_state()

    # -- gh: the one call path --

    def limited(self, message):
        return bool(self.tr.RATE_LIMIT.search(message) or self.status_write.RATE_LIMIT.search(message))

    def gh(self, *args, parse=True):
        """set_status.gh, logged and counted, with every rate-limit signal raised as Limited."""
        self.calls += 1
        self.put("gh.log", "$ gh %s\n" % " ".join(shown(item)[:80] for item in args), append=True)
        try:
            value = self.set_status.gh(*args, parse=parse)
        except self.set_status.RateLimited as error:
            raise self.Limited("API rate limit exceeded: " + shown(error))
        except self.set_status.Failure as error:
            if self.limited(str(error)):
                raise self.Limited("API rate limit exceeded: " + shown(error))
            raise
        if parse and isinstance(value, dict) and value.get("errors"):
            if self.limited(json.dumps(value["errors"])):
                raise self.Limited("API rate limit exceeded: " + shown(json.dumps(value["errors"])))
        return value

    def graphql(self, query, **variables):
        """One GraphQL read; `variables` values that are int go as -F, the rest as -f."""
        words = ["api", "graphql", "-f", "query=" + query]
        for key, value in variables.items():
            words += ["-F" if isinstance(value, int) else "-f", "%s=%s" % (key, value)]
        return self.gh(*words)["data"]

    # -- git --

    def git(self, *args):
        self.put("git.log", "$ git %s\n" % " ".join(shown(item) for item in args), append=True)
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        try:
            return subprocess.run(["git", "-C", self.args.repo, *args], capture_output=True, text=True, env=env)
        except OSError as error:
            raise Stop(FAILED, ["can't run git: %s" % shown(error)])

    def git_failed(self, what, done):
        first = (done.stderr.strip().splitlines() or ["exit %d" % done.returncode])[0]
        return Stop(FAILED, ["%s failed: %s" % (what, shown(first))])

    # -- the record --

    def load_record(self):
        try:
            self.record, _ = self.tr.load_record(self.args.record)
        except self.tr.Exit as stop:
            raise Stop(stop.code, stop.lines)
        self.selected, seen = [], set()
        self.promotion_drops = {}
        if self.args.promotion_drops:
            data = read_json_file(self.args.promotion_drops,"promotion drops")
            if not self.args.empty_only or not isinstance(data,dict) or not data:
                raise Stop(BAD,["promotion drops requires issue-only reporting and measured evidence"])
            for pr,row in data.items():
                if (not re.fullmatch(r"[1-9][0-9]*",pr) or not isinstance(row,dict)
                        or set(row)!={"head","issue","message"} or not isinstance(row["head"],str)
                        or not HEX40.fullmatch(row["head"]) or type(row["issue"])!=int or row["issue"]<1
                        or not isinstance(row["message"],str) or not row["message"].strip()):
                    raise Stop(BAD,["invalid promotion drop target or message"])
                self.promotion_drops[int(pr)] = row
        for item in self.record["dropped"]:  # one entry per marker (run, PR, head): a repeat can't comment twice
            identity = (item["run"], item["pr"], item["head"])
            measured = self.promotion_drops.get(item["pr"])
            promotion = measured and item["head"]==measured["head"] and item["reason"] in ("matrix","not-ready")
            if item["run"] == self.args.run and (promotion or item["reason"] in ("conflict", "build")) and identity not in seen:
                seen.add(identity)
                self.selected.append(item)
        if self.promotion_drops and {r["pr"] for r in self.selected if r["reason"] in ("matrix","not-ready")}!=set(self.promotion_drops):
            raise Stop(BAD,["promotion drops do not match the record"])

    def refuse_destination(self):
        train, default = self.record["train"], self.config.default
        if train in (default, "heads/" + default, "refs/heads/" + default):
            raise Stop(BAD, ["refusing to push %s: it is the default branch %s" % (shown(train), shown(default))])
        if not train.startswith(self.config.prefix):
            raise Stop(BAD, ["refusing to push %s: it isn't under train.branchPrefix %s" % (
                shown(train), shown(self.config.prefix))])

    # -- step 1: push --

    def push(self):
        train = self.record["train"]
        ref = "refs/heads/" + train
        done = self.git("rev-parse", "--verify", "--quiet", ref)
        local = done.stdout.strip()
        if done.returncode != 0 or not HEX40.fullmatch(local):
            raise Stop(FAILED, ["git rev-parse failed: no local branch %s" % shown(train)])
        if local != self.record["head"]:
            raise Stop(AGENT, ["the record's head %s isn't %s's local head %s; nothing pushed" % (
                self.record["head"][:12], shown(train), local[:12])])
        self.head = local
        done = self.git("ls-remote", "origin", ref)
        if done.returncode != 0:
            raise self.git_failed("git ls-remote", done)
        remote = ZEROS
        for line in done.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) == 2 and fields[1] == ref and HEX40.fullmatch(fields[0]):
                remote = fields[0]
        if remote != local:
            lease = ["--force-with-lease=%s:%s" % (ref, self.args.rebuilt)] if self.args.rebuilt else []
            done = self.git("push", *lease, "origin", "%s:%s" % (ref, ref))
            if done.returncode != 0:
                raise self.git_failed("git push", done)
        self.pushed = "pushed %s..%s" % (remote[:12], local[:12])
        self.step("pushed")

    # -- step 2: the draft PR and its description --

    def read_everything(self):
        """The one aliased read: (train PRs, {pr: closing facts}, project id, Status field)."""
        config = self.config
        owner, name = config.slug.split("/", 1)
        aliases = "".join(DROPPED_ALIAS % {"pr": item["pr"]} for item in self.selected)
        data = self.graphql(BATCH % aliases, owner=owner, name=name, train=self.record["train"],
                            projectOwner=config.owner, projectNumber=config.number, field=config.field)
        repository, board = data["repository"], data["board"]
        project = board["projectV2"] if isinstance(board, dict) else None
        if not isinstance(repository, dict) or not isinstance(project, dict) or not isinstance(
                project.get("field"), dict) or "options" not in project["field"]:
            raise Stop(FAILED, ["gh api graphql returned no repository or project data"])
        closing, issues = {}, {}
        for item in self.selected:
            found = repository.get("d%d" % item["pr"])
            closing[item["pr"]] = {"total": 0, "issues": []} if found is None else {
                "total": found["closingIssuesReferences"]["totalCount"],  # one object per issue node ID, shared
                "issues": [issues.setdefault(node["id"], node) for node in found["closingIssuesReferences"]["nodes"]]}
        return repository["train"]["nodes"], closing, project["id"], project["field"]

    def older_comments(self, closing):
        """Page every issue's comments back to the oldest: one aliased query per round, all issues that have more."""
        by_id = {node["id"]: node for found in closing.values() for node in found["issues"]}
        issues = list(by_id.values())  # one per node ID (a number can repeat across repositories); the alias is its index
        pending = {index: node["comments"]["pageInfo"] for index, node in enumerate(issues)
                   if node["comments"]["pageInfo"]["hasPreviousPage"]}
        while pending:
            query = "query { %s }" % " ".join(PAGE_ALIAS % (index, json.dumps(issues[index]["id"]),
                                                          json.dumps(info["startCursor"]))
                                              for index, info in pending.items())
            data = self.gh("api", "graphql", "-f", "query=" + query)["data"]
            for index in list(pending):
                comments = data["i%d" % index]["comments"]
                issues[index]["comments"]["nodes"] = comments["nodes"] + issues[index]["comments"]["nodes"]
                if comments["pageInfo"]["hasPreviousPage"]:
                    pending[index] = comments["pageInfo"]
                else:
                    del pending[index]

    def describe(self, trains):
        """Create the draft PR or write the open one's description; the PR line."""
        train = self.record["train"]
        if len(trains) > 1:
            raise Stop(AGENT, ["%d open PRs have head %s: %s; nothing written" % (
                len(trains), shown(train), ", ".join("#%d" % node["number"] for node in trains))])
        config = self.config
        if not trains:
            try:
                text = self.tr.fit(self.record, "")[1]
            except self.tr.Exit as stop:
                raise Stop(stop.code, stop.lines)
            path = self.put("description.md", text)
            made = self.gh("pr", "create", "-R", config.slug, "--draft", "--base", config.default, "--head", train,
                           "--title", "[train] " + train, "--body-file", path, parse=False)
            found = PR_URL.search((made.decode("utf-8", "replace").strip().splitlines() or [""])[-1])
            if not found:
                raise Stop(FAILED, ["gh pr create printed no pull request URL"])
            self.pr_line = "PR #%s draft description written" % found.group(1)
            self.step("described")
            return
        number, draft, body = trains[0]["number"], trains[0]["isDraft"], trains[0]["body"] or ""
        written = self.write_description(number, body)
        self.pr_line = "PR #%d %s description %s" % (number, "draft" if draft else "ready",
                                                    "written" if written else "unchanged")
        self.step("described")

    def write_description(self, number, body):
        """train-record's write on the PR, its own say and run folder pointed here; True when it wrote."""
        tr = self.tr
        tr.github = lambda: types.SimpleNamespace(gh=self.gh, Failure=self.set_status.Failure)
        tr.say = lambda lines, err=False: None

        def folder():
            tr.RUN_DIR = self.path("train-record")
            os.makedirs(tr.RUN_DIR, exist_ok=True)
            return tr.RUN_DIR

        tr.run_folder = folder
        args = types.SimpleNamespace(command="write", pr=number, path=self.args.record, sha=tr.digest(body),
                                     out=None, as_json=False)
        try:
            tr.write_command(args, self.config.data, self.config.prefix)
        except tr.Exit as stop:
            if stop.code == OK:
                return False
            raise Stop(RATE if stop.code == RATE else stop.code, ["rate limited; rerun the same command to resume"]
                       if stop.code == RATE else stop.lines)
        return True

    # -- step 3: the dropped PRs --

    def marked(self, node, line):
        return any(text.startswith(line) for body in node["comments"]["nodes"] for text in body["body"].splitlines())

    def project_item(self, node):
        config = self.config
        for item in node["projectItems"]["nodes"]:
            project = item["project"]
            if project["number"] == config.number and project["owner"] == {"login": config.owner}:
                return item
        return None

    def comment_text(self, drop, evidence):
        """The comment's text for the drop, or None when a build drop has no usable evidence."""
        if drop["pr"] in self.promotion_drops:
            return self.promotion_drops[drop["pr"]]["message"]
        values = dict.fromkeys(PLACEHOLDERS, "")
        values.update(train=self.record["train"], files=", ".join(drop["files"]),
                      against_pr="unknown" if drop["against_pr"] is None else str(drop["against_pr"]))
        if drop["reason"] == "build":
            if drop["pr"] not in evidence:
                return None
            check, log = evidence[drop["pr"]]
            found = excerpt(log)
            if found is None:
                return None
            values.update(check=check, excerpt=found)
        return self.config.messages[drop["reason"]].format_map(values)

    def add(self, text, drop, issue, result, problem=False):
        line = "#%d %s%s: %s" % (drop["pr"], drop["reason"], " issue #%d" % issue if issue else "", text)
        self.items.append(line)
        self.details.append({"pr": drop["pr"], "reason": drop["reason"], "issue": issue, "result": result, "line": line})
        if problem:
            self.code = max(self.code, AGENT)

    def drop_one(self, drop, closing, project, field, evidence):
        config, status_write = self.config, self.status_write
        found = closing[drop["pr"]]
        if found["total"] != 1 or len(found["issues"]) != 1:
            self.add("%d closing issues, need 1; nothing posted" % found["total"], drop, None, "no issue", True)
            return
        node = found["issues"][0]
        number = node["number"]
        measured = self.promotion_drops.get(drop["pr"])
        if measured and measured["issue"]!=number:
            self.add("closing issue changed",drop,number,"issue changed",True)
            return
        where = node["repository"]["nameWithOwner"]
        if where.lower() != config.slug.lower():
            self.add("in %s, not %s; nothing posted" % (shown(where), shown(config.slug)), drop, number,
                     "other repository", True)
            return
        item = self.project_item(node)
        if item is None:
            self.add("not on project %d of %s; nothing posted" % (config.number, shown(config.owner)), drop, number,
                     "not on project", True)
            return
        status = item["fieldValueByName"]["name"] if item["fieldValueByName"] else None
        line = "<!-- train-drop train=%s pr=%d head=%s -->" % (self.record["train"], drop["pr"], drop["head"])
        if self.marked(node, line):
            if status == config.drop:
                self.counts["done"] += 1
                self.add("already done", drop, number, "already done")
            else:
                self.add("already done; marker present, Status is %s, not changed" % shown(status or "empty"), drop,
                         number, "marker, other status", True)
            return
        text = self.comment_text(drop, evidence)
        if text is None:
            self.add("no build evidence; nothing posted", drop, number, "no evidence", True)
            return
        status_write.option_id(field, config.drop)
        path = self.put("comment-%d.md" % drop["pr"], text + "\n\n" + line)
        self.gh("issue", "comment", str(number), "-R", config.slug, "--body-file", path, parse=False)
        self.step("commented #%d" % drop["pr"])
        try:
            status_write.write_status(self.gh, project, item["id"], field, config.drop)
        except status_write.Mismatch as error:
            self.add("Status read back %s, not %s" % (shown(error.read or "empty"), shown(config.drop)), drop, number,
                     "read-back differs")
            raise Stop(FAILED, [])
        item["fieldValueByName"] = {"name": config.drop}  # read back: the shared item's later drops see it
        self.step("status #%d" % drop["pr"])
        self.counts["commented"] += 1
        self.add("commented, %s set" % config.drop, drop, number, "commented")

    # -- the run --

    def stages(self):
        if self.args.empty_only:
            if self.record["included"] or self.args.rebuilt:
                raise Stop(BAD,["empty drop reporting requires an empty train without a replacement push"])
            self.head = self.record["head"]
        else:
            self.push()
        trains, closing, project, field = self.read_everything()
        self.older_comments(closing)
        if not self.args.empty_only:
            self.describe(trains)
        for drop in self.selected:
            self.drop_one(drop, closing, project, field, self.evidence)

    def summary(self):
        if self.args.empty_only:
            return "empty train %s; dropped %d: commented %d, already done %d" % (
                self.record["train"],len(self.selected),self.counts["commented"],self.counts["done"])
        return "train %s published at %s; dropped %d: commented %d, already done %d" % (
            self.record["train"], self.head[:12], len(self.selected), self.counts["commented"], self.counts["done"])


def finish(run, code, extra, args):
    """Print the run's lines (or its one JSON object); the exit code."""
    summary = run.summary() if code in (OK, AGENT) and run.head and run.pr_line and len(run.details) >= len(
        run.selected) else None
    run.items.extend(extra)
    dropped = run.put("dropped.json", json.dumps(run.details, indent=2) + "\n")
    where = [("run folder", run.folder), ("state", run.path("state.json"))]
    if args.as_json:
        print(json.dumps({"train": run.record["train"], "head": run.head, "pushed": run.pushed, "pr": run.pr_line,
                          "dropped": run.details, "problems": extra, "summary": summary, "exit": code,
                          "run_folder": run.folder, "state": run.path("state.json"), "gh_calls": run.calls},
                         separators=(",", ":")))
        return code
    items = run.items
    if len(items) > ITEMS:
        items = items[:ITEMS - 1] + ["... %d more in %s" % (len(items) - (ITEMS - 1), shlex.quote(dropped))]
    lines = [text for text in (run.pushed, run.pr_line) if text] + items + ([summary] if summary else []) + [
        "%s: %s" % (name, shlex.quote(path)) for name, path in where]
    print("\n".join("train-publish: " + line for line in lines))
    return code


def execute(config, args):
    run = Run(config, args)
    run.load_record()
    run.refuse_destination()
    run.evidence = build_evidence(args, run.selected)
    run.make_folder()
    code, extra = OK, []
    try:
        run.stages()
        code = run.code
    except Stop as stop:
        code, extra = stop.code, stop.lines
    except run.rate:
        code, extra = RATE, ["rate limited; rerun the same command to resume"]
    except run.set_status.Failure as error:
        code, extra = FAILED, [shown((str(error).splitlines() or ["gh failed"])[0])]
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        code, extra = FAILED, ["gh returned output of the wrong shape (%s)" % shown(repr(error))]
    return finish(run, code, extra, args)


def main(argv):
    try:
        config = read_config()
        return execute(config, parse_args(argv))
    except Stop as stop:
        print("\n".join("train-publish: " + line for line in stop.lines))
        return stop.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
