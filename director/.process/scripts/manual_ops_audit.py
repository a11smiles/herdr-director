"""Find the instructions that have an agent run an issue change or docker by hand, and check the checklist that
records them. Run through manual-ops-audit.

  scan [--root DIR] [--gh]
      Lists every direct docker command and issue-mutation command in every tracked file under the folders named by
      <root>/.process/project/manual-ops.json ("folders"), and whether a "covered" entry of that file covers it.
  checklist FILE [--root DIR] [--gh] [--train REF]
      Validates a checklist (the committed copy or one exported from the issue body) against the tree.

<root> defaults to the checkout holding this script and must be a git work tree: the file list is
`git -C <root> ls-files` and ancestry is `git merge-base --is-ancestor`, so a checkout or a
`git worktree add --detach` of any commit works and an exported folder is refused.

The configuration is {"folders": [<folder>...], "covered": [{"file", "line", "command", "ordinal", "task", "op"}...]}.
An occurrence is one command, identified by its file, the physical line it starts on, its normalized command (`docker
inspect`, `gh issue edit`, `gh api`) and its ordinal, its 1-based position among identical commands starting on
that line. A covered entry covers exactly the occurrence whose four identity fields equal its own, never a second
command. "op" is the operation identifier of the gap (`op:<slug>` in the Task and the checklist).

Each file is split into logical commands before matching: a line ending in an odd number of backslashes, the last
not inside single quotes or a shell comment, is joined to the next, and each prose paragraph
(blank-line separated, and cut at each list item, heading or table row) is collapsed to one line, so a command
broken across lines is still found; in a fenced code block (``` or ~~~, closed by the same character at least as
long) and in every file that isn't Markdown, each logical line is its own command, so a newline without a
backslash ends it, unless a quote opened on the line closes on a later line of the block or file (a quote that
never closes there joins nothing). A command also ends at an unquoted `;`, `|`, `&&`, background `&` (not a redirection such as
`2>&1`) or `#` comment. A match is reported at its first physical line. A `gh api` command writes only
through its option tokens (the shell words of its arguments): a method other than GET, a body option (-f, -F,
--field, --raw-field, --input) without a GET method, or a GraphQL mutation in a field named query; text inside an
argument value is never an option.

Output of scan: `file:line: <command> covered by #<task>` or `... NOT COVERED`, `stale: ...` for an entry that
matches no occurrence, `<file>: binary, not scanned` for a file that isn't UTF-8 text, and a count line. With --gh,
each covering Task is read (`gh issue view`, a read only) and must be open, of type Task, and its body must hold
the entry's file path and `op:<slug>`.

Checklist rows (a line starting `- [ ]` or `- [x]` followed by a backtick or `**`):
  file box     - [ ] `<file>` (<n> lines)             then instruction rows for that file, or
               - [ ] `<file>` (<n> lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
  script row   - [ ] `<file>:<line>` - <manual step> - script: `<script path>` (skill `<name>`)
               (the line, or the skill's own SKILL.md as the file, names the skill)
  follow-up    - [ ] `<file>:<line>` - <manual step> - follow-up: #<n> `op:<slug>`
Text may follow the form. A checked box needs `merged: <full sha>`; with --train that commit must exist and be an
ancestor of the ref.

Exit codes: 0 every occurrence covered and no stale entry (scan) or every row passes (checklist); 1 otherwise;
2 bad arguments, configuration or root.
"""
import collections
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
from train_project import checkout_for
USAGE = """usage: manual-ops-audit scan [--root DIR] [--gh]
       manual-ops-audit checklist FILE [--root DIR] [--gh] [--train REF]"""
CONFIG = os.path.join(".process", "project", "manual-ops.json")
PROJECT = os.path.join(".process", "project.json")
GATE = ".process/scripts/manual-ops-audit"
KIT = Path(HERE).parent
KIT_PREFIXES = ("/run/process-kit/", "$HOME/.process/")
SKILL_FILE = ".claude/skills/%s/SKILL.md"  # a skill's own file names that skill by being it
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SHA = re.compile(r"[0-9a-f]{40}")
DOCKER_SUBCOMMANDS = ("run exec inspect ps rm rmi stop start kill pull push build compose logs cp images image network "
                      "volume container create restart port stats top info version login logout tag commit system save "
                      "load buildx context events wait rename update pause unpause diff export import history attach "
                      "search manifest plugin swarm service stack node secret config trust builder").split()
