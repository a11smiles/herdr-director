"""Tests of the train's delivery-exemption boundary (#2324): the one procedure (criterion 1, T1) and the one comment
reader and parser (criterion 8, T8). They read the repository's files only; nothing is run.

Usage: python3 -I -B run_train_exemption_boundary.py
"""
import ast
import os
import re
import shlex
import subprocess
import unittest
from unittest.mock import patch

here = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(here, "..", "..", ".."))
SKILLS = (".claude/skills/record-exemption/SKILL.md", ".github/skills/record-exemption/SKILL.md")
ENTRY_POINTS = (".process/adapters/codex/hourly-train-build.md", ".process/adapters/codex/twice-daily-merge-train.md",
                ".process/adapters/codex/codex-review.md")
EXEMPTIONS = ".process/project/delivery-exemptions.md"
SECTION_LINK = "delivery-exemptions.md#verifying-at-train-time"
SKILL_LINK = ".claude/skills/record-exemption/SKILL.md#verify-at-train-time"
FOLDERS = (".process/scripts", ".process/adapters/codex/scripts", ".claude/scripts")
PARSER = ".claude/scripts/delivery_check.py"
# The shared process ships the same parser, which the train loads through train.exemptionCheck.
KIT_PARSER = ".process/scripts/delivery_check.py"
PARSERS = (PARSER, KIT_PARSER)
ASSEMBLER = ".process/scripts/train-assemble.py"
# (a1) the heading's text, and (a2) a regex of an entry check or the heading: delivery_check.py's alone (plan v8).
FORMAT_TEXT = re.compile(r"(?i:Product-owner delivery exemption)|Wiki entry|Exempt lines|exempt \(approved")
REGEX_TEXT = re.compile(r"has no Refs|has no Lane|has no \(\?:Refs|Product-owner delivery exemption", re.IGNORECASE)
MATCHERS = {"match", "search", "fullmatch", "findall", "finditer", "sub", "subn", "split"}
MARKER_MATCHERS = MATCHERS - {"sub", "subn", "split"}
REGEX_FUNCTIONS = MATCHERS | {"compile", "escape", "purge", "template"}
SHELL_MATCHERS = {"grep", "egrep", "rg"}
COMMENT_READ = re.compile(r"--json[ =\"']+(?:[a-zA-Z]+,)*comments\b|\bcomments\s*[({]|/comments(?![\w-])|\bbodyText\b")
# S92 and S101 identify each existing operation by function, line and expression.
# Columns distinguish operations that occur more than once on the same line.
READER_PROTOCOLS = {
    PARSER: ("delivery exemptions", (), ()),
    ".claude/scripts/director_activity.py": ("issue activity dates", (), ()),
    ".claude/scripts/edit_issue.py": ("edit read-back", (), (
        ("same_text", 64, 52, (r"read.replace('\r\n', '\n')", r"read.replace('\r\n', '\n').strip()"),
         "normalize line endings and whitespace before comparing the posted text"),
    )),
    ".process/scripts/edit_issue.py": ("edit read-back", (), (
        ("same_text", 62, 52, (r"read.replace('\r\n', '\n')", r"read.replace('\r\n', '\n').strip()"),
         "normalize line endings and whitespace before comparing the posted text"),
    )),
    ".claude/scripts/new_issue.py": ("new issue workflow", (), ()),
    ".claude/scripts/open_pr.py": ("review thread context", (), (
        ("thread_lines", 391, 18, ("'    ' + line",), "indent the review thread preview"),
        ("thread_lines", 391, 44, ("thread['comments']['nodes'][0]['body'].splitlines()",),
         "indent each line of the review thread preview"),
    )),
    ".process/scripts/open_pr.py": ("review thread context", (), (
        ("thread_lines", 387, 18, ("'    ' + line",), "indent the review thread preview"),
        ("thread_lines", 387, 44, ("thread['comments']['nodes'][0]['body'].splitlines()",),
         "indent each line of the review thread preview"),
    )),
    ".claude/scripts/resume_check.py": ("resume markers", ("RESUMED",), (
        ("continued", 199, 51, ("isinstance(c['body'], str)",), "check body types before normalizing them"),
        ("continued", 199, 12, ("c['body'].strip()",), "normalize a Resumed marker before comparing its blockers"),
        ("continued", 199, 82, ("c['body'].strip()", "c['body'].strip().startswith('Resumed:')"),
         "filter the comments to existing Resumed markers"),
    )),
    ".claude/scripts/start_task.py": ("Question answers", ("ANSWERED",), (
        ("answered", 155, 11, ("isinstance(body, str)",), "validate the last comment's type"),
        ("answered", 156, 14, ('''TypeError("#%d's last comment body isn't a string: %r" % (sub['number'], body))''',),
         "format the unexpected body into the type error"),
        ("answered", 157, 31, ("body.strip()",), "ignore surrounding whitespace on the close-date marker"),
    )),
    ".process/adapters/codex/scripts/set-verdict.py": ("verdict markers", (), (
        ("has_marker", 395, 15, ("start.search(body)",), "match the dynamically constructed verdict and head marker"),
    )),
    ".process/scripts/pr-metadata.py": ("PR provenance", ("QA_HEADER", "REVIEW_MARKER"), (
        ("qa_rows", 1102, 38, ("node.get('body') or ''",), "substitute empty text for a missing QA comment body"),
        ("qa_rows", 1104, 16, ("text.splitlines()",), "read Markdown QA table rows in the PR and comments"),
    )),
    ".process/scripts/provenance-check.py": ("provenance claims", (), (
        ("normalize", 334, 15, ("text.translate(CURLY)",), "normalize curly quotes"),
        ("normalize", 337, 11, ("straight[index]", "straight[index] in '*_'"), "identify an emphasis marker"),
        ("normalize", 339, 33, ("straight[end]", "straight[end] in '*_'"), "find the end of the emphasis run"),
        ("normalize", 341, 35, ("straight[index - 1]", "straight[index - 1].isalnum()"),
         "check the character before the emphasis run"),
        ("normalize", 342, 35, ("straight[end]", "straight[end].isalnum()"),
         "check the character after the emphasis run"),
        ("normalize", 344, 29, ("straight[i]",), "retain the positions of the kept emphasis characters"),
        ("normalize", 347, 12, ("kept.append((straight[index], index, index + 1))",),
         "retain the other characters with their source spans"),
        ("normalize", 347, 25, ("straight[index]",), "read the character at its source position"),
        ("parse_item", 423, 24, ("Comment(c['body'], c['createdAt'], c['url'], None)",),
         "store the comment body with its source metadata"),
        ("parse_item", 429, 63, ("c.body + c.created_at", "c.body + c.created_at + c.url"),
         "collect the fetched comment text and metadata for response-shape validation"),
        ("parse_comment", 455, 19, ("Comment(data['body'], data['created_at'], None, int(owner.rsplit('/', 1)[1]))",),
         "store a linked comment body with its source metadata"),
        ("spans", 384, 24, ("normalized.find(self.needle, position)",), "find the cited quote"),
        ("spans", 385, 19, ("index < 0",), "check whether the quote was found"),
        ("spans", 387, 16, ("found.append((index, index + len(self.needle)))",), "store the quote's span"),
        ("spans", 388, 27, ("index + len(self.needle)",), "continue searching after the quoted text"),
        ("spans", 390, 22, ("m.start()",), "get the start of the ruling match"),
        ("spans", 390, 33, ("m.end()",), "get the end of the ruling match"),
        ("spans", 390, 51, ("self.pattern.finditer(normalized)",), "find rulings by name"),
        ("spans", 391, 21, ("spans[a]", "spans[a][0]"), "map the match start to its source position"),
        ("spans", 391, 34, ("spans[b - 1]", "spans[b - 1][1]"), "map the match end to its source position"),
    )),
    ".process/scripts/ready-check.py": ("readiness answers", ("ANSWERED",), (
        ("is_open", 143, 11, ("not answered_comment(comments[-1].get('body'))",), "check the canonical answer on the last comment"),
        ("answered_comment", 147, 31, ("(body or '').strip()",), "normalize the answer before matching its close date"),
    )),
    ".process/scripts/review-queue.py": ("review markers", ("MARKER", "LIST_LINE", "LOCATION"), (
        ("marker_lines", 483, 41, (r"line.rstrip('\r')",), "normalize the review marker's line ending"),
        ("marker_lines", 483, 72, (r"(body or '').split('\n')",), "match review markers on whole lines"),
        ("last_review", 604, 15, ("entry['body'] or ''",), "default to empty text when the review comment has no body"),
        ("last_review", 608, 24, (r"body.split('\n')",), "read the finding lines below a review marker"),
        ("last_review", 609, 41, (r"line.rstrip('\r')",), "normalize the finding's line ending"),
        ("last_review", 614, 13, (r"re.search('\\b%s\\b' % re.escape(not_ready), body)",),
         "match the configured legacy Not Ready marker"),
    )),
    ".process/scripts/set_status.py": ("issue status", (), ()),
    ASSEMBLER: ("Ready markers and candidate comment snapshots for the shared exemption parser", (), (
        ("issue_of", 555, 50, ("comment['body'] or ''",), "default an empty issue comment body"),
        ("pr_of", 567, 57, ("comment['body'] or ''",), "default an empty PR comment body"),
        ("head_status", 605, 16, ("issue['comments']",), "walk the closing issue's comments"),
        ("head_status", 606, 21, ("pattern.finditer(body)",), "find the Ready verdict marker"),
        ("screen", 816, 66, ("comment['body']", "comment['body'].splitlines()"),
         "recognize a claimed exemption heading when the project grants no delivery exemptions, so the PR is dropped"),
        ("screen", 815, 30, ("re.fullmatch('#{1,6}[ \\\\t]+Product-owner delivery exemption[ \\\\t]*', next((line for line in comment['body'].splitlines() if line.strip()), ''))",),
         "match the claimed exemption heading on the first non-blank line of a comment"),
        ("screen", 816, 98, ("line.strip()",), "skip blank lines before the first line"),
        ("screen", 817, 45, ("pr['comments']",), "walk the candidate's comments for that heading"),
    )),
    ".process/scripts/train-publish.py": ("publication markers", (), (
        ("marked", 604, 19, ("text.startswith(line)",), "match the generated publication marker"),
        ("marked", 604, 91, ("body['body'].splitlines()",), "check each comment line for the publication marker"),
    )),
}
READER_PROTOCOLS[KIT_PARSER] = READER_PROTOCOLS[PARSER]
SHARED_PATTERNS = {"EXEMPTION_HEADING", "FENCE_CLOSE", "QUOTE", "LINK", "WIKI_ENTRY"}
SHARED_LABELS = {"WIKI_ENTRY_LABEL", "EXEMPT_LINES_LABEL", "EXEMPTION_HEADING_TEXT", "FENCE"}
BODY_PARSERS = {"split_exemption", "parse_exemption", "wiki_links", "parse_answer", "question_entries",
                "read_drop_markers"}
