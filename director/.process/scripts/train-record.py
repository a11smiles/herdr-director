"""Read, render and write the train record kept in a train PR's description. Run through train-record.

Usage:
  train-record read <pr> [--json] [--out <file>]
  train-record render <json file> [--json] [--out <file>]
  train-record write <pr> <json file> --expect-sha256 <sha256 of the description read> [--json]

The record: the description ends with one hidden block, `<!-- train-record v1`, a newline, the record as JSON, a
newline and `-->`. The record is defined by train-record.schema.json beside this file (JSON Schema, draft 2020-12),
the one definition other scripts read. Keys, in that order, and nested the same way: train (the branch name, one
`git check-ref-format --branch` accepts: no control character, space, ~ ^ : ? * [ or \\, no `..` or `@{`, no component
that starts with `.` or ends with `.lock`, no leading `-` or `/`, no `//`, no trailing `/` or `.`; the schema holds the
same pattern, and a name that breaks it is refused like any other schema problem), base
and head (40 lowercase hex characters), included (in merge order: pr, head, issue, added_at, added_by_run, exemption
(a comment URL, `https://github.com/<owner>/<name>/issues/<n>#issuecomment-<id>` or `.../pull/<n>#...`, or
null), resolutions (a list of texts)), dropped (pr, head, reason: conflict, build, matrix, not-ready or exemption,
files, against_pr, run, at), runs (run, at, kind: build or matrix, head, result, commands (cmd, exit, seconds, log);
or at most one folded entry {"folded": <count>, "kind": "build", "from": <at>, "to": <at>}) and matrix (null, or rows
of id, start, end, seconds, result, note). Times are text and compare as text. A text can't be a lone surrogate (a
JSON escape such as \\ud800 that UTF-8 can't encode), and a number is finite and from -9007199254740991 to
9007199254740991 (2**53 - 1, the largest integer a JSON reader keeps exactly; the schema states it as `minimum` and
`maximum`, and an integer is never tested for finiteness, which no integer can fail; JSON has no NaN or Infinity, so a
file holding one is not JSON). This script checks every record it reads or writes with a checker in this file that
the tests hold to the schema file. The JSON is written with two-space indents, the keys in schema order and every `>`
as the escape `\\u003e` (the same value), so no `-->` ever occurs inside the block. A description with more than one
block is wrong. The block pattern is the one definition in train_record_block.py beside this file.

Project values come only from ../project.json beside this folder: `train.branchPrefix` (this task's key, optional)
and `repository.slug` ("<owner>/<name>"; read and required only by read and write). This script uses no default
branch, tracker, status, field or pool-environment value, and looks up no field or option ID. A run checks
`train.branchPrefix` first, before it reads `repository.slug` or loads set_status. Only a project.json with no
`train` key, or a `train` object with no `branchPrefix` key, turns the capability off: every command prints
`train-record: project.json has no train.branchPrefix; the train record is off.` and exits 0. A project.json that
isn't an object, a `train` that isn't an object and a `branchPrefix` that isn't text with a character other than
whitespace (null included) are bad config, exit 1. `train.branchPrefix` is the prefix of the record's `train` and of
the PR's head branch.

Files read: the <json file> and project.json are opened without waiting and must be regular files, and one over 1 MiB
(1,048,576 bytes) is refused; a path that isn't a regular file prints `<path> isn't a regular file`, exit 1. JSON
that nests too deep to parse is not JSON. The --out file is opened the same way.

Commands:
  read <pr>    Reads the description and saves the record (JSON, keys in schema order, two-space indents) to
               record.json in the run folder, and prints 8 lines, exit 0: `train-record: train: <train>`,
               `train-record: base: <sha>`, `train-record: head: <sha>`, `train-record: included: <n>`,
               `train-record: dropped: <n>`, `train-record: runs: <n>` (entries of the record's runs, a folded one
               included), `train-record: matrix rows: <n>` and the summary
               `train-record: read #<pr>; description sha256 <hex>; record saved <path>; description saved <path>`,
               the sha256 of the description's UTF-8 bytes being what write wants as --expect-sha256. With --json it
               prints the whole record instead, compact on one line (the product; no record.json is made), and the
               one line `train-record: read #<pr>; description sha256 <hex>; saved <path>` goes to stderr. A
               description with no block prints `train-record: no record in #<pr>; rebuild it` and a
               `description sha256 ... saved ...` line, exit 2. A head branch not under the prefix prints one line
               naming it, exit 2, with no record.
  render <json file>
               Builds the description for the record: the sections `## Included PRs`, `## Dropped PRs`, `## Runs`,
               `## Matrix timing — descending wall time` and `## Generated-text resolutions`, each a heading, a blank
               line, its lines or `none`, and a blank line; then the hidden block; no preamble and no added newline. It
               saves the description exactly to description.md in the run folder and never prints it. It prints 6
               lines, exit 0: `train-record: <section>: <n>` for Included PRs, Dropped PRs, Runs (the runs shown),
               Matrix timing and Generated-text resolutions, and the summary
               `train-record: rendered <n> characters, <n> lines; runs shown <n>, folded <n>; saved <path>` (lines are
               newline-separated; runs folded is the folded entry's count). With --json it prints one compact JSON
               object on one line instead, its keys in this order: `path` (of description.md), `characters`, `lines`,
               `sections` (a list of {"heading", "items"}, one per section, items as in the lines above),
               `runs_shown`, `runs_folded` and `description` (the full text). It makes no gh call.
  write <pr> <json file> --expect-sha256 <sha256>
               Replaces the description with the preamble followed by the same text render builds. It prints one
               line per section with its item count, the saved path and a summary (at most 40 lines; --json prints
               one JSON object with the same facts and the paths instead).

--out <file> (read and render) saves the product to that file instead of the run folder (read: the record; render:
the description, and then no run folder is made) and prints the same lines with its path in place of the default one.
With --json, render's `path` is that file, and read also saves the record there. A path is shell-quoted.

Rendering: included and dropped PRs are bullet lines in record order, a head shown as its first 12 characters;
`## Runs` lists the newest 24 runs, newest first by `at`, ties by `run`, then `<N> older runs not shown` when N is
more than 0 (N counts the folded entry's runs); the matrix is a table sorted by `seconds` descending, ties by `id`;
resolutions are `- #<pr>: <text>` per included PR. Text in the sections has whitespace runs made one space, `|`
written `\\|` and `<` written `&lt;`. No clock, locale or environment value enters the output: the same record
renders the same bytes.

Preamble (write): every byte of the current description before the first heading line, a line of `## Included PRs`
with up to three spaces before it and spaces or tabs after it (a trailing carriage return aside; four spaces, other
text after it, other case and `###` make a different line); with no such line, the bytes before the hidden block; with
neither, the whole description. A preamble that doesn't end with a newline gets one. Anything after the old block is
dropped. A preamble that holds a `<!-- train-record v1` marker, closed by a `-->` line or not and at the start of a line
or after prose, would leave a second block or a marker that the block pattern reads through to the new block's end, a
description `read` can't read: write refuses it with exit 3 and writes nothing.

Size: GitHub's limit is 65,536 characters; this script keeps the whole description (preamble, sections, block) to
60,000 characters, counted as Python `len` counts. While it is longer, the oldest build run (by `at`, then `run`;
matrix runs never) is folded into the first entry {"folded": N, "kind": "build", "from", "to"}, which is created
when there is none. write stores the folded record; render prints it. Still longer with no build run left: one line
naming the size, exit 2, nothing written.

write's steps: read the PR (1 gh call); a head branch or record `train` not under the prefix is exit 2; the text to
write equal to the current description prints `train-record: #<pr> already written` and exits 0 (checked before the
sha, so a rerun after an edit that landed succeeds); a current description whose sha256 isn't --expect-sha256 is
exit 2 with nothing written; then `gh pr edit <pr> -R <slug> --body-file <file>` (1 call) and a read-back (1 call)
that must equal what was written.

gh: every call goes through set_status.gh (the call path set_status.py uses); reads are one aliased GraphQL query
(`pr: pullRequest(number:) { body headRefName headRefOid }`). Most gh calls one run makes: 3 (write: read, edit,
read-back); read: 1; render: 0. A gh failure is a rate limit, whatever its case, when its message holds `rate limit`
or `rate-limit` (any run of spaces, tabs or hyphens between the words; so API rate limit exceeded and a secondary
rate limit too), `submitted too quickly`, `HTTP 429`, `Too Many Requests` or `RATE_LIMITED`; any other failure is a
plain gh failure.

Files: each read, write or render (without --out) makes a folder $TMPDIR/process/train-record/<run id>/, the run id
being <UTC yyyymmddThhmmssZ>-<pid>, holding body.md (read and write: the description read), record.json (read: the
record, unless --json or --out), input.json (write: a copy of the JSON file, made before the first gh call),
description.md (write: what it writes; render: the description it builds, unless --out) and gh-error.txt (a failed gh
call's message); their paths are printed, each shell-quoted (`shlex.quote`), so a path with a space can be pasted. Nothing
prints a log, diff or command output, and a gh message is shown as its first line cut to 200 characters. Every text
from outside in an error line (a record key, the record's train, a head branch, a gh message, a prefix, a slug, a file
name or path) has its whitespace runs made one space and `|` and `<` escaped, as the sections' text does, and is cut
to 200 characters, so each line is one physical line. Standard output is at most 40 lines in every run, whatever the
size of the record or the description; only the one JSON line of --json (read's record, render's description, write's
facts being indented) carries the whole product.

Exit codes: 0 done, nothing wrong (or the capability off, or already written); 1 bad arguments or config: a usage
error, an unreadable or invalid <json file>, a malformed --expect-sha256, a project.json that can't be read or has
no `repository.slug` when the prefix is set, a project.json or `train` that isn't an object, a blank or null
`branchPrefix`, a file that isn't regular or is over 1 MiB, an --out file that can't be written; 2 something an
agent must act on: no record (read), a description changed since it was read (write), a size over 60,000 after
folding, a `train` or head branch not under the prefix; 3 a gh call failed or returned the wrong shape (read-back
differing included, a lone surrogate in the reply included), a description whose block isn't valid JSON or valid by
the schema, two blocks, or (write) a marker before the heading, or a closed standard output (a reader that went away
before the product was written: one line on stderr when that is open, nothing on stdout); 75 rate limited: write
prints the saved input path and the exact `train-record write` rerun line first, each path shell-quoted, so a rerun
resumes; 130 (SIGINT; 129 and 143 for SIGHUP and SIGTERM) interrupted: one line, no traceback, the run's folder
removed.
"""
import datetime
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import stat
import sys
import tempfile
import types