DOCKER = re.compile(r"(?<![\w/.-])(docker-compose(?![\w-]|\.\w)|docker\s+(?:%s)(?![\w-])|docker\s+-)" %
                    "|".join(DOCKER_SUBCOMMANDS))
GH_VERBS = (("issue", "create edit comment close reopen delete transfer lock unlock pin unpin develop"),
            ("project", "item-add item-edit item-delete item-archive item-create field-create field-delete"),
            ("label", "create edit delete clone"))
GH = re.compile(r"(?<![\w/.-])gh\s+(?:%s)(?![\w-])" % "|".join(
    r"(?:%s)\s+(?:%s)" % (noun, "|".join(verbs.split())) for noun, verbs in GH_VERBS))
GH_API = re.compile(r"(?<![\w/.-])gh\s+api(?![\w-])")
NEXT_COMMAND = re.compile(r"(?<![\w/.-])(?:gh|docker|docker-compose)\s")
# A background `&` ends a command; the `&` of a redirection (`2>&1`, `>&2`, `<&0`, `&>file`) doesn't.
ARGUMENT_END = re.compile(r"`|;|&&|\||(?<![<>])&(?!>)")
METHOD_NAME = re.compile(r"[A-Za-z]+")
BODY_OPTIONS = ("-f", "-F", "--field", "--raw-field", "--input")
# The `gh api` options that take a value; the next token is that value even when it looks like an option.
SHORT_VALUE_OPTIONS = ("-X", "-f", "-F", "-H", "-q", "-t", "-p")
VALUE_OPTIONS = ("--method", "--field", "--raw-field", "--input", "--header", "--jq", "--template", "--preview",
                 "--cache", "--hostname")
MUTATION = re.compile(r"\bmutation\b")
FENCE = re.compile(r"\s*(`{3,}|~{3,})(.*)")
BLOCK_START = re.compile(r"\s*(#+ |[-*] |\d+\. |\||>)")
Occurrence = collections.namedtuple("Occurrence", "file line command ordinal")
Unit = collections.namedtuple("Unit", "text offsets first last")


class Refused(Exception):
    """A usage, root or configuration problem: exit 2."""


def git(root, *args, check=True):
    run = subprocess.run(["git", "-C", root] + list(args), capture_output=True, text=True, check=False)
    if check and run.returncode:
        raise Refused("%s is not a git work tree: %s" % (root, run.stderr.strip() or "git failed"))
    return run


def work_tree(root):
    root = os.path.realpath(root)
    git(root, "rev-parse", "--is-inside-work-tree")
    return root


def read_text(path):
    """The file's text, or None when it isn't UTF-8 (a binary file)."""
    with open(path, "rb") as f:
        data = f.read()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def is_markdown(file):
    return file.lower().endswith((".md", ".markdown"))


def fence_closes(fence, opening):
    """Whether a fence line (match of FENCE) opens a block (none is open) or closes the open one: the same
    delimiter character, at least as long, and nothing after it. Any other fence line is content of the block."""
    if opening is None:
        return True
    run = fence.group(1)
    return run[0] == opening[0] and len(run) >= opening[1] and not fence.group(2).strip()


ANSI_QUOTE = "$'"  # the state inside $'...', where a backslash escapes the next character, so \' doesn't close it


def opener(text, k):
    """(kind, length) of the quote that opens at text[k], or None. The one place that knows the quote forms:
    ' and " and $' (ANSI_QUOTE); the line joining, the boundary mask and the tokenizer all read quotes through it
    and through `quote_close`."""
    if text[k] == "$" and text[k + 1:k + 2] == "'":
        return ANSI_QUOTE, 2
    if text[k] in "'\"":
        return text[k], 1
    return None


def quote_close(text, k, kind):
    """The index of the quote that closes a `kind` quote, looking from text[k] inside it, or -1 when it doesn't
    close in the text. A backslash escapes the next character inside " and $' and is literal inside '."""
    k = max(k, 0)
    while k < len(text):
        if text[k] == "\\" and kind != "'":
            k += 2
        elif text[k] == kind[-1]:
            return k
        else:
            k += 1
    return -1


