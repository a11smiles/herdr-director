"""Acceptance criteria as checkboxes that only QA ticks. Run through the `criteria` wrapper beside it (or `python3 -I -B criteria.py`).

A task's criteria are the `- [ ] <n>. <text>` lines under its `### Acceptance criteria` heading. Only QA ticks or unticks
a box, and only through `tick` or `untick`, which also record who ticked, the evidence and a hash of the criterion's
text in one `<!-- criteria-ledger {...} -->` line at the end of the body. A box typed into the body by hand has no ledger
entry, so `check` refuses it. The rule for who edits a box is stated once, in definitions/definition-of-complete.md
("Who edits the criteria boxes"); the text here only enforces it.

Commands (exit codes: 0 done, 1 bad arguments, 2 refused, 3 a gh call failed):
  check <issue>                          every criterion ticked by QA, else each problem is printed (set-status.sh
                                         runs the same check before it sets Complete)
  apply-qa <issue> <QA report JSON> --by qa-analyst
                                         record QA evidence for the exact current criteria in one update
  tick <issue> <n> --by <role> --evidence <text>
                                         QA only; a tick without evidence is refused
  untick <issue> <n> --by <role>         QA only; the criterion counts as unvalidated again
  accept <issue> <acceptance report JSON> --by requirement-acceptance
                                         a REQUIREMENT's criteria: tick each criterion the signed acceptance verdict calls
                                         satisfied, with its citation as evidence (the verifying reviewer's verdict is the
                                         only authority; QA never ticks a Requirement and the reviewer never ticks a Task)
  refresh <issue>                        clear the tick of each criterion whose text changed after QA ticked it, and
                                         name it for QA to validate again (the business analyst runs it after editing)
  edit-check <old-file> <new-file> --by <role>
                                         refuse an edit by `role` that changes a box it may not change
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

QA = "qa-analyst"
ACCEPTOR = "requirement-acceptance"  # the hosted review that verifies a Requirement after every one of its Tasks landed
HEADING = re.compile(r"^###\s+Acceptance criteria\s*$")
ANY_HEADING = re.compile(r"^###\s")
CRITERION = re.compile(r"^- \[([ xX])\] (\d+)\. (.*)$")
# A line that looks like a list item or a box but isn't a well-formed criterion: it could hide one from the check.
LIST_LIKE = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]|\[[ xX]?\])")
NUMBER = re.compile(r"[0-9]+")  # an issue or criterion number: ASCII digits only
LEDGER = re.compile(r"^<!-- criteria-ledger (\{.*\}) -->$")
LEDGER_LINE = "<!-- criteria-ledger %s -->"
ONLY_QA = "only QA ticks or unticks a criterion box (definitions/definition-of-complete.md, \"Who edits the criteria boxes\")"
DEBT_CONJUNCTION = r"\band\b"
OUTCOME_START = r"\bthen\b"


class Refusal(Exception):
    """A change the rules refuse."""


def text_hash(text):
    """A short hash of a criterion's text with its whitespace collapsed, so a re-wrap isn't a change."""
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()[:12]


def shown(text):
    """`text` with each unprintable character written as its escape, so a hostile body can't reach a terminal."""
    return "".join(char if char.isprintable() else repr(char)[1:-1] for char in str(text))


def newline(body):
    """The body's own line ending: CRLF when it has one, else LF."""
    return "\r\n" if "\r\n" in (body or "") else "\n"


def section_lines(lines):
    """Each (index, line) of the Acceptance criteria section, its heading and the next heading left out."""
    inside = False
    for index, line in enumerate(lines):
        if HEADING.match(line):
            inside = True
        elif inside and ANY_HEADING.match(line):
            inside = False
        elif inside:
            yield index, line


def criterion_lines(lines):
    """The (index, number, text, ticked) of each criterion line in the Acceptance criteria section."""
    found = []
    for index, line in section_lines(lines):
        match = CRITERION.match(line)
        if match:
            found.append((index, int(match.group(2)), match.group(3).strip(), match.group(1) != " "))
    return found


def malformed(body):
    """Each line of the Acceptance criteria section that looks like a list item or a box but isn't a well-formed
    criterion (`- [ ] <n>. <text>`): QA's F1, a reformatted criterion that the check would otherwise never see."""
    return [line for _, line in section_lines((body or "").splitlines())
            if LIST_LIKE.match(line) and not CRITERION.match(line)]