SCRIPTS = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, SCRIPTS)  # python3 -I leaves this folder off
from train_record_block import RECORD_BLOCK, RECORD_MARKER  # noqa: E402  (the one definition of the block pattern)

from train_project import effective_project, project_file
LIMIT = 60000
SHOWN_RUNS = 24
MAX_LINES = 40
SHOWN = 200  # characters of one text from outside in an error line
MAX_NUMBER = (1 << 53) - 1  # a number is from -MAX_NUMBER to MAX_NUMBER; the schema's `maximum` and `minimum`
READ_LIMIT = 1 << 20  # bytes of a <json file> or project.json read at most
READ_FLAGS = os.O_RDONLY | os.O_NONBLOCK  # a FIFO with no writer opens at once, so it is refused, never waited on
WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NONBLOCK  # a FIFO with no reader fails at once (ENXIO)
OFF = "train-record: project.json has no train.branchPrefix; the train record is off."
USAGE = ("train-record: usage: train-record read <pr> [--json] [--out <file>] | "
         "render <json file> [--json] [--out <file>] | "
         "write <pr> <json file> --expect-sha256 <sha256 of the description read> [--json]")
OPTIONS = {"read": {"--out": True, "--json": False}, "render": {"--out": True, "--json": False},
           "write": {"--expect-sha256": True, "--json": False}}