# train-assemble loads delivery_check through train.exemptionCheck instead of importing project code.
ASSEMBLER_PARSERS = {711: "exemptions.parse_exemption", 826: "self.exemptions.parse_exemption",
                     832: "self.exemptions.parse_exemption"}
TEXT_PARSERS = {"split", "rsplit", "partition", "rpartition", "splitlines", "startswith", "endswith", "find", "index",
                "count", "replace", "strip", "lstrip", "rstrip"}
SHELL_PART = re.compile(r'''\\.|"(?:\\.|[^"\\])*"|'[^']*'|(?<![^\s;|&()])#.*''')
SHELL_WORD = re.compile(r'''(?:\\.|"(?:\\.|[^"\\])*"|'[^']*'|[^\s;&|"'\\])+|[;&|\n]+''')
SHEBANG = re.compile(r"^#![^\n]*[ /](python[0-9.]*|bash|sh)(?:\s|$)")
COMMAND = re.compile(r"`(?:gh|git|python(?:3(?:\.[0-9]+)?)?|bash|sh|(?:\.{0,2}/)?[^\s`]+\.(?:sh|py)|"
                     r"[^\s`]*/[^\s`]+)(?:\s|`)")
MARKDOWN_CODE = re.compile(
    r"^[ \t]*(?P<fence>`{3,}|~{3,})[^\n]*\n(?P<block>.*?)^[ \t]*(?P=fence)[ \t]*$"
    r"|(?P<indented>(?:(?<=\n\n)|\A)(?:(?: {4}|\t)[^\n]+\n?)+)"
    r"|(?P<ticks>`+)(?P<inline>[^`\n]+)(?P=ticks)", re.M | re.S)
VERIFICATION_SCRIPTS = {"delivery-check.sh", "delivery_check.py", "record-exemption.sh", "record_exemption.py",
                        "exemption-wiki-check.sh", "exemption_wiki_check.py"}
CALLERS = (".claude/scripts/record_exemption.py", ".claude/scripts/exemption_wiki_check.py",
           ".process/scripts/record_exemption.py", ".process/scripts/exemption_wiki_check.py")
REPORT_LITERALS = {
    # trunk-check counts delivery-check stdout. The process kit cannot import project scripts (ADR-0015).
    ".process/scripts/trunk-check.py": {
        (726, "exempt (approved "), (728, "exit 0; %d exempt (approved ...) lines; log %s"),
    },
    # train-assemble drops a PR that claims an exemption when the project grants none; it has no parser to load then.
    ".process/scripts/train-assemble.py": {
        (815, r"#{1,6}[ \t]+Product-owner delivery exemption[ \t]*"),
    },
    # pr-metadata tells the operator how to request an exemption when raising the risk lane.
    ".process/scripts/pr-metadata.py": {
        (191, "Refused: PR #%d's lane %s is below %s, which risk %s requires. Raise the lane: change the task issue's "
              "Context `Lane:` line and the PR body to %s, give every new commit `Lane: %s`, and for each earlier own "
              "commit get a product-owner delivery exemption `commit <sha8> has no Lane: %s line`. "
              "See the project delivery-exemption procedure. Never lower the risk below what the diff supports."),

    },
}


def text(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def section(document, heading):
    """The lines of `document` from the `## <heading>` line to the next `## ` heading."""
    found = re.search(r"^## %s\n(.*?)(?=^## |\Z)" % re.escape(heading), document, re.S | re.M)
    return found.group(1) if found else None


def tracked_scripts():
    """Every non-test script file under FOLDERS, by its repository path."""
    listed = subprocess.run(["git", "-C", ROOT, "ls-files", *FOLDERS], capture_output=True, text=True,
                            check=True).stdout.splitlines()
    return [path for path in listed if "/tests/" not in path and os.path.isfile(os.path.join(ROOT, path))
            and script_kind(path, text(path))]


def script_kind(path, source):
    if path.endswith(".py"):
        return "python"
    if path.endswith(".sh"):
        return "shell"
    match = SHEBANG.match(source)
    if match:
        return "python" if match[1].startswith("python") else "shell"
    return None


def docstrings(tree):
    """The ids of the docstring constants of a module, class or function."""
    return {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body
            and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}


def strings(node):
    return [part for part in ast.walk(node) if isinstance(part, ast.Constant) and isinstance(part.value, str)]


def heading_problems(path, source):
    """(a1) The heading's text in a code string literal of any non-test file other than delivery_check.py (a
    non-Python file: its text outside `#` comment lines); docstrings and comments are prose."""
    if path in PARSERS:
        return []
    if script_kind(path, source) == "shell":
        return ["%s: (a1) %s" % (path, match.group(0)) for match in FORMAT_TEXT.finditer(strip_comments(source))]
    tree = ast.parse(source)
    skipped = docstrings(tree)
    return ["%s: (a1) %s" % (path, node.value[:60]) for node in strings(tree)
            if id(node) not in skipped and FORMAT_TEXT.search(node.value)
            and (node.lineno, node.value) not in REPORT_LITERALS.get(path, ())]


def imports(tree, module):
    """Names that refer to the module or to individual imports from it."""
    modules, names = {module}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(part.asname or part.name for part in node.names if part.name == module)
        elif isinstance(node, ast.ImportFrom) and node.module == module:
            names.update((part.asname or part.name, part.name) for part in node.names)
    return modules, names


def member(node, bindings):
    modules, names = bindings
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.Attribute) and getattr(node.value, "id", None) in modules:
        return node.attr
    return None


def literal_assignments(tree):
    """String literals bound to a name by one assignment."""
    assigned = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    assigned.setdefault(target.id, []).extend(strings(node.value))
    return assigned


def used_literals(node, assigned):
    """Strings used directly or through a name, without following another assignment."""
    yield from strings(node)
    for name in ast.walk(node):
        if isinstance(name, ast.Name):
            yield from assigned.get(name.id, ())


def regex_arguments(tree, calls, assigned):
    """String literals supplied as re patterns."""
    regex = imports(tree, "re")
    for call in calls:
        if member(call.func, regex) in REGEX_FUNCTIONS - {"escape", "purge"}:
            for argument in [*call.args[:1], *(kw.value for kw in call.keywords if kw.arg == "pattern")]:
                yield from used_literals(argument, assigned)


def parsing_literals(tree, assigned):
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            yield from used_literals(node, assigned)
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", None) in TEXT_PARSERS:
            for argument in [*node.args[:1], *(kw.value for kw in node.keywords if kw.arg in {"sep", "prefix", "suffix"})]:
                yield from used_literals(argument, assigned)


def pattern_problems(path, source):
    """(a2) Entry or heading patterns used for matching or parsing outside delivery_check.py."""
    if path in PARSERS:
        return []
    if script_kind(path, source) == "shell":
        return ["%s: %s" % (path, match.group(0)) for command in shell_commands(source)
                for pattern in shell_patterns(command) for match in REGEX_TEXT.finditer(pattern)]
    tree = ast.parse(source)
    assigned = literal_assignments(tree)
    calls = (node for node in ast.walk(tree) if isinstance(node, ast.Call))
    checked = dict.fromkeys(regex_arguments(tree, calls, assigned))
    return ["%s: %s" % (path, literal.value[:60]) for literal in checked
            if REGEX_TEXT.search(literal.value) and (literal.lineno, literal.value) not in REPORT_LITERALS.get(path, ())]


def strip_comments(source):
    return SHELL_PART.sub(lambda match: "" if match.group(0).startswith("#") else match.group(0), source)


def shell_commands(source):
    """The words of each shell command, honoring quoting, comments and separators."""
    command = []
    for match in SHELL_WORD.finditer(strip_comments(source.replace("\\\n", ""))):
        word = match[0]
        if all(char in ";&|\n" for char in word):
            if command:
                yield command
                command = []
        else:
            try:
                command.extend(shlex.split(word))
            except ValueError:
                continue
    if command:
        yield command


def shell_patterns(command, *, fixed=False):
    """Regex operands of a shell match or a grep command."""
    operators = {"=~", "=", "==", "!="} if fixed else {"=~"}
    if "[" in command or "[[" in command or "test" in command:
        return [operand for index, flag in enumerate(command[1:-1], 1) if flag in operators
                for operand in (command[index - 1:index + 2:2] if fixed else command[index + 1:index + 2])]
    matcher = next((index for index, word in enumerate(command) if os.path.basename(word) in SHELL_MATCHERS), None)
    if matcher is None:
        return []
    command = command[matcher:]
    flags = set(command[1:])
    if not fixed and ({"-F", "--fixed-strings"} & flags
                      or os.path.basename(command[0]) == "grep" and not {"-E", "--extended-regexp"} & flags):
        return []
    options = {"-e", "--regexp"}
    explicit = [pattern for flag, pattern in zip(command, command[1:]) if flag in options]
    explicit.extend(word.split("=", 1)[1] for word in command[1:] if word.startswith("--regexp="))
    if explicit:
        return explicit
    if {"-f", "--file"} & set(command[1:]):
        return []
    return [next((word for word in command[1:] if not word.startswith("-")), "")]


def argument_markers(values):
    """A comment read's command-line or GraphQL selectors, irrespective of the script's purpose."""
    pairs = list(zip(values, values[1:]))
    post = ("-X", "POST") in pairs
    if "--comments" in values or any(flag == "--json" and "comments" in value.split(",") for flag, value in pairs):
        yield "--json comments" if "--comments" not in values else "--comments"
    for value in values:
        yield from markers(value, post)
        if re.search(r"\.(?:comments)(?:\[|\.|\b)", value):
            yield "jq comments"


def markers(value, post=False):
    for match in COMMENT_READ.finditer(value):
        marker = match.group()
        if marker != "/comments" or not post:
            yield "--json comments" if marker.startswith("--json") else marker


def gh_command(words):
    return any(words[i:i + 2] in (["gh", "api"], ["gh", "pr"], ["gh", "issue"])
               for i in range(len(words)))


