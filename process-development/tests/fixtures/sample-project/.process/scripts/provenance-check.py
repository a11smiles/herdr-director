"""Check each provenance claim of a pull request body against its source and mark it VERIFIED, FAILED or UNVERIFIABLE.
Run through provenance-check. This docstring is the only definition of every check, verdict, source and exit code.

Usage: provenance-check (--pr <n> | --claims <file>) [--json]

Input, exactly one per run:
  --pr <n>       runs `provenance-claims --pr <n>` (the provenance-claims.py beside this file, its output read from a
                 pipe) and checks its claims.
  --claims <file>  reads that JSON from a regular UTF-8 file.
Both inputs, neither, a repeated or unknown flag, a missing value and a file that is missing, unreadable, not a regular
file or not UTF-8 print the usage line on stderr and exit 1 with no gh call. The checks run in the current folder's git
repository, which must hold the claimed head: a `head` that is not a commit here is exit 3, "a stale clone; fetch it".
The repository is `repository.slug`, the default branch `repository.defaultBranch` and the label the baseline issue
carries is `bug`, which `labels.type` must hold, `labels.question` the Question label, all in ../project.json beside
this folder; a file that can't be read, or lacks one of them, is exit 1 with one line. `origin/<defaultBranch>` below
is that branch's remote-tracking ref; one that does not resolve is exit 3.
The claims JSON is refused with exit 1 (one line naming the reason) when it is not provenance-claims' format: not an
object with exactly the keys `pr` (an integer or null), `head` (a string or null), `body_sha256` (64 lowercase hex
digits) and `claims` (a list); a claim that is not an object holding `id`, `kind`, `text`, `sentence` and `role`
(strings, `role` a string or null), `start`, `end` and `line` (integers), `kind` one of sha, ref, url, quote, ruling;
the kind's own fields of the wrong type (`pr` an integer or null for a sha; `target` and `comment` an integer or null for
a url; `attributed` a string or null for a quote; `name` and `word` strings for a ruling), or a key outside the
kind's; a `role` that is not one of its kind's (head, base, included, main-baseline or other for a sha; included, closing,
baseline, exemption or other for a ref; null for the rest), or an included sha with no `pr`; an `id` used by two claims;
a negative `start`, or an `end` before its `start`; a ref whose `text` is not `#` and a number (ASCII digits, no leading
zero: `[1-9][0-9]*`); a sha whose `text` is not 7 to 40 lowercase hex digits (the SHA rule of commit-check.py, loaded as
provenance-claims loads it); a file nested so deeply that JSON can't be read from it; or, when the body is
available (the claims name a pull request), a `text` that is not the body's characters from `start` to `end`. It is
refused too when `body_sha256` is not the SHA-256 of the pull request's body read now (the body changed after listing).
A claims file with `pr` null was listed from a body file: no body is available, the body-sha256 and text checks are
skipped, and the head is the file's `head`.

Head. With `pr` set, the head is the pull request's `headRefOid` read now, and the file's `head`, when not null, is
only checked to be a commit here. With `pr` null the head is the file's `head`, which may be null. A check that needs a
head the run does not have is UNVERIFIABLE (reason "no head in the claims"); `sha/head` with `pr` null is UNVERIFIABLE
(reason "no PR in the claims").

Verdicts, one per claim. VERIFIED: the check below passed; the output names where: a commit, an issue or PR (`#<n>`),
a comment URL, or `<path>:<line>` at `origin/<defaultBranch>`. FAILED: a source the claim names exists and contradicts
it. UNVERIFIABLE: no source the script can read settles it, and the reason is stated. UNVERIFIABLE is never counted as
FAILED or as VERIFIED.

Checks, by kind and role.
  sha, every role. A SHA of fewer than 40 digits is first counted with `git rev-parse --disambiguate=<sha>`: more than
        one object is FAILED "ambiguous", none is FAILED "no such commit". Then `git cat-file -e <sha>^{commit}` must pass,
        else FAILED ("no such commit", or "not a commit" for a short SHA that names another kind of object only). One
        exception, role `other` only: a SHA that names a tree object, in a sentence that says "tree", is VERIFIED as
        that tree (and said to be the tree of the head when it is). Then:
    head           equals the pull request's `headRefOid`; a short SHA must be its prefix. Else FAILED, naming the head.
    base           is an ancestor of the head, and an ancestor of or equal to `origin/<defaultBranch>`. Each is its own
                   FAILED.
    included       equals (as head does) the current `headRefOid` of PR `#pr`, which must exist and be a PR: when its head
                   has moved, FAILED naming the current head; and is an ancestor of or equal to the head.
    main-baseline  is an ancestor of or equal to `origin/<defaultBranch>`.
    other          is an ancestor of the head, or a merge commit in `origin/<defaultBranch>`'s history: delivery_check's
                   is_ancestor and main_merge, loaded from .claude/scripts/delivery_check.py two folders above this
                   file, not copied. Neither is FAILED; with no head, a SHA that is not such a merge is UNVERIFIABLE.
        Ancestor means `git merge-base --is-ancestor`: exit 0 is yes, exit 1 is no, anything else is exit 3.
  ref, every role: issue or PR `#<n>` exists in the repository, else FAILED "doesn't exist". Then:
    included       is a PR.
    closing        is an issue.
    baseline       is an open issue that carries the `bug` label; else FAILED, naming its state and its labels.
  url. A comment link is read with `gh api repos/<slug>/issues/comments/<id>` (`pulls/comments/<id>` for
        `discussion_r`); it must exist and belong to the issue or PR number in the URL (a comment of another number is
        FAILED naming both). Any other link in the repository that names an issue or PR must resolve to one; a link that
        names none is UNVERIFIABLE.
  quote, with every found location listed.
    1. When the claim's sentence holds a comment link, else its paragraph (the text between blank lines; with no body,
       the sentence only), the quote must be in that comment's body: with several links it is checked in each, VERIFIED
       naming each comment that holds it. FAILED when every link resolves and none holds it. When none holds it and
       one does not resolve, UNVERIFIABLE "comment <url> doesn't resolve" (the url claim is FAILED); step 2 is not run.
       The links are chosen first (those of the sentence, else of the paragraph), then a comment URL written more than
       once among them counts once.
    2. Otherwise the sources are searched in this order, stopping at the first that has a match: (a) the PR's own body
       and comments; (b) the PR's closing issues (closingIssuesReferences and the `ref/closing` claims) and each one's
       parent chain up to the root, bodies and comments (a chain stops at an issue with no parent or one it already
       passed); (c) every issue or PR a `ref` claim names, bodies and comments, the PR itself excepted; (d) the text
       files under .process/, .claude/ and wiki/ at `origin/<defaultBranch>`: `git grep -F -l -I -z` names the files
       holding the longest run of letters and digits of the quote (every text file when the quote has none), and each is
       read with `git show` and searched, in path order, its match mapped to a 1-based line. A source that does not
       exist (a missing issue) is skipped. Found: VERIFIED with the first match's location and the number of other
       matches in the same source (`others`). Not found: UNVERIFIABLE "no GitHub or repository record".
       In (a), a match counts only when it overlaps no quote or ruling claim of the claims file (each is itself in the
       body), so a quote never verifies itself and two copies of one quote do not verify each other.
    3. Matching is exact after exactly these three normalizations of both sides, in this order: a curly double quote
       “” becomes ", a curly single quote ‘’ becomes '; a Markdown emphasis marker, a run of * or _ with a word character
       (letter, digit, _) on one side only, is removed (`**word**` loses both runs, `snake_case` keeps its `_`); each
       run of whitespace characters (those `str.isspace` is true of), line breaks included, becomes one space. Nothing
       else: no case folding, no fuzzy matching, no truncation. Matches are found without overlapping.
    4. Times are reported, not judged. When the matched comment has a `createdAt`, the output shows it beside the
       claim's `attributed`; the verdict never depends on either.
  ruling. `Q-<name>: <word>` is found by the search above (steps 2 and 3, and step 1 for a link in the sentence), but only
        where no letter, digit, `_` or hyphen directly precedes the `Q` and the word ends as provenance-claims' word
        ends (letters joined by single hyphens): no word character follows it, and no hyphen followed by an ASCII
        letter, so `Q-a: Yesterday` and `Q-a: Yes-no` do not verify `Q-a: Yes`, while `Q-a: Yes-`, `Q-a: Yes.` and
        `Q-a: Yes-1` do. Within the source where the search stops, a match in an issue or PR
        that carries `labels.question` is listed first.

Authorship. GitHub shows the product owner and the agents under the same login, so who wrote a text is not checked and
no verdict depends on a comment's author. The first output line says so.

Output. Text mode: the header `provenance-check: location only; authorship is not checked`, one line per claim in
claim order, `<id> <kind>[/<role>] VERIFIED|FAILED|UNVERIFIABLE <location or reason>` then, for a quote whose matched
comment has a `createdAt`, `(comment <createdAt>; attributed <attributed or none>)`, then the claim's text in quotes
(`json.dumps(..., ensure_ascii=False)` of its first 80 characters, 79 and `…` when longer), then the summary
`<v> verified, <f> failed, <u> unverifiable`. A location is followed by `(+<n> others)` when `others` is not 0. With
--json, stdout is one JSON object, `json.dumps(..., ensure_ascii=False, indent=1)` and a newline, with the claims
file's keys (`pr`, `head`, `body_sha256`, `claims`), each claim holding its own keys and `verdict`, `location` (or
null), `others`, `reason` (or null), `comment_created_at` (or null) and `attributed` (the quote's, else null); the
header goes to stderr.

gh. Every gh call is `set_status.gh`, loaded through delivery_check, so a rate-limit signal (the gate's exit 75, or
GitHub's rate-limit text) ends the run with exit 75, and a not-found answer (HTTP 404, or GraphQL's "Could not resolve
to an issue or pull request") is a missing source, never exit 3. An issue or PR is read with one
`gh api graphql --paginate --slurp` call that returns its kind, state, labels, body, head or parent or closing issues,
and every page of its comments; a comment link with one `gh api repos/<slug>/...comments/<id>` call. Each is fetched at
most once per run (an in-memory cache). A run makes at most C + I + L gh calls, where
C claims, plus I distinct issues and PRs, plus L distinct comment URLs. Under --pr, provenance-claims' one call is that run's first read of the PR: with no
claims it is the only call (1, within 0 + 1 + 0), and with claims the PR is read once more, which the claims term
covers. A fixture test counts the calls. provenance-claims' own gh call is not set_status.gh: it reports a rate limit
only as its exit status 75, which its message names, and that ends this run with exit 75 too.

Exit codes:
  0    no claim FAILED (UNVERIFIABLE allowed)
  1    bad arguments or claims input, or an unreadable ../project.json (one line on stderr)
  2    one or more claims FAILED
  3    a gh or git call failed, returned output of the wrong shape, or the head is not in this repository (stale clone)
  75   rate limited
  130  interrupted by SIGINT or SIGTERM, with no traceback and the running gh or git call killed. The first statements
       install the handlers, before every other import, as provenance-claims does.
"""
import _signal
from os import _exit