SECTION_NAMES = ("Included PRs", "Dropped PRs", "Runs", "Matrix timing", "Generated-text resolutions")
# A name `git check-ref-format --branch` accepts, as far as a record's train goes: no control character, space, ~ ^ : ?
# * [ or \; no .. or @{; no component that starts with . or ends with .lock; no leading - or /, no //, no trailing / or
# . . The schema file holds the same pattern.
BRANCH_NAME = re.compile(r"^(?!-)(?!/)(?!\.)(?!.*(?:\.\.|@\{|//|/\.|\.lock(?:/|$)|[/.]$))[^\x00-\x20\x7f~^:?*\[\\]+$")
POSITIONALS = {"read": 1, "render": 1, "write": 2}
NUMBER = re.compile(r"[1-9][0-9]{0,8}")
SHA256 = re.compile(r"[0-9a-f]{64}")
SLUG = re.compile(r"[^/\s]+/[^/\s]+")
HEX40 = re.compile(r"[0-9a-f]{40}")
HEADING = re.compile(r"^ {0,3}## Included PRs[ \t]*\r?$", re.MULTILINE)
# A comment URL GitHub could issue: an owner of 1 to 39 letters, digits and hyphens that starts with a letter or digit,
# a repository of 1 to 100 letters, digits, dots, underscores and hyphens that isn't . or .., issues or pull, a number
# from 1 and a comment id from 1. The schema file holds the same pattern.
EXEMPTION = re.compile(r"https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/(?!\.{1,2}/)[A-Za-z0-9._-]{1,100}"
                       r"/(issues|pull)/[1-9][0-9]*#issuecomment-[1-9][0-9]*")
# gh failures that are a rate limit: the primary and secondary texts (gh_gate.py's), HTTP 429 and GraphQL's code.
RATE_LIMIT = re.compile(r"rate[ \t-]+limit|rate_limited|submitted too quickly|http 429|too many requests",
                        re.IGNORECASE)
QUERY = ("query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { "
         "pr: pullRequest(number: %d) { body headRefName headRefOid } } }")
MATRIX_TITLE = "## Matrix timing — descending wall time"
RUN_DIR = None


class Exit(Exception):
    """The run ends with this exit code after printing these lines."""

    def __init__(self, code, lines):
        Exception.__init__(self, lines)
        self.code, self.lines = code, lines


# ---- the record's checker (the schema file's rules, as code) ----

def sized(value):
    """True when `value` (an int or a finite float) is from -MAX_NUMBER to MAX_NUMBER."""
    return -MAX_NUMBER <= value <= MAX_NUMBER


def whole(value):
    return isinstance(value, int) and not isinstance(value, bool) and sized(value)


def numeric(value):
    """True for an int or float within sized(); only a float is tested for finiteness (math.isfinite overflows on an
    int that no float holds)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return (isinstance(value, int) or math.isfinite(value)) and sized(value)


def encodable(value):
    """True when `value` (a str) can be written as UTF-8: a lone surrogate, which a JSON escape can carry, can't."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def text(value, where, found):
    if not (isinstance(value, str) and value and encodable(value)):
        found.append("%s isn't a non-empty text" % where)


def branch(value, where, found):
    """A non-empty text that `git check-ref-format --branch` accepts."""
    before = len(found)
    text(value, where, found)
    if len(found) == before and not BRANCH_NAME.fullmatch(value):
        found.append("%s isn't a valid git branch name" % where)


def sha(value, where, found):
    if not (isinstance(value, str) and HEX40.fullmatch(value)):
        found.append("%s isn't 40 lowercase hex characters" % where)


def number(value, where, found):
    if not (whole(value) and value >= 1):
        found.append("%s isn't a whole number from 1" % where)


def maybe_number(value, where, found):
    if value is not None:
        number(value, where, found)


