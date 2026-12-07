"""Check every Ready condition of a pull request that needs no judgment, and report each as PASS, FAIL or UNSETTLED.
Run through trunk-check. This docstring is the script's only definition.

Usage: trunk-check <pr> [--task <n> | --queue <queue.json>] [--json]

<pr> and <n> are positive integers; each option is given at most once; --task and --queue together are an error.
Anything else prints the usage line and exits 1. --task is the task the reviewer expects the PR to close. --queue is
review-queue's queue.json ({"items": [{"issue": <n>, "pr": <pr or null>, ...}]}); the task is the issue of the one item
whose pr is <pr>. A file that can't be read or isn't that shape exits 1 naming it. Run it in a clone of the
repository. It changes no branch and pushes nothing: it fetches the PR's head and the open PRs' heads into a scratch
repository; the clone's refs, its origin/<default> included, are never written.

Inputs. ../project.json, beside this file's real path, is the only source of project values: repository.slug,
repository.defaultBranch, review.noStackSince (an ISO 8601 time with an offset), train.generatedFiles (a list of
repository-relative paths or train-assemble resolver objects) and review.deliveryCheck (an argument list in which every
<pr> is replaced by the PR number). Legacy strings protect exact paths. Command resolver objects protect their path
patterns (fnmatchcase); keepBothRows objects only resolve conflicts in editable history rows and do not prohibit edits.
Resolver objects use train-assemble's generated_of validation. This check never executes resolver commands.
No tracker, status, field, option or pool value is read, so no ID is looked up. When any of the last three keys is
missing, trunk-check prints one line on stdout and exits 0 before any gh or git call, naming the first missing one in
this order: `trunk-check: project.json has no <key>; the capability is off.`

Lines, on stdout in this order, each `<name> PASS|FAIL|UNSETTLED: <evidence>`:
  base             PASS when the PR's base is repository.defaultBranch.
  closing          PASS "closes #<n> (--task)" or "(queue)" when closingIssuesReferences holds the task; FAIL listing the
                   issues it does close when not; UNSETTLED "no task: pass --task <n> or --queue <review-queue's
                   queue.json>" with neither, "PR #<pr> is not in <file>" or "PR #<pr> is in <file> <k> times".
  merge-main       PASS when `git merge-tree --write-tree origin/<default> <head>` is clean in the scratch repository;
                   FAIL lists the conflicting paths (at most 5, then a count; all of them in conflicts.txt). No other PR
                   is replayed: only the head and the default branch are merged.
  no-stack         For a PR created after review.noStackSince: PASS when no commit reachable from the head and not from
                   origin/<default> is reachable from another open PR's head (the same test); FAIL names each such
                   PR and the shared commits (stdout: at most 5 of 12 characters each, then a count; --json and
                   trunk.json: all of them); UNSETTLED naming a PR whose head is no longer fetchable (force-pushed or
                   closed since the read). A PR created at or before that time passes as such.
                   merge-main, no-stack and generated-files all use the one default-branch SHA fixed after the first
                   fetch; when a later fetch moves the default branch past it, each is UNSETTLED "default branch moved
                   during the check".
  generated-files  FAIL naming each protected generated file among the PR's own paths, which are review-scope's own_paths
                   (the merge base of origin/<default> and the head, to the head), so a file that only arrived by
                   merging the default branch is not the PR's; else PASS.
  checks           G19's check rules (qa-gate-check's classify_checks, buckets as `gh pr checks` maps them): FAIL on no
                   checks, or a check that failed or was cancelled; skipped and neutral checks pass; UNSETTLED "pending"
                   when the only problem is a check still running (pending is never FAIL).
  code-scanning    A code-scanning check that failed, was cancelled or was skipped is FAIL (skipped isn't passed), or
                   UNSETTLED "pending" while it runs. No code-scanning
                   check at all is UNSETTLED "no code-scanning check; the project's documented exception may apply",
                   never PASS.
  alerts           FAIL while a code-scanning alert is open for refs/pull/<pr>/head (qa-gate-check's alert_problems).
  threads          FAIL while a review thread is unresolved, every page read (qa-gate-check's thread_problems).
  delivery         review.deliveryCheck, run in the scratch repository with its output in delivery.log: exit 0 is PASS (the
                   evidence counts its `exempt (approved ...)` lines, which the delivery check prints for each problem
                   the product owner exempted); exit 2 is FAIL quoting each line that isn't an exempt one (at most 5, then a
                   count and the log); exit 75 (its own rate limit) writes the checkpoint and ends the run with exit 75;
                   any other exit is UNSETTLED and ends the run with exit 3.
  head-unchanged   The head read again at the end equals the head read first: PASS "head <12> at start and end".
                   Otherwise every line is UNSETTLED "head moved during the check", and this one "head moved: <first,
                   12> -> <last, 12>". The same holds when the fetched head already differs from the first read.
A last line closes the output: `trunk-check #<pr> <head, 12>: <p> PASS, <f> FAIL, <u> UNSETTLED; details <file>`. The
checks, code-scanning, alerts and threads rules are qa-gate-check's, imported, not copied; the own-paths rule is
review-scope's, imported.

Output, at most 40 lines (12 are written), never a log, a diff or a command's output. With --json, stdout is instead
the one-line detail document (pr, head, task, lines, counts). Both forms write it to <folder>/trunk.json, with delivery.log
and conflicts.txt, in the run folder $TMPDIR/process/trunk-check/<pr>-<head, 12>-<pid>/; the path is printed.

gh. Every call goes through set_status.gh. One aliased GraphQL read gets the PR (base, head, creation time, closing
issues, check contexts, review threads: 100 of each) and the open PRs (number and head: 100). Every one of those four
connections is read to its end: while any has a next page, one more aliased call reads the next page of each connection
still open, together. The open code-scanning alerts, which GitHub's GraphQL API doesn't expose, are the one REST read:
one `gh api --paginate --slurp` invocation with per_page=100, however many pages it fetches. One GraphQL read of the
head closes the run. Counted in gh invocations, trunk-check's own are at most 3 + R, R being the most extra pages any one
of the four connections needs (ceil(n/100) - 1). The delivery check is the project's own command with its own gh calls,
added on top (4 for this project's: the PR, the task, main's head and the comments); it runs with the scratch repository as its working folder, so the head and main's head it looks up with git
are the commits fetched there, and a relative script path in review.deliveryCheck is taken from the clone's root. No
`gh project` command is ever called. A rate-limit signal (the primary or secondary limit text, or the gh gate's exit 75)
from a trunk-check read, or from the delivery check (it exits 75, or exits 3 after set_status.reported with a stderr line
set_status.RATE_LIMIT_TEXT matches or holding `failed (exit 75)`), writes the checkpoint and exits 75. The checkpoint is
$TMPDIR/process/trunk-check/checkpoint-<pr>.json, written atomically, and holds only the git-derived merge-main and
generated-files results (with the conflict paths), keyed by the PR, its head, the SHA of origin/<default>, the SHA-256 of
project.json and --task. A rerun takes them only when every part of the key matches, and logs "resumed merge-main,
generated-files from <file>" in run.log of its run folder; otherwise it discards the checkpoint and recomputes. Every
GitHub-derived line and delivery is read again every run, and a finished run removes the checkpoint. Each run has a
folder of its own, <pr>-<head, 12>-<pid>, so concurrent runs never share one.

Exit codes: 0 every line PASS (or the opt-out above); 1 bad arguments, or an unreadable project.json or a wrong or
missing repository.slug, repository.defaultBranch, review.noStackSince, train.generatedFiles or review.deliveryCheck;
2 no problem with the run itself and at least one FAIL; 3 a gh, git or delivery-check call failed, or gh returned
the wrong shape (no such PR included), unless the head moved, which is 4; 4 no FAIL, but at least one UNSETTLED: the reviewer sets nothing on 4; it
reads the lines, waits and runs it again; 75 rate limited, state written; 130 interrupted by SIGINT, SIGTERM or SIGHUP,
on one line with no traceback, the delivery check's process group ended (SIGTERM, then SIGKILL) and the scratch
repository and the run folder this run made removed.
"""
import shutil
import signal
import sys