INTERRUPTED = 130
running = []


def interrupt(number, frame):
    try:
        for process in running:
            process.kill()
    finally:
        _exit(INTERRUPTED)


# First statements of the script, before any other import and before delivery_check loads, so a signal while the script
# loads exits 130 too. `_signal` is the builtin behind `signal`, which would load more first.
_signal.signal(_signal.SIGINT, interrupt)
_signal.signal(_signal.SIGTERM, interrupt)

import collections  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

HEADER = "provenance-check: location only; authorship is not checked"
USAGE = "usage: provenance-check (--pr <n> | --claims <file>) [--json]"
HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PROJECT = os.path.join(os.path.dirname(HERE), "project.json")
if os.path.isfile(os.path.join(HERE,"train_project.py")):
    sys.path.insert(0,HERE)
    from train_project import effective_project, project_file
    PROJECT = project_file(HERE)
    ROOT = os.path.dirname(os.path.dirname(PROJECT))
CLAIMS_SCRIPT = os.path.join(HERE, "provenance-claims.py")
DELIVERY_CHECK = os.path.join(ROOT, ".claude", "scripts", "delivery_check.py")
# One SHA rule for the kit, as provenance-claims takes it: loaded from commit-check.py (its main is guarded), not copied.
_spec = importlib.util.spec_from_file_location("provenance_commit_check", os.path.join(HERE, "commit-check.py"))
_commit_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_commit_check)
SHA = _commit_check.SHA
NUMBER = re.compile(r"[1-9][0-9]*")
REF_TEXT = re.compile("#" + NUMBER.pattern)
SLUG = re.compile(r"[^/\s]+/[^/\s]+")
HEX_SHA256 = re.compile(r"[0-9a-f]{64}")
BUG = "bug"
SEARCHED_FOLDERS = (".process", ".claude", "wiki")
BLANK_LINES = re.compile(r"\n[ \t\r]*\n(?:[ \t\r]*\n)*")
CURLY = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})
ALNUM_RUN = re.compile(r"[^\W_]+")
GATE_STATUS = re.compile(r"failed with exit status 75$")
NOT_FOUND = "doesn't exist"
NO_RECORD = "no GitHub or repository record"
NO_HEAD = "no head in the claims"
# One line: the log of a test's fake gh holds one line per call. Every page of the comments comes with the one query
# (`--paginate` follows $endCursor, and `--slurp` makes the pages one JSON array).
QUERY = ("query($owner: String!, $name: String!, $number: Int!, $endCursor: String) { repository(owner: $owner, "
         "name: $name) { issueOrPullRequest(number: $number) { __typename "
         "... on Issue { state body labels(first: 100) { nodes { name } } parent { number } "
         "comments(first: 100, after: $endCursor) { nodes { body createdAt url } pageInfo { hasNextPage endCursor } } } "
         "... on PullRequest { state body headRefOid labels(first: 100) { nodes { name } } "
         "closingIssuesReferences(first: 50) { nodes { number } } "
         "comments(first: 100, after: $endCursor) { nodes { body createdAt url } pageInfo { hasNextPage endCursor } } } "
         "} } }")
