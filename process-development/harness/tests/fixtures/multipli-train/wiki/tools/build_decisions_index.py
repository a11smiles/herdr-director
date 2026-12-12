"""Builds the "Architecture topics" table in wiki/decisions/Decisions.md from each ADR-NNNN-*.md file's header (plan
R6 item 1). Only that table is generated; every other byte of Decisions.md is kept.

Each ADR's header is the list right under its title, before the first other line; no field may appear in it twice.
The index needs these fields, and none of them may contain "|":
- "- Topic:" the index summary, shown in the Topic column;
- "- Status:" shown in the Status column as written;
- "- Last changed:" its leading stamp, shown in the Last changed column: YYYY-MM-DD, optionally followed by HH:MM or
  HH:MM:SS and a 2- to 5-letter time zone, all ASCII and a real date and time. After the stamp the value ends or goes
  on with " (", ";" or ","; that text is left out.

The table in Decisions.md must be the only "## Architecture topics" heading's first block: the head and separator
below, then rows of 4 cells, then a blank line or the end of the file. Decisions.md must use LF line endings.

Usage: python3 -I -B wiki/tools/build_decisions_index.py (--check | --write)
  --check  exit 1 and print a diff if the committed table differs from the generated one; never writes.
  --write  regenerate the table in place, atomically: a failed write leaves Decisions.md as it was.
  Either mode fails closed: it exits 1, writes nothing, and lists each problem on one line, naming its file, if a
  header breaks a rule above, Decisions.md's table doesn't, or a file can't be read, decoded or written. It always
  reads and writes the wiki/decisions folder next to this script's own folder.
Standard library only, and no sibling imports: the pre-commit hook runs it in isolated mode.
"""
import argparse
import datetime
import difflib
import errno
import os
import re
import stat
import sys
import tempfile

DEFAULT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "decisions")
FOLDER_NAME = "wiki/decisions"
INDEX_NAME = "Decisions.md"
ADR_FILE = re.compile(r"(ADR-\d{4})-.+\.md\Z", re.ASCII)
HEADER_FIELD = re.compile(r"- ([A-Za-z][A-Za-z ]*):(.*)\Z", re.ASCII)
STAMP = re.compile(r"(\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2}(?::\d{2})?)(?: ([A-Z]+))?)?", re.ASCII)
STAMP_ENDS = (" (", ";", ",")
ZONE_LENGTHS = range(2, 6)
FIELDS = ("Topic", "Status", "Last changed")
HEADING = "## Architecture topics"
TABLE_HEAD = "| ADR | Topic | Status | Last changed |\n|---|---|---|---|\n"
CELLS = 4
WRITE_HINT = "python3 -I -B wiki/tools/build_decisions_index.py --write"
DATE_PROBLEM = ("%s: \"- Last changed:\" must start with YYYY-MM-DD, optionally followed by HH:MM or HH:MM:SS and a 2- "
                "to 5-letter time zone, and then end or go on with \" (\", \";\" or \",\"")


class SourceError(Exception):
    """The ADR headers or Decisions.md can't produce an index. problems lists each one, one line apiece."""

    def __init__(self, problems):
        super().__init__("build_decisions_index: can't build the index; fix these in wiki/decisions:\n"
                         + "".join("  %s\n" % problem for problem in problems))
        self.problems = problems


def header_fields(file_name, text):
    """The "- Name: value" lines right under the title, up to the first other line. A name given twice is ambiguous,
    so it's refused."""
    lines = text.splitlines()[1:]
    while lines and not lines[0].strip():
        lines.pop(0)
    fields, problems = {}, []
    for line in lines:
        match = HEADER_FIELD.match(line)
        if not match:
            break
        name = match.group(1)
        if name in fields:
            problems.append("%s: \"- %s:\" appears more than once in the header" % (file_name, name))
        fields[name] = match.group(2).strip()
    if problems:
        raise SourceError(problems)
    return fields


def is_real_stamp(date, time, zone):
    """Whether the stamp's parts name a real date and time, and its zone has 2 to 5 letters."""
    try:
        datetime.datetime.strptime(date, "%Y-%m-%d")
        if time is not None:
            datetime.datetime.strptime(time, "%H:%M:%S" if len(time) > len("HH:MM") else "%H:%M")
    except ValueError:
        return False
    return zone is None or len(zone) in ZONE_LENGTHS


def leading_date(file_name, value):
    """The stamp that starts a "- Last changed:" value: the date, with its time and time zone if given."""
    match = STAMP.match(value)
    if match and is_real_stamp(*match.groups()):
        rest = value[match.end():]
        if not rest or rest.startswith(STAMP_ENDS):
            return match.group(0)
    raise SourceError([DATE_PROBLEM % file_name])


def build_row(file_name, text):
    fields = header_fields(file_name, text)
    problems = ["%s: missing \"- %s:\"" % (file_name, name) for name in FIELDS if not fields.get(name)]
    problems += ["%s: \"- %s:\" contains \"|\", which would split its table cell" % (file_name, name)
                 for name in FIELDS if "|" in fields.get(name, "")]
    if problems:
        raise SourceError(problems)
    changed = leading_date(file_name, fields["Last changed"])
    page = file_name[:-len(".md")]
    adr = ADR_FILE.match(file_name).group(1)
    return "| [%s](%s) | %s | %s | %s |" % (adr, page, fields["Topic"], fields["Status"], changed)


