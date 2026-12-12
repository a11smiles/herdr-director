"""Read-only checks for the instruction pointer and portable process kit (#1770).

Usage: check-instructions.sh [repository-root]. The default root is beside this
script's real .process directory. Exit 0 means every check passed, 1 means a
diagnostic, and 2 means an invalid command. Diagnostics name a file and line.

Markdown links include inline, reference and HTML links, with local fragments;
code examples are not links. Scheduling checks reject recurring instructions,
concrete structured cron declarations and active scheduling calls. Receipt
timestamps, capability limits, placeholders and passive fixture data are allowed.
Portability terms are optional project data, matched without case distinctions;
project.json, project/ and the configured portability.exclude paths are excluded
from that check. Invalid UTF-8 with a NUL byte near its start is binary and unread.
No check reads anything under .process/plans/: those Codex plan records are generated data, not instructions
(#2445). A relative link into that folder must still resolve, but its fragment is not validated.
"""
import ast
import codecs
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import unquote, urlsplit

USAGE = "usage: check-instructions.sh [repository-root]"
if __name__ == "__main__" and len(sys.argv) > 2:
    print(USAGE,file=sys.stderr)
    sys.exit(2)

try:
    from markdown_it import MarkdownIt
    from markdown_it.rules_inline import link as markdown_link, image as markdown_image, autolink, html_inline
except ImportError:
    print("check-instructions: missing CommonMark parser; install requirements-instructions.txt " +
          "in the Python environment running this command", file=sys.stderr)
    raise SystemExit(2)

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from check_test_switches import Failure, LIMIT, read_file  # noqa: E402

POINTER = "Follow [`copilot-instructions.md`](../.process/adapters/copilot/copilot-instructions.md)."
INSTALLED_POINTER = ("Read the installed Copilot adapter at `~/.process/adapters/copilot/copilot-instructions.md` "
                     "on the host or `/run/process-kit/adapters/copilot/copilot-instructions.md` in a managed worker.")
# Plan-review writes a hash-stamped copy of each task's plan here, quoting it word for word. That is generated
# data, not instructions, so no check reads it (the same reason #2408's commit 2c10c385e gives for
# run_codex_full_matrix.py's kit_files).
PLAN_RECORDS = ".process/plans"
SNIFF = 8000  # bytes read to tell a binary file from text, as git does
DEFINITIONS = ("definition-of-ready.md", "definition-of-complete.md", "definition-of-done.md",
               "risk-lanes.md", "qa-matrix.md")
NUMBER_WORD = (r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|" +
               r"fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|" +
               r"sixty|seventy|eighty|ninety|hundred|thousand|million|billion|trillion)")
COUNT = r"(?:[0-9]+|" + NUMBER_WORD + r"(?:[ \t-]+(?:" + NUMBER_WORD + r"|and))*)"
CADENCE = (r"(?:\bevery[ \t]+(?:" + COUNT + r"[ \t]+)?" +
           r"(?:seconds?|minutes?|hours?|days?|weeks?|months?)\b|" +
           r"\bonce[ \t]+(?:a|an|per)[ \t]+(?:second|minute|hour|day|week|month)\b|" +
           r"\b(?:hourly|daily|nightly|weekly|monthly)\b)")
DIRECTIVE = re.compile(r"\b(?:run|runs|report|reports|schedule|scheduled|dispatch|dispatches|check|checks|" +
                       r"review|reviews|poll|polls|execute|executes|send|sends|repeat|repeats)\b[^\n.?!]*?" + CADENCE, re.I)
CRON_KEY = re.compile(r"(?:^|[\s{,\[])['\"]?cron['\"]?\s*[:=]\s*(?:['\"]([^'\"]+)['\"]|([^\n}\],]+))", re.I)
CRON_ARGUMENT = re.compile(r"--cron(?:=|[ \t]+)['\"]([^'\"]+)['\"]", re.I)
CRON = re.compile(r"(?:@(?:annually|yearly|monthly|weekly|daily|midnight|hourly|reboot)|" +
                  r"[0-9*/?,#A-Za-z-]+(?:[ \t]+[0-9*/?,#A-Za-z-]+){4,6})", re.I)


def diagnostic(root, path, message, line=1):
    return "%s:%d: %s" % (Path(path).relative_to(root).as_posix(), line, message)


