"""Map the paths a pull request itself changed to the focused checks project.json lists for them. Run through
review-scope. This docstring is the script's only definition.

Usage: review-scope <pr> [--since <sha>] [--json]

<pr> is a positive integer. --since is the last reviewed head, 7 to 40 hexadecimal digits; each option is given at
most once. Anything else prints the usage line and exits 1. Run it in a clone of the repository; it changes nothing
there but the remote-tracking ref of the default branch and the objects a fetch brings.

Inputs. ../project.json, beside this file's real path, is the only source of project values: repository.slug,
repository.defaultBranch and review.scopes. No tracker, status, field, option or pool value is read, and no field or
option ID is looked up. review.scopes is an ordered list of scopes, each {id, paths, docsOnly, checks}:
`paths` is a list of globs; `docsOnly`
(optional) true or false; `checks` a list of {id, command, note}, `command` an argument list that may hold <...>
placeholders for the reviewer to fill. A glob is matched against the whole repository-relative path: `**` stands for
any number of whole folders, `*` and `?` stay inside one folder or file name. A path is matched against every scope,
so it can fall under several. A project.json without review.scopes is not an error (below).

The PR's own paths. The head comes from one gh read. git then fetches the default branch and that head from `origin`
and takes `git diff --name-only <merge-base of origin/<defaultBranch> and the head> <head>`, so paths that only arrived
by merging the default branch into the PR are never counted. With --since, only those paths that are also in
`git diff --name-only <since> <head>` stay. A --since that is not a commit after the fetch is exit 1.

Output, on stdout, at most 40 lines, never a path, a diff or a command's output. In order:
  docs-only: review the text; run only these checks     (only when every path matches only docsOnly scopes)
  review-scope #<pr> <head, 12 characters>: candidates; the reviewer decides what to run
  rule: merge-base <merge base, 12>..<head, 12>          or, with --since,
  rule: since <since, 12>..<head, 12> within merge-base <merge base, 12>..<head, 12>
  <scope id> <n> paths -> <check id>,<check id>          one per scope that a path matched, in project.json order
  unmapped: <n>                                         the paths no scope matched, never dropped silently
  <n> paths, <n> scopes hit, <n> unmapped; details <file>
When the scope lines would pass the 40-line limit, the last one that fits is `... <k> more scopes in <file>`.
The script never runs a check and never says one is unnecessary: every check is a candidate, and the reviewer decides.
A broad suite appears only when a scope lists it. With --json, stdout is instead the one-line detail document: the PR,
head, merge base, since, rule, every path under each scope and under `unmapped`, each scope's checks with their
command and note, and the counts. Both forms write that document to <file>, $TMPDIR/process/review-scope/<pr>-<since,
or base>/scope.json, overwritten by each run; a run that stops before it has the paths leaves no scope.json. stderr
has the error line of exit 1 and 3.

A project.json without review.scopes (no `review` key, or no `scopes` in it) prints one line on stdout and exits 0
before any gh or git call: `review-scope: project.json has no review.scopes; the capability is off.`

This project's checks, by scope (the commands are in project.json; the PR that added them lists each):
  web: web-tests-affected, web-typecheck, web-lint
  csharp: dotnet-build-affected, dotnet-tests-affected, sql-integration-affected
  ddl: ddl-schema, ddl-parse, ddl-integration
  tooling: tooling-runners-affected, tooling-runners-second-python
  docs (docsOnly): check-mirrors, check-instructions, decisions-index

gh. One call per run, through set_status.gh: `gh api graphql` with an aliased query that reads the PR's head commit.
A run makes at most 1 gh call; no `gh project` command is ever called, and the fixture test counts the calls. A rate-limit
signal from gh (its primary or secondary limit text, or the gh gate's exit 75) writes state.json (the step that
stopped, the gh read) in the run folder, prints its path and exits 75. A rerun with the same arguments uses the same
run folder and redoes that step, which is that one read.

Exit codes: 0 done, and nothing unmapped (a docs-only PR, a PR with no paths and the opt-out above included); 1 bad
arguments, an unreadable project.json or a wrong or missing review.scopes, repository.slug or repository.defaultBranch
entry (named), or a --since that is not a commit; 2 done, and at least one path is unmapped (the `unmapped:` line says
how many); 3 a gh or git call failed, or gh returned the wrong shape (no such PR, a head that is not a SHA, output
that is not JSON); 75 rate limited, state written; 130 interrupted by SIGINT, SIGTERM or SIGHUP, on one line with no
traceback, the run folder this run made removed.
"""
import shutil
import signal
import sys

CREATED = []  # the run folder this run made; an interrupt removes it