CREATED = []  # the scratch repository and the run folder this run made; an interrupt removes them
GROUPS = []  # the delivery check's process, in a process group of its own, while it runs


def end_group(process):
    """Terminate the process's whole group (SIGTERM, then SIGKILL after 5 s) and wait until no member is left, so no
    gh or git it started is still using the scratch repository."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, number)
        except OSError:  # no member is left
            return
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            process.poll()  # reaps the group's leader
            try:
                os.killpg(process.pid, 0)
            except OSError:  # no member is left, or only the reaped leader's zombie, which macOS refuses to signal
                return
            time.sleep(0.05)


def interrupt(number, frame):
    """The handler of SIGINT, SIGTERM and SIGHUP: end the delivery check's group, remove what this run made, one line,
    exit 130 (a SystemExit, so a gh or git that subprocess.run waits for is killed first)."""
    for process in GROUPS:
        end_group(process)
    for path in CREATED:
        shutil.rmtree(path, ignore_errors=True)
    print("trunk-check: interrupted by %s" % signal.Signals(number).name, file=sys.stderr)
    raise SystemExit(130)


def install_interrupt():
    """Install interrupt first, before the imports below, so a signal in their time ends cleanly, even a SIGINT that
    started ignored. The modules loaded below install handlers of their own: it is installed again after them."""
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupt)


install_interrupt()

import datetime  # noqa: E402
import fnmatch  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
PROJECT_FILE = os.path.join(os.path.dirname(HERE), "project.json")
if (os.path.basename(os.path.dirname(HERE)) != ".process" or os.path.isfile(os.path.join(HERE, "..", "config.json"))
        or os.path.isfile(os.path.join(HERE, "..", "release-manifest.json"))):
    sys.path.insert(0,HERE)
    from train_project import project_file
    PROJECT_FILE = project_file(HERE)
USAGE = "usage: trunk-check <pr> [--task <n> | --queue <queue.json>] [--json]"
LINE_LIMIT = 40
SHORT = 12
LISTED = 5  # the most paths, SHAs, problem lines and checks one line shows
MESSAGE_LIMIT = 300
EVIDENCE_LIMIT = 400
NUMBER = re.compile(r"[1-9][0-9]{0,8}")
FULL_SHA = re.compile(r"[0-9a-f]{40}")
NAMES = ("base", "closing", "merge-main", "no-stack", "generated-files", "checks", "code-scanning", "alerts", "threads",
         "delivery", "head-unchanged")
CHECKPOINTED = ("merge-main", "generated-files")  # the git-derived lines a checkpoint keeps
KEYS = (("review", "noStackSince"), ("train", "generatedFiles"), ("review", "deliveryCheck"))
DELIVERY_TIMEOUT = 900
PAGE = 100
CONNECTIONS = ("closing", "contexts", "threads", "prs")  # the four connections read to their ends
READ = ("query($owner:String!,$name:String!,$number:Int!,$closing:String,$contexts:String,$threads:String,$prs:String){"
        "pr:repository(owner:$owner,name:$name){pullRequest(number:$number){baseRefName headRefOid createdAt "
        "closingIssuesReferences(first:100,after:$closing){nodes{number} pageInfo{hasNextPage endCursor}} "
        "commits(last:1){nodes{commit{statusCheckRollup{contexts(first:100,after:$contexts){nodes{__typename "
        "... on CheckRun{name status conclusion} ... on StatusContext{context state}} "
        "pageInfo{hasNextPage endCursor}}}}}} "
        "reviewThreads(first:100,after:$threads){nodes{isResolved} pageInfo{hasNextPage endCursor}}}} "
        "open:repository(owner:$owner,name:$name){pullRequests(states:OPEN,first:100,after:$prs){"
        "nodes{number headRefOid} pageInfo{hasNextPage endCursor}}}}")
HEAD = ("query($owner:String!,$name:String!,$number:Int!){pr:repository(owner:$owner,name:$name){"
        "pullRequest(number:$number){headRefOid}}}")


class Stop(Exception):
    """The run ends with `code` and one line `message` on stderr."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