def parse(body):
    """Each criterion as {number, text, ticked}, in order."""
    return [{"number": number, "text": text, "ticked": ticked}
            for _, number, text, ticked in criterion_lines((body or "").splitlines())]


def debt_items_refusal(spec, issue):
    tasks = spec.get("tasks")
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 10:
        return "one debt outcome must fit one to ten direct Tasks"
    titles = set()
    for position, row in enumerate([spec.get("requirement"), *tasks]):
        # A Task may name the earlier Tasks of this list that block it: `after`, their positions counted from 1.
        after = row.get("after") if isinstance(row, dict) else None
        if after is not None and (not position or not isinstance(after, list) or len(set(map(repr, after))) != len(after)
                                  or any(type(n) != int or not 1 <= n < position for n in after)):
            return "a debt Task's after must list distinct earlier Tasks of the filing by position"
        if (not isinstance(row, dict) or set(row) - {"after"} != {"title", "body"} or
                any(not isinstance(row[key], str) or not row[key].strip() for key in ("title", "body")) or
                row["title"] in titles or "\n" in row["title"] or len(row["title"]) > 256):
            return "each debt item needs a distinct title and a project-formatted body"
        criteria = parse(row["body"])
        if len(criteria) != 1 or criteria[0]["number"] != 1 or criteria[0]["ticked"]:
            return "each filed debt item must have one unchecked observable criterion"
        outcome = re.split(OUTCOME_START, criteria[0]["text"], maxsplit=1, flags=re.IGNORECASE)[-1]
        if any(re.search(DEBT_CONJUNCTION, text, re.IGNORECASE) for text in (row["title"], outcome)):
            return "split compounded debt outcomes before filing"
        titles.add(row["title"])
    if issue is not None and not re.search(r"(?<!\w)#" + str(issue) + r"\b", spec["requirement"]["body"]):
        return "debt Requirement must cite the source Task"
    return None


def raw_ledger(body):
    """The ledger line's whole JSON object; empty when the body has none, or it isn't JSON or nests too deep to read."""
    for line in reversed((body or "").splitlines()):
        match = LEDGER.match(line.strip())
        if match:
            try:
                value = json.loads(match.group(1))
            except (ValueError, RecursionError):
                return {}
            return value if isinstance(value, dict) else {}
    return {}


def ledger(body):
    """The ledger's entries, {"<n>": {by, evidence, hash}}; the keys that start with _ are the ledger's own."""
    return {key: value for key, value in raw_ledger(body).items() if not key.startswith("_")}


def recorded_numbers(body):
    """The criterion numbers the task had when QA last ticked, unticked or refreshed it (the ledger's _numbers)."""
    found = raw_ledger(body).get("_numbers")
    return [n for n in found if type(n) is int] if isinstance(found, list) else []


def with_ledger(body, entries, numbers=None):
    """The body with its ledger line replaced by `entries` and the criterion `numbers` (dropped when there are neither),
    keeping the body's own line endings."""
    nl = newline(body)
    lines = [line for line in (body or "").splitlines() if not LEDGER.match(line.strip())]
    while lines and not lines[-1].strip():
        lines.pop()
    record = dict(entries, _numbers=sorted(numbers)) if numbers else dict(entries)
    if record:
        lines += ["", LEDGER_LINE % json.dumps(record, sort_keys=True)]
    return nl.join(lines) + nl


def current_numbers(body):
    return [c["number"] for c in parse(body)]


def problems(body, *, require_ticked=True):
    """Each reason the task's criteria don't yet hold Complete: none found, a criterion missing or mangled, an unticked
    one, or a tick QA didn't make."""
    found = parse(body)
    out = ["line %s isn't a well-formed criterion (`- [ ] <n>. <text>`): the check can't see it" % shown(line.strip())
           for line in malformed(body)]
    if not found:
        return ["no checkbox criteria: the task has no `- [ ] <n>. ...` criteria under its Acceptance criteria heading"] + out
    entries = ledger(body)
    out += ["criterion %d is missing: it was in the task when QA last ticked and is gone (QA confirms the change with "
            "criteria refresh)" % number for number in recorded_numbers(body) if number not in current_numbers(body)]
    for criterion in found:
        number, entry = criterion["number"], entries.get(str(criterion["number"]))
        if not criterion["ticked"]:
            if require_ticked:
                out.append("criterion %d isn't ticked: QA hasn't validated it" % number)
        elif not isinstance(entry, dict):
            out.append("criterion %d is ticked but QA didn't record it (QA ticks with criteria tick; %s)"
                       % (number, ONLY_QA))
        elif entry.get("by") != QA:
            out.append("criterion %d was ticked by %s, not QA (%s)" % (number, shown(entry.get("by")), ONLY_QA))
        elif entry.get("hash") != text_hash(criterion["text"]):
            out.append("criterion %d changed after QA ticked it: QA must validate it again" % number)
    return out