def interrupt(number, frame):
    """The handler of SIGINT, SIGTERM and SIGHUP: remove what this run made, one line, exit 130 (a SystemExit, so a gh
    that subprocess.run waits for is killed first)."""
    for path in CREATED:
        shutil.rmtree(path, ignore_errors=True)
    print("review-scope: interrupted by %s" % signal.Signals(number).name, file=sys.stderr)
    raise SystemExit(130)


def install_interrupt():
    """Install interrupt first, before the imports below and set_status's, so a signal in their time ends cleanly,
    even a SIGINT that started ignored (a background job of a non-interactive shell)."""
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupt)


install_interrupt()

import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0,HERE)
from train_project import effective_project, project_file, shared_argument
PROJECT_FILE = project_file(HERE)
USAGE = "usage: review-scope <pr> [--since <sha>] [--json]"
OFF = "review-scope: project.json has no review.scopes; the capability is off."
DOCS_ONLY = "docs-only: review the text; run only these checks"
HEADER = "candidates; the reviewer decides what to run"
LINE_LIMIT = 40
PR_NUMBER = re.compile(r"[1-9][0-9]{0,8}")
SINCE = re.compile(r"[0-9a-fA-F]{7,40}")
FULL_SHA = re.compile(r"[0-9a-f]{40}")
# The gh gate's rate-limit texts (gh_gate.py PRIMARY and SECONDARY) and its refusal, exit 75.
RATE_LIMIT = re.compile(r"API rate limit (already )?exceeded|secondary rate limit|submitted too quickly|\(exit 75\)")
QUERY = ("query($owner: String!, $name: String!, $number: Int!) { "
         "pr: repository(owner: $owner, name: $name) { pullRequest(number: $number) { headRefOid } } }")
SHORT = 12
MESSAGE_LIMIT = 300


class Stop(Exception):
    """The run ends with `code` and one line `message` on stderr."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def parse_args(argv):
    """(pr, since, as_json) from the arguments; anything that doesn't fit USAGE is Stop(1)."""
    pr, since, as_json, rest = None, None, False, list(argv)
    while rest:
        word = rest.pop(0)
        if word == "--json" and not as_json:
            as_json = True
        elif word == "--since" and since is None and rest and SINCE.fullmatch(rest[0]):
            since = rest.pop(0)
        elif pr is None and PR_NUMBER.fullmatch(word):
            pr = int(word)
        else:
            raise Stop(1, USAGE)
    if pr is None:
        raise Stop(1, USAGE)
    return pr, since, as_json


def named(value, kind, key, what):
    """`value` when it is a `kind` (a non-empty string stays non-empty); else Stop(1) naming `key`."""
    if not isinstance(value, kind) or (kind is str and not value) or (kind is list and not value):
        raise Stop(1, "review-scope: %s must be %s" % (key, what))
    return value


def strings(value, key):
    """The non-empty list of non-empty strings at `key`."""
    return [named(entry, str, "%s[%d]" % (key, n), "a non-empty string") for n, entry in
            enumerate(named(value, list, key, "a non-empty list of non-empty strings"))]


def read_check(entry, key):
    """One check as {id, command, note}."""
    named(entry, dict, key, "an object")
    try:
        command = [shared_argument(word) for word in strings(entry.get("command"), key + ".command")]
    except ValueError as error:
        raise Stop(1, "review-scope: " + str(error)) from error
    return {"id": named(entry.get("id"), str, key + ".id", "a non-empty string"),
            "command": command,
            **({"note": named(entry["note"], str, key + ".note", "a string")} if "note" in entry else {})}


def read_scope(entry, key):
    """One scope as {id, paths, docsOnly, checks}."""
    named(entry, dict, key, "an object")
    docs_only = entry.get("docsOnly", False)
    if not isinstance(docs_only, bool):
        raise Stop(1, "review-scope: %s.docsOnly must be true or false" % key)
    return {"id": named(entry.get("id"), str, key + ".id", "a non-empty string"),
            "paths": strings(entry.get("paths"), key + ".paths"),
            "docsOnly": docs_only,
            "checks": [read_check(check, "%s.checks[%d]" % (key, n)) for n, check in
                       enumerate(named(entry.get("checks"), list, key + ".checks", "a non-empty list"))]}


def read_scopes(review):
    """The scopes of project.json's `review` object, each id used once."""
    scopes = [read_scope(entry, "review.scopes[%d]" % n) for n, entry in
              enumerate(named(review["scopes"], list, "review.scopes", "a non-empty list"))]
    for n, scope in enumerate(scopes):
        if scope["id"] in [other["id"] for other in scopes[:n]]:
            raise Stop(1, "review-scope: review.scopes[%d].id repeats %s" % (n, scope["id"]))
    return scopes