def shell_state(text, state=None):
    """(the quote still open at the end of the text, one of ' " or $' (ANSI_QUOTE), or None, and whether the text
    ends inside a comment), given the quote open at its start. A comment is an unquoted `#` that starts a word and runs to the end of the
    line; a quote inside a comment doesn't count, and nor does one that is escaped."""
    k = 0
    while k < len(text):
        if state is not None:
            end = quote_close(text, k, state)
            if end < 0:
                return state, False
            state, k = None, end + 1
            continue
        char = text[k]
        found = opener(text, k)
        if char == "\\":
            k += 2
        elif found:
            state, k = found[0], k + found[1]
        elif char == "#" and (k == 0 or text[k - 1].isspace()):
            k = text.find("\n", k)
            if k < 0:
                return None, True
            k += 1
        else:
            k += 1
    return state, False


def open_quote(text, state=None):
    """The quote character still open at the end of the text, or None."""
    return shell_state(text, state)[0]


def continues(line, state, shell=True):
    """Whether a line is continued by the newline after it: it ends in an odd number of backslashes (an even
    number is escaped backslashes) and, in shell text, the last of them is neither inside single quotes, where a
    backslash is literal, nor in a comment, which the newline ends. `state` is the quote open at the start of the
    line; prose (`shell` false) has no quotes or comments."""
    trailing = len(line) - len(line.rstrip("\\"))
    if trailing % 2 == 0:
        return False
    quote, comment = shell_state(line[:len(line) - trailing], state) if shell else (None, False)
    return quote not in ("'", ANSI_QUOTE) and not comment


Logical = collections.namedtuple("Logical", "first text extra fence")


def logical_lines(lines, markdown):
    """The lines of a file with each continuation joined: [Logical(first physical line, text, extra physical lines
    joined into it, whether it is a fence delimiter)]. The quote open in a code block or a script is carried from
    line to line, so a backslash at the end of a line inside single quotes joins nothing."""
    out = []
    opening = None  # (delimiter character, length) of the open fenced block
    state = None  # the quote open at the start of the next line, in code
    k = 0
    while k < len(lines):
        code = opening is not None or not markdown
        first, parts, inside = k + 1, [lines[k]], state if code else None
        while continues(parts[-1], inside, code) and k + 1 < len(lines):
            inside = open_quote(parts[-1], inside) if code else None
            k += 1
            parts.append(lines[k])
        k += 1
        state = open_quote(parts[-1], inside) if code else None
        pieces = [p[:-1] if i < len(parts) - 1 else p for i, p in enumerate(parts)]
        text = " ".join(p.strip() if i else p for i, p in enumerate(pieces))
        fence = FENCE.match(text) if markdown else None
        if fence and fence_closes(fence, opening):
            opening = None if opening else (fence.group(1)[0], len(fence.group(1)))
            state = None
            out.append(Logical(first, text, len(parts) - 1, True))
        else:
            out.append(Logical(first, text, len(parts) - 1, False))
    return out


def quote_span(logical, k, line):
    """How many of the logical lines from index k on a command holds that opens a quote on `line` and closes it
    later: 0 when `line` leaves none open, when no later line closes it before the code block (a fence delimiter)
    or the file ends."""
    if not open_quote(line):
        return 0
    text = line
    for j in range(k, len(logical)):
        if logical[j].fence:
            return 0
        text += "\n" + logical[j].text
        if not open_quote(text):
            return j - k + 1
    return 0