SHA_ROLES = ("head", "base", "included", "main-baseline", "other")
TREE_WORD = re.compile(r"\btrees?\b", re.IGNORECASE)
REF_ROLES = ("included", "closing", "baseline", "exemption", "other")
CLAIM_FIELDS = {"id": (str,), "kind": (str,), "text": (str,), "start": (int,), "end": (int,), "line": (int,),
                "sentence": (str,), "role": (str, type(None))}
OWN_FIELDS = {"sha": {"pr": (int, type(None))}, "ref": {}, "url": {"target": (int, type(None)),
                                                                      "comment": (int, type(None))},
              "quote": {"attributed": (str, type(None))}, "ruling": {"name": (str,), "word": (str,)}}

Item = collections.namedtuple("Item", "number kind state labels body comments head parent closing")
Comment = collections.namedtuple("Comment", "body created_at url number")
Verdict = collections.namedtuple("Verdict", "verdict location others reason created_at", defaults=(None, 0, None, None))
Hit = collections.namedtuple("Hit", "location created_at question")


class Refused(Exception):
    """Bad arguments or claims input, or an unreadable project.json: one line, exit 1."""


class Unreadable(Exception):
    """A gh or git call failed, or returned the wrong shape, or the head is not here: one line, exit 3."""


class RateLimited(Exception):
    """gh was refused by the gate or by GitHub's rate limit: one line, exit 75."""