def read_project():
    """({"owner", "name", "default", "scopes"}) from project.json, or None when it has no review.scopes."""
    try:
        with open(PROJECT_FILE, encoding="utf-8") as f:
            project = json.load(f)
    except (OSError, ValueError) as error:
        raise Stop(1, "review-scope: %s can't be read as JSON: %s" % (PROJECT_FILE, error))
    named(project, dict, PROJECT_FILE, "a JSON object")
    project = effective_project(project)
    review = project.get("review")
    if review is None:
        return None
    named(review, dict, "review", "an object")
    if "scopes" not in review:
        return None
    scopes = read_scopes(review)
    repository = named(project.get("repository"), dict, "repository", "an object")
    slug = named(repository.get("slug"), str, "repository.slug", "a non-empty string")
    owner, _, name = slug.partition("/")
    if not owner or not name:
        raise Stop(1, "review-scope: repository.slug must be owner/name")
    default = named(repository.get("defaultBranch"), str, "repository.defaultBranch", "a non-empty string")
    return {"owner": owner, "name": name, "default": default, "scopes": scopes}


def segment_regex(segment):
    """The regular expression for one glob segment: `*` and `?` stay inside it."""
    return "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in segment)


def glob_regex(glob):
    """The compiled expression of a glob: a `**` segment is any number of whole folders (at the end, at least one name)."""
    parts, out = glob.split("/"), ""
    for n, part in enumerate(parts):
        last = n == len(parts) - 1
        if part == "**":
            out += ".+" if last else "(?:[^/]+/)*"
        else:
            out += segment_regex(part) + ("" if last else "/")
    return re.compile(out)


def matching(scope, path):
    """Whether `path` is in the scope: some `paths` glob matches it."""
    return any(glob_regex(g).fullmatch(path) for g in scope["paths"])


def run_folder(pr, since):
    """$TMPDIR/process/review-scope/<pr>-<since or base>, the folder of this run and of its resume."""
    base = os.environ.get("TMPDIR") or tempfile.gettempdir()
    return os.path.join(base, "process", "review-scope", "%d-%s" % (pr, since or "base"))


def open_folder(folder):
    """Make the run folder, and drop an earlier scope.json."""
    if not os.path.isdir(folder):
        os.makedirs(folder)
        CREATED.append(folder)
    detail = os.path.join(folder, "scope.json")
    if os.path.exists(detail):
        os.remove(detail)


def write_state(folder):
    """Record the step that stopped, so a rerun with the same arguments redoes it in this folder."""
    state = os.path.join(folder, "state.json")
    with open(state, "w", encoding="utf-8") as f:
        json.dump({"step": "head"}, f)
    return state


def short(text):
    """The first line of `text`, cut to MESSAGE_LIMIT characters."""
    return (text.strip().splitlines() or [""])[0][:MESSAGE_LIMIT]


def read_head(project, pr):
    """The PR's head SHA: the run's one gh call (set_status.gh); a rate limit is RateLimited, anything else Stop(3)."""
    sys.path.insert(0, HERE)  # python3 -I leaves this folder off sys.path
    try:
        import gh_process as set_status
    except Exception as error:  # the hook library or project.json it loads is missing or broken
        raise Stop(3, "review-scope: can't load set_status.py: %s" % short(str(error)))
    try:
        value = set_status.gh("api", "graphql", "-f", "query=" + QUERY, "-f", "owner=" + project["owner"],
                              "-f", "name=" + project["name"], "-F", "number=%d" % pr)
    except set_status.Failure as error:
        if RATE_LIMIT.search(str(error)):
            raise RateLimited()
        raise Stop(3, "review-scope: %s" % short(str(error)))
    try:
        pull = value["data"]["pr"]["pullRequest"]
        head = None if pull is None else pull["headRefOid"]
    except (KeyError, TypeError):
        raise Stop(3, "review-scope: gh returned an unexpected shape for PR #%d" % pr)
    if not isinstance(head, str) or not FULL_SHA.fullmatch(head):
        raise Stop(3, "review-scope: PR #%d has no head commit SHA in gh's answer" % pr)
    return head


class RateLimited(Exception):
    """gh said rate limited."""


def run_git(*args):
    """The CompletedProcess of git in the current folder, bytes; a git that can't run is Stop(3)."""
    try:
        return subprocess.run(["git", *args], capture_output=True)
    except OSError as error:
        raise Stop(3, "review-scope: can't run git: %s" % error)


def git(*args):
    """git's stdout bytes; a failure is Stop(3) with its first stderr line."""
    done = run_git(*args)
    if done.returncode != 0:
        raise Stop(3, "review-scope: git %s failed (exit %d): %s" % (
            args[0], done.returncode, short(done.stderr.decode("utf-8", "replace"))))
    return done.stdout


def changed(first, second):
    """The paths `git diff --name-only <first> <second>` lists, in its order."""
    names = git("diff", "--name-only", "-z", first, second).decode("utf-8", "surrogateescape").split("\0")
    return [name for name in names if name]