class RateLimited(Exception):
    """gh said rate limited."""


def load_module(name, filename):
    """The module at HERE/filename (hyphenated names can't be imported by name); it may install signal handlers."""
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, filename))
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as error:  # a missing or broken sibling script or the hook library it loads
        raise Stop(3, "trunk-check: can't load %s: %s" % (filename, short(str(error))))
    return module


def short(text):
    """The first line of `text`, cut to MESSAGE_LIMIT characters."""
    return (text.strip().splitlines() or [""])[0][:MESSAGE_LIMIT]


def parse_args(argv):
    """(pr, task, queue, as_json) from the arguments; anything that doesn't fit USAGE is Stop(1)."""
    pr, task, queue, as_json, rest = None, None, None, False, list(argv)
    while rest:
        word = rest.pop(0)
        if word == "--json" and not as_json:
            as_json = True
        elif word == "--task" and task is None and rest and NUMBER.fullmatch(rest[0]):
            task = int(rest.pop(0))
        elif word == "--queue" and queue is None and rest and rest[0]:
            queue = rest.pop(0)
        elif pr is None and NUMBER.fullmatch(word):
            pr = int(word)
        else:
            raise Stop(1, USAGE)
    if pr is None or (task is not None and queue is not None):
        raise Stop(1, USAGE)
    return pr, task, queue, as_json


def queue_task(path, pr):
    """(task, note) from review-queue's queue.json: the `issue` of the one item whose `pr` is `pr`; the task is None
    with the line's UNSETTLED note when there is no such item or more than one. An unreadable file or one not of the
    shape {"items": [{"issue": n, "pr": n or null}, ...]} is Stop(1)."""
    try:
        with open(path, encoding="utf-8") as f:
            items = json.load(f)["items"]
        found = [item["issue"] for item in items if item["pr"] == pr]
        if not isinstance(items, list) or not all(isinstance(issue, int) and not isinstance(issue, bool)
                                                  for issue in found):
            raise ValueError("items are not a list of {issue, pr}")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Stop(1, "trunk-check: --queue %s can't be used as a review-queue queue.json: %s" % (path, short(str(error))))
    if len(found) == 1:
        return found[0], None
    if not found:
        return None, "PR #%d is not in %s" % (pr, path)
    return None, "PR #%d is in %s %d times" % (pr, path, len(found))


def named(value, kind, key, what):
    """`value` when it is a `kind` (a string or list stays non-empty); else Stop(1) naming `key`."""
    if not isinstance(value, kind) or (kind in (str, list) and not value):
        raise Stop(1, "trunk-check: %s must be %s" % (key, what))
    return value


def moment(text, key):
    """The timezone-aware time in `text` (ISO 8601; GitHub's trailing Z too); else Stop(1) naming `key`."""
    try:
        found = datetime.datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        found = None
    if found is None or found.tzinfo is None:
        raise Stop(1, "trunk-check: %s must be an ISO 8601 time with an offset" % key)
    return found


def read_project():
    """The project values, or the opt-out line (a str) when one of KEYS is missing."""
    try:
        with open(PROJECT_FILE, encoding="utf-8") as f:
            project = json.load(f)
        if os.path.isfile(os.path.join(HERE, "..", "config.json")):
            import runpy
            project = runpy.run_path(os.path.join(HERE, "train_project.py"))["effective_project"](project)
    except (OSError, ValueError) as error:
        raise Stop(1, "trunk-check: %s can't be read as JSON: %s" % (PROJECT_FILE, error))
    named(project, dict, PROJECT_FILE, "a JSON object")
    for section, key in KEYS:
        found = project.get(section)
        if not isinstance(found, dict) or key not in found:
            return "trunk-check: project.json has no %s.%s; the capability is off." % (section, key)
    repository = named(project.get("repository"), dict, "repository", "an object")
    slug = named(repository.get("slug"), str, "repository.slug", "a non-empty string")
    owner, _, name = slug.partition("/")
    if not owner or not name:
        raise Stop(1, "trunk-check: repository.slug must be owner/name")
    since = named(project["review"]["noStackSince"], str, "review.noStackSince", "a non-empty string")
    files = project["train"]["generatedFiles"]
    if not isinstance(files, list):
        raise Stop(1, "trunk-check: train.generatedFiles must be a list of paths or resolvers")
    command = named(project["review"]["deliveryCheck"], list, "review.deliveryCheck", "a non-empty argument list")
    for n, entry in enumerate(files):
        if not isinstance(entry, dict):
            named(entry, str, "train.generatedFiles[%d]" % n, "a non-empty string")
    resolvers = [entry for entry in files if isinstance(entry, dict)]
    if resolvers:
        assembler = load_module("trunk_train_assemble", "train-assemble.py")
        try:
            assembler.generated_of(resolvers)
        except assembler.Exit as error:
            raise Stop(1, "trunk-check: %s" % short("; ".join(error.lines)))
    files = [entry for entry in files if isinstance(entry, str) or "command" in entry]
    for n, entry in enumerate(command):
        named(entry, str, "review.deliveryCheck[%d]" % n, "a non-empty string")
    return {"owner": owner, "name": name, "default": named(repository.get("defaultBranch"), str,
            "repository.defaultBranch", "a non-empty string"), "since": moment(since, "review.noStackSince"),
            "generated": files, "delivery": command}


