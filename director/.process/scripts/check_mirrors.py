"""Check that two copies of a project's agent instructions state the same rules. Run through check-mirrors.sh.

The pairs come from the "mirrors" object of .process/project.json in the repository root. Each entry of
mirrors.pairs has a "source" and a "mirror" path template, relative to the root, and a "compare" kind. A template
with one {name} (after a folder name: "agents/{name}.md" or "skills/{name}/SKILL.md") stands for every file or
folder of that name on either side; a template without it names one file. The kinds: "front-matter" compares the
text after the front matter, "title" the text after the first line. Both sides are normalized: whitespace is
collapsed within each Markdown block, then every substitution of the substitutions file replaces each of its
equivalent forms with one token, in file order. A form may hold ${key}, the value of mirrors.placeholders[key].
The substitutions file is the --substitutions option or, without it, mirrors.substitutions (relative to the root).
Any difference left fails, with a unified diff of the normalized text, one sentence per line.

A project.json without "mirrors", or without mirror pairs, has nothing to compare: the script says what it skipped
and exits 0.

Exit codes: 0 every pair equivalent, or nothing to check; 1 a pair differs or a mirror is missing; 2 bad arguments,
project.json or substitutions.
"""
import collections
import difflib
import json
import os
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from train_project import effective_project

USAGE = "usage: check-mirrors.sh [--substitutions FILE] [REPOSITORY-ROOT]"
PROJECT_FILE = ".process/project.json"
BLOCK_START = re.compile(r"\s*(#+ |[-*] |\d+\. |\||```)")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
KINDS = ("front-matter", "title")
NAME = "{name}"
DERIVED = "transcript-folder"
LINE_LIMIT = 4096
KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
PLACEHOLDER = re.compile(r"\$\{(%s)\}" % KEY.pattern)
Template = collections.namedtuple("Template", "text head tail")
Pair = collections.namedtuple("Pair", "source mirror compare")
Mirrors = collections.namedtuple("Mirrors", "pairs placeholders substitutions skipped")


class UsageError(Exception):
    """An unusable project.json or substitutions file: one line."""


class ArgumentError(UsageError):
    """Bad arguments: the line and the usage."""


def check_token(pattern, token):
    """Let the regex engine expand the token against the form: a bad reference or escape raises here
    (re.error or IndexError), at load time, instead of during a later substitution.

    An empty top-level alternative gives a match on "" with the form's own groups, numbered and named.
    """
    re.compile(pattern.pattern + "|", pattern.flags).match("").expand(token)


def fill(form, regex, placeholders, entry):
    """The form with each ${key} replaced by its value, literally, also inside a regular expression."""
    def value(match):
        if match.group(1) not in placeholders:
            raise UsageError('substitution %r uses ${%s}, which "mirrors.placeholders" in %s does not define'
                             % (entry.get("id"), match.group(1), PROJECT_FILE))
        return re.escape(placeholders[match.group(1)]) if regex else placeholders[match.group(1)]
    return PLACEHOLDER.sub(value, form)


def checked_path(root, path):
    """The absolute path of `path` (relative to the root) when it is inside the real root and no part of it,
    folders included, is a link."""
    base = os.path.realpath(root)
    full = os.path.normpath(os.path.join(base, path))
    if os.path.commonpath([base, full]) != base or os.path.realpath(full) != full:
        raise UsageError("%s must be inside the repository and not a link" % full)
    return full