def note(value, where, found):
    if not (value is None or (isinstance(value, str) and encodable(value))):
        found.append("%s isn't text or null" % where)


def exemption(value, where, found):
    if not (value is None or (isinstance(value, str) and encodable(value) and EXEMPTION.fullmatch(value))):
        found.append("%s isn't a GitHub comment URL or null" % where)


def exit_code(value, where, found):
    if not whole(value):
        found.append("%s isn't a whole number" % where)


def seconds(value, where, found):
    if not (numeric(value) and value >= 0):
        found.append("%s isn't a number from 0" % where)


def folded_count(value, where, found):
    if not (whole(value) and value >= 1):
        found.append("%s isn't a whole number from 1" % where)


def choice(*names):
    def rule(value, where, found):
        if not (isinstance(value, str) and value in names):
            found.append("%s isn't one of %s" % (where, ", ".join(names)))
    return rule


def listing(rule):
    def check(value, where, found):
        if not isinstance(value, list):
            found.append("%s isn't a list" % where)
            return
        for index, item in enumerate(value):
            rule(item, "%s[%d]" % (where, index), found)
    return check


def optional_listing(rule):
    def check(value, where, found):
        if value is not None:
            listing(rule)(value, where, found)
    return check


def shape(spec):
    def check(value, where, found):
        if not isinstance(value, dict):
            found.append("%s isn't an object" % (where or "the record"))
            return
        for key, rule in spec.items():
            name = "%s.%s" % (where, key) if where else key
            if key in value:
                rule(value[key], name, found)
            else:
                found.append("%s is missing" % name)
        for key in value:
            if key not in spec:
                found.append("%s isn't a known key" % ("%s.%s" % (where, shown(key)) if where else shown(key)))
    return check


def run_or_folded(value, where, found):
    shape(FOLDED if isinstance(value, dict) and "folded" in value else RUN)(value, where, found)


def run_list(value, where, found):
    """A list of runs holding at most one folded entry."""
    listing(run_or_folded)(value, where, found)
    if isinstance(value, list) and len([item for item in value if isinstance(item, dict) and "folded" in item]) > 1:
        found.append("%s holds more than one folded entry" % where)


COMMAND = {"cmd": text, "exit": exit_code, "seconds": seconds, "log": text}
RUN = {"run": text, "at": text, "kind": choice("build", "matrix"), "head": sha, "result": text,
       "commands": listing(shape(COMMAND))}
FOLDED = {"folded": folded_count, "kind": choice("build"), "from": text, "to": text}
INCLUDED = {"pr": number, "head": sha, "issue": maybe_number, "added_at": text, "added_by_run": text,
            "exemption": exemption, "resolutions": listing(text)}
DROPPED = {"pr": number, "head": sha, "reason": choice("conflict", "build", "matrix", "not-ready", "exemption"),
           "files": listing(text), "against_pr": maybe_number, "run": text, "at": text}
ROW = {"id": text, "start": text, "end": text, "seconds": seconds, "result": text, "note": note}
RECORD = {"train": branch, "base": sha, "head": sha, "included": listing(shape(INCLUDED)),
          "dropped": listing(shape(DROPPED)), "runs": run_list,
          "matrix": optional_listing(shape(ROW))}


def problems(record):
    """Every way `record` breaks the schema, one text each (empty when it is valid)."""
    found = []
    shape(RECORD)(record, "", found)
    return found


def problem_lines(prefix, found):
    """The problems as lines, cut to MAX_LINES with a count of the rest."""
    lines = ["train-record: %s%s" % (prefix, item) for item in found]
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES - 1] + ["train-record: and %d more problems" % (len(found) - (MAX_LINES - 1))]
    return lines


def pick(value, spec):
    return {key: value[key] for key in spec}


def arrange(record):
    """A copy of a valid record with every object's keys in schema order."""
    arranged = pick(record, RECORD)
    arranged["included"] = [pick(item, INCLUDED) for item in record["included"]]
    arranged["dropped"] = [pick(item, DROPPED) for item in record["dropped"]]
    arranged["runs"] = [pick(run, FOLDED) if "folded" in run else
                        dict(pick(run, RUN), commands=[pick(c, COMMAND) for c in run["commands"]])
                        for run in record["runs"]]
    arranged["matrix"] = None if record["matrix"] is None else [pick(row, ROW) for row in record["matrix"]]
    return arranged


# ---- rendering ----

def clean(value):
    """Text for a human section: whitespace runs one space, `|` and `<` escaped."""
    return re.sub(r"\s+", " ", str(value)).strip().replace("|", "\\|").replace("<", "&lt;")


def shown(value):
    """One text from outside in an error line: cleaned like a section's text and cut to SHOWN characters."""
    return clean(value)[:SHOWN]


def or_none(value, wrap="%s"):
    return "none" if value is None else wrap % clean(value)


def section(title, lines):
    return "%s\n\n%s\n\n" % (title, "\n".join(lines) if lines else "none")