REQUIREMENT_LINE = re.compile(r"^- \[([ xX])\] (?:(\d+)\. )?(\S.*)$")


def requirement_criteria(body):
    """A REQUIREMENT's criteria as (line index, number, text, ticked): each `- [ ] ...` line under its Acceptance criteria
    heading, written with a number (`- [ ] 1. text`) or without one (`- [ ] text`). The number is the criterion's place in
    the list, one to n, whatever the line says, so a Requirement written either way is read the same and no line is ever
    renumbered or reworded; `text` is what follows the box (and the number, when there is one)."""
    found = []
    for index, line in section_lines((body or "").splitlines()):
        match = REQUIREMENT_LINE.match(line)
        if match:
            found.append((index, len(found) + 1, match.group(3).strip(), match.group(1) != " "))
    return found


def requirement_parse(body):
    """Each Requirement criterion as {number, text, ticked}, in order."""
    return [{"number": number, "text": text, "ticked": ticked} for _, number, text, ticked in requirement_criteria(body)]


def requirement_problems(body):
    """Each reason a REQUIREMENT's criteria aren't all ticked by its acceptance review: none found, a criterion missing, an
    unticked one, or a tick that the acceptance review didn't record. The same rules as `problems`, with ACCEPTOR the
    one role whose tick counts."""
    found = requirement_parse(body)
    if not found:
        return ["no checkbox criteria: the Requirement has no `- [ ] ...` criteria under its Acceptance criteria heading"]
    entries, out = ledger(body), []
    for criterion in found:
        number, entry = criterion["number"], entries.get(str(criterion["number"]))
        if not criterion["ticked"]:
            out.append("criterion %d isn't ticked: its acceptance review hasn't found it satisfied" % number)
        elif not isinstance(entry, dict) or entry.get("by") != ACCEPTOR:
            out.append("criterion %d is ticked but not by the acceptance review (only %s ticks a Requirement)" % (number, ACCEPTOR))
        elif entry.get("hash") != text_hash(criterion["text"]):
            out.append("criterion %d changed after it was ticked: the acceptance review must verify it again" % number)
    return out


def set_requirement_box(body, index, ticked):
    """The body with the box on line `index` set, the rest of the line untouched."""
    lines = (body or "").splitlines()
    lines[index] = "- [%s]%s" % ("x" if ticked else " ", lines[index][5:])
    return newline(body).join(lines) + newline(body)


def accept(body, report):
    """(the Requirement body with each criterion the acceptance `report` calls satisfied ticked and recorded, the numbers
    ticked). `report` is {"criteria": [{"number", "verdict", "citation"}, ...]} covering every criterion in order; a
    Refusal when it doesn't, or a satisfied criterion has no citation. A criterion not satisfied is left as it is, and one
    ticked earlier whose verdict is no longer satisfied is unticked. Only the box changes: no line is renumbered or reworded."""
    current = requirement_criteria(body)
    rows = report.get("criteria") if isinstance(report, dict) else None
    if (not current or not isinstance(rows, list) or [r.get("number") if isinstance(r, dict) else None for r in rows]
            != [c[1] for c in current]):
        raise Refusal("the acceptance report must cover every written criterion of the Requirement, in order")
    entries, fresh, ticked = ledger(body), body, []
    for (index, number, text, was), row in zip(current, rows):
        if row.get("verdict") == "satisfied":
            citation = row.get("citation")
            if not isinstance(citation, str) or not citation.strip():
                raise Refusal("a satisfied criterion needs the file, test or PR that shows it (criterion %d)" % number)
            entries[str(number)] = {"by": ACCEPTOR, "evidence": citation.strip(), "hash": text_hash(text)}
            fresh = set_requirement_box(fresh, index, True)
            ticked.append(number)
        elif was:
            entries.pop(str(number), None)
            fresh = set_requirement_box(fresh, index, False)
    return with_ledger(fresh, entries, [c[1] for c in current]), ticked


def set_box(body, number, ticked):
    """The body with criterion `number`'s box set; a Refusal when the task has no such criterion."""
    lines = (body or "").splitlines()
    for index, n, _, _ in criterion_lines(lines):
        if n == number:
            line = lines[index]
            lines[index] = "- [%s]%s" % ("x" if ticked else " ", line[5:])
            return newline(body).join(lines) + newline(body)
    raise Refusal("the task has no criterion %d" % number)