def read_entries(path, root, may_follow=True):
    """The "substitutions" list of the file; a file that holds "moved" stands for the file that names, relative to
    the folder of the first file, which may not itself be a moved file. With a root, the target is checked."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or "moved" not in data:
        return data["substitutions"]
    if not may_follow:
        raise UsageError("%s is a moved file that points to another moved file" % path)
    if not isinstance(data["moved"], str) or not data["moved"]:
        raise UsageError('"moved" in %s must be a non-empty path' % path)
    if data["moved"] == "@process":
        shipped = os.path.join(os.path.dirname(os.path.realpath(__file__)), "mirror-substitutions.json")
        return read_entries(shipped, None, False)
    target = os.path.join(os.path.dirname(path), data["moved"])
    return read_entries(target if root is None else checked_path(root, target), root, False)


def load_substitutions(path, placeholders, root=None):
    """The substitutions as (claude paths or None, compiled forms, token), in file order. With a root, the file and
    every file it moves to must be inside it and not links; without one, the path is explicit input."""
    try:
        path = path if root is None else checked_path(root, path)
        entries = read_entries(path, root)
        loaded = []
        for entry in entries:
            forms, files = entry["forms"], entry.get("files")
            if not isinstance(forms, list) or not forms or not all(isinstance(form, str) and form for form in forms):
                raise UsageError('substitution %r needs "forms", a list of non-empty strings' % entry.get("id"))
            if files is not None and (not isinstance(files, list) or not all(isinstance(f, str) for f in files)):
                raise UsageError('substitution %r needs "files", a list of strings' % entry.get("id"))
            regex = entry.get("regex")
            filled = [fill(form, regex, placeholders, entry) for form in forms]
            patterns = [re.compile(form if regex else re.escape(form)) for form in filled]
            token = entry.get("token", "<%s>" % entry["id"])
            for pattern in patterns:
                check_token(pattern, token)
            loaded.append((files, patterns, token))
        return loaded
    except UsageError:
        raise
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, re.error) as error:
        raise UsageError("can't use substitutions file %s: %s" % (path, error))


def first_line(path):
    """The first line of the file, at most LINE_LIMIT characters, without surrounding whitespace."""
    with open(path, encoding="utf-8") as f:
        return f.readline(LINE_LIMIT).strip()


def repository_path(root):
    """The real path of the repository's main checkout: for a linked worktree, that checkout; otherwise the root.

    A linked worktree's .git file names <main>/.git/worktrees/<name>, and that folder's gitdir file points back to
    the root's .git, as git writes them; a resolved path never equals a link, so a linked .git is never accepted.
    Anything else, a failed read included, is the root.
    """
    base = os.path.realpath(root)
    git_file = os.path.join(base, ".git")
    try:
        named = re.match(r"gitdir: *(.+)", first_line(git_file))
        if not named:
            return base
        gitdir = os.path.normpath(os.path.join(base, named.group(1)))
        worktrees = os.path.dirname(gitdir)
        if os.path.basename(worktrees) != "worktrees" or os.path.basename(os.path.dirname(worktrees)) != ".git":
            return base
        if os.path.realpath(os.path.join(gitdir, first_line(os.path.join(gitdir, "gitdir")))) != git_file:
            return base
        return os.path.realpath(os.path.dirname(os.path.dirname(worktrees)))
    except (OSError, ValueError):
        return base


def transcript_folder(root):
    """The folder Claude names for the repository's main checkout: its real path with / and . as -."""
    return re.sub(r"[/.]", "-", repository_path(root))