def sections(record):
    included = ["- #%d `%s` issue: %s, added %s by run %s, exemption: %s" % (
        i["pr"], i["head"][:12], or_none(i["issue"], "#%s"), clean(i["added_at"]), clean(i["added_by_run"]),
        or_none(i["exemption"])) for i in record["included"]]
    dropped = ["- #%d `%s` %s, at %s by run %s, files: %s, against: %s" % (
        d["pr"], d["head"][:12], d["reason"], clean(d["at"]), clean(d["run"]),
        clean(", ".join(d["files"])) if d["files"] else "none", or_none(d["against_pr"], "#%s")) for d in
        record["dropped"]]
    real = [run for run in record["runs"] if "folded" not in run]
    ordered = sorted(sorted(real, key=lambda run: run["run"]), key=lambda run: run["at"], reverse=True)
    older = len(ordered) - SHOWN_RUNS if len(ordered) > SHOWN_RUNS else 0
    older += sum(run["folded"] for run in record["runs"] if "folded" in run)
    runs = ["- %s %s %s `%s` %s, commands: %d" % (clean(run["run"]), clean(run["at"]), run["kind"], run["head"][:12],
                                                  clean(run["result"]), len(run["commands"]))
            for run in ordered[:SHOWN_RUNS]]
    if older:
        runs.append("%d older runs not shown" % older)
    rows = sorted(record["matrix"] or [], key=lambda row: (-row["seconds"], row["id"]))
    table = ["| id | seconds | start | end | result | note |", "| --- | ---: | --- | --- | --- | --- |"] + [
        "| %s | %s | %s | %s | %s | %s |" % (clean(r["id"]), json.dumps(r["seconds"]), clean(r["start"]),
                                              clean(r["end"]), clean(r["result"]), or_none(r["note"]))
        for r in rows] if rows else []
    resolutions = ["- #%d: %s" % (i["pr"], clean(text_)) for i in record["included"] for text_ in i["resolutions"]]
    return (section("## Included PRs", included) + section("## Dropped PRs", dropped) + section("## Runs", runs) +
            section(MATRIX_TITLE, table) + section("## Generated-text resolutions", resolutions))


def dump(record):
    return json.dumps(record, indent=2, ensure_ascii=False)


def block(record):
    """The hidden block; every `>` is the JSON escape \\u003e so `-->` never occurs inside."""
    return "%s\n%s\n-->" % (RECORD_MARKER, dump(record).replace(">", "\\u003e"))


def description(record, preamble):
    return preamble + sections(record) + block(record)


def fold(record, run):
    """Fold `run` into the record's folded entry (created first when there is none)."""
    entries = [item for item in record["runs"] if "folded" in item]
    entry = entries[0] if entries else {"folded": 0, "kind": "build", "from": run["at"], "to": run["at"]}
    entry["folded"] += 1
    entry["from"], entry["to"] = min(entry["from"], run["at"]), max(entry["to"], run["at"])
    record["runs"] = [entry] + [item for item in record["runs"] if item is not run and item is not entry]


def fit(record, preamble):
    """(record, description): the record folded, oldest build runs first, until the description is at most LIMIT."""
    record = arrange(record)
    while True:
        result = description(record, preamble)
        if len(result) <= LIMIT:
            return record, result
        builds = [run for run in record["runs"] if "folded" not in run and run["kind"] == "build"]
        if not builds:
            raise Exit(2, ["train-record: the description is %d characters after folding; the limit is %d; nothing "
                           "written." % (len(result), LIMIT)])
        fold(record, min(builds, key=lambda run: (run["at"], run["run"])))


def kept_text(body):
    """The text of the current description that write keeps: before the first heading, else before the block."""
    heading = HEADING.search(body)
    if heading:
        return body[:heading.start()]
    found = RECORD_BLOCK.search(body)
    return body[:found.start()] if found else body


def refuse_kept_block(kept, number_):
    """Exit 3 when the kept text holds the block's opening marker, closed or not: a closed one leaves two blocks, an
    unclosed one is read through to the new block's end by RECORD_BLOCK, which `read` then can't parse."""
    if RECORD_MARKER in kept:
        raise Exit(3, ["train-record: #%d's description holds a train-record block before its ## Included PRs "
                       "heading; nothing written." % number_])


def preamble_of(kept):
    """The kept text ending with a newline (or empty)."""
    return kept + "\n" if kept and not kept.endswith("\n") else kept


# ---- files, output and the run folder ----

def emit(data, err=False):
    """Write the bytes `data` to stdout (stderr when `err`) and flush. Stdout that can't take them (a reader that went
    away, a closed descriptor) ends the run: one line on stderr if that is still open, exit 3, stdout pointed at
    /dev/null so the interpreter's own flush at exit can't fail again. A stderr that can't take them is ignored: there
    is nowhere left to say so."""
    stream = sys.stderr if err else sys.stdout
    try:
        stream.buffer.write(data)
        stream.flush()
    except (OSError, ValueError, AttributeError) as error:
        if err:
            return
        null = None
        try:
            null = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null, sys.stdout.fileno())
        except (OSError, ValueError, AttributeError):
            pass  # stdout has no descriptor to point elsewhere; nothing is left to flush at exit
        finally:
            if null is not None:
                os.close(null)
        say(["train-record: can't write to standard output: %s" % shown(error)], err=True)
        raise SystemExit(3)


def say(lines, err=False):
    emit(("\n".join(lines) + "\n").encode("utf-8", "backslashreplace"), err)


def product(value):
    emit(value.encode("utf-8"))