class Tracked(subprocess.Popen):
    """A Popen that the signal handler can kill: set_status.gh and delivery_check.git run through subprocess.run."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        running.append(self)


subprocess.Popen = Tracked


def arguments(argv):
    """(pr number or None, claims file or None, whether --json), or Refused."""
    values, rest, as_json = {}, list(argv), False
    while rest:
        flag = rest.pop(0)
        if flag == "--json" and not as_json:
            as_json = True
        elif flag in ("--pr", "--claims") and flag not in values and rest:
            values[flag] = rest.pop(0)
        else:
            raise Refused(USAGE)
    pr, path = values.get("--pr"), values.get("--claims")
    if (pr is None) == (path is None) or (pr is not None and not NUMBER.fullmatch(pr)):
        raise Refused(USAGE)
    return (int(pr) if pr is not None else None), path, as_json


def project():
    """(slug, default branch, question label) of ../project.json, or Refused with one line naming the file."""
    try:
        with open(PROJECT, encoding="utf-8") as f:
            data = json.load(f)
        if os.path.isfile(os.path.join(HERE, "train_project.py")):
            data = effective_project(data)
        slug, branch = data["repository"]["slug"], data["repository"]["defaultBranch"]
        question, types = data["labels"]["question"], data["labels"]["type"]
        if not isinstance(slug, str) or not SLUG.fullmatch(slug) or not isinstance(branch, str) or not branch:
            raise ValueError("repository.slug must be <owner>/<name> and repository.defaultBranch a branch name")
        if not isinstance(question, str) or not isinstance(types, list) or BUG not in types:
            raise ValueError("labels.question must be a label and labels.type must hold %s" % BUG)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refused("provenance-check: can't read %s: %s" % (PROJECT, error))
    return slug, branch, question


def read_claims_file(path):
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            raise Refused(USAGE)
        with open(path, "rb") as f:
            return json.loads(f.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError):
        raise Refused(USAGE)
    except ValueError:
        raise Refused("provenance-check: the claims file is not JSON")
    except RecursionError:
        raise Refused("provenance-check: the claims file is nested too deeply to read")


def kind_of(value, types):
    return type(value) in types


def validate(document):
    """The claims document when it is provenance-claims' format, else Refused."""
    def refuse(reason):
        raise Refused("provenance-check: the claims are not provenance-claims' format: " + reason)

    if not isinstance(document, dict) or set(document) != {"pr", "head", "body_sha256", "claims"}:
        refuse("the keys must be pr, head, body_sha256 and claims")
    if not kind_of(document["pr"], (int, type(None))) or not kind_of(document["head"], (str, type(None))):
        refuse("pr must be an integer or null and head a string or null")
    if not isinstance(document["body_sha256"], str) or not HEX_SHA256.fullmatch(document["body_sha256"]):
        refuse("body_sha256 must be 64 lowercase hex digits")
    if not isinstance(document["claims"], list):
        refuse("claims must be a list")
    seen = set()
    for claim in document["claims"]:
        if not isinstance(claim, dict) or not isinstance(claim.get("kind"), str) or claim["kind"] not in OWN_FIELDS:
            refuse("a claim must be an object of kind sha, ref, url, quote or ruling")
        fields = {**CLAIM_FIELDS, **OWN_FIELDS[claim["kind"]]}
        if set(claim) != set(fields):
            refuse("claim %s must have exactly the keys %s" % (claim.get("id"), ", ".join(fields)))
        for key, types in fields.items():
            if not kind_of(claim[key], types):
                refuse("claim %s: %s has the wrong type" % (claim["id"], key))
        roles = {"sha": SHA_ROLES, "ref": REF_ROLES}.get(claim["kind"])
        if (claim["role"] not in roles) if roles else claim["role"] is not None:
            refuse("claim %s: role %s is not one of its kind's" % (claim["id"], claim["role"]))
        if claim["kind"] == "sha" and claim["role"] == "included" and claim["pr"] is None:
            refuse("claim %s: an included SHA must name its pr" % claim["id"])
        if claim["id"] in seen:
            refuse("claim %s: the id is used twice" % claim["id"])
        seen.add(claim["id"])
        if claim["start"] < 0 or claim["end"] < claim["start"]:
            refuse("claim %s: start must not be negative and end must not be before start" % claim["id"])
        if claim["kind"] == "ref" and not REF_TEXT.fullmatch(claim["text"]):
            refuse("claim %s: a ref's text must be # and a number" % claim["id"])
        if claim["kind"] == "sha" and not SHA.fullmatch(claim["text"]):
            refuse("claim %s: a sha's text must be 7 to 40 lowercase hex digits" % claim["id"])
    return document


def normalize(text):
    """(normalized text, [(start, end) of each normalized character in the original]): curly quotes become straight, a
    Markdown emphasis marker (a run of * or _ with a word character on one side only) is removed, and each whitespace run
    becomes one space, in this order and nothing else."""
    straight = text.translate(CURLY)
    kept, index, size = [], 0, len(straight)
    while index < size:
        if straight[index] in "*_":
            end = index
            while end < size and straight[end] in "*_":
                end += 1
            before = index > 0 and straight[index - 1].isalnum()
            after = end < size and straight[end].isalnum()
            if before == after:
                kept.extend((straight[i], i, i + 1) for i in range(index, end))
            index = end
        else:
            kept.append((straight[index], index, index + 1))
            index += 1
    characters, spans, index = [], [], 0
    while index < len(kept):
        end = index
        if kept[index][0].isspace():
            while end < len(kept) and kept[end][0].isspace():
                end += 1
            characters.append(" ")
            spans.append((kept[index][1], kept[end - 1][2]))
            index = end
        else:
            characters.append(kept[index][0])
            spans.append((kept[index][1], kept[index][2]))
            index += 1
    return "".join(characters), spans


class Matcher:
    """What a quote or ruling claim looks for: its matches in a text, as spans of the original text."""

    def __init__(self, claim):
        if claim["kind"] == "quote":
            self.needle, self.pattern, raw = normalize(claim["text"])[0], None, claim["text"]
        else:
            wanted = "Q-%s: %s" % (claim["name"], claim["word"])
            self.needle, raw = wanted, wanted
            self.pattern = re.compile(r"(?<![\w-])%s(?!\w|-[A-Za-z])" % re.escape(wanted))
        runs = ALNUM_RUN.findall(raw)
        self.token = max(runs, key=len) if runs else None

    def spans(self, text, excluded=()):
        """[(start, end)] of the matches in text, in the original text, none of them overlapping an excluded span."""
        normalized, spans = normalize(text)
        found, position = [], 0
        if self.pattern is None:
            while self.needle:
                index = normalized.find(self.needle, position)
                if index < 0:
                    break
                found.append((index, index + len(self.needle)))
                position = index + len(self.needle)
        else:
            found = [(m.start(), m.end()) for m in self.pattern.finditer(normalized)]
        original = [(spans[a][0], spans[b - 1][1]) for a, b in found]
        return [(a, b) for a, b in original if not any(a < end and start < b for start, end in excluded)]