def verification_commands(document, expected):
    """Find S100 verification invocations within inline code and fenced code blocks."""
    seen_expected = False
    for match in MARKDOWN_CODE.finditer(document):
        source = (match["block"] or match["indented"] or match["inline"] or "").strip()
        if source == expected:
            yield match[0] if seen_expected else source
            seen_expected = True
            continue
        for words in shell_commands(source):
            while words and (words[0] in {"if", "elif", "then", "else", "do", "!", "command", "exec", "env"}
                             or re.match(r"[A-Za-z_]\w*=", words[0])):
                words = words[1:]
            if not words:
                continue
            executable = os.path.basename(words[0])
            if executable in VERIFICATION_SCRIPTS:
                yield source
            elif re.fullmatch(r"python[0-9.]*|bash|sh", executable):
                script = next((word for word in words[1:] if not word.startswith("-")), "")
                if os.path.basename(script) in VERIFICATION_SCRIPTS:
                    yield source
            elif (gh_command(words) or executable == "curl") and any(argument_markers(words)):
                yield source


def command_values(node, assigned):
    if isinstance(node, (ast.List, ast.Tuple)):
        args = node.elts
    elif isinstance(node, ast.Call):
        args = node.args
    else:
        return []
    return ["".join(part.value for part in used_literals(arg, assigned)) for arg in args]


def reader_calls(tree, assigned):
    """Commands and argv lists that select comments, including queries held in a local name."""
    for node in ast.walk(tree):
        values = command_values(node, assigned)
        if not values:
            continue
        name = getattr(node.func, "id", getattr(node.func, "attr", None)) if isinstance(node, ast.Call) else None
        if name in {"run", "check_output", "Popen", "system", "popen"}:
            for value in values:
                if "gh " not in value:
                    continue
                for command in shell_commands(value):
                    if gh_command(command) and (found := list(argument_markers(command))):
                        yield node, command, found
        listing = name in {"api_listing", "listing"}
        direct = name == "gh" or listing
        if not direct and not gh_command(values):
            continue
        if direct and values[:1] != ["api"] and not listing:
            if values[:2] not in (["pr", "view"], ["issue", "view"]):
                continue
        found = list(argument_markers(values))
        if not found and listing:
            # A formatted endpoint may end in /comments before its substitutions are read.
            found = [marker for arg in node.args for literal in strings(arg)
                     for marker in markers(literal.value)]
        if found:
            yield node, values, found


def valid_jq(expression):
    """Recognize only jq paths, enumeration, pipelines and object construction."""
    tokens = re.findall(r"[A-Za-z_][A-Za-z_0-9]*|\[\]|[^\s]", expression)
    position = 0

    def take(token):
        nonlocal position
        if position < len(tokens) and tokens[position] == token:
            position += 1
            return True
        return False

    def field():
        nonlocal position
        if position < len(tokens) and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", tokens[position]):
            position += 1
            return True
        return False

    def selection():
        if take("."):
            field()
            while position < len(tokens):
                if take("[]"):
                    continue
                if take("."):
                    if not field():
                        return False
                    continue
                break
            return True
        if not take("{"):
            return False
        while field():
            if take(":") and not pipeline():
                return False
            if not take(","):
                return take("}")
        return False

    def pipeline():
        if not selection():
            return False
        while take("|"):
            if not selection():
                return False
        return True

    if not pipeline():
        return False
    while take(","):
        if not pipeline():
            return False
    return position == len(tokens)


def valid_template(expression):
    """Recognize field references, nested ranges and literal text in a Go template."""
    depth, offset = 0, 0
    field = r"\.(?:[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)?"
    for match in re.finditer(r"\{\{(.*?)\}\}", expression, re.S):
        if "{{" in expression[offset:match.start()]:
            return False
        action = match[1].strip()
        if re.fullmatch(r"range\s+" + field, action):
            depth += 1
        elif action == "end" and depth:
            depth -= 1
        elif not re.fullmatch(field, action):
            return False
        offset = match.end()
    return bool(expression) and depth == 0 and "{{" not in expression[offset:]


SHAPING = {"--jq": ("jq", valid_jq), "-q": ("jq", valid_jq),
           "--template": ("template", valid_template), "-t": ("template", valid_template)}


def output_shaping(values):
    for index, value in enumerate(values):
        flag, separator, expression = value.partition("=")
        if flag in SHAPING:
            operand = values[index + 1] if index + 1 < len(values) else ""
            yield flag, expression if separator else operand
        elif value.startswith(("-q", "-t")) and len(value) > 2:
            yield value[:2], value[2:]


def shaping_problems(path, commands):
    for values in commands:
        for flag, expression in output_shaping(values):
            name, valid = SHAPING[flag]
            if not valid(expression):
                yield "%s: (b3) %s must only select comment fields: %s" % (path, name, expression)


def workflow_comment_operations(path,tree):
    # These workers read their own verdict or escalation protocol. Keep permission tied to each
    # reviewed expression, including the HTTP method, function, line and column.
    exact = {
        ".claude/scripts/save_verdict_comment.py": {
            ("read_comments",62,16): "set_status.gh('api', 'repos/%s/issues/%d/comments' % (set_status.REPOSITORY, number), '--paginate', '--slurp')",
        },
        ".process/scripts/plan_review.py": {
            ("marked_comments",740,10): "run_tool(['gh', 'api', '--paginate', 'repos/%s/issues/%d/comments' % (slug, number), '--jq', '.[] | @json'])",
            ("delete_comment",753,11): "['gh', 'api', '-X', 'DELETE', 'repos/%s/issues/comments/%d' % (slug, ident)]",
        },
    }.get(path,{})
    permitted = set()
    for function in tree.body:
        if not isinstance(function,ast.FunctionDef) or not exact:
            continue
        for node in ast.walk(function):
            expected = exact.get((function.name,getattr(node,"lineno",None),getattr(node,"col_offset",None)))
            if expected and ast.unparse(node)==expected:
                permitted.update(ast.walk(node))
    return permitted


def python_reader_markers(tree, assigned, commands, permitted):
    """Find standalone REST strings, inline shell commands and GraphQL selectors."""
    skipped = docstrings(tree)
    inline = {id(literal) for node in ast.walk(tree) if isinstance(node, (ast.Call, ast.List, ast.Tuple))
              and ("-X", "POST") in zip(command_values(node, assigned), command_values(node, assigned)[1:])
              for argument in (node.args if isinstance(node, ast.Call) else node.elts)
              for literal in strings(argument)}
    for literal in strings(tree):
        if id(literal) in skipped or id(literal) in inline or literal in permitted:
            continue
        if re.search(r"\b(?:gh|curl)\s+", literal.value):
            for command in shell_commands(literal.value):
                yield from argument_markers(command)
        else:
            yield from markers(literal.value)
    for node, _, found in commands:
        if node not in permitted:
            yield from found


def read_problems(path, source):
    """(b), (e) Only known Python readers may read comments, with selection-only output shaping."""
    if script_kind(path, source) == "shell":
        commands = [(command, tuple(dict.fromkeys(argument_markers(command)))) for command in shell_commands(source)
                    if gh_command(command) or "curl" in command]
        return (["%s: (e) %s" % (path, marker) for _, markers in commands for marker in markers]
                + list(shaping_problems(path, (command for command, markers in commands
                                               if markers and gh_command(command)))))
    tree = ast.parse(source)
    assigned = literal_assignments(tree)
    commands = list(reader_calls(tree, assigned))
    skipped = docstrings(tree)
    inline = [command for literal in strings(tree) if id(literal) not in skipped and "gh " in literal.value
              for command in shell_commands(literal.value) if gh_command(command) and any(argument_markers(command))]
    permitted = workflow_comment_operations(path,tree)
    found = list(dict.fromkeys(shaping_problems(path, [*(values for node, values, _ in commands
                                                       if node not in permitted), *inline])))
    if path not in READER_PROTOCOLS:
        found.extend("%s: (b2) %s" % (path, marker)
                     for marker in dict.fromkeys(python_reader_markers(tree, assigned, commands,permitted)))
    return found


def exemption_script(path, source):
    return path in CALLERS or (path not in READER_PROTOCOLS
                               and re.search(r"delivery[- ]exemptions?|exemption[_-]wiki|record[_-]exemption",
                                             path + "\n" + source, re.I) is not None)


def fence_problems(path, source):
    """(a3) A fence literal used in a regex, comparison or string parsing operation."""
    if not exemption_script(path, source):
        return []
    if script_kind(path, source) == "shell":
        commands = list(shell_commands(source))
        assigned = {word.split("=", 1)[0] for command in commands for word in command
                    if re.match(r"^\w+=", word) and "```" in word}
        return ["%s: (a3) %s" % (path, word) for command in commands for word in shell_patterns(command, fixed=True)
                if "```" in word or (word.startswith("$") and word[1:].strip("{}") in assigned)]
    tree = ast.parse(source)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assigned = literal_assignments(tree)
    checked = set(regex_arguments(tree, calls, assigned)) | set(parsing_literals(tree, assigned))
    return ["%s: (a3) %s" % (path, literal.value) for literal in sorted(checked, key=lambda node: node.lineno)
            if "```" in literal.value]


def body_receiver(node):
    """Return the record from an indexed or retrieved body field."""
    if isinstance(node, ast.Attribute) and node.attr in {"body", "bodyText"}:
        return node.value
    if isinstance(node, ast.Subscript):
        receiver, key = node.value, node.slice
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args:
        receiver, key = node.func.value, node.args[0]
    else:
        return None
    return receiver if isinstance(key, ast.Constant) and key.value in {"body", "bodyText"} else None


def local_nodes(scope):
    """Walk one scope without collecting the names of nested functions and classes."""
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            yield node
            pending.extend(ast.iter_child_nodes(node))


def derived_names(assignments, depends_on, inherited=()):
    """Follow assignments until every name derived from the source expressions is included."""
    names = set(inherited)
    while True:
        added = {name.id for target, value in assignments if depends_on(value, names)
                 for name in ast.walk(target) if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)}
        if added <= names:
            return names
        names.update(added)


def uses_name(node, names):
    return any(isinstance(part, ast.Name) and part.id in names for part in ast.walk(node))


def body_operation_inputs(node):
    """Yield operands of operators and conditions that act on a body without a call."""
    if isinstance(node, (ast.BinOp, ast.AugAssign, ast.BoolOp, ast.UnaryOp, ast.FormattedValue, ast.Starred)):
        yield from ast.iter_child_nodes(node)
    elif isinstance(node, (ast.If, ast.IfExp, ast.While, ast.Assert)):
        yield node.test
    elif isinstance(node, ast.comprehension):
        yield from node.ifs
    elif isinstance(node, getattr(ast, "Match", ())):
        yield node.subject