def text(path):
    return read_file(path, str(path), LIMIT).decode("utf-8")


def checked_text(root, path):
    try:
        if not path.resolve().is_relative_to(root.resolve()):
            raise Failure("path escapes the repository")
        return text(path), []
    except (Failure, OSError, RuntimeError, UnicodeError) as error:
        return "", [diagnostic(root, path, str(error))]


def binary(path):
    """Whether an ordinary file holds a NUL byte in its first SNIFF bytes, as git decides, and isn't valid UTF-8
    (QA round 2 ruling); such a file (an archive, say) is not text and no text check reads it. Valid UTF-8 text with
    a NUL is still checked. Anything unreadable is left for the text read to report."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return False
            chunk = f.read(SNIFF)
            if b"\0" not in chunk:
                return False
            decoder = codecs.getincrementaldecoder("utf-8")()
            while chunk:
                decoder.decode(chunk)
                chunk = f.read(1 << 16)
            decoder.decode(b"", final=True)
            return False
    except UnicodeDecodeError:
        return True
    except OSError:
        return False


def plan_record(root, path):
    """Whether path is inside the plan records folder; every read of a kit file asks this one question."""
    return path.resolve().is_relative_to((root / PLAN_RECORDS).resolve())


def files(root):
    """All ordinary kit text files, including linked folders inside the repository."""
    found, errors = [], []
    boundary = root.resolve()

    def visit(folder, ancestors):
        try:
            resolved = folder.resolve()
        except (OSError, RuntimeError) as error:
            errors.append(diagnostic(root, folder, str(error)))
            return
        if not resolved.is_relative_to(boundary) or resolved in ancestors:
            errors.append(diagnostic(root, folder, "folder escapes the repository or forms a link cycle"))
            return
        try:
            entries = sorted(folder.iterdir())
        except OSError as error:
            errors.append(diagnostic(root, folder, "cannot read folder: " + str(error)))
            return
        for entry in entries:
            try:
                if not entry.resolve().is_relative_to(boundary):
                    errors.append(diagnostic(root, entry, "path escapes the repository"))
                elif plan_record(root, entry):
                    continue
                elif entry.is_dir():
                    visit(entry, ancestors | {resolved})
                elif not binary(entry):
                    found.append(entry)
            except (OSError, RuntimeError) as error:
                errors.append(diagnostic(root, entry, str(error)))

    visit(root / ".process", set())
    return found, errors


def pointer(root, expected=POINTER):
    path = root / ".github/copilot-instructions.md"
    value, errors = checked_text(root, path)
    if not errors and value.replace("\r\n", "\n").rstrip("\n") != expected:
        errors.append(diagnostic(root, path, "expected exact Copilot adapter pointer"))
    return errors


def definitions(root):
    errors = []
    for name in DEFINITIONS:
        _, failed = checked_text(root, root / ".process/definitions" / name)
        errors.extend(failed)
    return errors


def word_limits(root):
    errors = []
    for name in ("AGENTS.md", "CLAUDE.md"):
        path = root / name
        value, failed = checked_text(root, path)
        errors.extend(failed)
        count = 0
        for line, content in enumerate(value.splitlines(), 1):
            count += len(content.split())
            if count > 650:
                errors.append(diagnostic(root, path, "exceeds 650 words", line))
                break
    return errors


def located_rule(rule):
    """Keep parser decisions intact while recording each inline token's line."""
    def parse(state, silent):
        start, previous = state.pos, len(state.tokens)
        accepted = rule(state, silent)
        if accepted and not silent:
            for token in state.tokens[previous:]:
                token.meta.setdefault("source_line", state.src.count("\n", 0, start))
        return accepted
    return parse


def markdown(value):
    parser = MarkdownIt("commonmark")
    parser.inline.ruler.at("link", located_rule(markdown_link))
    parser.inline.ruler.at("image", located_rule(markdown_image))
    parser.inline.ruler.at("autolink", located_rule(autolink))
    parser.inline.ruler.at("html_inline", located_rule(html_inline))
    return parser.parse(value)


