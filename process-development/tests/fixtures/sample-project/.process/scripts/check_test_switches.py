"""Fail when a test project holds a test switch the heavy-run wrapper's per-project table doesn't accept. Run through the
shell script beside this file (no arguments), from any folder: it reads the .process/project.json beside this folder and
the project files it names, as text, and never writes anything or runs a build tool.

Every value is data in project.json. The check is off (no output, exit 0) unless project.json has a testSwitches object:
  projects  a non-empty list of file patterns (glob, * ? [] and ** across folders), relative to the checkout, each
            without .., a backslash or NUL, and encodable as a filesystem path, naming the test project files to read;
            one that matches no file is refused. Usable Unicode and filesystem surrogateescape forms are preserved.
  pattern   the switch name, with * for any characters (letters, digits, _ . -), compared in any case: MSBuild's property
            names are case-insensitive
  argument  the argument the wrapper must see for a switch, holding {name} once (the name as the project file spells it)
The accepted-switch table is heavyRuns.optInProperties: each project file's path (as it is relative to the checkout, with
/) to a switch argument or a list of them (the wrapper's own shape). With no table every switch is refused.

A switch of a project file is any property of the pattern: a child of a PropertyGroup anywhere in the file (a Choose,
a Target or a conditional group too), or a $(name), $(name.member) or $(name.Method()) in an attribute or text (a Condition, say). Comments don't count.
It is accepted when the table lists the project with the argument, the name in any case and the rest exactly.

Exit codes: 0 every switch accepted, or the check is off; 1 a switch isn't accepted, one line on stderr for each project and
switch, sorted: "<project>: <name> isn't accepted by heavyRuns.optInProperties (needs "<argument>")"; 2 an argument, a
project.json that can't be used, or a project file that can't be read, isn't XML, holds a DOCTYPE (so no entity is ever
expanded), is over LIMIT bytes, resolves outside the checkout or doesn't exist, one line on stderr naming it.
"""
import glob
import json
import os
import re
import stat
import sys
from xml.parsers import expat

PROG = "check-test-switches"
USAGE = "usage: %s.sh" % PROG
LIMIT = 4 * 1024 * 1024  # bytes a project file may hold
NAME = re.compile(r"[A-Za-z0-9_.*-]+")  # what a switch pattern may hold
REFERENCE = re.compile(r"\$\(([A-Za-z_][A-Za-z0-9_.-]*)\)")  # an MSBuild property reference
# $(Prop.Method()) and $(Prop.Length) read the property Prop (a name has no dot): the name up to the first dot
MEMBER = re.compile(r"\$\(([A-Za-z_][A-Za-z0-9_-]*)\.")
KEYS = {"projects": "a non-empty list of relative file patterns, each without .. or a backslash",
        "pattern": "a name with * for any characters (letters, digits, _ . -)",
        "argument": "a string holding {name} once"}
TABLE = "heavyRuns.optInProperties"


class Failure(Exception):
    """A refusal to check: its text is the one line printed, exit 2."""


def read_file(path, label, limit):
    """The bytes of the ordinary file `path` (opened without blocking, so a FIFO is never read), at most `limit`; a
    Failure naming `label` when it can't be read, isn't an ordinary file or is longer."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise Failure("%s isn't an ordinary file" % label)
            data = f.read(limit + 1)
    except OSError as error:
        raise Failure("%s can't be read: %s" % (label, error.strerror))
    if len(data) > limit:
        raise Failure("%s is over %d bytes" % (label, limit))
    return data


def read_json(path, label):
    """The JSON object in `path`, read as UTF-8; a Failure naming `label` when it isn't one."""
    try:
        found = json.loads(read_file(path, label, LIMIT).decode("utf-8"))
    except (ValueError, RecursionError):
        raise Failure("%s isn't JSON" % label)
    if not isinstance(found, dict):
        raise Failure("%s isn't a JSON object" % label)
    return found