def parameter_values(signature, call):
    """Pair the arguments supplied in a local call with the function's parameter names."""
    positional = signature.posonlyargs + signature.args
    if isinstance(call.func, ast.Attribute) and positional and positional[0].arg in {"self", "cls"}:
        positional = positional[1:]
    yield from ((parameter.arg, value) for parameter, value in zip(positional, call.args))
    if signature.vararg is not None:
        yield from ((signature.vararg.arg, value) for value in call.args[len(positional):])
    keyword_names = {parameter.arg for parameter in signature.args + signature.kwonlyargs}
    for keyword in call.keywords:
        if keyword.arg in keyword_names:
            yield keyword.arg, keyword.value
        elif signature.kwarg is not None:
            yield signature.kwarg.arg, keyword.value


def call_targets(path, tree, definitions):
    """Bind local function names and functions imported from scanned script modules."""
    local = definitions[path]
    modules = {}
    names = {}

    def module_paths(name):
        matching = [file for file in definitions if os.path.basename(file) == name.rsplit(".", 1)[-1] + ".py"]
        nearby = [file for file in matching if os.path.dirname(file) == os.path.dirname(path)]
        return nearby or matching

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for binding in node.names:
                modules[binding.asname or binding.name] = module_paths(binding.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            for binding in node.names:
                names[binding.asname or binding.name] = [(file, binding.name) for file in module_paths(node.module)]

    def targets(function):
        if isinstance(function, ast.Name):
            bindings = [(path, function.id)] if function.id in local else names.get(function.id, ())
        elif isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name):
            receiver = function.value.id
            if receiver in modules:
                bindings = [(file, function.attr) for file in modules[receiver]]
            else:
                return [(path, target) for target in local.get(function.attr, ())
                        if (parameters := target.args.posonlyargs + target.args.args)
                        and parameters[0].arg in {"self", "cls"}]
        else:
            bindings = ()
        return [(file, target) for file, name in bindings for target in definitions[file].get(name, ())]

    return targets


def shared_label_problems(path, tree, shared):
    """(c3) Shared labels can construct output text. The compiled heading cannot be assigned to a local name."""
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for expression in ast.walk(tree):
        label = member(expression, shared)
        if label == "EXEMPTION_HEADING":
            parent = parents.get(expression)
            enclosing = parents.get(parent) if isinstance(parent, ast.Attribute) else parent
            if not isinstance(enclosing, ast.Call):
                yield "%s: (c3) line %d reads a shared comment label" % (path, expression.lineno)
        elif label in SHARED_LABELS and not builds_text(path, expression, parents):
            yield "%s: (c3) line %d reads a shared comment label" % (path, expression.lineno)


def builds_text(path, expression, parents):
    """Recognize the exact HEADING assignment and the three writers' return expressions."""
    if path not in (CALLERS[0], CALLERS[2]):
        return False
    parent = parents.get(expression)
    concatenation = isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Add)
    if not (concatenation or isinstance(parent, ast.List)):
        return False
    if (concatenation and parent.right is expression
            and isinstance(parent.left, ast.Constant) and parent.left.value == "## "):
        assignment = parents.get(parent)
        if isinstance(assignment, ast.Assign) and isinstance(parents.get(assignment), ast.Module):
            target = assignment.targets
            return (len(target) == 1 and isinstance(target[0], ast.Name) and target[0].id == "HEADING"
                    and isinstance(expression, ast.Attribute) and expression.attr == "EXEMPTION_HEADING_TEXT"
                    and isinstance(expression.value, ast.Name) and expression.value.id == "delivery_check")
    while isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Add):
        parent = parents.get(parent)
    if isinstance(parent, ast.List):
        join = parents.get(parent)
        if (isinstance(join, ast.Call) and isinstance(join.func, ast.Attribute) and join.func.attr == "join"
                and isinstance(join.func.value, ast.Constant) and isinstance(join.func.value.value, str)
                and join.args == [parent] and not join.keywords):
            parent = join
        parent = parents.get(parent)
    if not isinstance(parent, ast.Return):
        return False
    function = parents.get(parent)
    while function is not None and not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
        function = parents.get(function)
    return (isinstance(function, ast.FunctionDef) and isinstance(parents.get(function), ast.Module)
            and function.name in {"comment_body", "fresh_entry", "question_body"})