def units(text, file):
    """The logical commands of a file: each a Unit of one collapsed line and, for every physical line it holds, the
    offset where that line starts in the collapsed text. Prose (Markdown) wraps; code blocks and other files do
    not."""
    markdown = is_markdown(file)
    lines = text.split("\n")
    out = []
    current = []  # [(first physical line number, text, extra physical lines joined into it)]
    in_block = False  # inside a fenced block

    def flush():
        if current:
            collapsed, offsets = "", []
            for number, part, _ in current:
                if collapsed:
                    collapsed += " "
                offsets.append((len(collapsed), number))
                collapsed += part.strip()
            out.append(Unit(collapsed, offsets, current[0][0], current[-1][0] + current[-1][2]))
            del current[:]

    logical = logical_lines(lines, markdown)
    k = 0
    while k < len(logical):
        first, line, extra, delimiter = logical[k]
        k += 1
        if delimiter:
            flush()
            in_block = not in_block
            continue
        if not line.strip():
            flush()
            continue
        in_code = in_block or not markdown
        if not in_code and BLOCK_START.match(line):
            flush()
        current.append((first, line, extra))
        if in_code:  # in a code block or a script an uncontinued newline outside a quote ends the command
            for more in logical[k:k + quote_span(logical, k, line)]:
                current.append(more[:3])
                k += 1
            flush()
    flush()
    return out


def line_of(unit, offset):
    number = unit.first
    for start, physical in unit.offsets:
        if start <= offset:
            number = physical
    return number


def quoted(text):
    """Per character, whether it is inside a quoted string or escaped by a backslash. A quote with no closing quote
    is an apostrophe in prose, not a quote."""
    mask = [False] * len(text)
    k = 0
    while k < len(text):
        char = text[k]
        if char == "\\" and k + 1 < len(text):
            mask[k] = mask[k + 1] = True
            k += 2
            continue
        found = opener(text, k)
        if found:
            end = quote_close(text, k + found[1], found[0])
            if end >= 0:
                for j in range(k, end + 1):
                    mask[j] = True
                k = end + 1
                continue
        k += 1
    return mask


def arguments(text, start):
    """The text of a `gh api` command after `gh api`: up to a closing backtick, a shell separator or the next
    command, none of them inside quotes or escaped. A comment (an unquoted `#` that starts a word) ends the text."""
    rest = text[start:]
    mask = quoted(rest)
    comment = [k for k, char in enumerate(rest) if char == "#" and not mask[k] and (k == 0 or rest[k - 1].isspace())]
    if comment:
        rest = rest[:comment[0]]
    ends = [m.start() for pattern in (ARGUMENT_END, NEXT_COMMAND) for m in pattern.finditer(rest) if not mask[m.start()]]
    return rest[:min(ends)] if ends else rest


def shell_tokens(args):
    """The shell words of the arguments with their quotes removed. A quote that never closes ends the words: what
    follows it is dropped."""
    tokens = []
    word = None  # the word being read; None between words, "" for an empty quoted word
    k = 0
    while k < len(args):
        char = args[k]
        found = opener(args, k)
        if char.isspace():
            if word is not None:
                tokens.append(word)
                word = None
            k += 1
        elif char == "\\":
            word = (word or "") + args[k + 1:k + 2]
            k += 2
        elif found:
            end = quote_close(args, k + found[1], found[0])
            if end < 0:
                # An unclosed quote (an apostrophe in prose): keep the words read before it and stop.
                return tokens
            word = (word or "") + unquote(args[k + found[1]:end], found[0])
            k = end + 1
        else:
            word = (word or "") + char
            k += 1
    if word is not None:
        tokens.append(word)
    return tokens


ANSI_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"'}


def unquote(body, kind):
    """The text a quoted `kind` string stands for: ' keeps everything; " drops the backslash before " and \\;
    $' resolves the escapes it knows and keeps any other backslash and character."""
    if kind == "'":
        return body
    allowed = ANSI_ESCAPES if kind == ANSI_QUOTE else {'"': '"', "\\": "\\"}
    out, k = "", 0
    while k < len(body):
        if body[k] == "\\" and body[k + 1:k + 2] in allowed and k + 1 < len(body):
            out += allowed[body[k + 1]]
            k += 2
        else:
            out += body[k]
            k += 1
    return out