def tick(body, number, by, evidence):
    """The body with criterion `number` ticked and recorded; a Refusal unless QA ticks, with evidence."""
    if by != QA:
        raise Refusal("%s may not tick: %s" % (by, ONLY_QA))
    if not (evidence or "").strip():
        raise Refusal("a tick needs evidence: the test, command or file:line that shows the criterion met")
    text = next((c["text"] for c in parse(body) if c["number"] == number), None)
    if text is None:
        raise Refusal("the task has no criterion %d" % number)
    entries = ledger(body)
    entries[str(number)] = {"by": by, "evidence": evidence.strip(), "hash": text_hash(text)}
    return with_ledger(set_box(body, number, True), entries, current_numbers(body))


def untick(body, number, by):
    """The body with criterion `number` unticked and its record dropped; a Refusal unless QA unticks."""
    if by != QA:
        raise Refusal("%s may not untick: %s" % (by, ONLY_QA))
    entries = ledger(body)
    entries.pop(str(number), None)
    return with_ledger(set_box(body, number, False), entries, current_numbers(body))


def refresh(body):
    """(the body with the tick of each changed criterion cleared and the ledger's criterion numbers brought up to date,
    the lines that flag a change for QA): a criterion whose text changed after QA ticked it, or one that was removed."""
    entries, flagged, fresh = ledger(body), [], body
    for criterion in parse(body):
        entry = entries.get(str(criterion["number"]))
        if criterion["ticked"] and isinstance(entry, dict) and entry.get("hash") != text_hash(criterion["text"]):
            fresh = set_box(fresh, criterion["number"], False)
            entries.pop(str(criterion["number"]))
            flagged.append("criterion %d changed after QA ticked it; QA must validate it again" % criterion["number"])
    for number in recorded_numbers(body):
        if number not in current_numbers(body):
            entries.pop(str(number), None)
            flagged.append("criterion %d was removed; QA must confirm the task's criteria again" % number)
    return (with_ledger(fresh, entries, current_numbers(body)), flagged) if flagged else (body, [])


def edit_problems(old_body, new_body, by):
    """Each box `by` changed that it may not: anyone but QA changing a box, or QA ticking one it didn't record."""
    before = {c["number"]: c["ticked"] for c in parse(old_body)}
    after, entries, out = {c["number"]: c["ticked"] for c in parse(new_body)}, ledger(new_body), []
    for number in sorted(set(before) | set(after)):
        if before.get(number) == after.get(number):
            continue
        if by != QA:
            out.append("%s changed the box of criterion %d: %s" % (shown(by), number, ONLY_QA))
        elif after.get(number) and not isinstance(entries.get(str(number)), dict):
            out.append("criterion %d was ticked without a QA record: use criteria tick" % number)
    return out


def read_slug():
    """Read repository.slug from this command's selected project."""
    scripts = os.path.dirname(os.path.realpath(__file__))
    sys.path.insert(0,scripts)
    from train_project import project_file
    path = project_file(scripts)
    with open(path, encoding="utf-8") as f:
        return json.load(f)["repository"]["slug"]


def gh(*args):
    """gh's stdout; a RuntimeError when it can't run or exits non-zero."""
    try:
        done = subprocess.run(["gh", *args], capture_output=True, text=True)
    except OSError as error:
        raise RuntimeError("can't run gh: %s" % error)
    if done.returncode != 0:
        raise RuntimeError("gh %s failed (exit %d): %s" % (" ".join(args[:2]), done.returncode, done.stderr.strip()))
    return done.stdout


def issue_body(number):
    return json.loads(gh("api", "repos/%s/issues/%s" % (read_slug(), number))).get("body") or ""


def write_body(number, body, expected):
    """Replace the issue's body with `body`, unless it is no longer `expected` (the body `body` was made from): then
    someone edited it meanwhile, a Refusal, and nothing is written (QA's F7)."""
    if issue_body(number) != expected:
        raise Refusal("#%s changed while this update was made; nothing was written, run it again" % number)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "body.md")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(body)
        gh("issue", "edit", str(number), "--repo", read_slug(), "--body-file", path)


def flag_issue(number, lines):
    """Comment on the issue that QA must validate again (criterion 9): the business analyst changed a ticked criterion."""
    gh("issue", "comment", str(number), "--repo", read_slug(), "--body",
       "QA re-validation needed (criteria refresh): " + "; ".join(lines) + ".")