def scan_callers(path, tree, definitions, incoming, follow):
    """(c) Check comment-body operations and pass tainted arguments to the functions that receive them."""
    shared, regex = imports(tree, "delivery_check"), imports(tree, "re")
    json_calls = imports(tree, "json")
    collections_calls = imports(tree, "collections")
    assigned = literal_assignments(tree)
    command_reads = list(reader_calls(tree, assigned))
    readers = {id(node) for node, _, markers in command_reads if "/comments" in markers}
    connections = {id(node) for node, _, markers in command_reads
                   if any(marker == "--json comments" or marker.startswith("comments") for marker in markers)}
    connections.update(id(node) for node in ast.walk(tree)
                       if isinstance(node, ast.Call) and member(node.func, shared) == "read_question")
    # The exact escalation read serializes whole comment records as JSON lines.
    # Its argv is neither a comment body nor a transformation selecting body text.
    permitted = workflow_comment_operations(path,tree)
    text_reads = {id(node) for node, values, _ in command_reads if node not in permitted
                  and ("--comments" in values or any(output_shaping(values)))}
    targets = call_targets(path, tree, definitions)
    constants = {target.id: node.value for node in tree.body
                 if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None
                 for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
                 if isinstance(target, ast.Name)}
    record_constructors = {name for name, value in constants.items() if isinstance(value, ast.Call)
                           and member(value.func, collections_calls) == "namedtuple"}
    compiled_patterns = {target.id for node in ast.walk(tree) if isinstance(node, ast.Assign)
                         and isinstance(node.value, ast.Call) and member(node.value.func, regex) == "compile"
                         for target in node.targets if isinstance(target, ast.Name)}
    function_defs = definitions[path]
    collection_returns = (ast.List, ast.ListComp, ast.Set, ast.SetComp, ast.Dict, ast.DictComp, ast.GeneratorExp)
    returns_non_body = set()
    for function in (function for group in function_defs.values() for function in group):
        nodes = list(local_nodes(function))
        returns = [node.value for node in nodes if isinstance(node, ast.Return)]
        if returns and all(isinstance(value, (*collection_returns, ast.Compare)) or getattr(value, "id", None) in {
                target.id for node in nodes if isinstance(node, ast.Assign)
                and isinstance(node.value, collection_returns) for target in node.targets if isinstance(target, ast.Name)
        } for value in returns):
            returns_non_body.add(function)
    pattern_aliases = {target.id for node in ast.walk(tree) if isinstance(node, ast.Assign)
                       and member(node.value, shared) in SHARED_PATTERNS for target in node.targets
                       if isinstance(target, ast.Name)}
    def from_connection(node, names):
        return uses_name(node, names) or any(id(part) in connections for part in ast.walk(node))

    def comment_value(node, names, connection_names):
        """Track comment records and containers separately from the text in a body field."""
        if id(node) in readers or (isinstance(node, ast.Call) and member(node.func, shared) == "read_comments"):
            return True
        if isinstance(node, ast.Call) and member(node.func, shared) in BODY_PARSERS | {"read_question"}:
            return False
        if (((isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == "comments")
                or (isinstance(node, ast.Attribute) and node.attr == "comments"))
                and (path in READER_PROTOCOLS or from_connection(node.value, connection_names))):
            return True
        if path in READER_PROTOCOLS:
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "nodes" and any(
                    isinstance(arg, ast.Constant) and arg.value == "comments" for arg in node.args):
                return True
        if isinstance(node, ast.Compare) or body_receiver(node) is not None:
            return False
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return comment_value(node.elt, names, connection_names)
        return ((isinstance(node, ast.Name) and node.id in names)
                or any(comment_value(child, names, connection_names) for child in ast.iter_child_nodes(node)))

    def body_value(node, names, comments, connection_names, patterns):
        if isinstance(node, ast.Call):
            function = node.func
            regex_result = member(function, regex) in MARKER_MATCHERS or (
                isinstance(function, ast.Attribute) and function.attr in MARKER_MATCHERS
                and getattr(function.value, "id", None) in patterns)
            boolean_result = (getattr(function, "id", None) == "isinstance" and "isinstance" not in function_defs
                              or isinstance(function, ast.Attribute)
                              and function.attr in {"startswith", "endswith", "isalnum"})
            if (allowed_handoff(function) or regex_result or boolean_result
                    or getattr(function, "id", None) in record_constructors):
                return False
            callees = targets(function)
            if callees and all(target in returns_non_body for _, target in callees):
                return False
        if isinstance(node, ast.Compare):
            return False
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return False
        receiver = body_receiver(node)
        stdout = isinstance(node, ast.Attribute) and node.attr == "stdout" and (
            comment_value(node.value, comments, connection_names) or from_connection(node.value, connection_names))
        return ((receiver is not None and comment_value(receiver, comments, connection_names))
                or stdout or id(node) in text_reads
                or (isinstance(node, ast.Name) and node.id in names)
                or any(body_value(child, names, comments, connection_names, patterns)
                       for child in ast.iter_child_nodes(node)))

    def allowed_handoff(function):
        return (member(function, shared) in BODY_PARSERS or member(function, json_calls) is not None
                or (path == ASSEMBLER and isinstance(function, ast.Attribute)
                    and ASSEMBLER_PARSERS.get(function.lineno) == ast.unparse(function))
                or (isinstance(function, ast.Name) and function.id in {"print", "len"}
                    and function.id not in function_defs))

    def compiled_value(node, names):
        return (isinstance(node, ast.Name) and node.id in names
                or isinstance(node, ast.Call) and member(node.func, regex) == "compile")

    def heading_reference(node):
        return path in (CALLERS[0], CALLERS[2]) and uses_name(node, {"HEADING"})

    def format_value(node):
        return (any(member(part, shared) in SHARED_LABELS for part in ast.walk(node))
                or heading_reference(node)
                or any(FORMAT_TEXT.search(value.value) or REGEX_TEXT.search(value.value) or "```" in value.value
                       for value in used_literals(node, assigned)))

    def marker_kind(value):
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return "string"
        if isinstance(value, ast.Call) and member(value.func, regex) == "compile":
            return "compiled"
        return "pattern"

    def parsing_problems(nodes, scope, raw_bodies, comments, connection_names, patterns, origin, markers):
        name = getattr(scope, "name", "module" if scope is tree else "lambda")
        listed = origin in READER_PROTOCOLS
        existing = READER_PROTOCOLS[path][2] if path == origin and listed else ()

        def raw_body(node):
            return body_value(node, raw_bodies, comments, connection_names, compiled_patterns | patterns)

        def named_marker(value):
            return markers.get(getattr(value, "id", None))

        def existing_use(node):
            return (any(function == name and getattr(node, "lineno", None) == line and node.col_offset == column
                        and ast.unparse(node) in expressions
                        for function, line, column, expressions, _ in existing)
                    and not format_value(node))

        approved_expressions = {part for node in nodes if existing_use(node) for part in ast.walk(node)}
        escalation_uses = {
            (744,68): {"isinstance(c['body'], str)"},
            (745,20): {r"c['body'].split('\n', 1)", r"c['body'].split('\n', 1)[0]",
                       r"c['body'].split('\n', 1)[0].rstrip('\r')"},
        } if origin == path == ".process/scripts/plan_review.py" and name == "marked_comments" else {}
        called_methods = {node.func for node in nodes if isinstance(node, ast.Call)}
        for node in nodes:
            allowed = escalation_uses.get((getattr(node,"lineno",None),getattr(node,"col_offset",None)))
            if allowed and ast.unparse(node) in allowed:
                continue
            if isinstance(node, ast.Call):
                function = node.func
                arguments = [*node.args, *(kw.value for kw in node.keywords)]
                receiver = function.value if isinstance(function, ast.Attribute) else None
                if (origin == path and (any(member(part, shared) in SHARED_PATTERNS
                        for expression in [function, *arguments] for part in ast.walk(expression))
                        or receiver is not None and uses_name(receiver, pattern_aliases))):
                    yield "%s: (c1) line %d uses a shared comment pattern" % (path, node.lineno)
                regex_function = member(function, regex)
                compiled_method = (function.attr if receiver is not None and compiled_value(receiver, patterns)
                                   else None)
                matches = regex_function in REGEX_FUNCTIONS or compiled_method in MATCHERS | {"scanner"}
                parsing = receiver is not None and function.attr in TEXT_PARSERS
                body_args = any(raw_body(arg) for arg in arguments)
                body_receiver_used = receiver is not None and raw_body(receiver)
                pattern = (next((kw.value for kw in node.keywords if kw.arg == "pattern"),
                                node.args[0] if node.args else None)
                           if regex_function in MATCHERS else receiver)
                marker_match = (listed and (regex_function in MARKER_MATCHERS or compiled_method in MARKER_MATCHERS)
                                and named_marker(pattern) and not format_value(node))
                if origin == path and (body_args or body_receiver_used) and heading_reference(node):
                    yield "%s: (c3) line %d reads a shared comment label" % (path, node.lineno)
                regex_body = matches and body_args
                if ((regex_body or parsing and body_receiver_used)
                        and (not listed or format_value(node) or not (marker_match or existing_use(node)))):
                    code = "(c2)" if regex_body and not listed else "(c4)"
                    yield "%s: %s (%s) parses a comment body" % (path, code, name)
                    continue
                callees = targets(function) if body_args and not allowed_handoff(function) else ()
                for target_path, target in callees:
                    parameters = list(parameter_values(target.args, node))
                    bodies = frozenset(parameter for parameter, value in parameters if raw_body(value))
                    supplied = tuple(sorted((parameter, kind) for parameter, value in parameters
                                            if (kind := named_marker(value))))
                    if bodies:
                        follow(target_path, target, origin, bodies, supplied)
                verdict_body_type = (path==origin==".claude/scripts/save_verdict_comment.py" and name=="read_comments"
                                     and (node.lineno,node.col_offset)==(69,45)
                                     and ast.unparse(node)=="isinstance(comment.get('body'), (str, type(None)))")
                if (body_args and not allowed_handoff(function) and not marker_match and not verdict_body_type
                        and not (listed and (callees or existing_use(node)))):
                    yield "%s: (c4) line %d passes a comment body to an unapproved call" % (path, node.lineno)
                if (listed and body_receiver_used and not existing_use(node)
                        and not parsing and not allowed_handoff(function)):
                    yield "%s: (c4) line %d transforms a comment body" % (path, node.lineno)
            elif isinstance(node, ast.Compare):
                for left, op, right in zip([node.left, *node.comparators], node.ops, node.comparators):
                    if not (raw_body(left) or raw_body(right)):
                        continue
                    marker_check = (listed and isinstance(op, ast.In) and raw_body(right)
                                    and named_marker(left) == "string")
                    if origin == path and heading_reference(node):
                        yield "%s: (c3) line %d reads a shared comment label" % (path, node.lineno)
                    if (format_value(node)
                            or not isinstance(op, ast.Eq) and not marker_check and not existing_use(node)):
                        yield "%s: (c4) line %d parses a comment body" % (path, node.lineno)
            elif isinstance(node, ast.Subscript):
                if (raw_body(node.value) or listed and raw_body(node.slice)) and not existing_use(node):
                    yield "%s: (c4) line %d indexes or slices a comment body" % (path, node.lineno)
            elif isinstance(node, ast.Attribute) and listed and node not in called_methods:
                if raw_body(node.value) and not existing_use(node):
                    yield "%s: (c4) line %d accesses an attribute of a comment body" % (path, node.lineno)
            elif isinstance(node, (ast.For, ast.comprehension)) and raw_body(node.iter):
                if not listed or not existing_use(node.iter):
                    yield "%s: (c4) iterates a comment body" % path
            elif listed:
                for operand in body_operation_inputs(node):
                    operation = operand if isinstance(node, ast.comprehension) else node
                    if raw_body(operand) and operation not in approved_expressions:
                        yield "%s: (c4) line %d (%s) uses a comment body in an unapproved expression" % (
                            path, operation.lineno, name)

    scopes = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
    module_comments, module_connections, module_raw, module_patterns = set(), set(), set(), set()
    found = list(shared_label_problems(path, tree, shared))
    for scope in (node for node in ast.walk(tree) if isinstance(node, scopes)):
        nodes = list(local_nodes(scope))
        assignments = [(target, node.value) for node in nodes if isinstance(node, ast.Assign) for target in node.targets]
        assignments.extend((node.target, node.value) for node in nodes
                           if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None)
        iterations = [(node.target, node.iter) for node in nodes if isinstance(node, (ast.For, ast.comprehension))]
        assignments.extend(iterations)
        stored = {part.id for part in nodes if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store)
                  } if scope is not tree else set()
        local_names = stored | {part.arg for part in nodes if isinstance(part, ast.arg)}
        connection_names = derived_names(assignments, from_connection, module_connections)
        direct_iterations = {id(value) for _, value in iterations
                             if id(value) in connections or getattr(value, "id", None) in connection_names}
        comments = derived_names(assignments, lambda node, names: comment_value(node, names, connection_names),
                                 module_comments | derived_names(
                                     iterations, lambda value, _: id(value) in direct_iterations))
        patterns = derived_names(assignments, compiled_value, module_patterns)
        for origin, entries, supplied in {(path, frozenset(), ())} | incoming.get(scope, set()):
            known = comments if origin == path else set()
            own_markers = {marker: marker_kind(constants[marker]) for marker in READER_PROTOCOLS.get(path, (None, (), ()))[1]
                           if marker in constants and marker not in local_names and not format_value(constants[marker])
                           } if origin == path else {}
            markers = own_markers | {marker: kind for marker, kind in supplied if marker not in stored}
            scope_patterns = patterns | {marker for marker, kind in markers.items() if kind == "compiled"}
            raw = derived_names(assignments, lambda node, names: body_value(
                node, names, known, connection_names, compiled_patterns | scope_patterns), module_raw | entries)
            if scope is tree:
                module_comments, module_raw, module_patterns = comments, raw, patterns
                module_connections = connection_names
            found.extend(parsing_problems(nodes, scope, raw, known, connection_names, scope_patterns, origin, markers))
    return list(dict.fromkeys(found))


def caller_findings(files):
    trees = {path: ast.parse(source) for path, source in files.items()
             if path not in PARSERS and script_kind(path, source) == "python"}
    definitions = {path: {} for path in trees}
    for path, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                definitions[path].setdefault(node.name, []).append(node)
    pending, incoming, findings = set(trees), {path: {} for path in trees}, {}

    def follow(path, target, origin, bodies, markers):
        uses = incoming[path].setdefault(target, set())
        use = origin, bodies, markers
        if use not in uses:
            uses.add(use)
            pending.add(path)

    while pending:
        path = min(pending)
        pending.remove(path)
        findings[path] = scan_callers(path, trees[path], definitions, incoming[path], follow)
    return findings


def caller_problems(path, source):
    """(c) Check a single source fixture."""
    return caller_findings({path: source}).get(path, [])


def boundary_problems(files):
    """Every heading, pattern, fence, reader and parser problem of the given scripts."""
    found = []
    callers = caller_findings(files)
    for path, source in sorted(files.items()):
        found += (heading_problems(path, source) + pattern_problems(path, source) + fence_problems(path, source)
                  + read_problems(path, source) + callers.get(path, []))
    return found