def api_options(tokens):
    """([method], [body flag], [field value]) of the option tokens of `gh api`: the methods named, the body flags
    (-f, -F, --field, --raw-field, --input) and the values of the fields. A token that is the value of an option is
    never an option."""
    methods, bodies, fields = [], [], []
    k = 0
    while k < len(tokens):
        token = tokens[k]
        k += 1
        name, equals, value = token.partition("=") if token.startswith("--") else (token, "", "")
        if token.startswith("--") and name in VALUE_OPTIONS:
            if not equals:
                value = tokens[k] if k < len(tokens) else ""
                k += 1
            kind = name
        elif token[:2] in SHORT_VALUE_OPTIONS:
            kind = token[:2]
            value = token[2:]
            if not value:
                value = tokens[k] if k < len(tokens) else ""
                k += 1
        else:
            continue
        if kind in ("-X", "--method"):
            methods.append(value)
        elif kind in BODY_OPTIONS:
            bodies.append(kind)
            if kind != "--input":
                fields.append(value)
    return methods, bodies, fields


def api_mutates(args):
    """Whether `gh api` with these arguments writes: a method other than GET, a body option (which makes gh POST)
    without a GET method, or a GraphQL mutation in a field named query. Only option tokens count, never text
    inside an argument value."""
    methods, bodies, fields = api_options(shell_tokens(args))
    if any(field.startswith("query=") and MUTATION.search(field) for field in fields):
        return True
    methods = [m.group(0).upper() for m in map(METHOD_NAME.match, methods) if m]
    if methods:
        return any(m != "GET" for m in methods)
    return bool(bodies)


def matches(unit):
    """[(offset, normalized command)] of every direct docker and issue-mutation command in the unit."""
    found = []
    for m in DOCKER.finditer(unit.text):
        command = re.sub(r"\s+", " ", m.group(1))
        found.append((m.start(), "docker" if command == "docker -" else command))
    for m in GH.finditer(unit.text):
        found.append((m.start(), re.sub(r"\s+", " ", m.group(0))))
    for m in GH_API.finditer(unit.text):
        if api_mutates(arguments(unit.text, m.end())):
            found.append((m.start(), "gh api"))
    return sorted(found)


def occurrences(text, file):
    """Every occurrence in a file's text, with its ordinal among identical commands starting on the same line."""
    seen = collections.Counter()
    out = []
    for unit in units(text, file):
        for offset, command in matches(unit):
            line = line_of(unit, offset)
            seen[(line, command)] += 1
            out.append(Occurrence(file, line, command, seen[(line, command)]))
    return sorted(out, key=lambda o: (o.line, o.command, o.ordinal))


def load_config(root):
    relocated = os.path.join(root, ".process-records", "notes", "manual-ops.json")
    path = relocated if os.path.isfile(relocated) else os.path.join(root, CONFIG)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as error:
        raise Refused("%s: %s" % (CONFIG, error))
    if not isinstance(data, dict) or not isinstance(data.get("folders"), list) or not data["folders"] or \
            not all(isinstance(f, str) and f for f in data["folders"]) or not isinstance(data.get("covered"), list):
        raise Refused('%s: expected {"folders": [folder...], "covered": [entry...]}' % CONFIG)
    entries = []
    for k, entry in enumerate(data["covered"], 1):
        where = "%s: covered entry %d" % (CONFIG, k)
        if not isinstance(entry, dict) or set(entry) != {"file", "line", "command", "ordinal", "task", "op"}:
            raise Refused("%s needs exactly file, line, command, ordinal, task and op" % where)
        for key in ("line", "ordinal", "task"):
            if type(entry[key]) is not int or entry[key] < 1:
                raise Refused("%s: %s must be a positive integer" % (where, key))
        if not all(isinstance(entry[key], str) and entry[key] for key in ("file", "command", "op")) or \
                not SLUG.fullmatch(entry["op"]):
            raise Refused("%s: file and command must be text and op a lowercase hyphenated slug" % where)
        entries.append(entry)
    return data["folders"], entries


def installed_name(path):
    for prefix in KIT_PREFIXES:
        if path.startswith(prefix):
            name = path[len(prefix):]
            if not name or any(part in ("", ".", "..") for part in name.split("/")):
                return None
            return name
    return None