class Github:
    """The issues, pull requests and comments of one repository, each read with gh at most once."""

    def __init__(self, slug, gh, failures):
        self.slug, self.gh, self.failures = slug, gh, failures
        self.items, self.comments = {}, {}

    def item(self, number):
        """The Item of issue or pull request `number`, or None when it doesn't exist."""
        if number not in self.items:
            owner, name = self.slug.split("/")
            try:
                pages = self.gh("api", "graphql", "--paginate", "--slurp", "-f", "owner=" + owner, "-f", "name=" + name,
                                "-F", "number=%d" % number, "-f", "query=" + QUERY)
            except self.failures.NotFound:
                self.items[number] = None
            else:
                self.items[number] = self.parse_item(number, pages)
        return self.items[number]

    def parse_item(self, number, pages):
        def wrong():
            return Unreadable("provenance-check: gh api graphql for #%d returned output of the wrong shape" % number)

        try:
            nodes = [page["data"]["repository"]["issueOrPullRequest"] for page in pages]
            first = nodes[0]
            kind = {"Issue": "issue", "PullRequest": "pr"}[first["__typename"]]
            comments = [Comment(c["body"], c["createdAt"], c["url"], None) for node in nodes
                        for c in node["comments"]["nodes"]]
            labels = [label["name"] for label in first["labels"]["nodes"]]
            head = first["headRefOid"] if kind == "pr" else None
            parent = (first["parent"] or {}).get("number") if kind == "issue" else None
            closing = [ref["number"] for ref in first["closingIssuesReferences"]["nodes"]] if kind == "pr" else []
            texts = [first["state"], first["body"], *labels, *(c.body + c.created_at + c.url for c in comments)]
            numbers = [parent, *closing]
            if (not all(isinstance(t, str) for t in texts) or not all(kind_of(n, (int, type(None))) for n in numbers)
                    or (kind == "pr" and not isinstance(head, str))):
                raise TypeError
        except (KeyError, TypeError, IndexError):
            raise wrong() from None
        return Item(number, kind, first["state"], labels, first["body"], comments, head, parent, closing)

    def comment(self, review, ident):
        """The Comment `ident` (a review comment when `review`), or None when it doesn't exist."""
        key = (review, ident)
        if key not in self.comments:
            path = "repos/%s/%s/comments/%d" % (self.slug, "pulls" if review else "issues", ident)
            try:
                data = self.gh("api", path)
            except self.failures.NotFound:
                self.comments[key] = None
            else:
                self.comments[key] = self.parse_comment(path, data, review)
        return self.comments[key]

    @staticmethod
    def parse_comment(path, data, review):
        try:
            owner = data["pull_request_url" if review else "issue_url"]
            return Comment(data["body"], data["created_at"], None, int(owner.rsplit("/", 1)[1]))
        except (KeyError, TypeError, ValueError, AttributeError, IndexError):
            raise Unreadable("provenance-check: gh api %s returned output of the wrong shape" % path) from None


class Repository:
    """The git repository of the current folder, read through delivery_check's git helper."""

    def __init__(self, delivery, branch):
        self.delivery, self.main = delivery, "origin/" + branch
        self.checked, self.main_head, self.files = False, None, {}

    def git(self, *args):
        if not self.checked:
            self.checked = True
            if self.delivery.git("rev-parse", "--git-dir").returncode != 0:
                raise Unreadable("provenance-check: the current folder is not a git repository")
        return self.delivery.git(*args)

    def run(self, *args):
        done = self.git(*args)
        if done.returncode != 0:
            raise Unreadable("provenance-check: git %s failed (exit %d): %s" % (
                args[0], done.returncode, " ".join(done.stderr.split())))
        return done.stdout

    def is_commit(self, sha):
        return self.git("cat-file", "-e", sha + "^{commit}").returncode == 0

    def resolve(self, sha):
        """(the full SHA, None) of a commit, or (None, why not): ambiguous, no such commit or not a commit."""
        if len(sha) < 40:
            names = self.run("rev-parse", "--disambiguate=" + sha).split()
            if len(names) > 1:
                return None, "ambiguous: %d objects start with %s" % (len(names), sha)
            if not names:
                return None, "no such commit"
            if not self.is_commit(sha):
                return None, "not a commit"
        elif not self.is_commit(sha):
            return None, "no such commit"
        return self.run("rev-parse", "--verify", sha + "^{commit}").strip(), None

    def tree(self, sha):
        """The full id of the tree object `sha` names, or None when it names no tree."""
        if self.git("cat-file", "-t", sha).stdout.strip() != "tree":
            return None
        return self.run("rev-parse", "--verify", sha + "^{tree}").strip()

    def tree_of(self, commit):
        return self.run("rev-parse", "--verify", commit + "^{tree}").strip()

    def require_head(self, sha):
        """The full SHA of the head, which must be a commit here."""
        full = self.resolve(sha)[0]
        if full is None:
            raise Unreadable("provenance-check: the head %s is not in this repository (a stale clone; fetch it)" % sha)
        return full

    def main_commit(self):
        if self.main_head is None:
            done = self.git("rev-parse", "--verify", "--quiet", self.main + "^{commit}")
            if done.returncode != 0:
                raise Unreadable("provenance-check: %s does not resolve here" % self.main)
            self.main_head = done.stdout.strip()
        return self.main_head

    def ancestor(self, commit, head):
        return self.delivery.is_ancestor(commit, head)

    def merge_in_main(self, sha):
        return self.delivery.main_merge(sha, self.main_commit())

    def texts(self, matcher):
        """[(path, text)] of the files under the searched folders at origin/<defaultBranch> that may hold the match."""
        main = self.main_commit()
        pathspecs = [":(top)" + folder for folder in SEARCHED_FOLDERS]
        done = self.git("grep", "-F", "-l", "-I", "-z", "-e", matcher.token or "", main, "--", *pathspecs)
        if done.returncode not in (0, 1):
            raise Unreadable("provenance-check: git grep failed (exit %d): %s" % (done.returncode, " ".join(done.stderr.split())))
        paths = sorted(name[len(main) + 1:] for name in done.stdout.split("\0") if name)
        for path in paths:
            if path not in self.files:
                self.files[path] = self.run("show", "%s:%s" % (main, path))
        return [(path, self.files[path]) for path in paths]