class ProcedureTests(unittest.TestCase):
    """Criterion 1 (T1) and criterion 8 (d): all entry points link directly to the skill section."""

    def test_workflow_comment_permissions_identify_only_the_reviewed_operations(self):
        for path,name in ((".claude/scripts/save_verdict_comment.py","read_comments"),
                          (".process/scripts/plan_review.py","marked_comments")):
            source = text(path)
            self.assertEqual([],read_problems(path,source))
            changed = source.replace("def "+name+"(","def different_reader(",1)
            self.assertTrue(any("(b2)" in result for result in read_problems(path,changed)))
            extra = source+'\ndef other_reader():\n    return gh("api", "repos/example/project/issues/4/comments")\n'
            self.assertTrue(any("(b2)" in result for result in read_problems(path,extra)))
        path = ".claude/scripts/save_verdict_comment.py"
        altered = text(path).replace('isinstance(comment.get("body"), (str, type(None)))',
                                     'comment.get("body").strip()')
        self.assertTrue(any("(c4)" in result for result in caller_problems(path,altered)))
        path = ".process/scripts/plan_review.py"
        altered = text(path).replace('c["body"].split("\\n", 1)', 'c["body"].split("EXEMPT", 1)')
        self.assertNotEqual(altered,text(path))
        self.assertTrue(any("(c4)" in item for item in caller_problems(path,altered)))

    def test_the_skill_section_names_the_command_both_forms_and_the_owners_comment(self):
        for path in SKILLS:
            body = section(text(path), "Verify at train time")
            self.assertIsNotNone(body, path)
            flat = " ".join(body.split())
            for needed in ("record-exemption.sh verify-train", "`exempt (approved <ref>): <problem>`",
                           "`EXEMPT <problem> (approved <ref>)`", "`productOwnerLogin`", "`received by HH:MM:SS EST`",
                           "authored by the product owner's account", "his exact quote", "--apply --train",
                           "--report", "verify-train: include:", "first passing comment"):
                with self.subTest(path=path, needed=needed):
                    self.assertIn(needed, flat)

    def test_each_entry_point_links_the_same_skill_section(self):
        for path in ENTRY_POINTS:
            with self.subTest(path=path):
                item = re.search(r"^\d+\. \[Delivery exemptions\].*(?:\n +[^\n]+)*", text(path), re.M)
                self.assertIsNotNone(item)
                self.assertIn("](../../project/" + SECTION_LINK + ")", item[0])
                self.assertIn("../../../" + SKILL_LINK, item[0])
        body = section(text(EXEMPTIONS), "Verifying at train time")
        self.assertIn("../../" + SKILL_LINK, body)
        self.assertNotRegex(body, COMMAND)

    def test_forwarding_detects_gh_git_python_and_script_paths(self):
        for command in ("gh pr view 1", "git show HEAD", "python3 -I helper.py", ".process/scripts/train-promote",
                        "./helper.sh"):
            with self.subTest(command=command):
                self.assertRegex("`%s`" % command, COMMAND)

    def test_each_loop_requires_the_exact_verification_command_before_its_decision(self):
        apply = "record-exemption.sh verify-train <the train's PRs> --apply --train <train> --report <file>"
        for path, action, command in zip(ENTRY_POINTS, ("the build", "promotion", "Ready"),
                                         (apply, apply, "record-exemption.sh verify-train <pr>")):
            with self.subTest(path=path):
                document = text(path)
                step = r"(?m)^(?:\d+\. )?Before " + re.escape(action) + r"[^\n]*\brun\s+`"
                self.assertRegex(document, step + re.escape(command) + r"`")
                self.assertEqual([command], re.findall(step + r"([^`]+)`", document))
                invocations = list(verification_commands(document, command))
                self.assertTrue(all(invocation == command for invocation in invocations), invocations)

    def test_a_second_delivery_check_command_is_rejected(self):
        documents = {path: text(path) for path in ENTRY_POINTS}
        documents[ENTRY_POINTS[0]] += "\nRun `.claude/scripts/delivery-check.sh <pr>` as a second step.\n"
        verifier = ProcedureTests("test_each_loop_requires_the_exact_verification_command_before_its_decision")
        with patch(__name__ + ".text", side_effect=documents.__getitem__):
            with self.assertRaises(AssertionError):
                verifier.test_each_loop_requires_the_exact_verification_command_before_its_decision()

    def test_workflow_rebuilds_from_include_and_stops_on_read_errors(self):
        workflow = text(".process/workflows/merge-train.md")
        for phase in ("Build", "Promotion"):
            with self.subTest(phase=phase):
                instructions = " ".join(section(workflow, phase).split())
                for expected in ("exit 0 or 2", "exit 3", "default branch's head", "exactly the `include:`",
                                 "`--report <run scratch folder>/exemptions.md`"):
                    self.assertIn(expected, instructions)


class CommandDocumentationTests(unittest.TestCase):
    def test_wrapper_and_module_document_train_arguments_and_codes(self):
        sources = [text(".claude/scripts/record-exemption.sh"), ast.get_docstring(ast.parse(text(CALLERS[0])))]
        for source in sources:
            with self.subTest(source=source[:40]):
                self.assertIn("verify-train <pr>... [--apply --train <name>]", source)
                self.assertIn("multi-line", source)
                self.assertRegex(source, r"0.*1.*2.*3")

    def test_skill_links_the_keyed_question_command_and_fixed_answer_forms(self):
        skill = " ".join(text(SKILLS[1]).split())
        self.assertIn("record-exemption.sh ask <pr>", skill)
        self.assertIn("Q-<task>-exemption: approve delivery-check lines on PR #<pr>", skill)
        self.assertIn("fenced", skill)
        self.assertIn("`approved`", skill)
        self.assertIn("`approved:`", skill)


class ParserBoundaryTests(unittest.TestCase):
    """Criterion 8 (a) to (c): delivery_check.py holds the only comment reader and the only exemption parsers."""

    def test_no_train_script_reads_or_parses_an_exemption_comment_itself(self):
        files = {path: text(path) for path in tracked_scripts()}
        self.assertIn(PARSER, files)
        self.assertEqual([], boundary_problems(files))

    def test_a_planted_reader_or_parser_is_found(self):
        path = CALLERS[0]
        reader = '\n\ndef peek(pr):\n    return set_status.gh("api", "repos/x/issues/%d/comments" % pr)\n'
        heading = '\n\nTITLE = re.compile(r"^## Product-owner delivery exemption$")\n'
        entry = '\n\nMINE = r"commit [0-9a-f]{8} has no (?:Refs #[0-9]+|Lane: [A-Za-z]+) line"\n' \
                         'ENTRY_AGAIN = re.compile(MINE)\n'
        local = ('\n\nFENCE = re.compile("fence")\n\ndef sniff():\n'
                 '    comment = delivery_check.read_comments(1)[0]\n    text = comment["body"]\n'
                 '    return FENCE.search(text)\n')
        self.assertEqual(["%s: (b2) /comments" % path], boundary_problems({path: reader}))
        self.assertEqual(1, len(heading_problems(path, heading)))
        self.assertEqual(1, len(pattern_problems(path, heading)))
        self.assertEqual(["%s: %s" % (path, "commit [0-9a-f]{8} has no (?:Refs #[0-9]+|Lane: [A-Za-z]+) line"[:60])],
                         boundary_problems({path: entry}))
        self.assertEqual(["%s: (c2) (sniff) parses a comment body" % path], boundary_problems({path: local}))

    def test_a_message_format_string_is_no_pattern(self):
        """(a2): commit-check's message `%s has no Lane: line`, formatted with `%`, is no regex."""
        self.assertEqual([], pattern_problems("x.py", 'LINE = "%s has no Lane: line" % name\n'))
        self.assertEqual([], pattern_problems("x.py", 're.search("literal", "has no Lane")\n'))

    def test_the_runner_is_registered(self):
        self.assertIn('".claude/scripts/tests/run_train_exemption_boundary.py": (".github/skills",),',
                      text(".claude/scripts/preflight.py"))

    def test_extensionless_python_and_shell_scripts_are_discovered(self):
        paths = tracked_scripts()
        for path in (".process/scripts/train-promote", ".process/scripts/merge-replay",
                     ".process/adapters/codex/scripts/set-verdict", ".process/scripts/commit-check"):
            with self.subTest(path=path):
                self.assertIn(path, paths)


class CommentReaderBoundaryTests(unittest.TestCase):
    def test_exemption_files_cannot_read_list_or_single_comment_endpoints(self):
        path = ".process/adapters/codex/scripts/train-check.py"
        for endpoint in ('"repos/x/issues/%d/comments" % pr', '"repos/x/issues/comments/%d" % identifier',
                         'f"repos/x/issues/{pr}/comments/{identifier}"'):
            with self.subTest(endpoint=endpoint):
                purpose = ("Check delivery-exemption evidence." if endpoint.endswith("% pr") else
                           "Check delivery-exemption evidence alongside delivery_check.read_comments.")
                source = ('"""%s"""\n'
                          'def get(pr, identifier):\n    return gh("api", %s)\n' % (purpose, endpoint))
                self.assertEqual(["%s: (b2) /comments" % path], read_problems(path, source))

    def test_comments_fields_are_refused_and_only_a_same_call_post_is_allowed(self):
        path = ".claude/scripts/train-check.py"
        source = ('# Read delivery exemption evidence\n'
                  'gh("api", "repos/x/issues/1/comments", "-X", "POST")\n'
                  'gh("api", "repos/x/issues/1/comments", "POST", "-X", "GET")\n'
                  'gh("pr", "view", "--json", "number,comments")\n'
                  'QUERY = "query { issue { comments(first: 5) { nodes { body } } } }"\n')
        self.assertCountEqual(["%s: (b2) %s" % (path, marker) for marker in ("/comments", "--json comments", "comments(")],
                              read_problems(path, source))
        self.assertEqual([], read_problems(".process/scripts/provenance-check.py", source))

    def test_shell_reader_is_detected_and_shell_comment_and_post_are_allowed(self):
        path = ".claude/scripts/train-check.sh"
        source = ('# Check delivery exemption evidence\n'
                  '# gh api repos/x/issues/1/comments\n'
                  'gh api repos/x/issues/1/comments -X POST\n'
                  'gh api "repos/x/issues/comments/1"\n')
        self.assertEqual(["%s: (e) /comments" % path], read_problems(path, source))

    def test_shell_and_python_comment_commands_follow_their_own_separators(self):
        for separator in (";", "&&", "||", "|"):
            with self.subTest(separator=separator):
                source = 'run("gh api repos/x/y/issues/1/comments %s gh api /other -X POST")\n' % separator
                self.assertEqual(["local.py: (b2) /comments"], read_problems("local.py", source))
        self.assertEqual([], read_problems("local.py", 'argv = ["gh", "api", "-X", "POST", "/comments"]'))
        self.assertEqual(["local.py: (b2) /comments"],
                         read_problems("local.py", 'argv = ["gh", "api", "/comments"]; post = ["-X", "POST"]'))

    def test_shell_read_is_rejected_even_for_an_unrelated_script(self):
        shell = "#!/bin/bash\ngh api repos/x/y/issues/1/comments | awk '/Wiki entry/ {print}'\n"
        found = boundary_problems({"read-train": shell})
        self.assertIn("read-train: (a1) Wiki entry", found)
        self.assertIn("read-train: (e) /comments", found)