def adr_names(decisions_dir):
    """The ADR-NNNN-*.md file names in the folder, sorted."""
    try:
        names = os.listdir(decisions_dir)
    except OSError as error:
        raise SourceError(["%s: can't list the folder (%s)" % (FOLDER_NAME, error.strerror)])
    return sorted(name for name in names if ADR_FILE.match(name))


def read_text(decisions_dir, name, newline=None):
    """The file's text, decoded as UTF-8; a file that can't be read or decoded is a problem naming it."""
    try:
        with open(os.path.join(decisions_dir, name), encoding="utf-8", newline=newline) as f:
            return f.read()
    except OSError as error:
        raise SourceError(["%s: can't read it (%s)" % (name, error.strerror)])
    except UnicodeDecodeError as error:
        raise SourceError(["%s: isn't UTF-8 (%s at byte %d)" % (name, error.reason, error.start)])


def replace_file(decisions_dir, name, text):
    """Replaces the file atomically: the text goes to a temporary file in the same folder, which is flushed, synced,
    given the original file's mode and renamed over it. On any failure the temporary file is removed and the original
    is untouched. A read-only original is refused, as an in-place write would be, although a rename could replace it."""
    path = os.path.join(decisions_dir, name)
    try:
        if not os.access(path, os.W_OK):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
        mode = stat.S_IMODE(os.stat(path).st_mode)
        descriptor, temporary = tempfile.mkstemp(dir=decisions_dir, prefix="." + name + ".")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(temporary, mode)
            os.replace(temporary, path)
        except BaseException:
            os.unlink(temporary)
            raise
    except OSError as error:
        raise SourceError(["%s: can't write it (%s)" % (name, error.strerror)])


def build_table(decisions_dir):
    rows, problems = [], []
    for file_name in adr_names(decisions_dir):
        try:
            rows.append(build_row(file_name, read_text(decisions_dir, file_name)))
        except SourceError as error:
            problems.extend(error.problems)
    if problems:
        raise SourceError(problems)
    return TABLE_HEAD + "".join(row + "\n" for row in rows)


def table_problem(number, text):
    return SourceError(["%s line %d: %s" % (INDEX_NAME, number + 1, text)])


def table_span(lines):
    """The start and end line numbers of the topics table: the first block under the only "## Architecture topics"
    heading (blank lines between are allowed). It must start with the topics head and separator, hold only rows of 4
    cells, and be followed by a blank line or the end of the file."""
    headings = [number for number, line in enumerate(lines) if line == HEADING + "\n"]
    if len(headings) > 1:
        raise SourceError(["%s: \"%s\" appears more than once" % (INDEX_NAME, HEADING)])
    start = headings[0] + 1 if headings else len(lines)
    while start < len(lines) and not lines[start].strip():
        start += 1
    end = start
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    if end == start:
        raise SourceError(["%s: no table directly under \"%s\"" % (INDEX_NAME, HEADING)])
    head = TABLE_HEAD.splitlines(keepends=True)
    if lines[start:start + len(head)] != head:
        raise table_problem(start, "the table under \"%s\" doesn't start with the topics table's head \"%s\" and "
                                   "separator \"%s\"" % (HEADING, head[0].rstrip("\n"), head[1].rstrip("\n")))
    for number in range(start + len(head), end):
        row = lines[number].rstrip("\n")
        if row.count("|") != CELLS + 1 or not row.endswith("|"):
            raise table_problem(number, "a topics-table row needs %d cells, \"| a | b | c | d |\"" % CELLS)
    if end < len(lines) and lines[end].strip():
        raise table_problem(end, "the topics table must be followed by a blank line or the end of the file")
    return start, end


def splice_table(document, table):
    lines = document.splitlines(keepends=True)
    start, end = table_span(lines)
    return "".join(lines[:start]) + table + "".join(lines[end:])


def read_index(decisions_dir):
    """Decisions.md's text, exactly as stored (no newline translation). CRLF line endings are refused."""
    text = read_text(decisions_dir, INDEX_NAME, newline="")
    if "\r\n" in text:
        raise SourceError(["%s: uses CRLF line endings; the wiki uses LF" % INDEX_NAME])
    return text


def check(decisions_dir, out):
    """Returns 0 if the committed table matches the generated one; otherwise prints a diff and returns 1."""
    table = build_table(decisions_dir)
    lines = read_index(decisions_dir).splitlines(keepends=True)
    start, end = table_span(lines)
    committed = "".join(lines[start:end])
    if committed == table:
        return 0
    diff = difflib.unified_diff(committed.splitlines(), table.splitlines(), lineterm="",
                                fromfile="wiki/decisions/%s (committed table)" % INDEX_NAME,
                                tofile="generated from the ADR headers")
    out.write("".join(line + "\n" for line in diff))
    out.write("build_decisions_index: the index is out of date; regenerate it with %s\n" % WRITE_HINT)
    return 1


def write(decisions_dir):
    """Regenerates the table in place and returns 0."""
    document = splice_table(read_index(decisions_dir), build_table(decisions_dir))
    replace_file(decisions_dir, INDEX_NAME, document)
    return 0


def main(args):
    parser = argparse.ArgumentParser(description="Build the decisions index from the ADR headers.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail with a diff if the committed table differs")
    mode.add_argument("--write", action="store_true", help="regenerate the table in place")
    options = parser.parse_args(args)
    try:
        if options.check:
            return check(DEFAULT_DIR, sys.stdout)
        return write(DEFAULT_DIR)
    except SourceError as error:
        sys.stderr.write(str(error))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