class Checker:
    """Checks every claim of a validated document against gh and git."""

    def __init__(self, document, github, repo, slug, question):
        self.document, self.github, self.repo, self.slug, self.question = document, github, repo, slug, question
        self.claims = document["claims"]
        self.pr, self.body, self.head, self.pr_head = document["pr"], None, None, None

    def prepare(self, read_pull_request):
        """Reads the pull request now (when there is one and a check needs it) and settles the head."""
        document = self.document
        if document["head"] is not None:
            self.head = self.repo.require_head(document["head"])
        if self.pr is None or not (self.claims or read_pull_request):
            return
        item = self.github.item(self.pr)
        if item is None or item.kind != "pr":
            raise Unreadable("provenance-check: PR #%d can't be read in %s" % (self.pr, self.slug))
        if hashlib.sha256(item.body.encode("utf-8")).hexdigest() != document["body_sha256"]:
            raise Refused("provenance-check: the body of PR #%d changed after the claims were listed" % self.pr)
        for claim in self.claims:
            if item.body[claim["start"]:claim["end"]] != claim["text"]:
                raise Refused("provenance-check: claim %s: text is not the body's characters from start to end" % claim["id"])
        self.body, self.pr_head = item.body, self.repo.require_head(item.head)
        self.head = self.pr_head

    def check(self):
        return [self.check_claim(claim) for claim in self.claims]

    def check_claim(self, claim):
        handler = {"sha": self.check_sha, "ref": self.check_ref, "url": self.check_url, "quote": self.check_quote,
                   "ruling": self.check_quote}[claim["kind"]]
        return handler(claim)

    def check_sha(self, claim):
        sha, role = claim["text"], claim["role"]
        full, problem = self.repo.resolve(sha)
        if full is None and role == "other" and TREE_WORD.search(claim["sentence"]):
            tree = self.repo.tree(sha)
            if tree:
                # A report may state the tree it compared. A tree is no commit: it is verified as the object it is.
                same = self.head is not None and self.repo.tree_of(self.head) == tree
                return Verdict("VERIFIED", "tree " + tree + (" (the tree of the head)" if same else ""))
        if full is None:
            return Verdict("FAILED", reason=problem)
        located = Verdict("VERIFIED", "commit " + full)
        if role == "head":
            if self.pr is None:
                return Verdict("UNVERIFIABLE", reason="no PR in the claims")
            if not self.pr_head.startswith(sha):
                return Verdict("FAILED", reason="%s isn't the PR head %s" % (sha, self.pr_head))
            return located
        if role == "included":
            return self.check_included(claim, sha, full, located)
        if role == "main-baseline":
            return located if self.repo.ancestor(full, self.repo.main_commit()) else Verdict(
                "FAILED", reason="%s isn't an ancestor of or equal to %s" % (sha, self.repo.main))
        if role == "base":
            return self.check_base(sha, full, located)
        return self.check_other(sha, full, located)

    def check_base(self, sha, full, located):
        if self.head is None:
            return Verdict("UNVERIFIABLE", reason=NO_HEAD)
        if not self.repo.ancestor(full, self.head):
            return Verdict("FAILED", reason="%s isn't an ancestor of the head %s" % (sha, self.head))
        if not self.repo.ancestor(full, self.repo.main_commit()):
            return Verdict("FAILED", reason="%s isn't an ancestor of or equal to %s" % (sha, self.repo.main))
        return located

    def check_included(self, claim, sha, full, located):
        number = claim["pr"]
        item = self.github.item(number)
        if item is None or item.kind != "pr":
            return Verdict("FAILED", reason="#%d isn't a PR that exists in %s" % (number, self.slug))
        if not item.head.startswith(sha):
            return Verdict("FAILED", reason="PR #%d's current head is %s, not %s" % (number, item.head, sha))
        if self.head is None:
            return Verdict("UNVERIFIABLE", reason=NO_HEAD)
        if not self.repo.ancestor(full, self.head):
            return Verdict("FAILED", reason="%s isn't an ancestor of or equal to the head %s" % (sha, self.head))
        return located

    def check_other(self, sha, full, located):
        if self.head is not None and self.repo.ancestor(full, self.head):
            return located
        if self.repo.merge_in_main(full):
            return located
        if self.head is None:
            return Verdict("UNVERIFIABLE", reason=NO_HEAD)
        return Verdict("FAILED", reason="%s isn't an ancestor of the head and isn't a merge commit in %s's history" % (
            sha, self.repo.main))

    def check_ref(self, claim):
        number, role = int(claim["text"][1:]), claim["role"]
        item = self.github.item(number)
        if item is None:
            return Verdict("FAILED", reason="#%d %s in %s" % (number, NOT_FOUND, self.slug))
        if role == "included" and item.kind != "pr":
            return Verdict("FAILED", reason="#%d is an issue, not a PR" % number)
        if role in ("closing", "baseline") and item.kind != "issue":
            return Verdict("FAILED", reason="#%d is a PR, not an issue" % number)
        if role == "baseline" and (item.state != "OPEN" or BUG not in item.labels):
            return Verdict("FAILED", reason="baseline #%d must be an open issue with the %s label; it is %s with labels: %s"
                           % (number, BUG, item.state, ", ".join(item.labels) or "none"))
        return Verdict("VERIFIED", "%s #%d" % ("PR" if item.kind == "pr" else "issue", number))

    def comment_of(self, claim):
        return self.github.comment("#discussion_r" in claim["text"], claim["comment"])

    def check_url(self, claim):
        if claim["comment"] is not None:
            comment = self.comment_of(claim)
            if comment is None:
                return Verdict("FAILED", reason="comment %d %s" % (claim["comment"], NOT_FOUND))
            if comment.number != claim["target"]:
                return Verdict("FAILED", reason="comment %d belongs to #%d, not #%d" % (
                    claim["comment"], comment.number, claim["target"]))
            return Verdict("VERIFIED", claim["text"])
        if claim["target"] is None:
            return Verdict("UNVERIFIABLE", reason="the link names no issue, PR or comment")
        item = self.github.item(claim["target"])
        if item is None:
            return Verdict("FAILED", reason="#%d %s in %s" % (claim["target"], NOT_FOUND, self.slug))
        return Verdict("VERIFIED", "%s #%d" % ("PR" if item.kind == "pr" else "issue", claim["target"]))

    def near_links(self, claim):
        """The comment links of the claim's sentence, else of its paragraph (the sentence alone with no body)."""
        links = [other for other in self.claims if other["kind"] == "url" and other["comment"] is not None]
        sentence = claim["sentence"]
        if self.body is None:
            return self.once([other for other in links if other["sentence"] == sentence
                              and abs(other["start"] - claim["start"]) < len(sentence)])
        spans = [(self.sentence_span(claim)), self.paragraph_span(claim)]
        for span in spans:
            found = [other for other in links if span is not None and span[0] <= other["start"] and other["end"] <= span[1]]
            if found:
                return self.once(found)
        return []

    @staticmethod
    def once(links):
        """The links with each comment URL kept once, after the span was chosen (a URL written twice is one comment)."""
        return list({other["text"]: other for other in links}.values())

    def sentence_span(self, claim):
        sentence, start = claim["sentence"], self.body.find(claim["sentence"])
        while start >= 0:
            if start <= claim["start"] < start + len(sentence):
                return start, start + len(sentence)
            start = self.body.find(sentence, start + 1)
        return None

    def paragraph_span(self, claim):
        start = 0
        for gap in BLANK_LINES.finditer(self.body):
            if gap.start() > claim["start"]:
                return start, gap.start()
            start = gap.end()
        return start, len(self.body)

    def check_quote(self, claim):
        matcher = Matcher(claim)
        links = self.near_links(claim)
        if links:
            return self.check_in_comments(claim, links, matcher)
        for hits in self.searches(matcher):
            if hits:
                if claim["kind"] == "ruling":
                    hits = [h for h in hits if h.question] + [h for h in hits if not h.question]
                return Verdict("VERIFIED", hits[0].location, len(hits) - 1, None, hits[0].created_at)
        return Verdict("UNVERIFIABLE", reason=NO_RECORD)

    def check_in_comments(self, claim, links, matcher):
        holders, unresolved, reasons = [], [], []
        for link in links:
            comment = self.comment_of(link)
            if comment is None:
                unresolved.append(link["text"])
            elif comment.number != link["target"]:
                reasons.append("comment %s belongs to #%d, not #%d" % (link["text"], comment.number, link["target"]))
            elif matcher.spans(comment.body):
                holders.append((link, comment))
            else:
                reasons.append("comment %s resolves and doesn't hold the quote" % link["text"])
        if holders:
            return Verdict("VERIFIED", ", ".join(link["text"] for link, _ in holders), 0, None, holders[0][1].created_at)
        if unresolved:
            return Verdict("UNVERIFIABLE", reason="comment %s doesn't resolve" % ", ".join(unresolved))
        return Verdict("FAILED", reason="; ".join(reasons))

    def searches(self, matcher):
        """The hits of each source in turn, read only when the sources before it had none."""
        yield self.item_hits(self.own_items(), matcher)
        yield self.item_hits(self.closing_items(), matcher)
        yield self.item_hits(self.referenced_items(), matcher)
        yield self.file_hits(matcher)

    def item_hits(self, items, matcher):
        excluded = [(c["start"], c["end"]) for c in self.claims if c["kind"] in ("quote", "ruling")]
        hits = []
        for item in items:
            question = self.question in item.labels
            own = item.number == self.pr
            for _ in matcher.spans(item.body, excluded if own else ()):
                hits.append(Hit("#%d body" % item.number, None, question))
            for comment in item.comments:
                hits.extend(Hit(comment.url, comment.created_at, question) for _ in matcher.spans(comment.body))
        return hits

    def own_items(self):
        return [] if self.pr is None else [self.github.item(self.pr)]

    def closing_items(self):
        numbers = list(self.github.item(self.pr).closing) if self.pr is not None else []
        numbers += [int(c["text"][1:]) for c in self.claims if c["kind"] == "ref" and c["role"] == "closing"]
        items, seen = [], set()
        for number in dict.fromkeys(numbers):
            walked = set()
            while number is not None and number not in walked:
                walked.add(number)
                item = self.github.item(number)
                if item is None:
                    break
                if number not in seen:
                    seen.add(number)
                    items.append(item)
                number = item.parent
        return items

    def referenced_items(self):
        numbers = dict.fromkeys(int(c["text"][1:]) for c in self.claims if c["kind"] == "ref" and int(c["text"][1:]) != self.pr)
        return [item for item in (self.github.item(number) for number in numbers) if item is not None]

    def file_hits(self, matcher):
        hits = []
        for path, text in self.repo.texts(matcher):
            for start, _ in matcher.spans(text):
                hits.append(Hit("%s:%d" % (path, text.count("\n", 0, start) + 1), None, False))
        return hits