def words(value):
    """Whether `value` is a non-empty list of non-empty strings."""
    return isinstance(value, list) and bool(value) and all(isinstance(word, str) and word for word in value)


def read_settings(project):
    """(patterns, pattern, argument) of project.json's testSwitches, or None when it is absent; a Failure naming the key
    when a part is missing or wrong."""
    if "testSwitches" not in project:
        return None
    found = project["testSwitches"]
    if not isinstance(found, dict):
        raise Failure("project.json testSwitches must be an object")
    projects, pattern, argument = (found.get(key) for key in KEYS)
    usable_projects = words(projects) and not any(
        os.path.isabs(item) or "\\" in item or ".." in item.split("/") for item in projects)
    if usable_projects:
        try:
            usable_projects = all(b"\0" not in os.fsencode(item) for item in projects)
        except UnicodeEncodeError:
            usable_projects = False
    valid = {"projects": usable_projects,
             "pattern": isinstance(pattern, str) and bool(NAME.fullmatch(pattern)),
             "argument": isinstance(argument, str) and argument.count("{name}") == 1}
    for key, why in KEYS.items():
        if not valid[key]:
            raise Failure("project.json testSwitches.%s must be %s" % (key, why))
    return projects, pattern, argument


def read_table(project):
    """{project file path: the set of switch arguments it accepts} of project.json's heavyRuns.optInProperties; {} when
    absent; a Failure naming the key when it is wrong."""
    runs = project.get("heavyRuns", {})
    if not isinstance(runs, dict):
        raise Failure("project.json heavyRuns must be an object")
    table = runs.get("optInProperties", {})
    if not isinstance(table, dict):
        raise Failure("project.json %s must be an object of project paths" % TABLE)
    found = {}
    for path, accepted in table.items():
        accepted = [accepted] if isinstance(accepted, str) and accepted else accepted
        if not words(accepted):
            raise Failure("project.json %s must be an object of project paths, each with a switch or a list of them" % TABLE)
        found[path] = set(accepted)
    return found


def project_files(root, patterns):
    """The sorted relative paths (with /) of the ordinary files the `patterns` match under `root`; a Failure naming a
    pattern that matches none, or a file that resolves outside `root`."""
    found = set()
    real = os.path.realpath(root)
    for number, pattern in enumerate(patterns):
        matched = [path for path in glob.glob(os.path.join(glob.escape(root), pattern), recursive=True)
                   if os.path.isfile(path) and stat.S_ISREG(os.stat(path).st_mode)]
        if not matched:
            raise Failure("project.json testSwitches.projects[%d] %s matches no file" % (number, pattern))
        for path in matched:
            relative = os.path.relpath(path, root).replace(os.sep, "/")
            if os.path.commonpath([real, os.path.realpath(path)]) != real:
                raise Failure("%s resolves outside the checkout" % relative)
            found.add(relative)
    return sorted(found)


def properties(data, label, wanted):
    """The names, as the file spells them and in order, of each property of `wanted` (wanted_pattern's function) the
    project file `data` defines or references; a Failure naming `label` when it isn't XML or holds a DOCTYPE."""
    parser = expat.ParserCreate(namespace_separator=" ")
    stack, values, chunk, names = [], [], [], []

    def local(tag):
        return tag.rsplit(" ", 1)[-1]

    def doctype(*unused):
        raise Failure("%s holds a DOCTYPE" % label)

    def flush(*unused):
        """Ends the text node being read: the characters since the last event are one value, whole (expat hands over
        an entity's text and a long run in several calls)."""
        if chunk:
            values.append("".join(chunk))
            chunk.clear()

    def start(tag, attributes):
        flush()
        name = local(tag)
        if stack and stack[-1] == "PropertyGroup":
            names.append(name)
        stack.append(name)
        values.extend(attributes.values())

    def end(tag):
        flush()
        stack.pop()

    parser.StartDoctypeDeclHandler = doctype
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chunk.append
    # a comment, a CDATA section or a processing instruction ends the text node before and after it
    parser.CommentHandler = parser.ProcessingInstructionHandler = flush
    parser.StartCdataSectionHandler = parser.EndCdataSectionHandler = flush
    try:
        parser.Parse(data, True)
    except expat.ExpatError as error:
        raise Failure("%s isn't well-formed XML: %s" % (label, expat.ErrorString(error.code)))
    except LookupError:  # an encoding name Python has no codec for
        raise Failure("%s isn't well-formed XML: unknown encoding" % label)
    except ValueError:  # a known codec expat cannot use (for example, a multibyte codec)
        raise Failure("%s isn't well-formed XML: unsupported encoding" % label)
    for value in values:  # each value on its own: a reference never spans two
        names += REFERENCE.findall(value) + MEMBER.findall(value)
    found, seen = [], set()
    for name in names:
        if wanted(name.casefold()) and name.casefold() not in seen:
            seen.add(name.casefold())
            found.append(name)
    return found


