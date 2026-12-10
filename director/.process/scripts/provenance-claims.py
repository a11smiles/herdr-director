"""List every provenance claim in a pull request body, with its exact text and position. Run through provenance-claims.

Usage: provenance-claims (--pr <n> | --body-file <path> [--head <sha>])

Exactly one input per run:
  --pr <n>            reads the body and head with one call, `gh pr view <n> --repo <repository.slug> --json
                      body,headRefOid,number`. The repository is `repository.slug` in ../project.json beside this
                      folder. The reply must be an object with a string `body`, a string `headRefOid` and an integer
                      `number` equal to <n>.
  --body-file <path>  reads a regular UTF-8 file and makes no gh or git call. `--head <sha>` (7 to 40 lowercase hex
                      digits) may be added; otherwise `head` is null. `--head` is refused with `--pr`.
Both inputs, neither, a repeated or unknown flag, a missing value, `--body-file -`, and a file that is missing,
unreadable, a directory, not a regular file or not UTF-8 print the usage line on stderr and exit 1 with no gh call.
The script only finds and lists claims. It never decides whether one is true, calls git, or makes a second gh call.

Output: one JSON object, `json.dumps(..., ensure_ascii=False, indent=1, sort_keys=False)` and one newline, UTF-8, so
the same body always gives the same bytes. Keys in order: `pr` (the number, or null), `head` (or null), `body_sha256`
(SHA-256 of the body's UTF-8 bytes, hex) and `claims`, a list that is empty (`"claims": []`) when there are none.
A body file's bytes are decoded as they are: a BOM stays as the first character and line endings stay. The claims are
found in O(n log n) time for a body of n characters and written one at a time; the output itself is larger, because each
claim holds its whole sentence (a 65,536-character body that is one sentence of 21,845 references makes 1.4 GB).
Each claim has, in order: `id` (C1, C2, ... in order of `start`; claims with the same `start` list a quote first,
then url, sha, ref, ruling), `kind`, `text` (exactly the body's characters from `start` to `end`), `start` and `end`
(Python str indices, so code points, end excluded), `line` (1-based, of `start`; only a line feed ends a line),
`sentence` (the sentence holding `start`, trimmed) and `role` (a string or null). Then the kind's own fields.

Kinds, patterns and fields. A span is found per kind; every claim has exactly one kind. "Any case" below means ASCII
case: a letter that only a Unicode case fold ties to an ASCII one (U+017F long s, U+0130 dotted I, U+0131 dotless i)
is not that letter, so `cloſes #5` holds no closing keyword.
  sha     7 to 40 lowercase hex digits on word boundaries (no ASCII letter, digit, `_` or `-` joined to either
          end; a non-ASCII letter such as é does not join: `éabcdef1` holds the SHA `abcdef1`), never all digits. The pattern is the one commit-check.py holds, loaded from that file; it is the rule
          .claude/scripts/delivery_check.py uses, and a test compares them. Case: uppercase hex is not a SHA. Own
          field `pr` (the item's number for role included, else null). `role`, first match wins:
            head           the first SHA after `Head:` (as written: `HEAD:` is not it) at the start of a line (an
                           optional BOM, spaces, a `-` or `*` bullet, and one backtick may stand between)
            base           the same after `Base:`
            included       the SHA of a line `- #<n> <em dash> <sha>` (a `-` bullet only, optional backticks around
                           the SHA); `pr` is <n>
            main-baseline  a SHA directly after `fails on main` (spaces, tabs and a backtick may stand between)
            other          any other SHA, inside code spans included
  ref     `#<n>`, n without a leading zero, with no word character, `&`, `/` or `#` before the `#` and no word
          character after n. Not inside a url or sha claim. `role`, first match wins:
            included       the `#<n>` of an included line
            closing        directly after a closing keyword (close, closes, closed, fix, fixes, fixed, resolve,
                           resolves, resolved; in any ASCII case; on the same line, spaces or tabs, and one colon, may
                           stand between: `Closes #5`, `Closes: #5`, `Closes:#5`, `Closes :#5` and `Closes : #5`
                           are closing, `Closes::#5` is not)
            baseline       every `#<n>` after a baseline result's dash. A baseline result line is a line holding
                           the word `baseline` or the phrase `fails on main` (in any ASCII case, whole words); its dash is
                           the first dash after the first of them (an em dash, an en dash or a hyphen, but not a
                           hyphen between two word characters, as in `pre-existing`). So `BASELINE — #2164, #2175`
                           and `pnpm test fails on main — #1998` give role baseline to each number; a number
                           before the dash, or on a line with neither word, is not baseline. A closing keyword
                           or an included line keeps its own role.
            exemption      in a sentence holding the text `exemption` (in any ASCII case; `exemptions` and `preexemption` hold it, `exempt` and `exempted` do not)
            other          every other
  url     a link in this repository: `http://` or `https://`, an optional user-info (`user@`, `user:password@`), an
          optional `www.`, `github.com`, an optional port (`:443`, `:80`, any digits) and `/<repository.slug>`, the
          scheme, host and slug in any ASCII case (they reach the same repository), followed by no word character, `-` or
          `.<word>`, then every following character that can be part of a link: ASCII letters and digits and
          `- . _ ~ : / ? # @ ! $ & * + , ; = %`. The link ends at the first other character (a space, a quote, a
          parenthesis, a bracket, `<`, `>`, `|`, a brace, a backtick, any non-ASCII character such as `…`, `—`, `。`,
          a curly quote or a no-break or other Unicode space), and its trailing `. , ; : ! ? * _ ~` are not part of
          it, so Markdown emphasis or strike-through around a link is not in its `text`. `role` is null. Own fields
          `target` and `comment`. A comment link has the form `/issues/<n>#issuecomment-<id>`,
          `/pull/<n>#issuecomment-<id>` or `#discussion_r-<id>`, where the hyphen before the id is optional (GitHub
          writes `discussion_r<id>`); its `target` is <n> and its `comment` is <id>, both integers, the id being all
          the digits up to the first non-digit. Any other link in the repository has `comment` null and `target` <n>
          when its path starts `/issues/<n>` or `/pull/<n>`, else null. A link to another repository or host (user-info
          that names another host included) is not a claim.
  quote   the text inside straight (") or curly (“ ”) double quotes, delimiters excluded, in a sentence that
          holds a word of ATTRIBUTION_WORDS: `product owner`, `owner`, `received by`, `instructed`, `approved`,
          `ruling` (whole words, in any ASCII case). A quote may wrap one line break but not a blank line; a pair that is
          unbalanced, empty or only whitespace is not listed; nested curly quotes list the innermost; single quotes
          are not quotes. Text inside an inline code span or a fenced block (``` or ~~~, closed by the same mark or
          the end of the body) is not a quote. `role` is null. Own field `attributed`: the time in the sentence
          nearest to the quote (distance in characters between the quote's text and the time; a tie goes to the
          earlier; a time inside the quote is ignored), else null:
            `received by HH:MM[:SS] <TZ> on YYYY-MM-DD`  gives `YYYY-MM-DD HH:MM[:SS] <TZ>`
            `received by HH:MM[:SS] <TZ>`                gives the same, with the date of the nearest earlier
                                                         YYYY-MM-DD in the body, or `HH:MM[:SS] <TZ>` with none
            `On YYYY-MM-DD` (any ASCII case of On)             gives `YYYY-MM-DD`
          <TZ> is two to five ASCII letters in any case, kept as written, and never the word `on` (any ASCII case), so
          `received by 12:30 on 2026-01-02` gives `2026-01-02` by the `On` rule. A quote's text may hold other
          claims; they are listed too.
  ruling  `Q-<name>: <word>`: `Q-`, a name of letters and digits joined by single hyphens, a colon, spaces or tabs,
          then a word of letters joined by single hyphens, with no word character before the `Q` or after the word.
          `role` is null. Own fields `name` and `word`.

Precedence. Spans of different kinds never overlap, except that a quote may contain other claims. Where two spans
overlap, the kind first in this order keeps it and the other is dropped: url, sha, ref, ruling. So a SHA or number
inside a link is part of the link, and a number is never part of a SHA. Code spans and fences hide quotes only; a
SHA or number in code is still a claim. A SHA in a link to another host is still a sha.

Sentences. A sentence ends at `.`, `?` or `!` followed by a space, a tab, a carriage return, a line feed or the end
(not U+00A0, a vertical tab, a form feed, U+0085, U+3000 or any other whitespace character), but not at the full stop
of an abbreviation (ABBREVIATIONS: `i.e.`, `e.g.`, `etc.`, `vs.`, in any ASCII case, not joined to a word or a full stop before
it), at a blank line (a line of spaces, tabs and carriage returns only; a line ends at a line feed alone, so U+2028,
U+0085, a form feed and the like neither end a line nor make one blank, here and in code spans and fences), before a line
that starts a list item (`-`, `*`, `+` or `1.` or `1)` then a space or tab) or a heading (`#` to `######` then a
space or tab), and at the end of a heading line. A boundary inside a quote's pair of quotation marks, an inline code span or a link is not a boundary.

Exit codes:
  0    the claims are listed
  1    bad arguments or body file (the usage line on stderr); also an unreadable ../project.json (one line on stderr)
  3    the gh call failed or returned output of the wrong shape (one line on stderr naming `gh pr view <n>`)
  4    stdout could not be written, for example a reader that stopped early (`| head`) or no open stdout (one line on
       stderr, no traceback); what was written is not a result
  130  interrupted by SIGINT or SIGTERM, with no traceback. The script's first statements import the builtin
       `_signal` and install both handlers, before every other import and the commit-check.py load; a handler kills
       the running gh call and ends the process at once with `os._exit(130)`, writing nothing, so Python can't turn
       it into a traceback or swallow it (an exception raised in a `__del__` or a weakref callback is ignored).
       An interrupted run's stdout is not a result: it may be empty or cut short. Only the interpreter's own
       start-up before the script's first statement (the wrapper's `exec python3 -I -B`) lies outside this code.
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


# First statements of the script, before any other import and before commit-check.py loads, so a signal while the
# script loads exits 130 too. `_signal` is the builtin behind `signal`, which would load enum and more first, and
# `os` is already loaded by the interpreter's start-up.
_signal.signal(_signal.SIGINT, interrupt)
_signal.signal(_signal.SIGTERM, interrupt)

import bisect
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
PROJECT = os.path.join(os.path.dirname(HERE), "project.json")
if os.path.isfile(os.path.join(HERE,"train_project.py")):
    sys.path.insert(0,HERE)
    from train_project import project_file
    PROJECT = project_file(HERE)
USAGE = "usage: provenance-claims (--pr <n> | --body-file <path> [--head <sha>])"
STDOUT_CLOSED = "provenance-claims: stdout was closed before the listing was written"
NUMBER = re.compile(r"[1-9][0-9]*")
HEAD_ARGUMENT = re.compile(r"[0-9a-f]{7,40}")
SLUG = re.compile(r"[^/\s]+/[^/\s]+")
GH_FIELDS = "body,headRefOid,number"

# One SHA rule for the kit: loaded from commit-check.py (its main is guarded), not copied.
_spec = importlib.util.spec_from_file_location("provenance_commit_check", os.path.join(HERE, "commit-check.py"))
_commit_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_commit_check)
SHA = _commit_check.SHA

ATTRIBUTION_WORDS = ("product owner", "owner", "received by", "instructed", "approved", "ruling")
CLOSING_KEYWORDS = ("close", "closes", "closed", "fix", "fixes", "fixed", "resolve", "resolves", "resolved")
BASELINE_WORD = "baseline"
BASELINE_DASHES = ("—", "–", "-")
FAILS_ON_MAIN = "fails on main"
EXEMPTION_WORD = "exemption"
KIND_ORDER = {"quote": 0, "url": 1, "sha": 2, "ref": 3, "ruling": 4}

LINE = r"^﻿?[ \t]*"
BULLET = r"(?:[-*][ \t]+)?"
HEAD_LINE = re.compile(LINE + BULLET + r"(Head|Base):[ \t]*`?(" + SHA.pattern + ")", re.MULTILINE)
INCLUDED = re.compile(LINE + r"-[ \t]+#([1-9][0-9]*)[ \t]+—[ \t]+`?(" + SHA.pattern + ")`?", re.MULTILINE)
REF = re.compile(r"(?<![\w&/#])#([1-9][0-9]*)(?!\w)")
RULING = re.compile(r"(?<![\w-])Q-([A-Za-z0-9]+(?:-[A-Za-z0-9]+)*):[ \t]+([A-Za-z]+(?:-[A-Za-z]+)*)(?!\w)")
# Case is ASCII case: each word with an `i` or an `s` sits in an `(?ai:...)` group, so a letter that only a Unicode
# case fold ties to an ASCII one (U+017F, U+0130, U+0131) is not that letter. (`on` has no such letter: `(?i:on)`.)
# The look-arounds around a word keep the Unicode `\w`.
CLOSING = re.compile(r"(?:^|\W)(?ai:%s)\Z" % "|".join(CLOSING_KEYWORDS))
CLOSING_WINDOW = max(len(word) for word in CLOSING_KEYWORDS) + 2
ATTRIBUTION = re.compile(r"(?<!\w)(?:%s)(?!\w)" % "|".join(
    r"\s+".join("(?ai:%s)" % re.escape(part) for part in word.split()) for word in ATTRIBUTION_WORDS))
BASELINE_MARKER = re.compile(r"(?<!\w)(?ai:%s|%s)(?!\w)" % (re.escape(BASELINE_WORD), re.escape(FAILS_ON_MAIN)))
_DASHES = "".join(re.escape(dash) for dash in BASELINE_DASHES)
DASH = re.compile(r"(?<!\w)[%s]|[%s](?!\w)" % (_DASHES, _DASHES))
DATE = re.compile(r"(?<![0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}(?![0-9])")
RECEIVED = re.compile(r"(?<!\w)(?ai:received[ \t]+by)[ \t]+([0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?)[ \t]+(?!(?i:on)(?!\w))([A-Za-z]{2,5})(?!\w)"
                      r"(?:[ \t]+(?i:on)[ \t]+([0-9]{4}-[0-9]{2}-[0-9]{2})(?![0-9]))?")
ON_DATE = re.compile(r"(?<!\w)(?i:on)[ \t]+([0-9]{4}-[0-9]{2}-[0-9]{2})(?![0-9])")
COMMENT_LINK = re.compile(r"/(?:issues|pull)/([0-9]+)#(?:issuecomment|discussion_r)-?([0-9]+)")
NUMBERED_LINK = re.compile(r"/(?:issues|pull)/([0-9]+)(?![0-9])")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
BACKTICKS = re.compile(r"`+")
CURLY = re.compile("“([^“”\n]*(?:\n(?![ \\t\\r]*\n)[^“”\n]*)*)”")
STRAIGHT = re.compile(r'"([^"\n]*(?:\n(?![ \t\r]*\n)[^"\n]*)*)"')
BLANK_LINE = re.compile(r"[ \t\r]*")
BLANK_LINES = re.compile(r"\n[ \t\r]*\n(?:[ \t\r]*\n)*")
LIST_OR_HEADING = re.compile(r"\n(?=[ \t]*(?:[-*+]|[0-9]+[.)])[ \t]+|#{1,6}[ \t])")
HEADING_END = re.compile(r"^#{1,6}[ \t][^\n]*(\n)", re.MULTILINE)
STOP = re.compile(r"[.?!](?:[ \t\r\n]+|$)")
ABBREVIATIONS = ("i.e.", "e.g.", "etc.", "vs.")
ABBREVIATION = re.compile(r"(?<![\w.])(?ai:%s)$" % "|".join(re.escape(word) for word in ABBREVIATIONS))
LONGEST_ABBREVIATION = max(len(word) for word in ABBREVIATIONS)
TRAILING_PUNCTUATION = ".,;:!?*_~"
LINK_CHARACTERS = "A-Za-z0-9._~:/?#@!$&*+,;=%-"
USER_INFO = "A-Za-z0-9._~:!$&*+,;=%-"


class Refused(Exception):
    """Bad arguments or body file: the usage line, exit 1."""


class GhFailed(Exception):
    """The gh call failed or returned the wrong shape: one stderr line, exit 3."""


def arguments(argv):
    """(pr number or None, body file or None, head or None), or Refused."""
    values, rest = {}, list(argv)
    while rest:
        flag = rest.pop(0)
        if flag not in ("--pr", "--body-file", "--head") or flag in values or not rest:
            raise Refused(USAGE)
        values[flag] = rest.pop(0)
    pr, path, head = values.get("--pr"), values.get("--body-file"), values.get("--head")
    if (pr is None) == (path is None) or (pr is not None and head is not None):
        raise Refused(USAGE)
    if pr is not None and not NUMBER.fullmatch(pr):
        raise Refused(USAGE)
    if head is not None and not HEAD_ARGUMENT.fullmatch(head):
        raise Refused(USAGE)
    if path == "-":
        raise Refused(USAGE)
    return (int(pr) if pr is not None else None), path, head


def read_body_file(path):
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            raise Refused(USAGE)
        with open(path, "rb") as f:
            data = f.read()
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise Refused(USAGE)


def repository():
    """repository.slug of ../project.json, or Refused with one line naming the file."""
    try:
        with open(PROJECT, encoding="utf-8") as f:
            slug = json.load(f)["repository"]["slug"]
        if not isinstance(slug, str) or not SLUG.fullmatch(slug):
            raise ValueError("repository.slug must be <owner>/<name>")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refused("provenance-claims: can't read %s: %s" % (PROJECT, error))
    return slug


def read_pull_request(number, slug):
    """(body, head) from the one gh call, or GhFailed."""
    call = "gh pr view %d" % number
    try:
        with subprocess.Popen(["gh", "pr", "view", str(number), "--repo", slug, "--json", GH_FIELDS],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            running.append(process)
            stdout, _ = process.communicate()
    except OSError as error:
        raise GhFailed("provenance-claims: %s failed: gh could not run (%s)" % (call, error.strerror or "error"))
    if process.returncode != 0:
        raise GhFailed("provenance-claims: %s failed with exit status %d" % (call, process.returncode))
    try:
        data = json.loads(stdout.decode("utf-8"))
    except ValueError:
        data = None
    if (not isinstance(data, dict) or not isinstance(data.get("body"), str)
            or not isinstance(data.get("headRefOid"), str) or type(data.get("number")) is not int
            or data["number"] != number):
        raise GhFailed("provenance-claims: %s returned output of the wrong shape" % call)
    try:
        data["body"].encode("utf-8")
    except UnicodeEncodeError:
        raise GhFailed("provenance-claims: %s returned a body that is not valid text" % call)
    return data["body"], data["headRefOid"]


class Intervals:
    """Pairwise disjoint [start, end) spans, sorted, to ask in O(log n) whether a span overlaps one. Spans are added
    a batch at a time (a merge of two sorted runs, O(n)), never one by one into the middle of a list."""

    def __init__(self, spans=()):
        self.spans = sorted(spans)

    def overlaps(self, start, end):
        index = bisect.bisect_left(self.spans, (start, -1))
        if index > 0 and self.spans[index - 1][1] > start:
            return True
        return index < len(self.spans) and self.spans[index][0] < end

    def extend(self, spans):
        """Adds spans that overlap none of these nor each other."""
        self.spans = sorted(self.spans + sorted(spans))

    def contains(self, point):
        """True when start <= point < end for some span."""
        index = bisect.bisect_left(self.spans, (point + 1, -1))
        return index > 0 and self.spans[index - 1][1] > point

    def inside(self, point):
        """True when start < point < end for some span."""
        index = bisect.bisect_left(self.spans, (point, -1))
        return index > 0 and self.spans[index - 1][0] < point < self.spans[index - 1][1]


def merged(spans):
    result = []
    for start, end in sorted(spans):
        if result and start < result[-1][1]:
            result[-1] = (result[-1][0], max(end, result[-1][1]))
        else:
            result.append((start, end))
    return result


def code_spans(body):
    """([fenced block spans], [inline code spans]), each [start, end). Inline code can't cross a blank line or a
    fence, so it is found in each run of consecutive non-blank lines outside a fence."""
    fenced, inline, region, fence, offset = [], [], [], None, 0

    def flush():
        if region:
            inline.extend(inline_code(body, region[0][0], region[-1][1]))
            region.clear()

    lines = body.split("\n")
    for number, text in enumerate(lines):
        start = offset
        end = start + len(text) + (1 if number < len(lines) - 1 else 0)
        offset = end
        if fence is not None:
            if re.fullmatch(r" {0,3}%s{%d,}[ \t\r]*" % (re.escape(fence[0][0]), len(fence[0])), text):
                fenced.append((fence[1], end))
                fence = None
            continue
        opening = FENCE.fullmatch(text)
        if opening and not (opening.group(1)[0] == "`" and "`" in opening.group(2)):
            flush()
            fence = (opening.group(1), start)
        elif BLANK_LINE.fullmatch(text):
            flush()
        else:
            region.append((start, end))
    flush()
    if fence is not None:
        fenced.append((fence[1], len(body)))
    return fenced, inline


def inline_code(body, start, end):
    runs = [(m.start(), m.end()) for m in BACKTICKS.finditer(body, start, end)]
    following, last = [None] * len(runs), {}
    for index in range(len(runs) - 1, -1, -1):
        length = runs[index][1] - runs[index][0]
        following[index] = last.get(length)
        last[length] = index
    spans, index = [], 0
    while index < len(runs):
        other = following[index]
        if other is None:
            index += 1
        else:
            spans.append((runs[index][0], runs[other][1]))
            index = other + 1
    return spans


def mask(body, spans):
    """The body with the characters of each span but its line feeds replaced by spaces."""
    pieces, last = [], 0
    for start, end in merged(spans):
        pieces.append(body[last:start])
        pieces.append(re.sub(r"[^\n]", " ", body[start:end]))
        last = end
    pieces.append(body[last:])
    return "".join(pieces)


def quote_pairs(body, codes):
    """[(span start, span end, text start, text end)] of each pair of quotation marks outside code."""
    view = mask(body, codes)
    pairs = []
    for pattern in (STRAIGHT, CURLY):
        for match in pattern.finditer(view):
            if match.group(1).strip():
                pairs.append((match.start(), match.end(), match.start(1), match.end(1)))
    return sorted(pairs)


def sentences(body, protected):
    """[(start, end)] of the sentences, in order. A boundary inside a protected span is not one."""
    cuts = []
    for match in BLANK_LINES.finditer(body):
        cuts.append((match.start(), match.end()))
    for match in LIST_OR_HEADING.finditer(body):
        cuts.append((match.start(), match.end()))
    for match in HEADING_END.finditer(body):
        cuts.append((match.start(1), match.end(1)))
    for match in STOP.finditer(body):
        if not ABBREVIATION.search(body, max(match.start() + 1 - LONGEST_ABBREVIATION, 0), match.start() + 1):
            cuts.append((match.start() + 1, match.end()))
    result, start = [], 0
    for end, following in sorted(cuts):
        if end < start or protected.inside(end):
            continue
        result.append((start, end))
        start = following
    result.append((start, len(body)))
    return result


class Body:
    """The body with the lookups every claim needs: line numbers and sentences."""

    def __init__(self, text, protected):
        self.text = text
        self.line_starts = [0] + [match.end() for match in re.finditer("\n", text)]
        self.sentence_spans = sentences(text, protected)
        self.sentence_starts = [start for start, _ in self.sentence_spans]
        self.trimmed, self.exemption, self.attributed = {}, {}, {}

    def line_of(self, position):
        return bisect.bisect_right(self.line_starts, position)

    def line_start(self, position):
        return self.line_starts[self.line_of(position) - 1]

    def sentence_index(self, position):
        return max(bisect.bisect_right(self.sentence_starts, position) - 1, 0)

    def sentence(self, position):
        """The sentence holding position, trimmed; each sentence is cut out once, however many claims it holds."""
        index = self.sentence_index(position)
        if index not in self.trimmed:
            start, end = self.sentence_spans[index]
            self.trimmed[index] = self.text[start:end].strip()
        return self.trimmed[index]

    def holds_exemption(self, position):
        index = self.sentence_index(position)
        if index not in self.exemption:
            start, end = self.sentence_spans[index]
            self.exemption[index] = EXEMPTION_WORD in self.text[start:end].lower()
        return self.exemption[index]

    def holds_attribution_word(self, position):
        index = self.sentence_index(position)
        if index not in self.attributed:
            start, end = self.sentence_spans[index]
            self.attributed[index] = ATTRIBUTION.search(self.text, start, end) is not None
        return self.attributed[index]


def skipped_back(text, position, floor, characters):
    """The index before position after stepping back over characters, no further than floor."""
    while position > floor and text[position - 1] in characters:
        position -= 1
    return position


def sha_role(body, start, heads):
    text = body.text
    if start in heads:
        return heads[start]
    before = skipped_back(text, start, body.line_start(start), " \t`")
    phrase = text[max(before - len(FAILS_ON_MAIN), 0):before]
    if phrase.lower() == FAILS_ON_MAIN and (before - len(FAILS_ON_MAIN) <= 0
                                           or not re.match(r"\w", text[before - len(FAILS_ON_MAIN) - 1])):
        return "main-baseline"
    return "other"


def ref_role(body, start, included_refs, baselines):
    text = body.text
    if start in included_refs:
        return "included"
    floor = body.line_start(start)
    before = skipped_back(text, start, floor, " \t")
    if before > floor and text[before - 1] == ":":
        before = skipped_back(text, before - 1, floor, " \t")
    if CLOSING.search(text[max(before - CLOSING_WINDOW, 0):before]):
        return "closing"
    if floor not in baselines:
        baselines[floor] = baseline_dash(text, floor)
    if baselines[floor] is not None and baselines[floor] < start:
        return "baseline"
    if body.holds_exemption(start):
        return "exemption"
    return "other"


def baseline_dash(text, floor):
    """The index of a baseline result's dash on the line starting at floor, or None: the first dash after the first
    baseline marker (the word baseline or the phrase fails on main) on that line."""
    end = text.find("\n", floor)
    end = len(text) if end < 0 else end
    marker = BASELINE_MARKER.search(text, floor, end)
    dash = None if marker is None else DASH.search(text, marker.end(), end)
    return None if dash is None else dash.start()


def links(text, slug):
    """[(start, end, target, comment)] of the links in this repository."""
    pattern = re.compile(r"(?P<prefix>(?ai:https?://(?:[%s]*@)?(?:www\.)?github\.com(?::[0-9]*)?/%s))(?![\w-])(?!\.\w)[%s]*"
                         % (USER_INFO, re.escape(slug), LINK_CHARACTERS))
    found = []
    for match in pattern.finditer(text):
        link = match.group().rstrip(TRAILING_PUNCTUATION)
        path = link[len(match.group("prefix")):]
        comment, numbered = COMMENT_LINK.match(path), NUMBERED_LINK.match(path)
        if comment:
            target, ident = int(comment.group(1)), int(comment.group(2))
        else:
            target, ident = (int(numbered.group(1)) if numbered else None), None
        found.append((match.start(), match.start() + len(link), target, ident))
    return found


class Attributions:
    """The time in a quote's sentence nearest to the quote's text. The times of a sentence are found once, however
    many quotes it holds, and the nearest one is found by bisection."""

    def __init__(self, body):
        self.body = body
        self.dates = [(m.start(), m.end()) for m in DATE.finditer(body.text)]
        self.stops = [stop for _, stop in self.dates]
        self.times = {}

    def found(self, index):
        """([start], [end], [value]) of the times of sentence index, in order of position. The spans are disjoint:
        a received-by time ends after its clock or its own date, and an `On` date starts at its `on`, which is
        never inside a received-by time, so the ends are in order too."""
        if index not in self.times:
            text = self.body.text
            start, end = self.body.sentence_spans[index]
            times = []
            for match in RECEIVED.finditer(text, start, end):
                date = match.group(3)
                if date is None:
                    position = bisect.bisect_right(self.stops, match.start()) - 1
                    date = text[self.dates[position][0]:self.dates[position][1]] if position >= 0 else None
                clock = "%s %s" % (match.group(1), match.group(2))
                times.append((match.start(), match.end(), (date + " " + clock) if date else clock))
            received = Intervals([(a, b) for a, b, _ in times])
            for match in ON_DATE.finditer(text, start, end):
                if not received.contains(match.start()):
                    times.append((match.start(), match.end(), match.group(1)))
            times.sort()
            self.times[index] = ([a for a, _, _ in times], [b for _, b, _ in times], [v for _, _, v in times])
        return self.times[index]

    def nearest(self, pair):
        """The value of the time nearest to the quote's text (pair[2]:pair[3]), a tie going to the earlier, ignoring
        a time inside the quote; None with no time."""
        starts, ends, values = self.found(self.body.sentence_index(pair[0]))
        first, last = pair[2], pair[3]
        before = bisect.bisect_right(ends, first) - 1
        after = bisect.bisect_left(starts, last)
        best = None if before < 0 else (first - ends[before], starts[before], values[before])
        if after < len(starts) and (best is None or (starts[after] - last, starts[after]) < best[:2]):
            best = (starts[after] - last, starts[after], values[after])
        return None if best is None else best[2]


def claims(text, slug):
    fences, inline = code_spans(text)
    pairs = quote_pairs(text, fences + inline)
    found_links = links(text, slug)
    protected = Intervals(merged([(a, b) for a, b, _, _ in pairs] + inline
                                 + [(a, b) for a, b, _, _ in found_links]))
    body = Body(text, protected)
    heads = {m.start(2): m.group(1).lower() for m in HEAD_LINE.finditer(text)}
    included_shas, included_refs = {}, set()
    for match in INCLUDED.finditer(text):
        if not match.group(2).isdigit():
            included_shas[match.start(2)] = int(match.group(1))
            included_refs.add(match.start(1) - 1)
    baselines, taken, spans = {}, Intervals(), []
    sha_roles = {**heads, **{start: "included" for start in included_shas}}

    def keep(kind, candidates):
        """Keeps each candidate (start, end, fields) that overlaps no span of an earlier kind. The candidates of one
        kind never overlap each other (they are the matches of one pattern), so the kept ones join `taken` together,
        after the last lookup of this kind."""
        kept = [(start, end, kind, fields) for start, end, fields in candidates if not taken.overlaps(start, end)]
        spans.extend(kept)
        taken.extend([(start, end) for start, end, _, _ in kept])

    keep("url", ((start, end, {"role": None, "target": target, "comment": comment})
                 for start, end, target, comment in found_links))
    keep("sha", ((m.start(), m.end(), {"role": sha_role(body, m.start(), sha_roles), "pr": included_shas.get(m.start())})
                 for m in SHA.finditer(text) if not m.group().isdigit()))
    keep("ref", ((m.start(), m.end(), {"role": ref_role(body, m.start(), included_refs, baselines)})
                 for m in REF.finditer(text)))
    keep("ruling", ((m.start(), m.end(), {"role": None, "name": m.group(1), "word": m.group(2)})
                    for m in RULING.finditer(text)))
    attributions = Attributions(body)
    for pair in pairs:
        if body.holds_attribution_word(pair[0]):
            spans.append((pair[2], pair[3], "quote", {"role": None, "attributed": attributions.nearest(pair)}))
    spans.sort(key=lambda item: (item[0], KIND_ORDER[item[2]]))
    result = []
    for number, (start, end, kind, fields) in enumerate(spans, 1):
        claim = {"id": "C%d" % number, "kind": kind, "text": text[start:end], "start": start, "end": end,
                 "line": body.line_of(start), "sentence": body.sentence(start)}
        claim.update(fields)
        result.append(claim)
    return result


def render(pr, head, text, slug):
    """The output as an iterator of UTF-8 chunks that join to json.dumps(document, ensure_ascii=False, indent=1,
    sort_keys=False) and a newline. The claims are found before the first chunk is made."""
    found = claims(text, slug)
    top = json.dumps({"pr": pr, "head": head, "body_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()},
                     ensure_ascii=False, indent=1, sort_keys=False)
    return chunks(top, found)


def chunks(top, found):
    """The document as json.dumps writes it, one claim at a time. Every value of a claim is a string, an integer or
    null, so a claim is written field by field; a string is encoded once, however many claims repeat it (a claim
    holds its whole sentence, so a body that is one long sentence makes an output of hundreds of megabytes), and
    nothing is joined into one document, to keep the memory small."""
    yield (top[:-2] + ',\n "claims": ' + ("[" if found else "[]")).encode("utf-8")
    encoded = {}
    for number, claim in enumerate(found):
        fields = []
        for key, value in claim.items():
            if not isinstance(value, str):
                value_json = json.dumps(value).encode("utf-8")
            elif value in encoded:
                value_json = encoded[value]
            else:
                value_json = encoded[value] = json.dumps(value, ensure_ascii=False).encode("utf-8")
            fields.append(b'   "' + key.encode("utf-8") + b'": ' + value_json)
        yield (b",\n  {\n" if number else b"\n  {\n") + b",\n".join(fields) + b"\n  }"
    yield b"\n ]\n}\n" if found else b"\n}\n"


def main(argv):
    try:
        number, path, head = arguments(argv)
        text = read_body_file(path) if path is not None else None
        slug = repository()
        if number is not None:
            text, head = read_pull_request(number, slug)
        output = render(number, head, text, slug)
    except Refused as refused:
        print(refused, file=sys.stderr)
        return 1
    except GhFailed as failed:
        print(failed, file=sys.stderr)
        return 3
    if not write_output(output):
        # Python's own advice for a closed pipe: point stdout's descriptor at /dev/null, so the flush at shutdown
        # (which would fail again and print "Exception ignored") writes there.
        replacement = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(replacement, 1)
        finally:
            os.close(replacement)  # with stdout closed the open returns 1 itself: nothing flushes at shutdown then
        print(STDOUT_CLOSED, file=sys.stderr)
        return 4
    return 0


def write_output(chunks_of_output):
    """Writes the chunks to stdout; False when stdout can't be written (a reader that stopped, or no stdout)."""
    stream = getattr(sys.stdout, "buffer", None)  # None: stdout was not open when the script started
    if stream is None:
        return False
    try:
        for chunk in chunks_of_output:
            stream.write(chunk)
        stream.flush()
    except OSError:  # a closed pipe
        return False
    return True


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