def shortened(text):
    return json.dumps(text if len(text) <= 80 else text[:79] + "…", ensure_ascii=False)


def render_text(document, results):
    lines = [HEADER]
    counts = {"VERIFIED": 0, "FAILED": 0, "UNVERIFIABLE": 0}
    for claim, result in zip(document["claims"], results):
        counts[result.verdict] += 1
        detail = result.location if result.verdict == "VERIFIED" else result.reason
        if result.others:
            detail += " (+%d others)" % result.others
        if result.created_at is not None:
            detail += " (comment %s; attributed %s)" % (result.created_at, claim.get("attributed") or "none")
        role = "/" + claim["role"] if claim["role"] else ""
        lines.append("%s %s%s %s %s %s" % (claim["id"], claim["kind"], role, result.verdict, detail, shortened(claim["text"])))
    lines.append("%d verified, %d failed, %d unverifiable" % (counts["VERIFIED"], counts["FAILED"], counts["UNVERIFIABLE"]))
    return "\n".join(lines) + "\n", counts


def render_json(document, results):
    claims = []
    for claim, result in zip(document["claims"], results):
        out = dict(claim, verdict=result.verdict, location=result.location, others=result.others, reason=result.reason,
                   comment_created_at=result.created_at)
        out.setdefault("attributed", None)
        claims.append(out)
    top = {key: document[key] for key in ("pr", "head", "body_sha256")}
    return json.dumps(dict(top, claims=claims), ensure_ascii=False, indent=1) + "\n"