def wanted_pattern(pattern):
    """A function of a case-folded name, true when it fits `pattern` (case-folded; each * any characters, the rest
    itself). It never backtracks: the first part is a prefix, the last a suffix, each part between the leftmost one
    after the one before, so the time grows with the name's length."""
    parts = pattern.casefold().split("*")
    if len(parts) == 1:
        return lambda name: name == parts[0]
    first, middle, last = parts[0], parts[1:-1], parts[-1]

    def fits(name):
        if not name.startswith(first) or not name.endswith(last) or len(name) < len(first) + len(last):
            return False
        position, end = len(first), len(name) - len(last)
        for part in middle:
            found = name.find(part, position, end)
            if found < 0:
                return False
            position = found + len(part)
        return True

    return fits


def accepted(name, argument, entries):
    """Whether `entries` hold `argument` for `name`: the name in any case, the rest exactly."""
    before, after = argument.split("{name}")
    for entry in entries:
        middle = entry[len(before):len(entry) - len(after)] if len(entry) >= len(before) + len(after) else None
        if middle is not None and entry.startswith(before) and entry.endswith(after) \
                and middle.casefold() == name.casefold():
            return True
    return False


def check(root):
    """The refusal lines (sorted) for the checkout `root`, none when it passes or the check is off."""
    project = read_json(os.path.join(root, ".process", "project.json"), ".process/project.json")
    defaults_file = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "config.json")
    if isinstance(project.get("testSwitches"), dict) and os.path.isfile(defaults_file):
        defaults = read_json(defaults_file, "installed config.json")
        project["testSwitches"] = {**defaults.get("testSwitches", {}), **project["testSwitches"]}
    settings = read_settings(project)
    if settings is None:
        return []
    patterns, pattern, argument = settings
    table, wanted, lines = read_table(project), wanted_pattern(pattern), []
    for relative in project_files(root, patterns):
        data = read_file(os.path.join(root, relative), relative, LIMIT)
        for name in properties(data, relative, wanted):
            if not accepted(name, argument, table.get(relative, ())):
                lines.append("%s: %s isn't accepted by %s (needs \"%s\")" % (relative, name, TABLE,
                                                                             argument.replace("{name}", name)))
    return sorted(lines)


def main(argv):
    if argv:
        print(USAGE, file=sys.stderr)
        return 2
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    try:
        scripts=os.path.dirname(os.path.realpath(__file__))
        if os.path.basename(os.path.dirname(scripts))!=".process" or os.path.isfile(os.path.join(scripts, "..", "release-manifest.json")):
            sys.path.insert(0,scripts)
            from train_project import project_file
            root=os.path.dirname(os.path.dirname(project_file(scripts)))
        lines = check(root)
    except (Failure,ValueError) as error:
        print("%s: %s" % (PROG, error), file=sys.stderr)
        return 2
    for line in lines:
        print("%s: %s" % (PROG, line), file=sys.stderr)
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