class PatternBoundaryTests(unittest.TestCase):
    def test_a_shell_entry_pattern_is_detected_outside_comments(self):
        path = ".process/scripts/train-check.sh"
        for pattern in ("has no Refs", "has no Lane", "has no (?:Refs", "Product-owner delivery exemption"):
            with self.subTest(pattern=pattern):
                source = '# %s\nrg "%s" log # %s\n' % (pattern, pattern, pattern)
                self.assertEqual(["%s: %s" % (path, pattern)], pattern_problems(path, source))
        source = r'if [[ "$line" =~ has\ no\ Refs ]]; then echo matched; fi' + "\n"
        self.assertEqual(["%s: has no Refs" % path], pattern_problems(path, source))
        for prefix in ("if ", "! ", "true && ", "false || ", "echo test | ", "true; "):
            with self.subTest(prefix=prefix):
                self.assertEqual(["%s: has no Refs" % path],
                                 pattern_problems(path, prefix + 'grep -E "has no Refs" log'))

    def test_shell_messages_and_literal_searches_are_not_regexes(self):
        source = 'echo "has no Lane"\nrg -F "has no Refs" log\nrg "warning" "has no Lane"\ngrep "has no Lane" log\n'
        self.assertEqual([], pattern_problems(".process/scripts/train-check.sh", source))

    def test_fence_regex_and_fence_startswith_are_detected(self):
        path = ".process/scripts/train-check.py"
        for statement in ('re.compile(r"```")', 'line.startswith("```")', 'line == "```"', 'line.split("```")',
                          'fence = "```"\nline.startswith(fence)', 'fence: str = "```"\nline == fence',
                          'fence = "```"\nline.split(fence)', 'line.split(sep="```")',
                          'fence = "```"\nre.search(pattern=fence, string=line)'):
            with self.subTest(statement=statement):
                source = '# Check delivery-exemption evidence\n' + statement + '\n'
                self.assertEqual(1, len(boundary_problems({path: source})))
        self.assertEqual([], boundary_problems({path: '# Render delivery exemption evidence\nFENCE = "```"\n'}))
        self.assertEqual(["test.sh: (a3) $fence"],
                         fence_problems("test.sh", "# Delivery exemption checks\nfence='```'\n"
                                        "if [[ \"$line\" == \"$fence\" ]]; then :; fi"))
        self.assertEqual([], fence_problems("test.sh", "grep -E message 'file```.log'"))

    def test_fences_on_unrelated_documents_are_allowed_without_a_file_exception(self):
        source = 'def read_template(text):\n    return text.split("```markdown\\n", 1)\n'
        self.assertEqual([], boundary_problems({".process/scripts/other.py": source}))

    def test_trunk_report_literals_are_allowed_only_at_the_two_recorded_lines(self):
        path = ".process/scripts/trunk-check.py"
        self.assertEqual([], heading_problems(path, text(path)))
        for candidate in (path, ".claude/scripts/trunk-check.py"):
            with self.subTest(candidate=candidate):
                self.assertEqual(1, len(heading_problems(candidate, 'prefix = "exempt (approved "\n')))


class CommentSelectionBoundaryTests(unittest.TestCase):
    COMMAND = 'gh("pr", "view", "1", "--json", "comments", "--jq", %r)'

    def test_unknown_and_allowlisted_readers_cannot_parse_the_same_gh_output(self):
        source = "out = " + self.COMMAND % ".comments[].bodyText" + '\ncopy = out\ncopy.split("```")'
        unknown = boundary_problems({"unknown.py": source})
        self.assertTrue(any("(b2)" in problem for problem in unknown), unknown)
        listed = boundary_problems({".process/scripts/provenance-check.py": source})
        self.assertTrue(any("(c4)" in problem for problem in listed), listed)

    def test_graphql_comments_connection_with_no_arguments_tracks_body_fields(self):
        source = ('query = "query { repository { pullRequest(number: 1) { comments { nodes { body } } } } }"\n'
                  'result = gh("api", "graphql", "-f", "query=" + query)\n'
                  'for node in result:\n    node["body"].split("```")\n')
        found = boundary_problems({"graphql.py": source})
        self.assertTrue(any("(b2)" in problem for problem in found), found)
        self.assertTrue(any("(c4)" in problem for problem in found), found)

    def test_jq_allows_field_selection_and_rejects_transformations(self):
        for expression in ('.comments[].body | split("```")[1]', '[.comments[].body | explode[]] | first',
                           ".comments[0].body", ".comments[].body | . + ."):
            with self.subTest(expression=expression):
                found = read_problems(".process/scripts/provenance-check.py", self.COMMAND % expression)
                self.assertTrue(any("(b3)" in problem for problem in found), found)
        for expression in (".comments[].body", ".comments[] | {body, author: .author.login}", ".body, .author"):
            with self.subTest(expression=expression):
                self.assertEqual([], read_problems(".process/scripts/provenance-check.py", self.COMMAND % expression))

    def test_only_the_repository_path_grants_reader_permission(self):
        source = self.COMMAND % ".comments[].body"
        self.assertEqual([], read_problems(".process/scripts/provenance-check.py", source))
        found = read_problems(".claude/scripts/provenance-check.py", source)
        self.assertTrue(any("(b2)" in problem for problem in found), found)

    def test_reader_and_parser_both_restrict_output_shaping(self):
        path = ".process/scripts/provenance-check.py"
        commands = ('gh("pr", "view", "1", "--json", "comments", %r, %r)',
                    'gh("api", "repos/owner/repo/issues/1/comments", %r, %r)')
        for reader in (path, PARSER):
            for command in commands:
                for flag in ("--template", "-t"):
                    with self.subTest(reader=reader, command=command, flag=flag):
                        positive = "{{range .comments}}{{.author.login}}: {{.body}}{{end}}"
                        self.assertEqual([], read_problems(reader, command % (flag, positive)))
                        for action in ("slice .body 0 40", "index .body 0", "printf .body", "split .body",
                                       "truncate .body 2", "regexMatch .body", ".body | printf"):
                            negative = "{{range .comments}}{{" + action + "}}{{end}}"
                            found = read_problems(reader, command % (flag, negative))
                            self.assertTrue(any("(b3)" in problem for problem in found), found)
                found = read_problems(reader, command % ("--jq", '.[] | .body | split("x")'))
                self.assertTrue(any("(b3)" in problem for problem in found), found)


class SharedParserBoundaryTests(unittest.TestCase):
    def test_shared_labels_may_build_output_and_may_not_parse_input(self):
        positive = 'def comment_body(link):\n    return delivery_check.WIKI_ENTRY_LABEL + " " + link\n'
        negative = ('for c in delivery_check.read_comments(1):\n'
                    '    c.get("body").startswith(delivery_check.WIKI_ENTRY_LABEL)\n')
        self.assertEqual([], caller_problems(CALLERS[0], positive))
        self.assertTrue(any("(c3)" in problem for problem in caller_problems("builder.py", positive)))
        self.assertTrue(any("(c3)" in problem for problem in caller_problems("reader.py", negative)))

    def test_only_the_designated_heading_assignment_can_build_with_the_label(self):
        assignment = 'HEADING = "## " + delivery_check.EXEMPTION_HEADING_TEXT\n'
        self.assertEqual([], caller_problems(CALLERS[0], assignment))
        for path, source in (("builder.py", assignment),
                             (CALLERS[0], 'OTHER = "## " + delivery_check.EXEMPTION_HEADING_TEXT\n'),
                             (CALLERS[0], 'HEADING = f"{delivery_check.WIKI_ENTRY_LABEL}: value"\n')):
            with self.subTest(path=path, source=source):
                self.assertTrue(any("(c3)" in problem for problem in caller_problems(path, source)))

    def test_heading_assignment_cannot_be_used_to_inspect_comment_bodies(self):
        source = ('HEADING = "## " + delivery_check.EXEMPTION_HEADING_TEXT\n'
                  'for c in delivery_check.read_comments(1):\n    c["body"].startswith(HEADING)\n')
        found = caller_problems(CALLERS[0], source)
        for check in ("(c3)", "(c4)"):
            self.assertTrue(any(check in problem for problem in found), found)

    def test_designated_writers_cannot_inspect_labels_or_pass_them_to_other_calls(self):
        for expression in ('label == "x"', 'label.startswith("x")', 'label in values', 'inspect([label])'):
            with self.subTest(expression=expression):
                source = 'def fresh_entry(values):\n    return ' + expression.replace(
                    "label", "delivery_check.EXEMPT_LINES_LABEL") + "\n"
                self.assertTrue(any("(c3)" in problem for problem in caller_problems(CALLERS[0], source)))

    def test_assigning_the_shared_heading_is_not_writing_text(self):
        found = caller_problems("reader.py", "alias = delivery_check.EXEMPTION_HEADING\n")
        self.assertTrue(any("(c3)" in problem for problem in found), found)


