"""Input, deadline, fault, project-folder, file and transcript helpers shared by the hook cores (#483). Load it with
library.load("hookio").

Every function takes the core's os, sys or time as an argument when it's called, so a core's module.os or
module.sys reaches it. It imports only the standard library and loads no other library module.
"""
import json
import math
import re
import stat
import runpy
from pathlib import Path

TAIL = 4 * 1024 * 1024
TASK_LINE = re.compile(r"Task: #([1-9][0-9]*)")
FAULTS = {"MemoryError": MemoryError, "RecursionError": RecursionError, "KeyError": KeyError,
          "KeyboardInterrupt": KeyboardInterrupt}
PROJECT_LIMIT = 1024 * 1024


class ProjectError(ValueError):
    """Present project configuration cannot be consumed; never an absent opt-in."""


def read_project(core_file, os):
    """Bounded regular .process/project.json at the existing environment/fallback root.

    A missing file is an empty configuration. Present unreadable, non-UTF-8,
    malformed or non-object JSON is an error naming the file.
    """
    path = os.path.join(project_dir(core_file, os, 5), ".process", "project.json")
    try:
        opened = open_regular(path, os)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ProjectError("can't read " + path) from error
    try:
        if opened is None:
            raise ValueError("not a regular file")
        with opened[0] as file:
            data = file.read(PROJECT_LIMIT + 1)
        if len(data) > PROJECT_LIMIT:
            raise ValueError("over size limit")
        root = json.loads(data.decode("utf-8"))
        if not isinstance(root, dict):
            raise ValueError("not an object")
        kit = Path(__file__).resolve().parents[4]
        if (kit / "config.json").is_file() and (kit / "runtime/settings.py").is_file():
            settings = runpy.run_path(str(kit / "runtime/settings.py"))
            root = settings["project_settings"](root)
            commands = root.get("scripts")
            if isinstance(commands, dict):
                for role, value in commands.items():
                    if value == "@process":
                        commands[role] = str(settings["installed_program"](role))
        return root
    except Exception as error:
        raise ProjectError("can't read " + path) from error


def project_value(root, key, kind):
    """An optional dotted key; missing parents/leaves differ from invalid values.

    String values are display/path data, never commands to execute. A list must
    contain strings; an empty list is present and deliberately permits nothing.
    """
    value = root
    for part in key.split("."):
        if not isinstance(value, dict):
            raise ProjectError("invalid " + key)
        if part not in value:
            return None
        value = value[part]
    if not isinstance(value, kind) or (kind is list and any(not isinstance(item, str) for item in value)):
        raise ProjectError("invalid " + key)
    return value


def read_payload(sys):
    """The JSON object read from sys.stdin as strict UTF-8, or None when it isn't one."""
    try:
        root = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except Exception:  # not UTF-8, not JSON, or nested too deeply to parse
        return None
    return root if isinstance(root, dict) else None


def deadline_seconds(variable, maximum, os):
    """The number in the environment variable named variable when it's finite and from 0 to maximum, else maximum."""
    try:
        seconds = float(os.environ.get(variable, ""))
    except ValueError:
        return maximum
    return seconds if math.isfinite(seconds) and 0 <= seconds <= maximum else maximum


def raise_fault(variable, os):
    """Raise the FAULTS exception named by the environment variable named variable, "simulated by <variable>"."""
    fault = os.environ.get(variable)
    if fault in FAULTS:
        raise FAULTS[fault]("simulated by " + variable)


def project_dir(core_file, os, depth=3):
    """$CLAUDE_PROJECT_DIR, or the repository depth folders above core_file: three for a script in <repository>/.claude/
    scripts, five for a core in <repository>/.process/adapters/claude/hooks."""
    root = os.path.abspath(core_file)
    for _ in range(depth):
        root = os.path.dirname(root)
    return os.environ.get("CLAUDE_PROJECT_DIR") or root


def open_regular(path, os):
    """(file open for binary reading, its fstat status), or None when path isn't a regular file (lstat, then fstat).
    It closes what it opened before returning None or raising; OSError and ValueError pass through."""
    # lstat first: a FIFO, device, folder or symlink is never opened, since opening a FIFO blocks. O_NONBLOCK and
    # O_NOFOLLOW, and the fstat check after the open, cover a swap between the lstat and the open.
    if not stat.S_ISREG(os.lstat(path).st_mode):
        return None
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        file = os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise
    try:
        status = os.fstat(file.fileno())
    except BaseException:
        file.close()
        raise
    if stat.S_ISREG(status.st_mode):
        return file, status
    file.close()
    return None


def tail_lines(transcript, os):
    """(whether the read started at byte 0, the lines of the last TAIL bytes) of an open transcript, without the
    first line when the read starts after byte 0, or None on a read error."""
    try:
        start = max(0, os.fstat(transcript.fileno()).st_size - TAIL)
        if start > 0:
            transcript.seek(start)
        data = transcript.read(TAIL)
    except OSError:
        return None
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]
    return start == 0, lines


def parse_lines(lines, deadline, time):
    """The JSON objects among lines, skipping blank lines and lines that aren't JSON objects, or None when
    time.monotonic() passes deadline (strictly after it)."""
    objects = []
    for line in lines:
        if time.monotonic() > deadline:
            return None
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except Exception:  # not UTF-8, not JSON, or nested too deeply to parse
            continue
        if isinstance(value, dict):
            objects.append(value)
    return objects


def has_checked_line(text):
    """Whether a line of text, split on "\\n" only, starts with exactly `Checked:`."""
    return any(line.startswith("Checked:") for line in text.split("\n"))


def task_number(text):
    """The issue number on text's one `Task: #NNN` line, or None when no line, or more than one, has that exact form:
    the whole line, split on "\\n" only, case-sensitive, fenced or not, NNN being ASCII digits with no leading zero."""
    found = [line for line in text.split("\n") if TASK_LINE.fullmatch(line)]
    return int(TASK_LINE.fullmatch(found[0]).group(1)) if len(found) == 1 else None