@lru_cache(maxsize=1)
def installed_files():
    try:
        records = json.loads((KIT / "release-manifest.json").read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refused("cannot read installed release manifest: %s" % error)
    if not isinstance(records, dict):
        raise Refused("invalid installed release manifest file list")
    return records


def installed_file(name, executable=False):
    record = installed_files().get(name)
    path = KIT / name
    if not isinstance(record, dict) or path.resolve() != path or not path.is_file():
        return None
    if executable and not (type(record.get("mode")) is int and record["mode"] & 0o111 and os.access(path, os.X_OK)):
        return None
    return path


def inventory(root, folders):
    paths, project_folders = {}, []
    for folder in folders:
        name = installed_name(folder)
        if name in ("roles", "workflows"):
            for entry in installed_files():
                if entry.startswith(name + "/"):
                    logical = folder + entry[len(name):]
                    path = installed_file(entry) if installed_name(logical) == entry else None
                    if path is None:
                        raise Refused("missing or invalid installed inventory file: " + logical)
                    paths[logical] = path
        elif os.path.isabs(folder) or folder.startswith(("$", "~")) or ".." in folder.split("/"):
            raise Refused("unsupported inventory folder: " + folder)
        else:
            project_folders.append(folder)
    if project_folders:
        listing = git(root, "ls-files", "-z", "--", *project_folders).stdout
        paths.update((path, os.path.join(root, path)) for path in listing.split("\0") if path)
    return paths


def script_names(root, script):
    name = installed_name(script)
    if name is not None:
        if re.fullmatch(r"(?:scripts|adapters/codex/scripts)/[\w.-]+", name) and installed_file(name, True):
            return [prefix + name for prefix in KIT_PREFIXES]
    elif not os.path.isabs(script) and not script.startswith(("$", "~")) and ".." not in script.split("/"):
        path = Path(root, script).resolve()
        if Path(root).resolve() in path.parents and path.is_file():
            return [script]
    return []


def scan_tree(root, folders):
    """([Occurrence], [binary file], {file: text}, [file]) of every tracked file under the folders."""
    found, binary, texts = [], [], {}
    paths = inventory(root, folders)
    files = sorted(paths)
    for file in files:
        text = read_text(paths[file])
        if text is None:
            binary.append(file)
            continue
        texts[file] = text
        found += occurrences(text, file)
    return found, binary, texts, files


def repository_slug(root):
    try:
        with open(os.path.join(root, PROJECT), encoding="utf-8") as f:
            return json.load(f)["repository"]["slug"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused("%s has no repository.slug" % PROJECT)


class Tasks:
    """Reads each Task once with gh (reads only) and says why it doesn't cover a file and operation."""

    def __init__(self, root):
        self.slug = repository_slug(root)
        self.cache = {}

    def read(self, number):
        if number not in self.cache:
            run = subprocess.run(["gh", "issue", "view", str(number), "--repo", self.slug, "--json",
                                  "state,issueType,body"], capture_output=True, text=True, check=False)
            try:
                if run.returncode:
                    raise ValueError(run.stderr.strip())
                self.cache[number] = json.loads(run.stdout)
            except ValueError:
                self.cache[number] = None
        return self.cache[number]

    def problem(self, number, file, op):
        """None when task `number` is open, a Task, and names the file and `op:<op>`; else the reason."""
        issue = self.read(number)
        if issue is None:
            return "task #%d can't be read" % number
        kind = issue.get("issueType")
        kind = kind.get("name") if isinstance(kind, dict) else kind
        body = issue.get("body") or ""
        if str(issue.get("state")).upper() != "OPEN" or kind != "Task" or file not in body or \
                not re.search(r"(?<![\w-])op:%s(?![\w-])" % re.escape(op), body):
            return "task #%d does not cover op:%s at %s" % (number, op, file)
        return None


def scan(root, use_gh, out):
    folders, entries = load_config(root)
    found, binary, texts, files = scan_tree(root, folders)
    by_identity = {(e["file"], e["line"], e["command"], e["ordinal"]): e for e in entries}
    tasks = Tasks(root) if use_gh else None
    bad = covered = 0
    used = set()
    for file in binary:
        print("%s: binary, not scanned" % file, file=out)
    for o in found:
        label = o.command + (" [%d]" % o.ordinal if o.ordinal > 1 else "")
        entry = by_identity.get((o.file, o.line, o.command, o.ordinal))
        if entry is None:
            print("%s:%d: %s NOT COVERED" % (o.file, o.line, label), file=out)
            bad += 1
            continue
        used.add((o.file, o.line, o.command, o.ordinal))
        why = tasks.problem(entry["task"], o.file, entry["op"]) if tasks else None
        if why:
            print("%s:%d: %s %s" % (o.file, o.line, label, why), file=out)
            bad += 1
        else:
            print("%s:%d: %s covered by #%d" % (o.file, o.line, label, entry["task"]), file=out)
            covered += 1
    stale = [e for e in entries if (e["file"], e["line"], e["command"], e["ordinal"]) not in used]
    for e in stale:
        print("stale: %s:%d: %s [%d] (task #%d) matches no occurrence" % (
            e["file"], e["line"], e["command"], e["ordinal"], e["task"]), file=out)
    print("%d files scanned, %d binary not scanned, %d occurrences, %d covered, %d not covered, %d stale" % (
        len(files) - len(binary), len(binary), len(found), covered, bad, len(stale)), file=out)
    return 0 if not bad and not stale else 1


ROW = re.compile(r"- \[([ xX])\] (?=`|\*\*)(.*)")
FILE_BOX = re.compile(r"`([^`:]+)` \((\d+ lines|binary, not scanned)\)(?: - (no manual step) - checked by `([^`]+)`)?(.*)")
STEP = re.compile(r"`([^`]+):(\d+)` - (.+?) - (?:script: `([^`]+)` \(skill `([^`]+)`\)|follow-up: #(\d+) `op:([^`]+)`)(.*)")


def merged_problem(root, checked, rest, train):
    """Why a checked box is rejected, or None."""
    if not checked:
        return None
    on = " on %s" % train if train else ""
    m = re.search(r"merged: ([0-9a-fA-F]{40})(?![0-9a-zA-Z])", rest)
    if not m:
        return "checked without a merged change" + on
    if train:
        sha = m.group(1).lower()
        if git(root, "cat-file", "-e", sha + "^{commit}", check=False).returncode or \
                git(root, "merge-base", "--is-ancestor", sha, train, check=False).returncode:
            return "checked without a merged change on %s" % train
    return None


def unit_at(texts, file, line):
    """The collapsed text of the logical command holding the physical line, or the line itself."""
    for unit in units(texts[file], file):
        if unit.first <= line <= unit.last:
            return unit.text
    return texts[file].split("\n")[line - 1]


def row_problem(row, texts, files, root):
    """The reason a script or follow-up row is malformed, or None: line range, the script and skill named."""
    file, line, step, script, skill, task, op, rest = row
    if file not in texts:
        return "%s is not a scanned text file" % file
    length = len(texts[file].split("\n")) - (1 if texts[file].endswith("\n") else 0)
    if line < 1 or line > length:
        return "line %d is past the end of %s (%d lines)" % (line, file, length)
    if script:
        names = script_names(root, script)
        if not names:
            return "script %s does not exist" % script
        local_skill = os.path.isdir(os.path.join(root, ".claude", "skills", skill))
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", skill) or not (local_skill or (
                installed_name(script) and installed_file("skills/%s/SKILL.md" % skill))):
            return "skill %s does not exist" % skill
        text = unit_at(texts, file, line)
        if not any(name in text for name in names):
            return "line %d of %s does not name %s" % (line, file, script)
        if skill not in text and file != SKILL_FILE % skill:
            return "line %d of %s does not name the skill %s" % (line, file, skill)
        return None
    if not SLUG.fullmatch(op):
        return "operation identifier op:%s is malformed" % op
    return None