def option(args, name):
    """The value after --name in args, or None."""
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else None


USAGE = ("usage: criteria.py check <issue> | tick <issue> <n> --by <role> --evidence <text> | untick <issue> <n> --by "
         "<role> | apply-qa <issue> <report-file> --by qa-analyst | accept <issue> <report-file> --by requirement-acceptance | refresh <issue> | edit-check <old-file> <new-file> --by <role>")


def numbers_ok(args, *places):
    """Whether each of `places` in args is a whole number in ASCII digits (QA's F5): checked before any gh call."""
    return all(len(args) > place and NUMBER.fullmatch(args[place]) for place in places)


def run(args):
    command = args[0] if args else ""
    if command=="apply-qa" and len(args)==5 and args[3]=="--by" and numbers_ok(args,1):
        if args[4]!=QA:
            raise Refusal(ONLY_QA)
        with open(args[2],encoding="utf-8") as stream:
            report = json.load(stream)
        if (not isinstance(report, dict) or type(report.get("issue")) is not int
                or report["issue"] != int(args[1]) or not isinstance(report.get("head"), str)
                or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", report["head"])
                or not isinstance(report.get("criteria"), list)):
            raise Refusal("QA report must identify the task, the reviewed commit and its criteria")
        for entry in report["criteria"]:
            if (not isinstance(entry, dict) or not isinstance(entry.get("criterion"), str)
                    or not isinstance(entry.get("evidence"), str)):
                raise Refusal("QA report entries must contain criterion and evidence text")
        body = issue_body(args[1])
        current = parse(body)
        if (not current or len({c["number"] for c in current})!=len(current)
                or [c["text"] for c in current]!=[r["criterion"] for r in report["criteria"]]):
            raise Refusal("current criteria differ from the QA report")
        fresh = body
        for row,signed in zip(current,report["criteria"]):
            evidence = signed["evidence"].strip()
            if not evidence:
                raise Refusal("QA evidence missing")
            fresh = tick(fresh,row["number"],QA,report["head"]+" "+evidence)
        if problems(fresh):
            raise Refusal("QA report did not satisfy the criteria ledger")
        if fresh!=body:
            write_body(args[1],fresh,body)
        if issue_body(args[1])!=fresh:
            raise Refusal("QA ledger differs after readback")
        return 0
    if command == "accept" and len(args) == 5 and args[3] == "--by" and numbers_ok(args, 1):
        if args[4] != ACCEPTOR:
            raise Refusal("only %s ticks a Requirement's criteria" % ACCEPTOR)
        with open(args[2], encoding="utf-8") as stream:
            report = json.load(stream)
        body = issue_body(args[1])
        fresh, _ = accept(body, report)
        if fresh != body:
            write_body(args[1], fresh, body)
        return 0
    if command == "check" and len(args) == 2 and numbers_ok(args, 1):
        found = problems(issue_body(args[1]))
        for line in found:
            print("criteria: #%s: %s" % (args[1], line), file=sys.stderr)
        return 2 if found else 0
    if command in ("tick", "untick") and numbers_ok(args, 1, 2) and option(args, "--by"):
        body = issue_body(args[1])
        if command == "tick":
            fresh = tick(body, int(args[2]), option(args, "--by"), option(args, "--evidence"))
        else:
            fresh = untick(body, int(args[2]), option(args, "--by"))
        write_body(args[1], fresh, body)
        return 0
    if command == "refresh" and len(args) == 2 and numbers_ok(args, 1):
        body = issue_body(args[1])
        fresh, flagged = refresh(body)
        if flagged:
            write_body(args[1], fresh, body)
            flag_issue(args[1], flagged)
        for line in flagged:
            print("criteria: #%s: %s" % (args[1], line), file=sys.stderr)
        return 0
    if command == "edit-check" and len(args) >= 3 and option(args, "--by"):
        with open(args[1], encoding="utf-8") as old, open(args[2], encoding="utf-8") as new:
            found = edit_problems(old.read(), new.read(), option(args, "--by"))
        for line in found:
            print("criteria: refused: %s" % line, file=sys.stderr)
        return 2 if found else 0
    print(USAGE, file=sys.stderr)
    return 1


def main(args):
    try:
        return run(args)
    except Refusal as error:
        print("criteria: refused: %s" % error, file=sys.stderr)
        return 2
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        print("criteria: %s" % error, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