class Run:
    """One run: the loaded modules, the folder, the scratch repository and the lines found so far."""

    def __init__(self, project, pr, task, source, note):
        self.project, self.pr, self.task, self.source, self.note = project, pr, task, source, note
        self.lines, self.others, self.conflicts = {}, {}, []
        self.head = self.key = self.base = self.fetched = self.moved_head = None
        self.missing, self.base_moved, self.clean_env = [], False, None
        self.delivery_failed = False
        self.folder = self.scratch = self.url = self.root = None
        self.set_status = load_module("set_status", "gh_process.py")
        self.review_scope = load_module("review_scope", "review-scope.py")
        self.qa = load_module("qa_gate_check", "qa-gate-check.py")
        install_interrupt()

    def gh(self, *args):
        """set_status.gh's answer; a rate limit is RateLimited, any other failure Stop(3)."""
        try:
            return self.set_status.gh(*args)
        except self.set_status.RateLimited:
            raise RateLimited()
        except self.set_status.Failure as error:
            raise Stop(3, "trunk-check: %s" % short(str(error)))

    def graphql(self, query, **variables):
        """The `data` object of one GraphQL call; each variable is passed as text, `number` as an integer."""
        words = ["api", "graphql", "-f", "query=" + query, "-f", "owner=" + self.project["owner"],
                 "-f", "name=" + self.project["name"], "-F", "number=%d" % self.pr]
        for key, value in variables.items():
            words += ["-f", "%s=%s" % (key, value)]
        data = self.gh(*words)
        if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
            raise Stop(3, "trunk-check: gh returned an unexpected shape for PR #%d" % self.pr)
        return data["data"]

    def read(self):
        """The PR's facts from the aliased read, every connection read to its end, one more aliased call per round of
        next pages: (the first page's PR object, closing numbers, check contexts or None for no rollup, review threads,
        open PRs)."""
        first, closing, contexts, threads, opened = None, [], [], [], []
        cursors, want, rollup, seen = {}, set(CONNECTIONS), True, {key: set() for key in CONNECTIONS}
        while True:
            data = self.graphql(READ, **cursors)
            try:
                pull, listed = data["pr"]["pullRequest"], data["open"]["pullRequests"]
                if pull is None:
                    raise Stop(3, "trunk-check: PR #%d has no pull request in gh's answer" % self.pr)
                first = pull if first is None else first
                commits = pull["commits"]["nodes"]
                found = commits[0]["commit"]["statusCheckRollup"] if commits else None
                rollup = rollup and found is not None
                pages = {"closing": pull["closingIssuesReferences"], "threads": pull["reviewThreads"], "prs": listed,
                         "contexts": found["contexts"] if found is not None else {"nodes": [], "pageInfo": {
                             "hasNextPage": False}}}
                if not all(isinstance(pages[key]["nodes"], list) for key in want):
                    raise Stop(3, "trunk-check: gh returned nodes that aren't a list for PR #%d" % self.pr)
                closing += [issue["number"] for issue in pages["closing"]["nodes"]] if "closing" in want else []
                contexts += pages["contexts"]["nodes"] if "contexts" in want else []
                threads += pages["threads"]["nodes"] if "threads" in want else []
                opened += pages["prs"]["nodes"] if "prs" in want else []
                if not all(isinstance(pages[key]["pageInfo"]["hasNextPage"], bool) for key in want):
                    raise Stop(3, "trunk-check: gh returned a hasNextPage that isn't a boolean for PR #%d" % self.pr)
                want = {key for key in want if pages[key]["pageInfo"]["hasNextPage"]}
                cursors = {key: pages[key]["pageInfo"]["endCursor"] for key in want}
            except (KeyError, TypeError, IndexError):
                raise Stop(3, "trunk-check: gh returned an unexpected shape for PR #%d" % self.pr)
            if not cursors:
                return first, closing, contexts if rollup else None, threads, opened
            if not all(isinstance(cursor, str) for cursor in cursors.values()):
                raise Stop(3, "trunk-check: gh returned a next page with no cursor")
            # Every cursor of each connection is kept, so A → A and A → B → A both stop before A is requested again.
            for key, cursor in sorted(cursors.items()):
                if cursor in seen[key]:
                    raise Stop(3, "trunk-check: gh returned the %s cursor %s twice for PR #%d" % (key, cursor, self.pr))
                seen[key].add(cursor)

    def head_now(self):
        """The PR's head SHA by the one-field read."""
        try:
            head = self.graphql(HEAD)["pr"]["pullRequest"]["headRefOid"]
        except (KeyError, TypeError):
            raise Stop(3, "trunk-check: gh returned an unexpected shape for PR #%d" % self.pr)
        if not isinstance(head, str) or not FULL_SHA.fullmatch(head):
            raise Stop(3, "trunk-check: PR #%d has no head commit SHA in gh's answer" % self.pr)
        return head

    def git(self, folder, *args, codes=(0,)):
        """The CompletedProcess of git run in `folder`, bytes; an exit outside `codes` or a git that can't run is Stop(3).
        Git in the scratch repository runs without git's local variables (GIT_DIR and the like), so it stays there."""
        try:
            done = subprocess.run(["git", *args], cwd=folder, capture_output=True,
                                  env=self.clean_env if folder == self.scratch else None)
        except OSError as error:
            raise Stop(3, "trunk-check: can't run git: %s" % error)
        if done.returncode not in codes:
            raise Stop(3, "trunk-check: git %s failed (exit %d): %s" % (
                args[0], done.returncode, short(done.stderr.decode("utf-8", "replace"))))
        return done

    def lines_of(self, folder, *args, codes=(0,)):
        """The non-empty lines of git's stdout."""
        return [line for line in self.git(folder, *args, codes=codes).stdout.decode("utf-8", "replace").splitlines()
                if line]

    def set_line(self, name, status, evidence, brief=None):
        """Record a line: the whole evidence (--json and trunk.json keep it) and, when the evidence lists more than
        LISTED things, the shorter text that stdout prints."""
        whole = " ".join(evidence.split())
        self.lines[name] = [status, whole, " ".join((whole if brief is None else brief).split())]

    # ---- the run folder, the state and the scratch repository

    def tmp_base(self):
        return os.path.join(os.environ.get("TMPDIR") or tempfile.gettempdir(), "process", "trunk-check")

    def open_folder(self):
        """Make this run's own folder <pr>-<head, 12>-<pid>, so concurrent runs never share one; an interrupt removes it."""
        self.folder = os.path.join(self.tmp_base(), "%d-%s-%d" % (self.pr, self.head[:SHORT], os.getpid()))
        os.makedirs(self.folder)
        CREATED.append(self.folder)

    def log(self, text):
        """One line in the run folder's run.log."""
        with open(os.path.join(self.folder, "run.log"), "a", encoding="utf-8") as f:
            f.write(text + "\n")

    def checkpoint_file(self):
        return os.path.join(self.tmp_base(), "checkpoint-%d.json" % self.pr)

    def identify(self):
        """The checkpoint's key: everything the git-derived lines depend on, none of which the head alone fixes."""
        with open(PROJECT_FILE, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        self.key = {"pr": self.pr, "head": self.head, "base": self.base, "project": digest, "task": self.task}

    def resume(self):
        """Take merge-main and generated-files from the checkpoint when every part of its key matches this run's; a
        checkpoint that doesn't match or doesn't parse is discarded. Everything else is read again."""
        path = self.checkpoint_file()
        try:
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            if saved["key"] == self.key and all(saved["results"][name]["line"][0] in ("PASS", "FAIL")
                                                for name in CHECKPOINTED):
                for name in CHECKPOINTED:
                    self.lines[name] = list(saved["results"][name]["line"])
                self.conflicts = saved["results"]["merge-main"]["paths"]
                self.log("resumed merge-main, generated-files from %s" % path)
                return
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            pass  # no checkpoint, or one this version can't trust
        try:
            os.remove(path)
        except OSError:
            pass  # safe to ignore: the checkpoint is already gone or was never written

    def limited(self):
        """The rate-limited end: write the checkpoint (atomically) with the finished git-derived lines, print its path,
        exit 75."""
        path = self.checkpoint_file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        done = all(name in self.lines for name in CHECKPOINTED) and self.key is not None
        saved = {"key": self.key or {"pr": self.pr, "head": self.head},
                 "results": {name: {"line": self.lines[name], "paths": self.conflicts if name == "merge-main" else []}
                             for name in CHECKPOINTED} if done else {}}
        handle, temporary = tempfile.mkstemp(prefix="checkpoint-", dir=os.path.dirname(path))
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            json.dump(saved, f)
        os.replace(temporary, path)
        print("trunk-check: rate limited; checkpoint in %s" % path)
        return 75

    def make_scratch(self):
        """The scratch repository: bare, borrowing the clone's objects, holding the default branch, this PR's head and
        every other open PR's head in refs of its own."""
        self.root = self.lines_of(os.getcwd(), "rev-parse", "--show-toplevel")[0]
        self.url = self.lines_of(self.root, "remote", "get-url", "origin")[0]
        if "://" not in self.url and ":" not in self.url.split("/", 1)[0] and not os.path.isabs(self.url):
            self.url = os.path.join(self.root, self.url)  # a relative local path names a folder next to the clone
        objects = self.lines_of(self.root, "rev-parse", "--path-format=absolute", "--git-path", "objects")[0]
        names = set(self.lines_of(self.root, "rev-parse", "--local-env-vars"))  # the caller's, kept for finding the clone
        self.clean_env = {name: value for name, value in os.environ.items() if name not in names}
        held = signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM, signal.SIGHUP))
        try:
            parent = os.environ.get("TMPDIR") or tempfile.gettempdir()
            self.scratch = tempfile.mkdtemp(prefix="trunk-check-", dir=parent)
            CREATED.append(self.scratch)
        except OSError as error:
            raise Stop(3, "trunk-check: can't make a scratch repository in TMPDIR: %s" % error)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, held)
        self.git(self.scratch, "init", "-q", "--bare")
        with open(os.path.join(self.scratch, "objects", "info", "alternates"), "w", encoding="utf-8") as f:
            f.write(objects + "\n")
        self.git(self.scratch, "remote", "add", "origin", self.url)
        default = self.project["default"]
        refspecs = ["+refs/heads/%s:refs/remotes/origin/%s" % (default, default),
                    "+refs/pull/%d/head:refs/trunk/pr/%d" % (self.pr, self.pr)]
        self.git(self.scratch, "fetch", "--quiet", "--no-tags", "origin", *refspecs)
        self.base = self.lines_of(self.scratch, "rev-parse", "origin/" + default)[0]  # the one base of every line
        self.fetched = self.lines_of(self.scratch, "rev-parse", "refs/trunk/pr/%d" % self.pr)[0]

    def fetch_others(self):
        """Fetch the other open PRs' heads, one fetch, or one each when a ref is gone; the numbers whose recorded head
        isn't in the scratch repository afterwards (force-pushed or closed since the API read) are self.missing."""
        specs = ["+refs/pull/%d/head:refs/trunk/pr/%d" % (number, number) for number in self.others]
        every = tuple(range(256))
        if specs and self.git(self.scratch, "fetch", "--quiet", "--no-tags", "origin", *specs, codes=every).returncode:
            for spec in specs:
                self.git(self.scratch, "fetch", "--quiet", "--no-tags", "origin", spec, codes=every)
        self.missing = [number for number, head in self.others.items()
                        if self.git(self.scratch, "cat-file", "-e", head + "^{commit}", codes=every).returncode]

    def remove_scratch(self):
        if self.scratch is not None:
            shutil.rmtree(self.scratch, ignore_errors=True)

    # ---- the lines

    def facts_lines(self, pull, listed, contexts, threads):
        """base, closing, checks, code-scanning and threads, from the aliased reads."""
        default = self.project["default"]
        base = pull["baseRefName"]
        self.set_line("base", "PASS" if base == default else "FAIL",
                      "base is %s" % base if base == default else "base is %s, not %s" % (base, default))
        names = ", ".join("#%d" % n for n in listed) or "nothing"
        if self.task is None:
            self.set_line("closing", "UNSETTLED", self.note or "no task: pass --task <n> or --queue <review-queue's "
                          "queue.json> (the PR closes %s)" % names)
        elif self.task in listed:
            self.set_line("closing", "PASS", "closes #%d (%s)" % (self.task, self.source))
        else:
            self.set_line("closing", "FAIL", "closes %s, not #%d (%s)" % (names, self.task, self.source))
        self.check_lines(contexts)
        try:
            problems = self.qa.thread_problems(threads)
        except self.qa.BadInput as error:
            raise Stop(3, "trunk-check: %s" % error)
        self.set_line("threads", "FAIL" if problems else "PASS",
                      "; ".join(text[5:] for text in problems) if problems else "no unresolved review threads (%d read)"
                      % len(threads))

    def buckets(self, contexts):
        """The rollup's contexts (None: no rollup) as {name, bucket}, qa-gate-check's buckets, as `gh pr checks` maps them."""
        found = []
        for node in contexts or []:
            if node.get("__typename") == "StatusContext":
                name, bucket = node.get("context"), {"SUCCESS": "pass", "PENDING": "pending", "EXPECTED": "pending"}.get(
                    node.get("state"), "fail")
            elif node.get("status") != "COMPLETED":
                name, bucket = node.get("name"), "pending"
            else:
                name, bucket = node.get("name"), {"SUCCESS": "pass", "NEUTRAL": "skipping", "SKIPPED": "skipping",
                                                  "CANCELLED": "cancel"}.get(node.get("conclusion"), "fail")
            found.append({"name": name, "bucket": bucket})
        return found

    def check_lines(self, contexts):
        """checks and code-scanning, by qa-gate-check's classify_checks."""
        checks = self.buckets(contexts)
        try:
            found = self.qa.classify_checks(checks)
        except self.qa.BadInput as error:
            raise Stop(3, "trunk-check: %s" % error)
        whole = lambda entries, prefix="": prefix + "; ".join(entry[2][5:] for entry in entries)
        brief = lambda entries, prefix="": prefix + "; ".join(entry[2][5:] for entry in entries[:LISTED]) + (
            "; +%d more" % (len(entries) - LISTED) if len(entries) > LISTED else "")
        plain = [entry for entry in found if entry[0] in ("none", "check")]
        if any(entry[1] != "pending" for entry in plain):
            failed = [e for e in plain if e[1] != "pending"]
            self.set_line("checks", "FAIL", whole(failed), brief(failed))
        elif plain:
            self.set_line("checks", "UNSETTLED", whole(plain, "pending: "), brief(plain, "pending: "))
        else:
            self.set_line("checks", "PASS", "%d checks pass or are skipped" % len(checks))
        scanning = [entry for entry in found if entry[0] == "scanning"]
        if not any(self.qa.SCANNING.fullmatch(str(check["name"])) for check in checks):
            self.set_line("code-scanning", "UNSETTLED",
                          "no code-scanning check; the project's documented exception may apply")
        elif any(entry[1] != "pending" for entry in scanning):
            failed = [e for e in scanning if e[1] != "pending"]
            self.set_line("code-scanning", "FAIL", whole(failed), brief(failed))
        elif scanning:
            self.set_line("code-scanning", "UNSETTLED", whole(scanning, "pending: "), brief(scanning, "pending: "))
        else:
            self.set_line("code-scanning", "PASS", "the code-scanning check passes")

    def git_lines(self, pull, created):
        """merge-main, no-stack and generated-files from the scratch repository; delivery from the clone."""
        self.make_scratch()
        if self.fetched != self.head:  # the PR's head moved since the API read: finish() settles every line
            self.moved_head = self.fetched
            return
        self.fetch_others()
        self.identify()
        self.resume()
        self.merge_line()
        self.generated_line()
        self.stack_line(created)
        if self.base_moved:  # one base for every line: lines computed on two bases are not settled
            for name in ("merge-main", "no-stack", "generated-files"):
                self.set_line(name, "UNSETTLED", "default branch moved during the check")
        self.delivery_line()

    def merge_line(self):
        default = self.project["default"]
        if "merge-main" in self.lines:
            self.write_conflicts()
            return
        done = self.git(self.scratch, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z",
                        self.base, self.head, codes=(0, 1))
        if done.returncode == 0:
            self.set_line("merge-main", "PASS", "clean onto origin/%s" % default)
            return
        paths = [name for name in done.stdout.decode("utf-8", "surrogateescape").split("\0")[1:] if name]
        self.conflicts = paths
        self.write_conflicts()
        more = "; +%d more of %d in conflicts.txt" % (len(paths) - LISTED, len(paths)) if len(paths) > LISTED else ""
        self.set_line("merge-main", "FAIL", "conflicts with origin/%s in %s%s" % (  # every path is in conflicts.txt
            default, ", ".join(paths[:LISTED]), more))

    def write_conflicts(self):
        """conflicts.txt in the run folder: every conflicting path, when there are any."""
        if self.conflicts:
            with open(os.path.join(self.folder, "conflicts.txt"), "w", encoding="utf-8", errors="surrogateescape") as f:
                f.write("\n".join(self.conflicts) + "\n")

    def stack_line(self, created):
        if "no-stack" in self.lines:
            return
        since = self.project["since"]
        if moment(created, "createdAt") <= since:
            self.set_line("no-stack", "PASS", "created %s, before review.noStackSince" % created)
            return
        mine = self.lines_of(self.scratch, "rev-list", self.head, "--not", self.base)
        reports, brief = [], []
        for number, head in self.others.items():
            if number in self.missing:
                continue
            theirs = set(self.lines_of(self.scratch, "rev-list", head, "--not", self.base))
            shared = [sha[:SHORT] for sha in mine if sha in theirs]
            if shared:
                more = " +%d more" % (len(shared) - LISTED) if len(shared) > LISTED else ""
                reports.append("#%d shares %s" % (number, ", ".join(shared)))
                brief.append("#%d shares %s%s" % (number, ", ".join(shared[:LISTED]), more))
        if reports:
            self.set_line("no-stack", "FAIL", "; ".join(reports), "; ".join(brief))
        elif self.missing:
            self.set_line("no-stack", "UNSETTLED", "the head of %s is no longer in the scratch repository (force-pushed "
                          "or closed since the read)" % ", ".join("#%d" % number for number in self.missing))
        else:
            self.set_line("no-stack", "PASS", "no commit is shared with the %d other open PRs" % len(self.others))

    def generated_line(self):
        if "generated-files" in self.lines:
            return
        before, kept = os.getcwd(), dict(os.environ)
        os.chdir(self.scratch)  # review-scope's own_paths works in the current folder, with the scratch environment
        for name in kept:
            if name not in self.clean_env:
                del os.environ[name]
        try:
            _, paths = self.review_scope.own_paths(self.project["default"], self.head, None)
        except self.review_scope.Stop as error:
            raise Stop(3, "trunk-check: %s" % short(error.message))
        finally:
            os.environ.update(kept)
            os.chdir(before)
        if self.lines_of(self.scratch, "rev-parse", "origin/" + self.project["default"])[0] != self.base:
            self.base_moved = True  # the helper's own fetch moved the default branch past the base fixed at the start
        hit = [path for path in paths if any(path == entry if isinstance(entry, str)
                                            else fnmatch.fnmatchcase(path, entry["path"])
                                            for entry in self.project["generated"])]
        if hit:
            self.set_line("generated-files", "FAIL", "the PR itself changes " + ", ".join(hit))
        else:
            self.set_line("generated-files", "PASS", "none of %d train-generated files is among the PR's %d own paths"
                          % (len(self.project["generated"]), len(paths)))

    def delivery_line(self):
        """The project's delivery check, run from the clone's root; its output goes to delivery.log."""
        command = [word.replace("<pr>", str(self.pr)) for word in self.project["delivery"]]
        if any(word.startswith("@process/") for word in command):
            import runpy
            resolve = runpy.run_path(os.path.join(HERE, "train_project.py"))["shared_argument"]
            try:
                command = [resolve(word) for word in command]
            except ValueError as error:
                raise Stop(1, "trunk-check: " + str(error)) from error
        command = [os.path.join(self.root, word) if not os.path.isabs(word) and os.path.isfile(
            os.path.join(self.root, word)) else word for word in command]  # a script path is relative to the clone
        log = os.path.join(self.folder, "delivery.log")
        process = None
        try:  # in the scratch repository: the head and the default branch it looks up are fetched there
            process = subprocess.Popen(command, cwd=self.scratch, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       env=self.clean_env, start_new_session=True)  # a group of its own, ended whole on any exit
            GROUPS.append(process)
            out, err = process.communicate(timeout=DELIVERY_TIMEOUT)
            done = subprocess.CompletedProcess(command, process.returncode, out, err)
        except (OSError, subprocess.TimeoutExpired) as error:
            self.delivery_failed = True
            self.set_line("delivery", "UNSETTLED", "delivery check can't run: %s" % short(str(error)))
            return
        finally:
            if process is not None:
                end_group(process)  # before the scratch repository is removed
                GROUPS.remove(process)
        with open(log, "wb") as f:
            f.write(done.stdout + b"\n--- stderr ---\n" + done.stderr)
        printed = [line for line in done.stdout.decode("utf-8", "replace").splitlines() if line.strip()]
        exempt = [line for line in printed if line.startswith("exempt (approved ")]
        if done.returncode == 0:
            self.set_line("delivery", "PASS", "exit 0; %d exempt (approved ...) lines; log %s" % (len(exempt), log))
        elif done.returncode == self.set_status.GATE_REFUSED or (done.returncode == 3 and (
                self.set_status.RATE_LIMIT_TEXT.search(done.stderr) or
                b"failed (exit %d)" % self.set_status.GATE_REFUSED in done.stderr)):
            raise RateLimited()  # its own rate limit, which set_status.reported turns into exit 3 and a stderr line
        elif done.returncode == 2:
            problems = [line[:120] for line in printed if line not in exempt]  # the whole log stays in delivery.log
            more = " | +%d more" % (len(problems) - LISTED) if len(problems) > LISTED else ""
            self.set_line("delivery", "FAIL", "exit 2 (log %s): %s%s" % (log, " | ".join(problems[:LISTED]), more))
        else:
            self.delivery_failed = True
            self.set_line("delivery", "UNSETTLED", "delivery check failed (exit %d); log %s" % (done.returncode, log))

    def alerts_line(self):
        """alerts: the open code-scanning alerts of refs/pull/<pr>/head, the one REST read: `gh api --paginate --slurp`
        with per_page=100, one request per 100 alerts."""
        pages = self.gh("api", "--paginate", "--slurp", "repos/%s/%s/code-scanning/alerts?ref=refs/pull/%d/head"
                        "&state=open&per_page=%d" % (self.project["owner"], self.project["name"], self.pr, PAGE))
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            raise Stop(3, "trunk-check: gh returned an unexpected shape for the code-scanning alerts")
        alerts = [alert for page in pages for alert in page]
        try:
            problems = self.qa.alert_problems(alerts)
        except self.qa.BadInput as error:
            raise Stop(3, "trunk-check: %s" % error)
        numbers = [str(alert.get("number")) for alert in alerts if isinstance(alert, dict)]
        if len(numbers) > LISTED:
            with open(os.path.join(self.folder, "alerts.txt"), "w", encoding="utf-8") as f:
                f.write("\n".join(numbers) + "\n")
        shown = "; numbers %s%s" % (", ".join(numbers[:LISTED]), ", +%d more in alerts.txt" % (len(numbers) - LISTED)
                                    if len(numbers) > LISTED else "")
        self.set_line("alerts", "FAIL" if problems else "PASS",
                      "; ".join(text[5:] for text in problems) + shown if problems else "no open code-scanning alerts")

    # ---- the run

    def execute(self, as_json):
        """The run: its exit code."""
        pull, closing, contexts, threads, opened = self.read()
        try:
            self.head, created = pull["headRefOid"], pull["createdAt"]
            if not isinstance(self.head, str) or not FULL_SHA.fullmatch(self.head):
                raise Stop(3, "trunk-check: PR #%d has no head commit SHA in gh's answer" % self.pr)
            self.open_folder()
            self.facts_lines(pull, closing, contexts, threads)
            self.others = {entry["number"]: entry["headRefOid"] for entry in opened if entry["number"] != self.pr}
        except (KeyError, TypeError, IndexError):
            raise Stop(3, "trunk-check: gh returned an unexpected shape for PR #%d" % self.pr)
        self.git_lines(pull, created)
        if self.moved_head is None:
            self.alerts_line()
        return self.finish(as_json)

    def finish(self, as_json):
        """Read the head again, settle the last line, print and write the result."""
        last = self.moved_head or self.head_now()  # a head the fetch found moved needs no second read
        if last == self.head:
            self.set_line("head-unchanged", "PASS", "head %s at start and end" % self.head[:SHORT])
        else:
            for name in NAMES:
                self.set_line(name, "UNSETTLED", "head moved during the check")
            self.set_line("head-unchanged", "UNSETTLED", "head moved: %s -> %s" % (self.head[:SHORT], last[:SHORT]))
        rows = [{"name": name, "status": self.lines[name][0], "evidence": self.lines[name][1]} for name in NAMES]
        counts = {status: sum(1 for row in rows if row["status"] == status) for status in ("PASS", "FAIL", "UNSETTLED")}
        detail = os.path.join(self.folder, "trunk.json")
        document = {"pr": self.pr, "head": self.head, "task": self.task, "lines": rows, "counts": counts,
                    "details": detail}
        with open(detail, "w", encoding="utf-8") as f:
            json.dump(document, f, indent=1)
        if as_json:
            print(json.dumps(document, separators=(",", ":")))
        else:
            summary = "trunk-check #%d %s: %d PASS, %d FAIL, %d UNSETTLED; details %s" % (
                self.pr, self.head[:SHORT], counts["PASS"], counts["FAIL"], counts["UNSETTLED"], detail)
            shown = [(name, self.lines[name][0], self.lines[name][-1]) for name in NAMES]  # the short text, cut at the limit
            print("\n".join(["%s %s: %s" % (name, status, text if len(text) <= EVIDENCE_LIMIT else text[:EVIDENCE_LIMIT - 3]
                                            + "...") for name, status, text in shown][:LINE_LIMIT - 1] + [summary]))
        try:
            os.remove(self.checkpoint_file())
        except OSError:
            pass  # removed only if present; a run that wrote no checkpoint has nothing to remove
        if self.delivery_failed and last == self.head:  # a moved head leaves every line UNSETTLED: exit 4, not 3
            return 3
        return 2 if counts["FAIL"] else 4 if counts["UNSETTLED"] else 0


def main(argv):
    """The exit code of one run."""
    try:
        pr, task, queue, as_json = parse_args(argv)
        project = read_project()
        if isinstance(project, str):
            print(project)
            return 0
        source, note = "--task", None
        if queue is not None:
            task, note = queue_task(queue, pr)
            source = "queue"
        run = Run(project, pr, task, source, note)
        try:
            return run.execute(as_json)
        except RateLimited:
            return run.limited()
        except Exception:  # a Stop or a bug; an interrupt is the handler's, which removes what this run made itself
            if run.folder in CREATED:
                shutil.rmtree(run.folder, ignore_errors=True)
            raise
        finally:
            run.remove_scratch()
    except Stop as stop:
        print(stop.message, file=sys.stderr)
        return stop.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