class LinkParser(HTMLParser):
    """Rendered HTML links and explicit anchors embedded in Markdown."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.anchors = [], set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if values.get("id"):
            self.anchors.add(values["id"])
        if tag == "a" and values.get("name"):
            self.anchors.add(values["name"])
        key = "src" if tag == "img" else "href"
        if tag in ("a", "img") and values.get(key):
            self.links.append((self.getpos()[0], values[key]))


def links(value):
    result = []
    for block in markdown(value):
        line = block.map[0] + 1 if block.map else 1
        if block.type == "html_block":
            parser = LinkParser()
            parser.feed(block.content)
            result.extend((line + offset - 1, target) for offset, target in parser.links)
        for token in block.children or []:
            if token.type in ("link_open", "image"):
                result.append((line + token.meta["source_line"], token.attrGet("src" if token.type == "image" else "href")))
            elif token.type == "html_inline":
                parser = LinkParser()
                parser.feed(token.content)
                result.extend((line + token.meta["source_line"] + offset - 1, target)
                              for offset, target in parser.links)
    return result


def anchors(value):
    tokens = markdown(value)
    found, counts = set(), {}
    for index, token in enumerate(tokens):
        for item in [token] + (token.children or []):
            if item.type in ("html_block", "html_inline"):
                parser = LinkParser()
                parser.feed(item.content)
                found.update(parser.anchors)
        if token.type == "heading_open":
            heading = "".join(child.content for child in tokens[index + 1].children or []
                              if child.type in ("text", "code_inline", "image"))
            slug = re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
            count = counts.get(slug, 0)
            found.add(slug + ("-%d" % count if count else ""))
            counts[slug] = count + 1
    return found


def link_problem(root, source, target):
    target = html.unescape(target.strip("<>"))
    target = re.sub(r"\\([() ])", r"\1", target)
    try:
        parts = urlsplit(target)
        if parts.scheme or parts.netloc or target.startswith("/"):
            return None
        path = (source.parent / unquote(parts.path)).resolve() if parts.path else source.resolve()
        if not path.is_relative_to(root.resolve()) or not path.exists():
            return "relative link does not resolve: " + target
        if not parts.fragment or plan_record(root, path):
            return None
        if path.is_dir():
            path = path / "README.md"
        content = text(path)
        fragment = unquote(parts.fragment)
        if path.suffix.casefold() in (".md", ".markdown"):
            valid = fragment in anchors(content)
        else:
            match = re.fullmatch(r"L([1-9][0-9]*)(?:-L([1-9][0-9]*))?", fragment)
            valid = bool(match and int(match.group(1)) <= int(match.group(2) or match.group(1)) <= len(content.splitlines()))
        return None if valid else "relative link fragment does not resolve: " + target
    except (Failure, OSError, RuntimeError, ValueError, UnicodeError) as error:
        return "cannot resolve relative link %s: %s" % (target, error)


def relative_links(root, paths=None):
    paths, errors = files(root) if paths is None else (paths, [])
    for path in paths:
        if path.suffix.casefold() not in (".md", ".markdown"):
            continue
        value, failed = checked_text(root, path)
        errors.extend(failed)
        for line, target in links(value):
            problem = link_problem(root, path, target)
            if problem:
                errors.append(diagnostic(root, path, problem, line))
    return errors


def concrete_cron(value):
    return isinstance(value, str) and CRON.fullmatch(value.strip()) is not None


def directive_rows(value):
    # Join wrapped prose without moving offsets or joining separate paragraphs.
    wrapped = re.sub(r"\r(?=\n)", " ", value)
    wrapped = re.sub(r"(?<=[^\n])\n(?=[^\n])", " ", wrapped)
    return [value.count("\n", 0, match.start()) + 1 for match in DIRECTIVE.finditer(wrapped)
            if not re.search(r"\b(?:at most|no more than)\b", match.group(), re.I)]


def command_aliases(tree):
    """Only module-level literal list assignments; no evaluation or dataflow."""
    aliases = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, (ast.List, ast.Tuple)):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    aliases[target.id] = node.value
    return aliases


def python_schedules(value):
    try:
        tree = ast.parse(value)
    except SyntaxError:
        return []
    aliases = command_aliases(tree)
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            doc = ast.get_docstring(node)
            if doc:
                lines.extend(node.body[0].lineno + row - 1 for row in directive_rows(doc))
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", getattr(node.func, "attr", "")).casefold()
        scheduling = any(word in name for word in ("schedule", "cron", "loops_create"))
        if scheduling and any(arg.arg in ("cron", "schedule") and isinstance(arg.value, ast.Constant)
                              and concrete_cron(arg.value.value) for arg in node.keywords):
            lines.append(node.lineno)
        if scheduling and any(isinstance(arg, ast.Constant) and concrete_cron(arg.value) for arg in node.args):
            lines.append(node.lineno)
        invocation = name in ("run", "call", "popen", "check_call", "check_output")
        if not invocation:
            continue
        for arg in node.args:
            if isinstance(arg, ast.Name):
                arg = aliases.get(arg.id, arg)
            if not isinstance(arg, (ast.List, ast.Tuple)):
                continue
            values = [entry.value if isinstance(entry, ast.Constant) else None for entry in arg.elts]
            if values[1:3] == ["loops", "create"]:
                for index, entry in enumerate(values[:-1]):
                    if entry == "--cron" and concrete_cron(values[index + 1]):
                        lines.append(node.lineno)
    return lines


def schedules(root, paths=None):
    paths, errors = files(root) if paths is None else (paths, [])
    for path in paths:
        value, failed = checked_text(root, path)
        errors.extend(failed)
        if path.suffix == ".py":
            rows = python_schedules(value)
        else:
            # A mounted document path can contain both /run/ and a cadence in its filename.
            # Keep the visible link label and all surrounding instructions in the cadence scan.
            prose = re.sub(r"(?<=\]\()/[^()\s]+(?=\))", "", value) if path.suffix == ".md" else value
            rows = directive_rows(prose)
            # Shell continuations are one command, reported at its first line.
            continued = re.sub(r"\\\r?\n", lambda match: " " * len(match.group()), value)
            offset = 0
            for content in continued.splitlines(keepends=True):
                line = value.count("\n", 0, offset) + 1
                structured = any(concrete_cron(match.group(1) or match.group(2)) for match in CRON_KEY.finditer(content))
                call = bool(re.search(r"\b[\w.-]+\s+loops\s+create\b", content)) and any(
                    concrete_cron(match.group(1)) for match in CRON_ARGUMENT.finditer(content))
                if structured or call:
                    rows.append(line)
                offset += len(content)
        errors.extend(diagnostic(root, path, "recurring schedule belongs in the harness configuration", line)
                      for line in sorted(set(rows)))
    return errors


def unique_object(pairs):
    found = {}
    for key, value in pairs:
        if key in found:
            raise ValueError("duplicate key: " + key)
        found[key] = value
    return found


def exclusions(root, items):
    """portability.exclude: repository paths under .process/, each an existing file, or an existing folder written
    with a trailing slash; a malformed or stale entry is a ValueError, so no exclusion silently widens or rots."""
    if not isinstance(items, list):
        raise ValueError("portability.exclude must be a list")
    for item in items:
        if not isinstance(item, str) or not item.startswith(".process/") or "\\" in item or item == ".process/":
            raise ValueError("portability.exclude entries must be paths under .process/: %r" % (item,))
        parts = (item[:-1] if item.endswith("/") else item).split("/")  # one trailing slash; "//" stays malformed
        if any(part in ("", ".", "..") for part in parts):
            raise ValueError("portability.exclude entry is not a plain path: " + item)
        target = root.joinpath(*parts)
        if not (target.is_dir() if item.endswith("/") else target.is_file()):
            raise ValueError("portability.exclude names no %s: %s" % ("folder" if item.endswith("/") else "file", item))
    return items


def portability(root, kit=None, documents=None):
    path = root / ".process/project.json"
    value, errors = checked_text(root, path)
    if errors:
        return errors
    try:
        data = json.loads(value, object_pairs_hook=unique_object)
        if not isinstance(data, dict):
            raise ValueError("project data must be an object")
        if kit is None and "portability" not in data:
            return []
        config = data.get("portability", {"terms": []})
        if not isinstance(config, dict) or not isinstance(config.get("terms"), list):
            raise ValueError("portability.terms must be a list")
        terms = config["terms"]
        if any(not isinstance(term, str) or not term.strip() for term in terms):
            raise ValueError("portability.terms must hold nonempty strings")
        excluded = exclusions(root, config.get("exclude", []))
        identifiers = []
        if kit is not None:
            checkout = str(root.resolve())
            end = r"(?![\w-]|\.[\w.-])"
            identifiers.append((checkout, re.compile(r"(?<![\w./-])" + re.escape(checkout) + end)))
            repo = data.get("repository", {})
            slug = repo.get("slug") if isinstance(repo, dict) else None
            if isinstance(slug, str) and re.fullmatch(r"[\w.-]+/[\w.-]+", slug):
                identifiers.append((slug, re.compile(r"(?<![\w.-])" + re.escape(slug) + r"(?:\.git)?" + end, re.I)))
    except (Failure, ValueError, UnicodeError, RecursionError) as error:
        return [diagnostic(root, path, str(error))]
    paths, errors = files(root) if documents is None else (documents, [])
    boundary = kit or root
    for entry in paths:
        relative = entry.relative_to(kit or root / ".process")
        if relative == Path("project.json") or relative.parts[0] == "project":
            continue
        named = (Path(".process") / relative).as_posix()
        if any(named == item or (item.endswith("/") and named.startswith(item)) for item in excluded):
            continue
        value, failed = checked_text(boundary, entry)
        errors.extend(failed)
        for line, content in enumerate(value.splitlines(), 1):
            for term in terms:
                if term.casefold() in content.casefold():
                    errors.append(diagnostic(boundary, entry, "project-specific term: " + term, line))
            for identifier, pattern in identifiers:
                if pattern.search(content):
                    errors.append(diagnostic(boundary, entry, "project-specific identifier: " + identifier, line))
    return errors


def installed_instructions(root, kit):
    errors = pointer(root, INSTALLED_POINTER) + word_limits(root)
    mandatory = [kit / "definitions" / name for name in DEFINITIONS]
    mandatory.append(kit / "adapters/copilot/copilot-instructions.md")
    for path in mandatory:
        _, failed = checked_text(kit, path)
        errors.extend(failed)
    # Only traverse published instruction directories. A machine install can also contain
    # user-owned state, project evidence, cached environments and temporary worktrees.
    documents = [path for name in ("adapters", "definitions", "guide", "roles", "skills", "workflows")
                 for path in (kit / name).rglob("*") if path.suffix.lower() in (".md", ".markdown")]
    documents.extend(kit.glob("*.md"))
    errors.extend(relative_links(kit, documents))
    programs = [path for name in ("bin", "adapters", "runtime", "scripts", "skills", "brokers")
                for path in (kit / name).rglob("*") if path.is_file() and
                (path.suffix in (".py", ".sh", ".json") or not path.suffix and os.access(path, os.X_OK))]
    errors.extend(schedules(kit, documents + programs))
    errors.extend(portability(root, kit, documents))
    errors.extend(relative_links(root, [root / "AGENTS.md", root / "CLAUDE.md"]))
    return errors


def main(args):
    if len(args) > 1:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        root = Path(args[0]).resolve() if args else Path(__file__).resolve().parents[2]
        if not args and (os.environ.get("PROCESS_PROJECT_ROOT") or not (root / ".process/project.json").is_file()):
            from train_project import project_file
            root=Path(project_file()).parent.parent
    except (OSError, RuntimeError, ValueError) as error:
        source = args[0] if args else os.environ.get("PROCESS_PROJECT_ROOT", __file__)
        print("%s:1: cannot resolve repository root: %s" % (source, error), file=sys.stderr)
        return 2
    if not root.is_dir():
        print("%s:1: repository root is not a directory" % (args[0] if args else root), file=sys.stderr)
        return 2
    if (root / ".process/journal.allowed-signers").is_file() and not (root / ".process/scripts").exists():
        errors = installed_instructions(root, Path(__file__).resolve().parents[1])
    else:
        errors = []
        for check in (pointer, definitions, word_limits, relative_links, schedules, portability):
            errors.extend(check(root))
    for error in dict.fromkeys(errors):
        print(error, file=sys.stderr)
    if errors:
        return 1
    data = json.loads(text(root / ".process/project.json"))
    if "portability" not in data and not (root / ".process/journal.allowed-signers").is_file():
        print("skipped: optional portability terms are absent")
    print("check-instructions: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