def checklist(path, root, use_gh, train, out):
    folders, entries = load_config(root)
    found, binary, texts, files = scan_tree(root, folders)
    by_identity = {(e["file"], e["line"], e["command"], e["ordinal"]): e for e in entries}
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().split("\n")
    except (OSError, UnicodeDecodeError) as error:
        raise Refused("%s: %s" % (path, error))
    tasks = Tasks(root) if use_gh else None
    failures = []
    boxes = collections.defaultdict(list)  # file -> [(number, checked, no manual step)]
    rows = collections.defaultdict(list)  # file -> [(number, line, task, op)]
    count = 0

    def fail(number, why):
        failures.append("checklist:%d: %s" % (number, why))

    for number, text in enumerate(lines, 1):
        m = ROW.fullmatch(text)
        if not m:
            continue
        count += 1
        checked, rest = m.group(1) != " ", m.group(2)
        box = FILE_BOX.fullmatch(rest)
        if box:
            file, size, quiet, script, tail = box.groups()
            if file not in files:
                fail(number, "%s is not a tracked file of %s" % (file, ", ".join(folders)))
                continue
            expected = "binary, not scanned" if file in binary else "%d lines" % (
                len(texts[file].split("\n")) - (1 if texts[file].endswith("\n") else 0))
            if size != expected:
                fail(number, "%s holds %s, not %s" % (file, expected, size))
            if quiet and script != GATE and not (installed_name(script) == "scripts/manual-ops-audit"
                                                  and script_names(root, script)):
                fail(number, "a file with no manual step is checked by `%s`" % GATE)
            why = merged_problem(root, checked, tail, train)
            if why:
                fail(number, why)
            boxes[file].append((number, checked, bool(quiet)))
            continue
        step = STEP.fullmatch(rest)
        if not step:
            fail(number, "malformed row: expected `<file>:<line>` - <manual step> - script: `<path>` (skill `<name>`) "
                         "or follow-up: #<n> `op:<slug>`, or a file box `<file>` (<n> lines)")
            continue
        file, line, text_, script, skill, task, op, tail = step.groups()
        row = (file, int(line), text_, script, skill, int(task) if task else None, op, tail)
        why = row_problem(row, texts, files, root) or merged_problem(root, checked, tail, train)
        if not why and row[5] is not None:
            if row[5] < 1:
                why = "task number must be a positive integer"
            elif tasks:
                why = tasks.problem(row[5], file, op)
        if why:
            fail(number, why)
            continue
        rows[file].append((number, row[1], row[5], op))
    for file in files:
        if len(boxes[file]) != 1:
            failures.append("checklist:0: %s has %d file boxes, expected exactly one" % (file, len(boxes[file])))
            continue
        number, checked, quiet = boxes[file][0]
        listed = [o for o in found if o.file == file]
        if quiet and (rows[file] or listed):
            fail(number, "%s says no manual step but has %s" % (file, "rows" if rows[file] else "a scan match"))
        if not quiet and not rows[file]:
            fail(number, "%s has no instruction row and isn't marked no manual step" % file)
    for o in found:
        entry = by_identity.get((o.file, o.line, o.command, o.ordinal))
        label = "%s:%d %s" % (o.file, o.line, o.command)
        if entry is None:
            failures.append("checklist:0: %s is not covered by a configuration entry" % label)
        elif not any(r[1] == o.line and r[2] == entry["task"] and r[3] == entry["op"] for r in rows[o.file]):
            failures.append("checklist:0: %s has no follow-up row with #%d op:%s" % (label, entry["task"], entry["op"]))
    for failure in failures:
        print(failure, file=out)
    print("checklist: %d rows, %d failed" % (count, len(failures)), file=out)
    return 0 if not failures else 1