def own_paths(default, head, since):
    """(merge base, paths): the PR's own paths by the merge base, and with `since` only those also changed since it."""
    git("fetch", "--quiet", "origin", "+refs/heads/%s:refs/remotes/origin/%s" % (default, default), head)
    base = git("merge-base", "origin/" + default, head).decode("ascii", "replace").strip()
    if not FULL_SHA.fullmatch(base):
        raise Stop(3, "review-scope: git merge-base returned no commit SHA")
    paths = changed(base, head)
    if since is not None:
        if run_git("rev-parse", "--verify", "--quiet", since + "^{commit}").returncode != 0:
            raise Stop(1, "review-scope: --since %s is not a commit in this repository" % since)
        recent = set(changed(since, head))
        paths = [path for path in paths if path in recent]
    return base, paths


def rule_text(base, head, since):
    """The `rule:` line: which list of paths was used."""
    span = "%s..%s" % (base[:SHORT], head[:SHORT])
    return "rule: merge-base " + span if since is None else "rule: since %s..%s within merge-base %s" % (
        since[:SHORT], head[:SHORT], span)


def classify(scopes, paths):
    """(hits, unmapped, docs_only): each scope's matched paths in project.json order, the paths no scope matched,
    and whether there is at least one path and every one matches only docsOnly scopes."""
    hits = {scope["id"]: [] for scope in scopes}
    unmapped, only_docs = [], bool(paths)
    for path in paths:
        matched = [scope for scope in scopes if matching(scope, path)]
        for scope in matched:
            hits[scope["id"]].append(path)
        if not matched:
            unmapped.append(path)
        only_docs = only_docs and bool(matched) and all(scope["docsOnly"] for scope in matched)
    return hits, unmapped, only_docs


def build_document(pr, head, base, since, scopes, paths, detail):
    """The detail document: what --json prints and scope.json holds."""
    hits, unmapped, only_docs = classify(scopes, paths)
    hit_scopes = [{"id": scope["id"], "docsOnly": scope["docsOnly"], "paths": hits[scope["id"]],
                   "checks": scope["checks"]} for scope in scopes if hits[scope["id"]]]
    return {"pr": pr, "head": head, "mergeBase": base, "since": since, "rule": rule_text(base, head, since),
            "docsOnly": only_docs, "scopes": hit_scopes, "unmapped": unmapped,
            "counts": {"paths": len(paths), "scopesHit": len(hit_scopes), "unmapped": len(unmapped)},
            "details": detail}


def text_lines(document):
    """The default stdout, at most LINE_LIMIT lines."""
    counts = document["counts"]
    head = ([DOCS_ONLY] if document["docsOnly"] else []) + [
        "review-scope #%d %s: %s" % (document["pr"], document["head"][:SHORT], HEADER), document["rule"]]
    tail = ["unmapped: %d" % counts["unmapped"], "%d paths, %d scopes hit, %d unmapped; details %s" % (
        counts["paths"], counts["scopesHit"], counts["unmapped"], document["details"])]
    rows = ["%s %d paths -> %s" % (scope["id"], len(scope["paths"]), ",".join(c["id"] for c in scope["checks"]))
            for scope in document["scopes"]]
    room = LINE_LIMIT - len(head) - len(tail)
    if len(rows) > room:
        rows = rows[:room - 1] + ["... %d more scopes in %s" % (len(rows) - room + 1, document["details"])]
    return head + rows + tail


def write_detail(path, document):
    """scope.json: the whole document, every path included."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(document, f, indent=1)


def review(pr, since, as_json, project, folder):
    """The run after the folder is open; its exit code."""
    head = read_head(project, pr)
    base, paths = own_paths(project["default"], head, since)
    detail = os.path.join(folder, "scope.json")
    document = build_document(pr, head, base, since, project["scopes"], paths, detail)
    write_detail(detail, document)
    print(json.dumps(document, separators=(",", ":")) if as_json else "\n".join(text_lines(document)))
    return 2 if document["counts"]["unmapped"] else 0


def main(argv):
    """The exit code of one run."""
    try:
        pr, since, as_json = parse_args(argv)
        project = read_project()
        if project is None:
            print(OFF)
            return 0
        folder = run_folder(pr, since)
        open_folder(folder)
        try:
            return review(pr, since, as_json, project, folder)
        except RateLimited:
            print("review-scope: rate limited at the gh read; state in %s" % write_state(folder))
            return 75
        except Exception:  # a Stop or a bug; an interrupt is the handler's, which removes the folder itself
            if folder in CREATED:
                shutil.rmtree(folder, ignore_errors=True)
            raise
    except Stop as stop:
        print(stop.message, file=sys.stderr)
        return stop.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
