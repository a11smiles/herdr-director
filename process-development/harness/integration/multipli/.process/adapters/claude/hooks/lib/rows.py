"""The STATE.md row format (#485): the title, the fixed sections and table columns, the line cap, reading and
rendering the file, table rows and cells, the atomic file replace, and the lock beside the file, with an optional
timeout (locked() and Timeout). ../../scripts/state.py loads it through
library.load("rows") and re-binds each name as its own global; its docstring holds the file's rules and exit codes.
"""
import contextlib
import fcntl
import os
import re
import tempfile
import time

TITLE = "# State"
SECTIONS = (("session", "Session start"), ("stack", "Stack heads"), ("running", "Running agents"),
            ("retired", "Retired agents"), ("queue", "Decision queue"), ("next", "Next step"), ("pointers", "Pointers"))
COLUMNS = {"stack": ("Branch", "SHA", "PR"), "running": ("ID", "Role", "Task", "Since"),
           "retired": ("ID", "Role", "Task", "Since", "Stopped"),
           "queue": ("ID", "Decision", "Default", "If approved", "Who")}
MAX_LINES = 60
HEADING = re.compile(r"#{1,2}(\s|$)")
RETRY = 0.05  # seconds between locked()'s tries when it has a timeout


class Failure(Exception):
    """The file, a table or gh and git aren't what this script expects (exit 3)."""


class UsageError(Exception):
    """An argument or a section body can't be written (exit 1)."""


class Refused(Exception):
    """The write is well formed but not allowed (exit 2)."""


def read_state(path):
    """The file's text, or None when it's missing. A file that can't be read or isn't UTF-8 is a Failure."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise Failure("can't read %s: %s; fix it by hand" % (path, error))


def load(path):
    """{slug: [body lines]} for the file; a missing file is the empty template."""
    text = read_state(path)
    if text is None:
        return {slug: [] for slug, _ in SECTIONS}
    lines = text.splitlines()
    titles = [line[3:] for line in lines if line.startswith("## ")]
    if titles != [title for _, title in SECTIONS] or not lines or lines[0] != TITLE:
        raise Failure("%s doesn't have the fixed title and sections (%s); fix it by hand"
                      % (path, ", ".join(title for _, title in SECTIONS)))
    starts = [i for i, line in enumerate(lines) if line.startswith("## ")]
    if any(line.strip() for line in lines[1:starts[0]]):
        raise Failure("%s has text between the title and the first section; fix it by hand" % path)
    ends = starts[1:] + [len(lines)]
    return {slug: strip_blank(lines[start + 1:end]) for (slug, _), start, end in zip(SECTIONS, starts, ends)}


def strip_blank(lines):
    while lines and not lines[0].strip():
        lines = lines[1:]
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    return lines


def render(sections):
    lines = [TITLE, ""]
    for slug, title in SECTIONS:
        lines += ["## " + title] + sections[slug] + [""]
    return "\n".join(lines[:-1]) + "\n"


def capped(sections):
    """The file's text, after checking the line cap."""
    text = render(sections)
    count = len(text.splitlines())
    if count > MAX_LINES:
        largest = max(SECTIONS, key=lambda section: len(sections[section[0]]))
        raise Refused("STATE.md would be %d lines; the cap is %d. Shorten a section with set-section first (the "
                      "longest is %s, %d lines)." % (count, MAX_LINES, largest[1], len(sections[largest[0]])))
    return text


def unwritable(path, error):
    return Failure("can't write %s: %s; STATE.md is unchanged" % (path, error))


def replace_file(path, text):
    """Write the text to a temporary file beside the path, then rename it over the path. If that fails, the temporary
    file is removed and the path is left as it was."""
    try:
        descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(path), prefix="." + os.path.basename(path) + ".")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, path)
        except BaseException:
            os.unlink(temporary)
            raise
    except OSError as error:
        raise unwritable(path, error)


class Timeout(Exception):
    """The lock was still held when locked()'s timeout ran out; the body didn't run and nothing was written."""


@contextlib.contextmanager
def locked(path, timeout, fcntl=fcntl, time=time):
    """Hold the exclusive lock beside the path; a lock file that can't be created or opened is a Failure. timeout None
    waits as long as it takes (one blocking flock). A number of seconds tries a non-blocking flock at once, then again
    every RETRY seconds, and raises Timeout before yielding once time.monotonic() reaches the start plus timeout. There
    is no default: the caller chooses (state.py passes None)."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lock = open(path + ".lock", "a")
    except OSError as error:
        raise unwritable(path, error)
    with lock:
        if timeout is None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            start = time.monotonic()
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= start + timeout:
                        raise Timeout("%s.lock is held by another writer; gave up after %s s" % (path, timeout))
                    time.sleep(RETRY)
        yield


def cell(value):
    # splitlines() is how load() reads the file back, so any separator it splits on would break the row.
    if "|" in value or value.splitlines() != [value]:
        raise UsageError("a table value can't be empty or hold a pipe or a line break: %r" % value)
    # An argument byte that isn't UTF-8 arrives as a lone surrogate, which the UTF-8 file can't hold.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise UsageError("a table value must be UTF-8 text: %r" % value)
    return value


def header(slug):
    columns = COLUMNS[slug]
    return ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]


def table(sections, slug):
    """The section's rows, as lists of cells."""
    body = sections[slug]
    if not body:
        return []
    if body[:2] != header(slug):
        raise Failure("the %s section isn't a table this script wrote; fix it with set-section" % slug)
    rows = []
    for line in body[2:]:
        cells = line[2:-2].split(" | ") if line.startswith("| ") and line.endswith(" |") else []
        if len(cells) != len(COLUMNS[slug]):
            raise Failure("the %s section has a row that isn't a table row this script wrote: %r; fix it with "
                          "set-section" % (slug, line))
        rows.append(cells)
    return rows


def put_table(sections, slug, rows):
    sections[slug] = header(slug) + ["| " + " | ".join(row) + " |" for row in rows] if rows else []