def load_project(root):
    """The project.json object of the repository root."""
    path = os.path.join(root, PROJECT_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            project = json.load(f)
    except (OSError, ValueError) as error:
        raise UsageError("can't read %s: %s" % (path, error))
    if not isinstance(project, dict):
        raise UsageError("%s must hold a JSON object" % path)
    return effective_project(project)


def check_path(value, label):
    """A relative path inside the root, written in a string."""
    if not isinstance(value, str) or not value or os.path.isabs(value) or ".." in value.split("/"):
        raise UsageError('"%s" must be a non-empty relative path without ..' % label)
    return value


def read_template(value, label):
    text = check_path(value, label)
    if NAME not in text:
        return Template(text, None, None)
    head, tail = text.split(NAME, 1)
    if NAME in tail or (head and not head.endswith("/")) or not tail:
        raise UsageError('"%s" must have one %s after a folder name and text after it, such as "agents/%s.md"'
                         % (label, NAME, NAME))
    return Template(text, head, tail)


def read_pair(entry, index):
    label = "mirrors.pairs[%d]" % index
    if not isinstance(entry, dict):
        raise UsageError('"%s" must be an object' % label)
    source = read_template(entry.get("source"), label + ".source")
    mirror = read_template(entry.get("mirror"), label + ".mirror")
    if (source.head is None) != (mirror.head is None):
        raise UsageError('"%s.source" and "%s.mirror" must both have %s, or neither' % (label, label, NAME))
    if entry.get("compare") not in KINDS:
        raise UsageError('"%s.compare" must be one of %s' % (label, ", ".join(KINDS)))
    return Pair(source, mirror, entry["compare"])


def read_placeholders(value):
    if not isinstance(value, dict):
        raise UsageError('"mirrors.placeholders" must be an object')
    for key, text in value.items():
        if key == DERIVED:
            raise UsageError('"mirrors.placeholders.%s" is derived from the repository path; remove it' % key)
        if not KEY.fullmatch(key):
            raise UsageError('"mirrors.placeholders" key %r must be a letter then letters, digits, - or _' % key)
        if not isinstance(text, str) or not text:
            raise UsageError('"mirrors.placeholders.%s" must be a non-empty string' % key)
    return value


def read_mirrors(project):
    """The validated "mirrors" object of project.json; its skipped lines say what is left out."""
    if "mirrors" not in project:
        return Mirrors([], {}, None, ['skipped mirrors: %s has no "mirrors" key' % PROJECT_FILE])
    mirrors = project["mirrors"]
    if not isinstance(mirrors, dict):
        raise UsageError('"mirrors" must be an object in %s' % PROJECT_FILE)
    placeholders = read_placeholders(mirrors["placeholders"]) if "placeholders" in mirrors else {}
    substitutions = check_path(mirrors["substitutions"], "mirrors.substitutions") if "substitutions" in mirrors else None
    entries, skipped = mirrors.get("pairs"), []
    if "pairs" not in mirrors:
        entries, skipped = [], ['skipped mirrors.pairs: "mirrors" has no "pairs"']
    elif not isinstance(entries, list):
        raise UsageError('"mirrors.pairs" must be a list')
    elif not entries:
        skipped = ['skipped mirrors.pairs: "mirrors.pairs" is empty']
    return Mirrors([read_pair(entry, i) for i, entry in enumerate(entries)], placeholders, substitutions, skipped)


def listing(root, folder):
    full = os.path.join(root, folder)
    try:
        return [(name, os.path.join(full, name)) for name in os.listdir(full)] if os.path.isdir(full) else []
    except OSError as error:
        raise UsageError("can't list %s: %s" % (full, error))


def template_names(root, template):
    """The names the template stands for: folders that hold its file, or files that end with its tail."""
    if template.tail.startswith("/"):
        return {name for name, full in listing(root, template.head) if os.path.isfile(full + template.tail)}
    return {name[:-len(template.tail)] for name, full in listing(root, template.head) if name.endswith(template.tail)}


def mirror_pairs(root, pairs):
    """(source path, mirror path, kind) for every file on either side, sorted by the source path."""
    found = []
    for pair in pairs:
        if pair.source.head is None:
            found.append((pair.source.text, pair.mirror.text, pair.compare))
            continue
        names = template_names(root, pair.source) | template_names(root, pair.mirror)
        found += [(pair.source.head + n + pair.source.tail, pair.mirror.head + n + pair.mirror.tail, pair.compare)
                  for n in names]
    return sorted(found)


def body(text, kind):
    """The compared part: after the front matter, or after the title line."""
    if kind == "title":
        return text.split("\n", 1)[1] if "\n" in text else ""
    if text.startswith("---\n"):
        end = text.find("\n---\n", 3)
        return text[end + 5:] if end >= 0 else text
    return text


def normalize(text, source_path, substitutions):
    """Markdown blocks joined by newlines, whitespace collapsed, substitutions applied."""
    blocks, current = [], []
    for line in text.splitlines() + [""]:
        if not line.strip() or BLOCK_START.match(line):
            if current:
                blocks.append(" ".join(" ".join(current).split()))
            current = [line] if line.strip() else []
        else:
            current.append(line)
    joined = "\n".join(blocks)
    for files, patterns, token in substitutions:
        if files is None or source_path in files:
            for pattern in patterns:
                joined = pattern.sub(token, joined)
    return joined


def display_lines(normalized):
    return [sentence for block in normalized.split("\n") for sentence in SENTENCE_END.split(block) if sentence]


def compare(root, source_path, mirror_path, kind, substitutions):
    """None when equivalent, otherwise the report lines."""
    paths = (checked_path(root, source_path), checked_path(root, mirror_path))
    missing = [p for p, full in zip((source_path, mirror_path), paths) if not os.path.isfile(full)]
    if missing:
        return ["MISSING %s (mirror of %s)" % (m, mirror_path if m == source_path else source_path) for m in missing]
    texts = []
    for full in paths:
        try:
            with open(full, encoding="utf-8") as f:
                text = f.read()
        except (OSError, ValueError) as error:
            raise UsageError("can't read %s: %s" % (full, error))
        texts.append(normalize(body(text, kind), source_path, substitutions))
    if texts[0].split() == texts[1].split():
        return None
    diff = difflib.unified_diff(display_lines(texts[0]), display_lines(texts[1]), source_path, mirror_path, lineterm="")
    return ["DIFF %s <-> %s" % (source_path, mirror_path)] + list(diff)


def parse_arguments(args):
    substitutions, roots, i = None, [], 0
    while i < len(args):
        if args[i] == "--substitutions" and i + 1 < len(args):
            substitutions, i = args[i + 1], i + 2
        elif args[i].startswith("-"):
            raise ArgumentError("unknown option %s" % args[i])
        else:
            roots.append(args[i])
            i += 1
    if len(roots) > 1:
        raise ArgumentError("give at most one repository root")
    scripts=os.path.dirname(os.path.realpath(__file__))
    root = roots[0] if roots else os.path.join(scripts, "..", "..")
    if not roots and (os.path.basename(os.path.dirname(scripts))!=".process" or os.path.isfile(os.path.join(scripts, "..", "release-manifest.json"))):
        sys.path.insert(0,scripts)
        from train_project import project_file
        root=os.path.dirname(os.path.dirname(project_file(scripts)))
    if not os.path.isdir(root):
        raise ArgumentError("%s isn't a directory" % root)
    return root, substitutions


def main(args):
    try:
        root, substitutions_path = parse_arguments(args)
        mirrors = read_mirrors(load_project(root))
        for line in mirrors.skipped:
            print("check-mirrors: " + line)
        if not mirrors.pairs:
            return 0
        substitutions = []
        placeholders = dict(mirrors.placeholders, **{DERIVED: transcript_folder(root)})
        if substitutions_path is not None:
            substitutions = load_substitutions(substitutions_path, placeholders)
        elif mirrors.substitutions == "@process":
            substitutions = load_substitutions(os.path.join(os.path.dirname(os.path.realpath(__file__)),
                                                           "mirror-substitutions.json"), placeholders)
        elif mirrors.substitutions is not None:
            substitutions = load_substitutions(mirrors.substitutions, placeholders, root)
        else:
            print('check-mirrors: skipped substitutions: no --substitutions option and no "mirrors.substitutions" in %s'
                  % PROJECT_FILE)
        return report_pairs(root, mirrors.pairs, substitutions)
    except ArgumentError as error:
        print("check-mirrors: %s\n%s" % (error, USAGE), file=sys.stderr)
        return 2
    except UsageError as error:
        print("check-mirrors: %s" % error, file=sys.stderr)
        return 2


def report_pairs(root, mirror_specs, substitutions):
    """Print each pair that differs, then the count; the exit code."""
    pairs = mirror_pairs(root, mirror_specs)
    failed = 0
    for source_path, mirror_path, kind in pairs:
        report = compare(root, source_path, mirror_path, kind, substitutions)
        if report:
            failed += 1
            print("\n".join(report))
    if failed:
        print("check-mirrors: %d pairs, %d not equivalent" % (len(pairs), failed))
        return 1
    print("check-mirrors: %d pairs, all equivalent" % len(pairs))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