class ListedCommentBodyTests(unittest.TestCase):
    PATH = ".claude/scripts/resume_check.py"
    SOURCE = ('import re\nRESUMED = r"Resumed: .*"\n'
              'for c in delivery_check.read_comments(1):\n    a(c["body"])\n')

    def assertParsing(self, files):
        found = boundary_problems(files)
        self.assertTrue(any("(c4)" in problem for problem in found), found)

    def test_local_helpers_preserve_body_taint_at_every_depth(self):
        calls = "def a(t): return step(t)\ndef step(t): return last(t)\n"
        self.assertParsing({".claude/scripts/edit_issue.py":
                            self.SOURCE + calls + 'def last(t): return t.split("```")\n'})
        self.assertEqual([], boundary_problems({
            self.PATH: self.SOURCE + calls + "def last(t): return re.fullmatch(RESUMED, t)\n"}))

    def test_imported_helpers_preserve_body_taint_at_every_depth(self):
        caller = self.SOURCE.replace('    a(c["body"])', '    helpers.extract(c["body"])')
        files = {self.PATH: "import helpers\n" + caller,
                 ".process/scripts/helpers.py": ("from another import actual\n"
                                                 "def extract(t): return actual(t)\n"),
                 ".process/scripts/another.py": 'def actual(t): return t.split("```")[1].splitlines()\n'}
        self.assertParsing(files)
        files[".process/scripts/another.py"] = ('import re\nRESUMED = r"Resumed: .*"\n'
                                              'def actual(t): return re.fullmatch(RESUMED, t)\n')
        self.assertParsing(files)

    def test_imported_helpers_match_only_the_readers_named_marker(self):
        path = ".claude/scripts/edit_issue.py"
        helper = ".process/scripts/helpers.py"
        source = ('import re\nimport helpers\nRESUMED = re.compile(r"Resumed: .*")\n'
                  'OTHER = re.compile(r"Other: .*")\n'
                  'for c in delivery_check.read_comments(1):\n'
                  '    helpers.is_resumed(c["body"], RESUMED)\n')
        match = 'def is_resumed(t, marker): return marker.fullmatch(t)\n'
        purpose, _, existing = READER_PROTOCOLS[path]
        with patch.dict(READER_PROTOCOLS, {path: (purpose, ("RESUMED",), existing)}):
            self.assertEqual([], boundary_problems({path: source, helper: match}))
            self.assertParsing({path: source.replace(', RESUMED)', ', OTHER)'), helper: match})
            self.assertParsing({path: source, helper: ('import re\nRESUMED = re.compile(r"Resumed: .*")\n'
                                                        'def is_resumed(t, marker): return RESUMED.fullmatch(t)\n')})

    def test_the_recorded_comment_cannot_be_extracted_by_position(self):
        recorded = text(".claude/scripts/tests/fixtures/pr-2126-comment.md")
        recorded_lines = recorded.splitlines()
        self.assertEqual("Q-2081-refs", recorded_lines[5][3:14])
        self.assertEqual(6, len(recorded_lines[11:17]))
        source = (self.SOURCE.replace("read_comments(1)", "read_comments(2126)")
                  + "def a(body): return body.splitlines()[5][3:14], body.splitlines()[11:17]\n")
        self.assertParsing({self.PATH: source})
        self.assertEqual([], boundary_problems({
            self.PATH: self.SOURCE + "def a(body): return re.fullmatch(RESUMED, body)\n"}))

    def test_structural_operations_and_undeclared_markers_are_forbidden(self):
        for expression in ("body[0]", "body[:2]", "body.partition('x')", "body.find('x')", "body.index('x')",
                           "[character for character in body]", "re.fullmatch('Resumed: .*', body)", "'x' in body"):
            with self.subTest(expression=expression):
                self.assertParsing({self.PATH: self.SOURCE + "def a(body): return " + expression + "\n"})
        self.assertEqual([], boundary_problems({
            self.PATH: self.SOURCE + "def a(body): return RESUMED in body\n"}))

    def test_named_markers_do_not_allow_regex_split_or_substitution(self):
        for expression in ("re.split(RESUMED, body)", "re.sub(RESUMED, '', body)", "re.subn(RESUMED, '', body)"):
            with self.subTest(expression=expression):
                self.assertParsing({self.PATH: self.SOURCE + "def a(body): return " + expression + "\n"})

    def test_unlisted_body_operations_are_forbidden(self):
        for expression in ("body + 'x'", "'%s' % body", "f'{body}'", "not body",
                           "body and 'x'", "'x' if body else 'y'"):
            with self.subTest(expression=expression):
                self.assertParsing({self.PATH: self.SOURCE + "def a(body): return " + expression + "\n"})

    def test_provenance_exceptions_apply_only_to_the_existing_operations(self):
        path = ".process/scripts/provenance-check.py"
        source = text(path)
        self.assertEqual([], boundary_problems({path: source}))
        for before, operation in (("straight = text.translate(CURLY)", "text.splitlines()"),
                                  ("index = normalized.find(self.needle, position)", "text.splitlines()")):
            with self.subTest(before=before):
                planted = source.replace(before, before + "; " + operation, 1)
                self.assertNotEqual(source, planted)
                self.assertParsing({path: planted})

    def test_comment_iteration_passes_and_raw_body_parsing_fails(self):
        prefix = 'for c in delivery_check.read_comments(pr):\n    login = c["user"]\n    print(c["html_url"])\n'
        passing = prefix + '    result = delivery_check.split_exemption(c["body"])\n'
        self.assertEqual([], caller_problems("shared.py", passing))
        for expression in ('c["body"].split("```")', 'c.get("body").strip()', 'c["body"][:8]',
                           '"needle" in c["body"]', '[char for char in c["body"]]'):
            with self.subTest(expression=expression):
                found = caller_problems("shared.py", prefix + "    result = " + expression + "\n")
                self.assertTrue(any("(c4)" in problem for problem in found), found)

    def test_format_literals_are_rejected_without_a_reader_in_the_same_file(self):
        for marker in ("Wiki entry", "Exempt lines", "Product-owner delivery exemption", "exempt (approved"):
            with self.subTest(marker=marker):
                self.assertEqual(1, len(heading_problems("local.py", "label = %r" % marker)))
        planted = ('result = gh("pr", "view", "1", "--json", "comments")\n'
                   'if "Wiki entry" in line:\n    result.splitlines()[0].partition(":")\n')
        self.assertTrue(any("(a1)" in problem for problem in boundary_problems({"local.py": planted})))


class RawCommentBodyTests(unittest.TestCase):
    def test_comment_source_tracks_body_without_relying_on_the_record_name(self):
        sources = ('for pr in delivery_check.read_comments(n):\n    pr["body"].split("```")\n',
                   'for pr in json.loads(gh("api", "repos/x/issues/1/comments")):\n    pr["body"].split("```")\n',
                   'from delivery_check import read_comments as read\ncomments = read(n)\n'
                   'parts = [issue.get("body").splitlines() for issue in comments]\n')
        for source in sources:
            with self.subTest(source=source):
                self.assertIn("local.py: (c4) (module) parses a comment body", caller_problems("local.py", source))

    def test_local_helper_parameter_is_checked_for_parsing(self):
        for argument in ('c["body"]', 'text=c["body"]'):
            with self.subTest(argument=argument):
                source = ('def helper(text):\n    return text.split("```")\n'
                          'for c in delivery_check.read_comments(n):\n    helper(%s)\n' % argument)
                self.assertIn("local.py: (c4) (helper) parses a comment body", caller_problems("local.py", source))

    def test_raw_body_handoff_to_unapproved_calls_is_rejected_at_the_first_call(self):
        source = ('def a(t):\n    return b(t)\ndef b(t):\n    return t.splitlines()\n'
                  'for c in delivery_check.read_comments(n):\n    a(c["body"])\n    external.parse(c["body"])\n')
        problems = caller_problems("local.py", source)
        for line in (6, 7):
            self.assertIn("local.py: (c4) line %d passes a comment body to an unapproved call" % line, problems)

    def test_raw_body_handoff_to_shared_parsers_and_neutral_calls_is_allowed(self):
        calls = ("delivery_check.split_exemption", "delivery_check.parse_exemption", "delivery_check.wiki_links",
                 "delivery_check.parse_answer", "delivery_check.question_entries", "delivery_check.read_drop_markers",
                 "json.dumps", "print", "len")
        source = 'for c in delivery_check.read_comments(n):\n' + "".join(
            '    %s(c["body"])\n' % call for call in calls)
        self.assertEqual([], caller_problems("local.py", source))

    def test_question_snapshot_accepts_an_issue_number_and_cannot_receive_a_body(self):
        source = ('question = delivery_check.read_question(1)\n'
                  'for c in delivery_check.read_comments(1):\n'
                  '    delivery_check.read_question(c["body"])\n')
        self.assertEqual(["local.py: (c4) line 3 passes a comment body to an unapproved call"],
                         caller_problems("local.py", source))


class EntryLiteralBoundaryTests(unittest.TestCase):
    def test_assigned_entry_literals_are_detected_when_used_to_parse(self):
        path = ".process/scripts/train-check.py"
        literal = "commit 1a2b3c4d has no Refs #6 line"
        assignment = 'entry = "%s"\n' % literal
        self.assertEqual([], pattern_problems(path, assignment + 'print(entry)\n'))
        for use in ("line.startswith(entry)", "entry == line", "line.split(entry)"):
            with self.subTest(use=use):
                self.assertEqual([], pattern_problems(path, assignment + use))
        self.assertEqual(["%s: %s" % (path, literal)], pattern_problems(path, assignment + "re.match(entry, line)"))


class CommentParserBoundaryTests(unittest.TestCase):
    def test_regex_on_an_issue_body_passes_and_on_a_comment_body_fails(self):
        issue = ('import re\nissue = gh("api", "repos/x/y/issues/1")\n'
                 're.search("private", issue["body"])\n')
        comments = ('import re\nfor c in gh("api", "repos/x/y/issues/1/comments"):\n'
                    '    re.search("private", c["body"])\n')
        self.assertEqual([], caller_problems("local.py", issue))
        self.assertEqual(["local.py: (c2) (module) parses a comment body"], caller_problems("local.py", comments))

    def test_regex_body_detection_does_not_exempt_record_names(self):
        for record in ("pr", "issue", "task", "view"):
            for access in ('%s["body"]', '%s.get("body")'):
                with self.subTest(record=record, access=access):
                    source = ('import re\nfor %s in delivery_check.read_comments(1):\n'
                              '    re.search("private", %s)\n') % (record, access % record)
                    self.assertEqual(["local.py: (c2) (module) parses a comment body"],
                                     caller_problems("local.py", source))

    def test_a_shared_parser_does_not_excuse_a_local_regex_in_the_same_function(self):
        source = ('import re\ndef sniff():\n    comment = delivery_check.read_comments(1)[0]\n'
                  '    body = comment["body"]\n'
                  '    delivery_check.split_exemption(body)\n    return re.search("private", body)\n')
        for path in (".claude/scripts/record_exemption.py", ".process/adapters/codex/scripts/train-check.py"):
            with self.subTest(path=path):
                self.assertEqual(["%s: (c2) (sniff) parses a comment body" % path], boundary_problems({path: source}))

    def test_forbidden_shared_patterns_are_detected_by_import_and_attribute(self):
        path = ".process/scripts/train-check.py"
        for name in ("EXEMPTION_HEADING", "FENCE_CLOSE", "QUOTE", "LINK", "WIKI_ENTRY"):
            for call in ("%s.match(body)" % name, "delivery_check.%s.match(body)" % name):
                with self.subTest(call=call):
                    source = "from delivery_check import %s\n%s\n" % (name, call)
                    self.assertEqual(1, len(boundary_problems({path: source})))

    def test_compiled_pattern_on_a_value_from_the_reader_or_splitter_is_detected(self):
        path = ".claude/scripts/train-check.py"
        sources = ('comments = delivery_check.read_comments(pr)\nreturn rx.search(comments[0].get("body"))',
                   'c = delivery_check.read_comments(pr)[0]\ndata = c["body"]\ncleaned = data\n'
                   'return rx.search(cleaned)')
        for source in sources:
            with self.subTest(source=source):
                function = 'import re\nrx = re.compile("private")\ndef sniff(body):\n    ' + source.replace("\n", "\n    ") + "\n"
                self.assertEqual(["%s: (c2) (sniff) parses a comment body" % path], boundary_problems({path: function}))

    def test_an_alias_of_a_shared_regex_cannot_be_called(self):
        path = "local.py"
        self.assertEqual(["local.py: (c1) line 2 uses a shared comment pattern"],
                         caller_problems(path, "p = delivery_check.WIKI_ENTRY\np.fullmatch(body)"))

    def test_references_to_shared_patterns_outside_calls_are_allowed(self):
        source = "from delivery_check import WIKI_ENTRY as entry\nflags = entry.flags\n"
        self.assertEqual([], caller_problems(".process/scripts/train-check.py", source))

    def test_non_regex_match_and_search_methods_can_use_comment_content(self):
        source = ('import re\nrx = re.compile("private")\n'
                  'def find(index, comment):\n    body = comment["body"]\n'
                  '    index.match(body)\n    return index.with_filter(rx).search(body)\n')
        self.assertEqual([], caller_problems(".process/scripts/train-check.py", source))


if __name__ == "__main__":
    unittest.main()