def save(path, content):
    """Write `content` to `path` (UTF-8, no newline translation), opened without waiting and a regular file; the path,
    or exit 1."""
    try:
        with os.fdopen(os.open(path, WRITE_FLAGS, 0o666), "w", encoding="utf-8", newline="") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise Exit(1, ["train-record: %s isn't a regular file" % shown(path)])
            f.write(content)
    except OSError as error:
        raise Exit(1, ["train-record: can't write %s: %s" % (shown(path), shown(error))])
    return path


def run_folder():
    global RUN_DIR
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    RUN_DIR = os.path.join(tempfile.gettempdir(), "process", "train-record", "%s-%d" % (stamp, os.getpid()))
    try:
        os.makedirs(RUN_DIR, exist_ok=True)
    except OSError as error:
        raise Exit(1, ["train-record: can't make %s: %s" % (shown(RUN_DIR), shown(error))])
    return RUN_DIR


def interrupt(signal_number, frame):
    """The SIGINT, SIGTERM and SIGHUP handler: the run folder removed, one line, 128 plus the signal's number."""
    if RUN_DIR:
        shutil.rmtree(RUN_DIR, ignore_errors=True)
    say(["train-record: interrupted by %s" % signal.Signals(signal_number).name], err=True)
    raise SystemExit(128 + signal_number)


def install_interrupt():
    for number_ in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number_, interrupt)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# ---- arguments and the project ----

def arguments(argv):
    if not argv or argv[0] not in OPTIONS:
        raise Exit(1, [USAGE])
    command, rest = argv[0], list(argv[1:])
    options, positional = {}, []
    while rest:
        item = rest.pop(0)
        if not item.startswith("--"):
            positional.append(item)
            continue
        takes = OPTIONS[command].get(item)
        if takes is None or item in options or (takes and not rest):
            raise Exit(1, [USAGE])
        options[item] = rest.pop(0) if takes else True
    if len(positional) != POSITIONALS[command]:
        raise Exit(1, [USAGE])
    first = positional[0]
    if command != "render" and not NUMBER.fullmatch(first):
        raise Exit(1, [USAGE])
    expected = options.get("--expect-sha256")
    if command == "write" and not (expected and SHA256.fullmatch(expected)):
        raise Exit(1, [USAGE])
    return types.SimpleNamespace(command=command, pr=None if command == "render" else int(first),
                                 path=positional[-1] if command != "read" else None, out=options.get("--out"),
                                 sha=expected, as_json="--json" in options)