def listed_claims(number):
    """The claims document `provenance-claims --pr <n>` prints. Its one gh call can only report a rate limit as the
    gate's exit status 75, which its message names."""
    done = subprocess.run([sys.executable, "-I", "-B", CLAIMS_SCRIPT, "--pr", str(number)], capture_output=True)
    message = done.stderr.decode("utf-8", "replace").strip()
    if done.returncode != 0:
        if GATE_STATUS.search(message):
            raise RateLimited(message)
        raise Unreadable("provenance-check: " + message)
    try:
        return json.loads(done.stdout.decode("utf-8"))
    except ValueError:
        raise Unreadable("provenance-check: provenance-claims printed output that is not JSON") from None


class PortableDelivery:
    """Native Git and packaged tracker reads for projects without a delivery module."""

    def __init__(self, tracker):
        self.set_status = tracker

    @staticmethod
    def git(*args):
        return subprocess.run(["git", *args], capture_output=True, text=True, errors="replace")

    @staticmethod
    def is_ancestor(commit, head):
        try:
            return _commit_check.is_ancestor(".", commit, head)
        except _commit_check.Failure as error:
            raise Unreadable(str(error)) from error

    def main_merge(self, sha, head):
        parents = self.git("rev-list", "--parents", "-n", "1", sha)
        if parents.returncode:
            raise Unreadable("provenance-check: cannot read commit parents")
        return len(parents.stdout.split()) > 2 and self.is_ancestor(sha, head)


def load_delivery():
    if not os.path.exists(DELIVERY_CHECK) and os.path.isfile(os.path.join(HERE, "train_project.py")):
        import gh_process
        return PortableDelivery(gh_process)
    try:
        spec = importlib.util.spec_from_file_location("delivery_check", DELIVERY_CHECK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except (OSError, ImportError, SyntaxError) as error:
        raise Unreadable("provenance-check: can't load %s: %s" % (DELIVERY_CHECK, error))
    return module


def check_all(delivery, number, path, slug, branch, question):
    """(the claims document, the verdict of each claim), with set_status's failures turned into this script's."""
    failures = delivery.set_status
    try:
        if number is not None:
            document = validate(listed_claims(number))
        else:
            document = validate(read_claims_file(path))
        checker = Checker(document, Github(slug, failures.gh, failures), Repository(delivery, branch), slug, question)
        checker.prepare(read_pull_request=number is None)
        return document, checker.check()
    except failures.RateLimited as error:
        raise RateLimited(" ".join(str(error).split())) from None
    except failures.Failure as error:
        raise Unreadable("provenance-check: " + " ".join(str(error).split())) from None


def main(argv):
    try:
        number, path, as_json = arguments(argv)
        slug, branch, question = project()
        document, results = check_all(load_delivery(), number, path, slug, branch, question)
    except Refused as refused:
        print(refused, file=sys.stderr)
        return 1
    except RateLimited as limited:
        print("provenance-check: rate limited: %s" % limited, file=sys.stderr)
        return 75
    except Unreadable as unreadable:
        print(unreadable, file=sys.stderr)
        return 3
    failed = any(result.verdict == "FAILED" for result in results)
    if as_json:
        sys.stdout.write(render_json(document, results))
        sys.stderr.write(HEADER + "\n")
    else:
        sys.stdout.write(render_text(document, results)[0])
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