def options(args, allowed):
    """(positionals, flags): --root, --train take a value, --gh doesn't; anything else is refused."""
    flags, positional, k = {}, [], 0
    while k < len(args):
        arg = args[k]
        if arg == "--gh" and "--gh" in allowed:
            flags[arg] = True
        elif arg in ("--root", "--train") and arg in allowed and k + 1 < len(args) and arg not in flags:
            flags[arg] = args[k + 1]
            k += 1
        elif arg.startswith("-"):
            raise Refused(USAGE)
        else:
            positional.append(arg)
        k += 1
    return positional, flags


def main(argv, out=sys.stdout):
    try:
        if not argv or argv[0] not in ("scan", "checklist"):
            raise Refused(USAGE)
        if argv[0] == "scan":
            positional, flags = options(argv[1:], ("--root", "--gh"))
            if positional:
                raise Refused(USAGE)
            return scan(work_tree(flags.get("--root") or checkout_for(HERE)), "--gh" in flags, out)
        positional, flags = options(argv[1:], ("--root", "--gh", "--train"))
        if len(positional) != 1:
            raise Refused(USAGE)
        return checklist(positional[0], work_tree(flags.get("--root") or checkout_for(HERE)), "--gh" in flags,
                         flags.get("--train"), out)
    except Refused as error:
        print("manual-ops-audit: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