def read_file(path):
    """The UTF-8 text of the regular file at `path`, opened without waiting and read to READ_LIMIT bytes at most; or
    exit 1 naming the file."""
    try:
        with os.fdopen(os.open(path, READ_FLAGS), "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise Exit(1, ["train-record: %s isn't a regular file" % shown(path)])
            data = f.read(READ_LIMIT + 1)
        if len(data) > READ_LIMIT:
            raise Exit(1, ["train-record: %s is over %d bytes" % (shown(path), READ_LIMIT)])
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise Exit(1, ["train-record: can't read %s: %s" % (shown(path), shown(error))])


def not_json(word):
    """json.loads' NaN, Infinity and -Infinity, which aren't JSON: refused as a ValueError."""
    raise ValueError(word)


def parse(raw):
    """The JSON value in `raw`; a ValueError when it isn't JSON, holds NaN or Infinity, or nests too deep to parse."""
    try:
        return json.loads(raw, parse_constant=not_json)
    except RecursionError:
        raise ValueError("it nests too deep")


def project_object():
    """project.json's object, or exit 1."""
    path = "project.json"
    try:
        path = project_file()
        value = parse(read_file(path))
    except ValueError as error:
        raise Exit(1, ["train-record: can't read %s: %s" % (shown(path),shown(error))])
    if not isinstance(value, dict):
        raise Exit(1, ["train-record: project.json isn't a JSON object."])
    return value


def train_prefix(project):
    """train.branchPrefix, or None when the capability is off (no `train` key, or no `branchPrefix` key in it)."""
    if "train" not in project:
        return None
    train = project["train"]
    if not isinstance(train, dict):
        raise Exit(1, ["train-record: train in project.json isn't an object."])
    if "branchPrefix" not in train:
        return None
    prefix = train["branchPrefix"]
    if not (isinstance(prefix, str) and prefix.strip()):
        raise Exit(1, ["train-record: train.branchPrefix in project.json isn't a non-empty text."])
    return prefix


def read_project():
    """(project.json's object, train.branchPrefix or None)."""
    project = effective_project(project_object())
    return project, train_prefix(project)


def repository_slug(project):
    repository = project.get("repository")
    slug = repository.get("slug") if isinstance(repository, dict) else None
    if not (isinstance(slug, str) and SLUG.fullmatch(slug)):
        raise Exit(1, ["train-record: project.json has no repository.slug."])
    return slug


def load_record(path):
    """(the valid record, the file's text), or exit 1 naming each problem."""
    name = os.path.basename(path)
    raw = read_file(path)
    try:
        record = parse(raw)
    except ValueError:
        raise Exit(1, ["train-record: %s isn't JSON" % shown(name)])
    found = problems(record)
    if found:
        raise Exit(1, problem_lines(shown(name) + ": ", found))
    return record, raw


# ---- gh ----

def gh_exit(failure, rate_lines):
    """The Exit for a set_status.Failure: 75 with `rate_lines` for a rate limit, else 3 with the message's first line."""
    message = str(failure)
    path = save(os.path.join(RUN_DIR, "gh-error.txt"), message)
    if RATE_LIMIT.search(message):
        return Exit(75, rate_lines)
    return Exit(3, ["train-record: " + shown((message.splitlines() or ["gh failed"])[0]),
                    "train-record: gh message saved: " + shlex.quote(path)])


def github():
    sys.path.insert(0, SCRIPTS)
    import gh_process
    return gh_process


def fetch(slug, number_, rate_lines):
    """{"body", "headRefName"} of the PR: one GraphQL query through set_status.gh."""
    set_status = github()
    owner, name = slug.split("/", 1)
    try:
        value = set_status.gh("api", "graphql", "-f", "query=" + QUERY % number_, "-f", "owner=" + owner,
                              "-f", "name=" + name)
    except set_status.Failure as failure:
        raise gh_exit(failure, rate_lines)
    try:
        found = value["data"]["repository"]["pr"]
    except (KeyError, TypeError):
        raise Exit(3, ["train-record: gh api graphql returned no pull request data."])
    if found is None:
        raise Exit(3, ["train-record: no pull request #%d in %s." % (number_, shown(slug))])
    if not well_shaped(found):
        raise Exit(3, ["train-record: gh api graphql returned a pull request of the wrong shape."])
    return {"body": found["body"] or "", "headRefName": found["headRefName"]}


def well_shaped(found):
    """True for a pull request object whose head branch and description (or null) are texts UTF-8 can hold."""
    if not isinstance(found, dict):
        return False
    body, branch = found.get("body"), found.get("headRefName")
    return (isinstance(branch, str) and (body is None or isinstance(body, str)) and encodable(branch) and
            encodable(body or ""))


def edit(slug, number_, path, rate_lines):
    set_status = github()
    try:
        set_status.gh("pr", "edit", str(number_), "-R", slug, "--body-file", path, parse=False)
    except set_status.Failure as failure:
        raise gh_exit(failure, rate_lines)


def check_branch(pr, number_, prefix, tail=""):
    if not pr["headRefName"].startswith(prefix):
        raise Exit(2, ["train-record: #%d's head branch %s isn't under train.branchPrefix %s%s." % (
            number_, shown(pr["headRefName"]), shown(prefix), tail)])


# ---- the commands ----

def block_text(body, number_, saved):
    """The JSON text of the description's one block: exit 2 (with `saved`) when there is none, 3 when there are two."""
    found = list(RECORD_BLOCK.finditer(body))
    if not found:
        raise Exit(2, ["train-record: no record in #%d; rebuild it" % number_, saved])
    if len(found) > 1:
        raise Exit(3, ["train-record: #%d holds %d train-record blocks." % (number_, len(found))])
    return found[0].group(1)


def block_record(block_json, number_):
    """The value of a block's JSON text, or exit 3."""
    try:
        return parse(block_json)
    except ValueError:
        raise Exit(3, ["train-record: #%d's train-record block isn't JSON." % number_])


def check_block(record, number_):
    """Exit 3 naming each way the block's record breaks the schema."""
    found = problems(record)
    if found:
        raise Exit(3, problem_lines("#%d's block: " % number_, found))


def target(args, name):
    """Where the product goes: the --out file, else `name` in the run folder."""
    return args.out if args.out is not None else os.path.join(RUN_DIR, name)


def print_record(args, record, sha_text, body_path):
    """read's product. By default the record is saved (record.json in the run folder, or the --out file) and stdout
    gets one line per item and a summary. With --json the whole record is one compact JSON line on stdout (also saved
    to the --out file when there is one) and the sha line goes to stderr."""
    arranged = arrange(record)
    result = dump(arranged) + "\n"
    if args.as_json:
        if args.out is not None:
            save(args.out, result)
        product(json.dumps(arranged, separators=(",", ":")) + "\n")
        say(["train-record: read #%d; description sha256 %s; saved %s" % (args.pr, sha_text, shlex.quote(body_path))],
            err=True)
        return
    path = save(target(args, "record.json"), result)
    say(["train-record: train: " + shown(arranged["train"]), "train-record: base: " + arranged["base"],
         "train-record: head: " + arranged["head"], "train-record: included: %d" % len(arranged["included"]),
         "train-record: dropped: %d" % len(arranged["dropped"]), "train-record: runs: %d" % len(arranged["runs"]),
         "train-record: matrix rows: %d" % len(arranged["matrix"] or []),
         "train-record: read #%d; description sha256 %s; record saved %s; description saved %s" % (
             args.pr, sha_text, shlex.quote(path), shlex.quote(body_path))])


def read_command(args, project, prefix):
    slug = repository_slug(project)
    folder = run_folder()
    pr = fetch(slug, args.pr, ["train-record: rate limited; rerun: train-record read %d" % args.pr])
    sha_text = digest(pr["body"])
    body_path = save(os.path.join(folder, "body.md"), pr["body"])
    check_branch(pr, args.pr, prefix)
    saved = "train-record: description sha256 %s; saved %s" % (sha_text, shlex.quote(body_path))
    record = block_record(block_text(pr["body"], args.pr, saved), args.pr)
    check_block(record, args.pr)
    print_record(args, record, sha_text, body_path)
    return 0


def tally(record):
    """The counts of a record: included, dropped, real runs, runs shown, folded runs, matrix rows, resolutions."""
    runs = len([run for run in record["runs"] if "folded" not in run])
    return types.SimpleNamespace(
        included=len(record["included"]), dropped=len(record["dropped"]), runs=runs, shown=min(runs, SHOWN_RUNS),
        folded=sum(run["folded"] for run in record["runs"] if "folded" in run), matrix=len(record["matrix"] or []),
        resolutions=sum(len(item["resolutions"]) for item in record["included"]))


def report_render(args, record, result, path):
    """render's product: the description is saved to `path`; stdout gets one line per section and a summary, or with
    --json one compact JSON line holding the detail and the whole description."""
    counts = tally(record)
    items = (counts.included, counts.dropped, counts.shown, counts.matrix, counts.resolutions)
    lines = result.count("\n") + (0 if result.endswith("\n") else 1)
    if args.as_json:
        say([json.dumps({"path": path, "characters": len(result), "lines": lines,
                         "sections": [{"heading": name, "items": count} for name, count in zip(SECTION_NAMES, items)],
                         "runs_shown": counts.shown, "runs_folded": counts.folded, "description": result},
                        separators=(",", ":"))])
    else:
        say(["train-record: %s: %d" % (name, count) for name, count in zip(SECTION_NAMES, items)] +
            ["train-record: rendered %d characters, %d lines; runs shown %d, folded %d; saved %s" % (
                len(result), lines, counts.shown, counts.folded, shlex.quote(path))])


def render_command(args, project, prefix):
    record, raw = load_record(args.path)
    record, result = fit(record, "")
    if args.out is None:
        run_folder()
    report_render(args, record, result, save(target(args, "description.md"), result))
    return 0


def check_record_prefix(record, prefix):
    """Exit 2 when the record's `train` isn't under the prefix."""
    if not record["train"].startswith(prefix):
        raise Exit(2, ["train-record: the record's train %s isn't under train.branchPrefix %s; nothing written." % (
            shown(record["train"]), shown(prefix))])


def rerun_lines(args, saved_input):
    """The lines a rate limit prints: the saved input and the exact write rerun."""
    path = shlex.quote(saved_input)
    return ["train-record: rate limited; input saved: %s" % path,
            "train-record: rerun: train-record write %d %s --expect-sha256 %s" % (args.pr, path, args.sha)]


def settle(args, body, result):
    """Exit 0 when `result` is already the description; exit 2 when the description isn't the one that was read."""
    if body == result:
        raise Exit(0, ["train-record: #%d already written." % args.pr])
    if digest(body) != args.sha:
        raise Exit(2, ["train-record: #%d's description changed since it was read; nothing written." % args.pr])


def confirm_written(slug, args, result, description_path, rate):
    """Exit 3 when reading the description back doesn't give `result`."""
    if fetch(slug, args.pr, rate)["body"] != result:
        raise Exit(3, ["train-record: #%d's description read back differs from what was written." % args.pr,
                       "train-record: what was written is saved: " + shlex.quote(description_path)])


def report_write(args, record, result, paths):
    """write's summary: one line per section and the saved path, or one JSON object with the same facts."""
    counts = tally(record)
    if args.as_json:
        say([json.dumps({"pr": args.pr, "result": "written", "characters": len(result), "included": counts.included,
                         "dropped": counts.dropped, "runs": counts.runs, "folded": counts.folded,
                         "matrix": counts.matrix, "input": paths["input"], "body": paths["body"],
                         "description": paths["description"]}, indent=2)])
    else:
        say(["train-record: Included PRs: %d" % counts.included, "train-record: Dropped PRs: %d" % counts.dropped,
             "train-record: Runs: %d (%d folded)" % (counts.runs, counts.folded),
             "train-record: Matrix rows: %d" % counts.matrix,
             "train-record: description saved: " + shlex.quote(paths["description"]),
             "train-record: wrote #%d (%d characters)" % (args.pr, len(result))])


def write_command(args, project, prefix):
    record, raw = load_record(args.path)
    check_record_prefix(record, prefix)
    slug = repository_slug(project)
    folder = run_folder()
    saved_input = save(os.path.join(folder, "input.json"), raw)
    rate = rerun_lines(args, saved_input)
    pr = fetch(slug, args.pr, rate)
    body_path = save(os.path.join(folder, "body.md"), pr["body"])
    check_branch(pr, args.pr, prefix, "; nothing written")
    kept = kept_text(pr["body"])
    refuse_kept_block(kept, args.pr)
    record, result = fit(record, preamble_of(kept))
    settle(args, pr["body"], result)
    description_path = save(os.path.join(folder, "description.md"), result)
    edit(slug, args.pr, description_path, rate)
    confirm_written(slug, args, result, description_path, rate)
    report_write(args, record, result, {"input": saved_input, "body": body_path, "description": description_path})
    return 0


COMMANDS = {"read": read_command, "render": render_command, "write": write_command}


def main(argv):
    install_interrupt()
    try:
        args = arguments(argv)
        project, prefix = read_project()
        if prefix is None:
            raise Exit(0, [OFF])
        return COMMANDS[args.command](args, project, prefix)
    except Exit as stop:
        say(stop.lines)
        return stop.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
