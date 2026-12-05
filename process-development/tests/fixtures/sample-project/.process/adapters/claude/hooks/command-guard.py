"""PreToolUse hook core (Bash): one fixed route table, one row per recorded miss, and one fixed table of ask cases. A
row of ROUTES names a typed command that has a script of its own and refuses it with a line naming that script (exit 2,
nothing on stdout). A row of ASKS names a command the ask list in .claude/settings.json can't tell routine from harmful
by glob; the hook prints one stdout line, {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision":
"ask", "permissionDecisionReason": "<reason>"}}, and exits 0, so Claude Code prompts. A route's refusal wins over an
ask. No match: exit 0, no output. Run through launch.sh command-guard block. It is a workflow guard, not a security
boundary (ADR-0001 item 8): fixed lists, no bypass hunting.

The ask cases (#2442). Each lets a routine command through and asks for the rest; anything the hook can't resolve asks:
an earlier simple command in the text that isn't a read or commit (git add, commit, status, log, diff, show,
rev-parse or ls-files; echo, printf, true, pwd, date, ls, cat, head, tail, wc or grep; the hook reads the repository
before any command runs), a NAME=value, env or sudo prefix on git, a command or process substitution ($(...), backticks, <(...), >(...); in single quotes, comments or after a backslash
it is text) anywhere in the text, an earlier git command with a global option other than -C <path>, --no-pager, -P, -p
or --paginate, a git global option other than -C <path>,
--no-pager, -P, -p and --paginate, a missing or non-string cwd, a folder that isn't a git work tree, a detached HEAD, a
failed git read, or an option the case doesn't list. Git is read with `git -C <dir>` (read-only commands; GIT_*
variables removed; core.fsmonitor off), <dir> being cwd changed by each -C. Each read is bounded by the 2-second
deadline; the one ls-remote of case A has its own 6-second bound, past which the case asks.
- A. git push with --force, --force-with-lease, -f (alone or in a cluster such as -fu) or a + refspec: passes only for
  the checked-out issue-<digits>-* branch, with listed options only, a configured remote, refspecs that name only that
  branch (or, with none, its same-named upstream, remote.<r>.push or push.default), one push destination (no pushurl,
  second url or insteadOf), no mirror, no followTags tag that is missing from the remote, and a remote whose own HEAD
  (read with ls-remote) isn't that branch.
- B. git reset --hard, checkout --, restore --worktree, stash pop, filter-branch and git branch deleting with force:
  pass only in a linked worktree on an issue-<digits>-* branch; a branch delete names only such branches; a
  filter-branch has one range <base>..<tip> (tip HEAD or the branch, base no other branch than it and the default one)
  whose commits no other branch, remote-tracking branch or tag holds.
- C. gh api whose URL path holds actions/, git/refs or protection, with a method other than GET (or no path word): ask.
- G. gh api whose endpoint, method or field value holds a shell expansion ($ or a backtick that quoting doesn't make
  literal): the hook can't know the request, so it asks.
- E. gh api graphql with --input or a -F/--field value starting @: the body isn't in the text, so it asks.
- F. gh api graphql mutation whose state: is CLOSED or a $variable (decided on GraphQL tokens, not text), or whose
  field state or [state] is CLOSED; a lexing error in a query holding "mutation" asks.
- D. A command lib/shell.py can't split asks.

The routes, in order:
- `>`, `>>` (with any fd number), `tee` or `tee -a` whose target word is exactly .plans/state-events.log, or a $L or
  ${L} whose latest assignment in the same command is that word. An assignment is a NAME=value word before a simple
  command's program (a leading time and its options included), or an argument of declare, export, local, readonly or
  typeset, also behind command -p; an env or sudo argument isn't. Another path form is a recorded gap, as an Edit-tool
  change to the log is.
- `gh pr create`, -R or --repo anywhere among its words, or a `gh api` POST to exactly repos/<o>/<r>/pulls (a leading /,
  one trailing / and a ?query allowed; a sub-path such as /pulls/N/reviews passes): configured PR advice. POST is what gh 2.103.3
  sends: the last -X or --method in any case, or else POST when a -f, -F, --raw-field, --field or --input is given.
  The script's own gh call isn't shell text and passes, and so does `gh stack submit`, which is also the push command
  (D14 revised). The same advice refuses a `gh api graphql` call that can submit the createPullRequest mutation
  (#2340), failing closed: an inline `query=` field holding the name; a `-F`/`--field` `name=@<path>` file, or an
  `--input <path>` JSON body (decoded first, so \\u escapes count), that holds it, can't be read (stdin, a relative
  path, since the hook can't know the command's folder, missing, not regular, over 1 MiB, not UTF-8, or a check past
  its deadline before the read) or, for --input, isn't valid JSON. A read query passes; the refusal wins over case E.
- Issues (#2314), after those routes: `gh issue create`, or a `gh api` POST to exactly repos/<o>/<r>/issues or a GraphQL
  mutation field createIssue, name scripts.newIssue. `gh issue edit|close|reopen`, a `gh api` write (any method but GET)
  to repos/<o>/<r>/issues/<n> or its labels, sub_issue, sub_issues or dependencies sub-paths (any depth), `gh project
  item-edit` and a GraphQL mutation field updateIssue, closeIssue, reopenIssue, addSubIssue, removeSubIssue,
  addLabelsToLabelable, removeLabelsFromLabelable, addBlockedBy, removeBlockedBy, updateProjectV2ItemFieldValue or
  clearProjectV2ItemFieldValue name scripts.editIssue (and scripts.setStatus for the project-field ones and item-edit).
  A GraphQL query is read by a small document reader (graphql_mutation_fields): strings and comments are opaque, the
  top-level fields of each mutation operation are collected through aliases, fragment spreads and inline fragments, so
  text that only mentions createIssue passes. Comments and reads pass, and so do help requests. Fail closed, naming the
  reason: a query the command words don't hold (-F query=@file, --input, a shell expansion in it), a document the reader
  can't read, an option gh would read that holds a shell expansion (the tokenizer's marks tell an unquoted expansion,
  which can add words, from a double-quoted one, which is one word), a missing option value or endpoint or query, an
  unknown `gh api` option, and a command that names gh and the tokenizer can't split.
  A gh command inside a $( ) or backtick pair, quoted or not, is read as a command of its own; the pair stands as an
  unquoted expansion word in the command that holds it, whose later words stay its arguments (Copilot r1, PR #2599).
- A simple command that sets a variable (#2301): a NAME=value word before its program, a declaration builtin's argument,
  an env or sudo argument. It is refused with ASSIGNMENT_MESSAGE. A command that hits a route above and also sets a
  variable (in any of its simple commands) gets one line: the route's message, a space, then ASSIGNMENT_MESSAGE, so
  the route's advice and the rewrite both reach the agent. If the text after the route's simple command can't be split
  or runs past the deadline, the route's message (with ASSIGNMENT_MESSAGE if a variable was already met) still refuses.
  The words after a closed $( ), <( ) or backtick pair go on the command that holds the pair, so a NAME=value among
  them (echo $(date) A=1) is an argument, not an assignment. A pair a quoted word holds runs after the command that holds
  the word, so the command after it is a new one (echo "$(date)"; A=1 cmd is refused). The word after an env or sudo
  option that takes a value (env -C A=1 cmd) is that option's operand, not an assignment. A quoted word's pair whose
  own quotes never close can't be checked, so the call is refused with a line saying so.

A simple command, its prefixes and its program are lib/shell.py's, as in no-scripted-replace. Quoted text, heredoc
bodies, comments and other programs' arguments pass. A call acts only when tool_name is exactly Bash and command is a
string; any other input, unreadable input included, exits 0 silently; a command the tokenizer can't split asks (case D),
unless it names gh, which the issues route refuses. A check past its 2-second deadline refuses. Any other fault of this
core is a non-zero exit, which launch.sh block refuses. It reads cwd from the input for the git cases.

Tests only: COMMAND_GUARD_DEADLINE_SECONDS shortens the deadline (a value that isn't a finite number from 0 to
DEADLINE_SECONDS is ignored). It can only reduce what's allowed.

Inputs: stdin tool_name/tool_input.command; CLAUDE_PROJECT_DIR (else this
hook's repository) selects bounded regular UTF-8 .process/project.json.
Optional scripts.state, scripts.openPr, scripts.newIssue, scripts.editIssue and scripts.setStatus are display text only; absence omits
advice but never changes route matching. Wrong types block with the key named.
It writes only stderr. The clock and deadline environment input are above.
"""
import importlib.util
import itertools
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

# The hook library, loaded by path beside this file's real path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location(
    "library", os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib", "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
hookio = library.load("hookio")
shell = library.load("shell")

DEADLINE_SECONDS = 2.0
EVENT_LOG = ".plans/state-events.log"
PAST_DEADLINE = "command-guard hook: check past its deadline; blocking"
ASSIGNMENT_MESSAGE = ("Blocked by the command guard (#2301): a command may not set a variable (NAME=value cmd, env NAME=value cmd, "
                      "export NAME=value). Pass the value as the script's argument (for example --pool <name>) or read it from "
                      "the script's config file, and run the command with no assignment. Do not retry with a variable prefix.")
DECLARATIONS = {"declare", "export", "local", "readonly", "typeset"}  # builtins whose NAME=value arguments assign
ENV_PREFIXES = {"env", "sudo"}  # prefixes whose NAME=value arguments set a variable for the program they run
OPENERS = {"$(", "<(", ">("}  # the separator tokens that open a substitution by themselves
RELEASED = "released"  # an open pair the tokenizer read after the command that held it; its end starts a new command
UNREADABLE = "command-guard hook: a substitution's quotes can't be read; blocking"
PROGRAMS = {"gh", "git", "tee"} | DECLARATIONS  # the programs a route or an assignment names, for a word after a prefix option
WRITES = (">", ">>")
LITERAL_DOLLAR = "\0"  # what the tokenizer puts for a $ that quoting makes literal; no command text holds it
VARIABLE = re.compile(r"\$(?:([A-Za-z_][A-Za-z0-9_]*)|\{([A-Za-z_][A-Za-z0-9_]*)\})")
# gh's boolean options before its command words and on gh pr create (2.103.3); gh reads any other option word without
# an attached value as taking the next word, as cobra does (QA F01).
GH_BOOLEAN_OPTIONS = {"-h", "--help", "--version", "-d", "--draft", "--dry-run", "-f", "--fill", "--fill-first",
                      "--fill-verbose", "--no-maintainer-edit", "-w", "--web"}
HELP_OPTIONS = {"-h", "--help"}
API_METHOD_OPTIONS = {"-X", "--method"}
API_BODY_OPTIONS = {"-f", "--raw-field", "-F", "--field", "--input"}
# Every other value-taking option of `gh api` (2.103.3), as `gh api --help` lists them.
API_OTHER_OPTIONS = {"-H", "--header", "-q", "--jq", "-t", "--template", "-p", "--preview", "--cache", "--hostname"}
API_VALUE_OPTIONS = API_METHOD_OPTIONS | API_BODY_OPTIONS | API_OTHER_OPTIONS
API_BOOLEAN_OPTIONS = {"-i", "--include", "--paginate", "--silent", "--slurp", "--verbose", "-h", "--help"}
API_BOOLEAN_LETTERS = "ih"
# The marks shell.tokens puts for what quoting decides: a $ in double quotes that expands, a backquote that quoting makes
# literal, and a backquote in double quotes that expands. A $ or backquote left in a word is an unquoted expansion.
DOUBLE_DOLLAR, LITERAL_TICK, DOUBLE_TICK = MARKS = ("\1", "\2", "\3")
DOUBLE_EXPANSIONS = DOUBLE_DOLLAR + DOUBLE_TICK
ISSUE_KEYS = ("scripts.newIssue", "scripts.editIssue", "scripts.setStatus")
COLLECTION = re.compile(r"/?repos/[^/]+/[^/]+/issues/?")
ISSUE_PATH = re.compile(r"/?repos/[^/]+/[^/]+/issues/[0-9]+(?:/(?:labels|sub_issue|sub_issues|dependencies)(?:/.*)?)?/?")
# The mutation fields the issues route refuses, and the script each names ("status": editIssue and setStatus).
MUTATIONS = {"createIssue": "new", "updateIssue": "edit", "closeIssue": "edit", "reopenIssue": "edit",
             "addSubIssue": "edit", "removeSubIssue": "edit", "addLabelsToLabelable": "edit",
             "removeLabelsFromLabelable": "edit", "addBlockedBy": "edit", "removeBlockedBy": "edit",
             "updateProjectV2ItemFieldValue": "status", "clearProjectV2ItemFieldValue": "status"}
# gh issue's value-taking options, for a trailing one with no value.
ISSUE_VALUE_OPTIONS = {"-R", "--repo", "-t", "--title", "-b", "--body", "-F", "--body-file", "-l", "--label", "-m",
                       "--milestone", "-a", "--assignee", "-p", "--project", "--add-label", "--remove-label",
                       "--add-assignee", "--remove-assignee", "--add-project", "--remove-project", "-S", "--search",
                       "--json", "-q", "--jq", "-t", "--template", "-A", "--author", "-s", "--state", "-L", "--limit",
                       "--type", "--parent", "--blocked-by"}
COMMAND_WORDS_EXPANSION = "gh's command words hold a shell expansion"
UNQUOTED_EXPANSION = "an unquoted shell expansion can add gh options or words"
OPTION_EXPANSION = "a shell expansion where gh reads options"
QUERY_EXPANSION = "it holds a shell expansion; pass it in single quotes"
API_FILE_FIELDS = {"-F", "--field"}  # the field options that read `name=@<path>` from a file
API_FIELD_OPTIONS = API_FILE_FIELDS | {"-f", "--raw-field"}
CREATE_PR = "createPullRequest"  # the GraphQL mutation that opens a PR
REQUEST_BOUND = 1024 * 1024  # the most bytes read of a request file


def targets(name, args, simple):
    """The words a simple command writes to: its > and >> targets, and tee's operands."""
    found = [target for (kind, operator), (_, target) in zip(simple, simple[1:])
             if kind == "r" and operator.lstrip("0123456789") in WRITES]
    if name == "tee":
        found += args
    return found


def assignments(name, args, simple):
    """The NAME=value words a simple command assigns: those before its program, after any reserved word and a leading
    time, and a declaration builtin's arguments."""
    words = list(itertools.dropwhile(shell.RESERVED.__contains__, shell.arguments(simple)))
    if words[:1] == ["time"]:  # a leading time and its options keep the assignments after them in this shell
        words = list(itertools.dropwhile(lambda word: word.startswith("-"), words[1:]))
    words = list(itertools.takewhile(shell.ASSIGNMENT.match, words))
    if name in DECLARATIONS:
        words += args
    return [word for word in words if shell.ASSIGNMENT.match(word)]


def sets_variable(name, args, simple):
    """Whether a simple command sets a variable (#2301): a NAME=value word before its program, a declaration builtin's
    NAME=value argument, or a NAME=value argument of an env or sudo prefix (the words shell.program skips)."""
    if assignments(name, args, simple):
        return True
    words = shell.arguments(simple)
    before = words[:len(words) - len(args) - 1] if name else words  # the words before the program
    prefix, operand, seen = None, False, False  # operand: the word is the value of a prefix option (Copilot r1)
    for word in before:
        base = word.rsplit("/", 1)[-1]
        if operand:
            operand = False
        elif base in shell.PREFIXES:
            prefix, seen = base, seen or base in ENV_PREFIXES
        elif prefix and word.startswith("-"):
            operand = word in shell.PREFIX_VALUE_OPTIONS.get(prefix, ())
        elif seen and shell.ASSIGNMENT.match(word):
            return True
    return False


def closes_substitution(separator, simple, open_pairs, continuing=False):
    """Whether a separator token ends a $( ), <( ) or backtick pair, so the words after it are more arguments of the
    command that holds the pair, not a new command (#2301, AC 2). open_pairs lists the pairs and groups still open,
    innermost last; simple is the simple command the separator ends. A ( opens a pair when it follows a word that ends
    in $, as in echo a$(date); tokens() yields the $ as that word's last character."""
    if separator == "`":
        if open_pairs[-1:] in (["`"], [RELEASED + "`"]):
            return open_pairs.pop() == "`"
        # a pair that opens with no word before it, right after a command that holds no pair, was released
        open_pairs.append("`" if simple or continuing else RELEASED + "`")
        return False
    if separator == ")":
        return bool(open_pairs) and open_pairs.pop() == "pair"
    if separator == "$(":  # only the tokenizer's release of a quoted word's substitution yields this separator
        open_pairs.append(RELEASED)
    elif separator in OPENERS or separator == "(":
        after_dollar = simple[-1:] != [] and simple[-1][0] == "w" and simple[-1][1].endswith("$")
        open_pairs.append("pair" if separator in OPENERS or after_dollar else "(")
    return False


def resolved(word, assigned):
    """The value assigned to the variable word names, or word when it names none."""
    match = VARIABLE.fullmatch(word)
    return assigned.get(match.group(1) or match.group(2)) if match else word


def writes_log(name, args, simple, assigned, deadline):
    return EVENT_LOG in [resolved(word, assigned) for word in targets(name, args, simple)]


def gh_takes_value(word):
    """Whether gh reads an option word as taking the next word: one with no attached value that isn't boolean."""
    attached = "=" in word or not word.startswith("--") and len(word) > 2
    return word.startswith("-") and not attached and word not in GH_BOOLEAN_OPTIONS


class Undecided(Exception):
    """The issues route can't decide what a gh command does; the message is the reason it refuses."""


def gh_word_index(args, start, problems=None):
    """The index of gh's first command word at or after start, or len(args) when there is none: a -- ends gh's search
    for command words. An option that takes a value but has none left is added to problems, when given."""
    index = start
    while index < len(args) and args[index].startswith("-"):
        if args[index] == "--":
            return len(args)
        if gh_takes_value(args[index]):
            if index + 1 >= len(args) and problems is not None:
                problems.append("gh option %s has no value" % args[index])
            index += 2
        else:
            index += 1
    return index


def asks_help(args, takes_value):
    """Whether a -h or --help stands among args as an option, not as another option's value (QA F05)."""
    words = iter(args)
    for word in words:
        if word in HELP_OPTIONS:
            return True
        if takes_value(word):
            next(words, None)
    return False


def gh_command(args):
    """gh's first two command words, joined by a space."""
    first = gh_word_index(args, 0)
    second = gh_word_index(args, first + 1)
    return " ".join(args[first:first + 1] + args[second:second + 1])


def endpoint_path(endpoint):
    """The URL path gh sends for an endpoint: an absolute URL's own path, or else the text before any # or ?, which
    gh drops from the path (QA F04)."""
    if "://" in endpoint:
        return urllib.parse.urlsplit(endpoint).path
    return endpoint.split("#", 1)[0].split("?", 1)[0]


def api_parse(args, problems=None):
    """([operands], [(option, value)]) of the words after `gh api`, read as gh's flag parser reads them. A value option
    with no value left, and an option `gh api --help` doesn't list, are added to problems, when given."""
    operands, options, index = [], [], 0

    def note(text):
        if problems is not None:
            problems.append(text)

    def taken(flag):
        """The next word as flag's value; none left is a problem and an empty value."""
        if index >= len(args):
            note("gh option %s has no value" % flag)
            return ""
        return args[index]

    while index < len(args):
        word, index = args[index], index + 1
        if word.startswith("--"):
            flag, equals, value = word.partition("=")
            if flag in API_VALUE_OPTIONS:
                if not equals:
                    value, index = taken(flag), index + 1
                options.append((flag, value))
            elif flag not in API_BOOLEAN_OPTIONS and flag != "--":
                note("unknown gh api option %s" % flag)
        elif word.startswith("-") and word != "-":
            for position, letter in enumerate(word[1:], 2):  # a short cluster: a value option takes the rest of the word
                if "-" + letter in API_VALUE_OPTIONS:
                    value = word[position:].lstrip("=")
                    if not value:
                        value, index = taken("-" + letter), index + 1
                    options.append(("-" + letter, value))
                    break
                if letter not in API_BOOLEAN_LETTERS:
                    note("unknown gh api option -%s" % letter)
        else:
            operands.append(word)
    return operands, options


def api_read(args, problems=None):
    """(path, options) of the words after `gh api`, read as gh's flag parser reads them: the first word that is no
    option's value, and each value option as a (flag, value) pair."""
    operands, options = api_parse(args, problems)
    return (operands[0] if operands else None), options


def api_method(options):
    """The method gh sends: the last -X or --method in uppercase, else POST when a body option is given, else GET."""
    method, body = None, False
    for flag, value in options:
        if flag in API_METHOD_OPTIONS:
            method = value.upper()
        body = body or flag in API_BODY_OPTIONS
    return method or ("POST" if body else "GET")


def api_request(args):
    """(path, method) of the words after `gh api`; method is uppercase."""
    path, options = api_read(args)
    return path, api_method(options)


def api_arguments(args):
    """The words after `gh api` in a gh command's arguments, or None when it isn't `gh api` or asks for help."""
    index = gh_word_index(args, 0)
    if args[index:index + 1] != ["api"]:
        return None
    if asks_help(args[:index], gh_takes_value) or asks_help(args[index + 1:], API_VALUE_OPTIONS.__contains__):
        return None
    return args[index + 1:]


def api_post(args, collection):
    """Whether a gh command's arguments are a `gh api` POST whose URL path is exactly repos/<o>/<r>/<collection>, with or
    without one trailing /; a sub-path such as /pulls/N/reviews passes, and so does a help request."""
    words = api_arguments(args)
    if words is None:
        return False
    path, method = api_request(words)
    pattern = r"/?repos/[^/]+/[^/]+/%s/?" % collection
    return method == "POST" and path is not None and re.fullmatch(pattern, endpoint_path(path)) is not None


def read_request_file(path, deadline):
    """The UTF-8 text of the regular file `path` of at most REQUEST_BOUND bytes, or None when it can't be read: stdin
    (-), a relative path (the hook can't know the command's folder, so gh may read another file by that name), a
    file that is missing, isn't regular, is too large or isn't UTF-8, or a check past the deadline, made before the
    read."""
    if not path.startswith("/") or time.monotonic() > deadline:
        return None
    try:
        opened = hookio.open_regular(path, os)
        if opened is None:
            return None
        with opened[0] as file:
            data = file.read(REQUEST_BOUND + 1)
        return data.decode("utf-8") if len(data) <= REQUEST_BOUND else None
    except (OSError, ValueError):
        return None


def json_strings(text):
    """Every string of the JSON `text`, keys and values at any depth, decoded (so create\\u0050ullRequest reads as the
    name), or None when it isn't valid JSON that json can read."""
    try:
        pending = [json.loads(text)]
    except (ValueError, RecursionError):
        return None
    found = []
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, dict):
            pending += list(value) + list(value.values())
        elif isinstance(value, list):
            pending += value
    return found


def field_creates_pr(flag, value, deadline):
    """Whether a -f, -F, --raw-field or --field value `name=text` can submit createPullRequest: a query's inline text
    holds the name; -F and --field read `@<path>` from a file, whose text holds it or can't be read (any field's)."""
    name, _, text = value.partition("=")
    if flag in API_FILE_FIELDS and text.startswith("@"):
        content = read_request_file(text[1:], deadline)
        return content is None or CREATE_PR in content
    return name == "query" and CREATE_PR in text


def graphql_creates_pr(args, deadline):
    """Whether the arguments are a `gh api graphql` call whose request can submit a createPullRequest mutation (the
    route #2340 adds, failing closed): see field_creates_pr, and --input, whose file is the JSON request body, read
    decoded; a body that can't be read or decoded refuses. A help request passes."""
    words = api_arguments(args)
    if words is None:
        return False
    path, options = api_read(words)
    if not is_graphql(path):  # an enterprise host's /api/graphql too, as case E reads it
        return False
    for flag, value in options:
        if flag == "--input":
            content = read_request_file(value, deadline)
            strings = None if content is None else json_strings(content)
            if strings is None or any(CREATE_PR in text for text in strings):
                return True
        elif flag in API_FIELD_OPTIONS and field_creates_pr(flag, value, deadline):
            return True
    return False


def opens_pr(name, args, simple, assigned, deadline):
    if name != "gh":
        return False
    if gh_command(args) == "pr create":
        return not asks_help(args, gh_takes_value)
    return api_post(args, "pulls") or graphql_creates_pr(args, deadline)


class GraphQLError(Exception):
    """The GraphQL document can't be read; the message is the reason."""


GRAPHQL_NAME = re.compile(r"[_A-Za-z][_0-9A-Za-z]*")
GRAPHQL_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
GRAPHQL_IGNORED = " \t\r\n,﻿"
GRAPHQL_PUNCTUATORS = "!$&():=@[]{|}"
GRAPHQL_CLOSERS = {"{": "}", "(": ")", "[": "]"}
NOTHING = (None, None)


def graphql_string_end(text, start):
    """The offset after the string or block string that starts at start (GraphQL's lexical grammar)."""
    if text.startswith('"""', start):
        index = start + 3
        while index < len(text):
            if text.startswith('\\"""', index):
                index += 4
            elif text.startswith('"""', index):
                return index + 3
            else:
                index += 1
        raise GraphQLError("unterminated block string")
    index = start + 1
    while index < len(text) and text[index] not in "\r\n":
        if text[index] == '"':
            return index + 1
        index += 2 if text[index] == "\\" else 1
    raise GraphQLError("unterminated string")


def graphql_document_tokens(text):
    """[(kind, value)] of the document: names, numbers, strings (opaque) and punctuators; whitespace, commas and #
    comments are skipped."""
    found, index = [], 0
    while index < len(text):
        char = text[index]
        if char in GRAPHQL_IGNORED:
            index += 1
        elif char == "#":
            end = min([at for at in (text.find("\n", index), text.find("\r", index)) if at >= 0], default=len(text))
            index = end
        elif char == '"':
            index = graphql_string_end(text, index)
            found.append(("string", ""))
        elif text.startswith("...", index):
            found.append(("punct", "..."))
            index += 3
        elif char in GRAPHQL_PUNCTUATORS:
            found.append(("punct", char))
            index += 1
        else:
            match = GRAPHQL_NAME.match(text, index) or GRAPHQL_NUMBER.match(text, index)
            if not match:
                raise GraphQLError("unexpected character %r" % char)
            found.append(("name" if GRAPHQL_NAME.match(text, index) else "number", match.group()))
            index = match.end()
    return found


def graphql_at(tokens, index):
    return tokens[index] if index < len(tokens) else NOTHING


def graphql_skip_group(tokens, index):
    """The index after the bracket group that starts at index; an unclosed or mismatched one is an error."""
    expected, start = [], index
    while index < len(tokens):
        kind, value = tokens[index]
        index += 1
        if kind == "punct" and value in GRAPHQL_CLOSERS:
            expected.append(GRAPHQL_CLOSERS[value])
        elif kind == "punct" and value in GRAPHQL_CLOSERS.values():
            if not expected or expected.pop() != value:
                raise GraphQLError("mismatched %s" % value)
        if not expected:
            return index
    raise GraphQLError("unclosed %s" % tokens[start][1])


def graphql_skip_directives(tokens, index):
    while graphql_at(tokens, index) == ("punct", "@"):
        index += 2
        if graphql_at(tokens, index) == ("punct", "("):
            index = graphql_skip_group(tokens, index)
    return index


def graphql_selection(tokens, index):
    """(top-level field names, fragment spreads, the index after) of the selection set at index: an alias is skipped, a
    field's arguments and sub-selections are skipped by nesting, an inline fragment's fields count as the set's."""
    names, spreads = [], []
    index += 1
    while graphql_at(tokens, index) != ("punct", "}"):
        kind, value = graphql_at(tokens, index)
        if (kind, value) == ("punct", "..."):
            index += 1
            kind, value = graphql_at(tokens, index)
            if kind == "name" and value != "on":
                spreads.append(value)
                index = graphql_skip_directives(tokens, index + 1)
                continue
            index += 2 if value == "on" else 0
            index = graphql_skip_directives(tokens, index)
            if graphql_at(tokens, index) != ("punct", "{"):
                raise GraphQLError("an inline fragment has no selection set")
            inner, inner_spreads, index = graphql_selection(tokens, index)
            names, spreads = names + inner, spreads + inner_spreads
        elif kind == "name":
            index += 1
            if graphql_at(tokens, index) == ("punct", ":"):
                kind, value = graphql_at(tokens, index + 1)
                if kind != "name":
                    raise GraphQLError("an alias has no field")
                index += 2
            names.append(value)
            if graphql_at(tokens, index) == ("punct", "("):
                index = graphql_skip_group(tokens, index)
            index = graphql_skip_directives(tokens, index)
            if graphql_at(tokens, index) == ("punct", "{"):
                index = graphql_skip_group(tokens, index)
        elif kind is None:
            raise GraphQLError("unclosed {")
        else:
            raise GraphQLError("unexpected %s in a selection set" % value)
    return names, spreads, index + 1


def graphql_expand(names, spreads, fragments, deadline):
    """The distinct field names of an operation and of every fragment reachable from its spreads, in the order they are
    first visited, each fragment read once however many paths reach it (an acyclic document can reach one fragment by
    exponentially many); a spread of an undefined fragment is an error. A traversal past the deadline raises
    TimeoutError, which the hook turns into its deadline refusal."""
    found, visited, pending = dict.fromkeys(names), set(), list(reversed(spreads))
    while pending:
        shell.check_deadline(deadline)
        spread = pending.pop()
        if spread not in fragments:
            raise GraphQLError("unknown fragment %s" % spread)
        if spread not in visited:
            visited.add(spread)
            inner, inner_spreads = fragments[spread]
            found.update(dict.fromkeys(inner))
            pending.extend(reversed(inner_spreads))
    return list(found)


def graphql_mutation_fields(text, deadline):
    """The top-level field names of every mutation operation in the GraphQL document text, in order. A document it can't
    read (an unterminated string, unbalanced brackets, an unexpected token, an unknown fragment) is a GraphQLError."""
    tokens, index, operations, fragments = graphql_document_tokens(text), 0, [], {}
    if not tokens:
        raise GraphQLError("it is empty")
    while index < len(tokens):
        kind, value = tokens[index]
        if (kind, value) == ("punct", "{"):
            names, spreads, index = graphql_selection(tokens, index)
            operations.append(("query", names, spreads))
        elif kind == "name" and value in ("query", "mutation", "subscription"):
            index += 1
            index += graphql_at(tokens, index)[0] == "name"
            if graphql_at(tokens, index) == ("punct", "("):
                index = graphql_skip_group(tokens, index)
            index = graphql_skip_directives(tokens, index)
            if graphql_at(tokens, index) != ("punct", "{"):
                raise GraphQLError("%s has no selection set" % value)
            names, spreads, after = graphql_selection(tokens, index)
            operations.append((value, names, spreads))
            index = after
        elif (kind, value) == ("name", "fragment"):
            name, on, condition = (graphql_at(tokens, index + step) for step in (1, 2, 3))
            if name[0] != "name" or on != ("name", "on") or condition[0] != "name":
                raise GraphQLError("a fragment definition is malformed")
            index = graphql_skip_directives(tokens, index + 4)
            if graphql_at(tokens, index) != ("punct", "{"):
                raise GraphQLError("fragment %s has no selection set" % name[1])
            names, spreads, index = graphql_selection(tokens, index)
            fragments[name[1]] = (names, spreads)
        else:
            raise GraphQLError("unexpected %s where a definition must start" % value)
    found = []
    for operation, names, spreads in operations:
        expanded = graphql_expand(names, spreads, fragments, deadline)
        found += expanded if operation == "mutation" else []
    return found


def has_double(word):
    """Whether word holds a double-quoted shell expansion."""
    return any(mark in word for mark in DOUBLE_EXPANSIONS)


def has_unquoted(word):
    """Whether word holds an unquoted shell expansion: a $ or backquote quoting left expanding."""
    return "$" in word or "`" in word


def plain(word):
    """word with the text its literal $ and backquote marks stand for."""
    return word.replace(LITERAL_DOLLAR, "$").replace(LITERAL_TICK, "`")


def unreadable(why):
    return "the GraphQL query isn't readable from the command (%s)" % why


def unquoted_query(args):
    """Whether args (gh's words from api on) are a `gh api graphql` call whose query field holds an unquoted expansion."""
    operands, options = api_parse(args[1:])
    return args[:1] == ["api"] and bool(operands) and is_graphql(operands[0]) and any(
        flag in API_BODY_OPTIONS and value.partition("=")[0] == "query" and has_unquoted(value)
        for flag, value in options)


def graphql_verdict(options, deadline):
    """The refused kind of the mutation fields in the query of a `gh api graphql` call, or None; an unreadable query is
    Undecided."""
    queries = []
    for flag, value in options:
        if flag == "--input":
            raise Undecided(unreadable("it comes from --input"))
        if flag in API_BODY_OPTIONS:
            name, _, text = value.partition("=")
            if has_double(name):
                raise Undecided(unreadable("a field name holds a shell expansion; pass it in single quotes"))
            if name == "query":
                queries.append((flag, text))
    if not queries:
        raise Undecided("gh api graphql has no query")
    for flag, text in queries:
        if flag in ("-F", "--field") and text.startswith("@"):
            raise Undecided(unreadable("it is read from a file"))
        if has_double(text):
            raise Undecided(unreadable(QUERY_EXPANSION))
        try:
            fields = graphql_mutation_fields(plain(text), deadline)
        except GraphQLError as error:
            raise Undecided(unreadable(str(error)))
        for field in fields:
            if field in MUTATIONS:
                return MUTATIONS[field]
    return None


def api_verdict(args, deadline):
    """The refused kind of a `gh api` call (the words after api), None, or Undecided."""
    problems = []
    operands, options = api_parse(args, problems)
    if problems:
        raise Undecided(problems[0])
    if not operands:
        raise Undecided("gh api has no endpoint")
    if any(has_double(word) and word[0] in MARKS for word in operands):
        raise Undecided(OPTION_EXPANSION)
    path = endpoint_path(plain(operands[0]))
    if is_graphql(operands[0]):
        return graphql_verdict(options, deadline)
    methods = [value for flag, value in options if flag in API_METHOD_OPTIONS]
    method = plain(methods[-1]).upper() if methods else ("POST" if any(f in API_BODY_OPTIONS for f, _ in options)
                                                          else "GET")
    endpoint_open = has_double(operands[0])
    method_open = bool(methods) and has_double(methods[-1])
    if (endpoint_open and (method_open or method != "GET")) or (
            method_open and (COLLECTION.fullmatch(path) or ISSUE_PATH.fullmatch(path))):
        raise Undecided(OPTION_EXPANSION)
    if method == "GET" or endpoint_open or method_open:
        return None
    if method == "POST" and COLLECTION.fullmatch(path):
        return "new"
    return "edit" if ISSUE_PATH.fullmatch(path) else None


def check_option_words(args, takes_value):
    """Undecided when a double-quoted expansion stands where gh reads options (gh's words before any --): not as the
    value of an option, nor in the text attached to one, and not as a word that starts with a literal character."""
    option, ended = None, False
    for word in args:
        if not has_double(word):
            if option is not None:
                option = None
            elif word == "--":
                ended = True
            elif not ended and word.startswith("-") and takes_value(word):
                option = word
            continue
        if option is not None:
            if option in ("-R", "--repo"):
                raise Undecided(OPTION_EXPANSION)
            option = None
        elif not ended:
            first = min(word.index(mark) for mark in DOUBLE_EXPANSIONS if mark in word)
            attached = first > word.find("=") >= 0 if word.startswith("--") else (
                first >= 2 and word.startswith("-") and not word.startswith("--"))
            if word[0] in MARKS or (word.startswith("-") and not attached):
                raise Undecided(OPTION_EXPANSION)


def gh_verdict(args, deadline):
    """The kind of issue command a gh command (its words after gh) is: "new", "edit", "status" (an edit that also names
    the Status script), or None; a command it can't decide is Undecided."""
    problems = []
    index = gh_word_index(args, 0, problems)
    if asks_help(args[:index], gh_takes_value):
        return None
    if problems:
        raise Undecided(problems[0])
    if index >= len(args):
        return None
    if any(has_unquoted(word) for word in args):
        raise Undecided(unreadable(QUERY_EXPANSION) if unquoted_query(args[index:]) else UNQUOTED_EXPANSION)
    if has_double(args[index]):
        raise Undecided(COMMAND_WORDS_EXPANSION)
    if args[index] == "api":
        if asks_help(args[index + 1:], API_VALUE_OPTIONS.__contains__):
            return None
        return api_verdict(args[index + 1:], deadline)
    if asks_help(args, gh_takes_value):
        return None
    second = gh_word_index(args, index + 1, problems)
    if problems:
        raise Undecided(problems[0])
    subcommand = args[second] if second < len(args) else None
    if args[index] in ("issue", "project"):
        if subcommand is None:
            if len(args) > index + 1:
                raise Undecided("gh %s has no subcommand" % args[index])
            return None
        if has_double(subcommand):
            raise Undecided(COMMAND_WORDS_EXPANSION)
        if args[-1] in ISSUE_VALUE_OPTIONS and len(args) - 1 > second:
            raise Undecided("gh option %s has no value" % args[-1])
    check_option_words(args, gh_takes_value)
    command = (args[index], subcommand)
    if command == ("issue", "create"):
        return "new"
    if command in (("issue", "edit"), ("issue", "close"), ("issue", "reopen")):
        return "edit"
    return "status" if command == ("project", "item-edit") else None


def issue_message(kind, project):
    """The refusal line of an issue command kind, naming the scripts the project configures."""
    new, edit, status = (hookio.project_value(project, key, str) for key in ISSUE_KEYS)
    if kind == "new":
        return ("Create issues with %s; run it with no arguments for its usage." % new if new is not None
                else "Direct issue creation is refused.")
    line = ("Edit issues with %s; run it with no arguments for its usage." % edit if edit is not None
            else "Direct issue edits are refused.")
    return line + (" Set a Status with %s." % status if kind == "status" and status is not None else "")


def unparsable(command, error):
    """The refusal of a command the tokenizer can't split when it names gh, else None."""
    if re.search(r"\bgh\b", command):
        return "command-guard hook: can't parse a command that names gh (%s); blocking" % error
    return None


def simple_refusal(simple, deadline):
    """The refusal line of one simple command (its tokens) when it is a gh issue command or one it can't decide, else None."""
    name, args = shell.program(simple, PROGRAMS.__contains__)
    if name != "gh":
        return None
    try:
        kind = gh_verdict(args, deadline)
    except Undecided as reason:
        return "command-guard hook: %s; blocking" % reason
    return None if kind is None else issue_message(kind, hookio.read_project(__file__, os))


def scan_commands(words, pairs, deadline):
    """The refusal line of the first simple command among the tokens that simple_refusal refuses, or None. With pairs, a
    ("s", "`") token opens or closes an unquoted backtick pair: its body is commands of their own, and the pair stands
    as an unquoted expansion word in the command that holds it, whose later words stay its arguments."""
    simple, holders, pair_open = [], [], False  # holders: the commands that hold a backtick pair whose body is being read
    for kind, value in itertools.chain(words, [("s", "")]):
        if kind != "s":
            simple.append((kind, value))
        elif pairs and value == "`" and not pair_open:
            holders.append(simple + [("w", "`")])
            simple, pair_open = [], True
        elif pairs and value == "`":
            refused = simple_refusal(simple, deadline)
            if refused:
                return refused
            simple, pair_open = holders.pop(), False
        else:
            refused = simple_refusal(simple, deadline)
            if refused:
                return refused
            simple = []
    return None  # a pair that never closes leaves its holder with the pair's expansion word: the quoted reading refuses it


def issue_route(command, deadline=None):
    """The refusal line of the first gh issue command among the simple commands of the text, or None. It fails closed,
    naming the reason, for a command it can't decide. Two readings of the text: one with the pairs a quoted word holds
    (substitutions), and one with the unquoted backtick pairs (backticks), whose tokens can't tell a pair the tokenizer
    released after a command from one the text holds (Copilot r1 on PR #2599)."""
    deadline = time.monotonic() + DEADLINE_SECONDS if deadline is None else deadline
    try:
        quoted = list(shell.tokens(command, deadline, LITERAL_DOLLAR, dollar_quotes=True, substitutions=True, marks=MARKS))
        ticks = list(shell.tokens(command, deadline, LITERAL_DOLLAR, dollar_quotes=True, backticks=True, marks=MARKS))
    except ValueError as error:
        return unparsable(command, error)
    return scan_commands(ticks, True, deadline) or scan_commands(quoted, False, deadline)


ROUTES = ((writes_log, "scripts.state"), (opens_pr, "scripts.openPr"))


def refusal(command, deadline, assignment_rule=True):
    """The message of the first route a simple command in the text meets, followed by ASSIGNMENT_MESSAGE when any simple
    command sets a variable; ASSIGNMENT_MESSAGE alone when no route is met; else None. assignment_rule is on except in
    tests, which turn it off to see the routes alone."""
    project = hookio.read_project(__file__, os)
    state_command = hookio.project_value(project, "scripts.state", str)
    pr_command = hookio.project_value(project, "scripts.openPr", str)
    messages = {
        "scripts.state": ('Log events with %s log "<text>", which stamps the line from the clock.' % state_command
                          if state_command is not None else "Direct event-log writes are refused."),
        "scripts.openPr": ("Open PRs with %s; run it with no arguments for its two forms." % pr_command
                           if pr_command is not None else "Direct PR creation is refused.")}
    simple, assigned, sets, routed = [], {}, False, None
    open_pairs, continuing = [], False  # continuing: the simple command is the rest of one that holds a substitution
    words = shell.tokens(command, deadline, LITERAL_DOLLAR, dollar_quotes=True, backticks=True, substitutions=True)
    try:
        for kind, value in itertools.chain(words, [("s", "")]):  # "" ends the last simple command
            if kind != "s":
                simple.append((kind, value))
                continue
            name, args = shell.program(simple, PROGRAMS.__contains__)
            assigned.update(word.split("=", 1) for word in assignments(name, args, simple))
            if routed is None:
                routed = next((messages[key] for route, key in ROUTES
                               if route(name, args, simple, assigned, deadline)), None)
            sets = sets or (not continuing and sets_variable(name, args, simple))
            continuing = closes_substitution(value, simple, open_pairs, continuing)
            simple = []
    except (ValueError, TimeoutError):  # the rest of the text can't be read; a route already met still refuses
        if routed is None:
            raise
    if routed is None:
        for key in ISSUE_KEYS:
            hookio.project_value(project, key, str)  # a wrong type blocks, named
        routed = issue_route(command, deadline)
    if assignment_rule and sets:
        return ASSIGNMENT_MESSAGE if routed is None else routed + " " + ASSIGNMENT_MESSAGE
    return routed


class Unresolved(Exception):
    """What an ask case can't read or doesn't allow; its text is the reason the command asks."""


class Context:
    """What a simple command's ask cases share: the input's cwd, the deadline, and whether an earlier simple command of
    the text may have changed the folder, branch, refs, configuration or remotes."""

    def __init__(self, cwd, seconds):
        self.cwd, self.seconds, self.changed, self.substituted = cwd, seconds, False, False


class Repo:
    """Read-only git reads of one folder, as guardrail-integrity runs git: GIT_* variables removed, core.fsmonitor off."""

    def __init__(self, directory, seconds):
        self.directory, self.seconds, self.table = directory, seconds, None

    def read(self, *args, ok=(0,), bound=None):
        """The stdout of `git -C <folder> <args>` when its exit status is in ok; any other result is Unresolved. The call
        has the hook's deadline length from its own start (past it, TimeoutError), or bound seconds (past it,
        Unresolved)."""
        environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        environment.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
        seconds = bound if bound is not None else self.seconds
        if seconds <= 0:
            raise TimeoutError("deadline")
        try:
            done = subprocess.run(["git", "-C", self.directory, "-c", "core.fsmonitor=false", *args], env=environment,
                                  capture_output=True, text=True, errors="replace", timeout=seconds,
                                  stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            if bound is None:
                raise TimeoutError("deadline") from None
            raise Unresolved("git %s ran past its %s-second bound" % (args[0], bound)) from None
        except OSError as error:
            raise Unresolved("git can't run: %s" % error) from None
        if done.returncode not in ok:
            raise Unresolved("git %s failed (exit %d)" % (" ".join(args[:2]), done.returncode))
        return done.stdout if done.returncode == 0 else ""

    def settings(self):
        """Every configuration entry, read once: {canonical key: [value or None when the key has no value]}."""
        if self.table is None:
            self.table = {}
            for entry in self.read("config", "--list", "-z").split("\0"):
                name, equals, value = entry.partition("\n")
                if name:
                    self.table.setdefault(name, []).append(value if equals else None)
        return self.table

    def values(self, key):
        """The raw values of a configuration key; git lowercases a key's section and variable names."""
        head, dot, tail = key.rpartition(".")
        section, dot2, subsection = head.partition(".")
        return self.settings().get(section.lower() + dot2 + subsection + dot + tail.lower(), [])

    def config(self, key):
        """The values of a configuration key (none when unset)."""
        return ["" if value is None else value for value in self.values(key)]

    def single(self, key):
        """The effective value of a single-valued key as a list of one (git uses the last value), or none when unset."""
        return self.config(key)[-1:]

    def flag(self, key):
        """Whether the last value of a boolean key is true (a key with no value is)."""
        values = self.values(key)
        return bool(values) and (values[-1] is None or values[-1].lower() in ("true", "yes", "on", "1"))

    def rewrites(self):
        """Whether any url.<base>.insteadOf or url.<base>.pushInsteadOf key is set."""
        return any(re.fullmatch(r"url\..*\.(push)?insteadof", name) for name in self.settings())

    def branch(self):
        """The checked-out branch; a detached HEAD is Unresolved."""
        name = self.read("symbolic-ref", "--quiet", "--short", "HEAD", ok=(0, 1)).strip()
        if not name:
            raise Unresolved("HEAD is detached")
        return name


GIT_PLAIN_OPTIONS = {"--no-pager", "-P", "-p", "--paginate"}
GIT_VALUE_OPTIONS = {"-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env",
                     "--attr-source", "--exec-path"}
# The only commands that may stand before a git ask case in the same text: they read or commit and leave the branch,
# HEAD, refs, configuration and remotes as the hook read them.
KEEPING_GIT = {"add", "commit", "status", "log", "diff", "show", "rev-parse", "ls-files"}
KEEPING_PROGRAMS = {"echo", "printf", "true", "pwd", "date", "ls", "cat", "head", "tail", "wc", "grep"}
TASK_BRANCH = re.compile(r"issue-[0-9]+-.+", re.DOTALL)
PUSH_OPTIONS = {"--force", "-f", "--force-with-lease", "--force-if-includes", "-u", "--set-upstream", "-q", "--quiet",
                "-v", "--verbose", "--no-verify", "--progress"}
FILTER_VALUE_OPTIONS = {"--env-filter", "--tree-filter", "--index-filter", "--parent-filter", "--msg-filter",
                        "--commit-filter", "--subdirectory-filter", "--setup", "-d"}
FILTER_FLAGS = {"-f", "--force", "--prune-empty"}
LS_REMOTE_SECONDS = 6
UNSPLITTABLE = "the command can't be split into words, so what it runs can't be read"


class GitCall:
    """A git command's -C paths, whether it had only listed global options, its subcommand and that subcommand's words."""

    def __init__(self, paths, plain, subcommand, rest):
        self.paths, self.plain, self.subcommand, self.rest = paths, plain, subcommand, rest


def git_call(name, args):
    """The GitCall of a git command's arguments, or None when the program isn't git or names no subcommand."""
    if name != "git":
        return None
    paths, plain, index = [], True, 0
    while index < len(args) and args[index].startswith("-"):
        word = args[index]
        if word == "-C" and index + 1 < len(args):
            paths.append(args[index + 1])
            index += 2
            continue
        plain = plain and word in GIT_PLAIN_OPTIONS
        index += 2 if word in GIT_VALUE_OPTIONS or word == "-C" else 1
    if index >= len(args):
        return None
    return GitCall(paths, plain, args[index], args[index + 1:])


def prefixed(simple, name):
    """Whether a NAME=value word, or an env or sudo, stands before the program of a simple command: each can change the
    folder, the environment or the user it runs as."""
    for word in shell.arguments(simple):
        if word.rsplit("/", 1)[-1] == name:
            return False
        if shell.ASSIGNMENT.match(word) or word.rsplit("/", 1)[-1] in ("env", "sudo"):
            return True
    return False


def keeps_repository(name, args):
    """Whether a simple command only reads or commits: it leaves the branch, HEAD, refs, configuration and remotes as
    they were. Only the fixed set below does; anything else may change what a later git case reads."""
    if name == "git":
        call = git_call(name, args)
        return call is not None and call.plain and call.subcommand in KEEPING_GIT
    return name == "" or name in KEEPING_PROGRAMS


def locate(call, simple, context):
    """The Repo a git command runs in; Unresolved when where it runs can't be read."""
    if context.changed:
        raise Unresolved("an earlier command may change the folder, branch, refs, configuration or remotes")
    if context.substituted:
        raise Unresolved("the text holds a command or process substitution, which the hook doesn't judge")
    if prefixed(simple, "git"):
        raise Unresolved("a NAME=value, env or sudo prefix on git")
    if not call.plain:
        raise Unresolved("a git global option the case doesn't list")
    if not isinstance(context.cwd, str) or not os.path.isabs(context.cwd):
        raise Unresolved("the input names no working folder")
    directory = context.cwd
    for path in call.paths:
        directory = os.path.join(directory, path)
    if not os.path.isdir(directory):
        raise Unresolved("the working folder isn't a folder")
    return Repo(directory, context.seconds)


def task_branch(repo):
    """The checked-out branch when it is named issue-<digits>-*."""
    branch = repo.branch()
    if not TASK_BRANCH.fullmatch(branch):
        raise Unresolved("the checked-out branch %s isn't named issue-<digits>-*" % branch)
    return branch


def unless_allowed(case, check):
    """None when check() raises nothing, else the reason the case asks."""
    try:
        check()
    except Unresolved as error:
        return "%s: %s" % (case, error)
    return None


def forces(words):
    """Whether a push's words force: --force, -f (in a cluster too), --force-with-lease[=...] or a + refspec."""
    return any(word in ("--force", "-f") or word.startswith("--force-with-lease") or word.startswith("+")
               or re.fullmatch(r"-[A-Za-z]*f[A-Za-z]*", word) for word in words)


def push_words(words):
    """(remote word or None, refspecs) of a push's words; Unresolved for an option the case doesn't list."""
    positional = []
    for word in words:
        if not word.startswith("-"):
            positional.append(word)
        elif not (word in PUSH_OPTIONS or word.startswith("--force-with-lease=") or re.fullmatch(r"-[fuqv]+", word)):
            raise Unresolved("push option %s isn't listed" % word)
    return (positional[0] if positional else None), positional[1:]


def push_remote(repo, branch, word):
    """The remote a push goes to: the remote word (a configured remote), else git's choice, which must be the branch's."""
    if word is not None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", word) or not repo.config("remote.%s.url" % word):
            raise Unresolved("%s isn't a configured remote" % word)
        return word
    upstream = repo.single("branch.%s.remote" % branch)
    chosen = (repo.single("branch.%s.pushRemote" % branch) or repo.single("remote.pushDefault") or upstream
              or ["origin"])[0]
    if upstream != [chosen]:
        raise Unresolved("the push remote %s isn't the branch's upstream remote" % chosen)
    return chosen


def owns(destination, branch):
    return destination in (branch, "refs/heads/" + branch)


def mapped(repo, remote, branch):
    """The destinations of a source-only refspec for branch: remote.<r>.push values that apply, else the branch itself."""
    full, found = "refs/heads/" + branch, []
    for value in repo.config("remote.%s.push" % remote):
        source, colon, destination = value.lstrip("+").partition(":")
        destination = destination if colon else source
        if value.startswith("^") or not source or source.count("*") > 1 or destination.count("*") != source.count("*"):
            raise Unresolved("remote.%s.push value %s can't be read" % (remote, value))
        head, star, tail = source.partition("*")
        if star and full.startswith(head) and full.endswith(tail) and len(full) >= len(head) + len(tail):
            found.append(destination.replace("*", full[len(head):len(full) - len(tail)]))
        elif not star and source in (full, branch, "HEAD"):
            found.append(destination)
    return found or [branch]


def check_refspec(repo, remote, branch, spec):
    source, colon, destination = (spec[1:] if spec.startswith("+") else spec).partition(":")
    if not owns(source, branch) and source != "HEAD":
        raise Unresolved("refspec %s names another source" % spec)
    destinations = [destination] if colon else mapped(repo, remote, branch)
    if not all(owns(found, branch) for found in destinations):
        raise Unresolved("refspec %s pushes to another ref" % spec)


def check_default_push(repo, remote, branch):
    """The refs a push with no refspec updates are the branch's own: remote.<r>.push, else push.default and upstream."""
    if repo.single("branch.%s.remote" % branch) != [remote]:
        raise Unresolved("the branch's upstream isn't on %s" % remote)
    values = repo.config("remote.%s.push" % remote)
    for value in values:
        source, colon, destination = value.lstrip("+").partition(":")
        if source not in ("refs/heads/" + branch, branch, "HEAD") or colon and not owns(destination, branch):
            raise Unresolved("remote.%s.push value %s selects more than the branch" % (remote, value))
    default = repo.single("push.default")
    if not values and (default and default[0] not in ("simple", "current", "upstream")
                       or repo.single("branch.%s.merge" % branch) != ["refs/heads/" + branch]):
        raise Unresolved("a push with no refspec doesn't update only the branch's same-named upstream")


def check_destinations(repo, remote):
    """One push destination, the remote's url, and no mirror."""
    if repo.config("remote.%s.pushurl" % remote) or len(repo.config("remote.%s.url" % remote)) != 1:
        raise Unresolved("the remote has a pushurl or several urls")
    if repo.rewrites():
        raise Unresolved("a url insteadOf rewrite is configured")
    if repo.flag("remote.%s.mirror" % remote):
        raise Unresolved("the remote is a mirror")


def follow_tag_names(repo, branch):
    """The annotated tags push.followTags would also push, before the remote's tags are known."""
    if not repo.flag("push.followTags"):
        return set()
    listing = repo.read("for-each-ref", "--merged=refs/heads/" + branch, "--format=%(objecttype) %(refname)",
                        "refs/tags").splitlines()
    return {line.split(" ", 1)[1][len("refs/tags/"):] for line in listing if line.startswith("tag ")}


def check_remote_head(repo, remote, branch, tags):
    """The remote's own HEAD isn't the branch, and it holds every tag a follow-tags push would add."""
    listing = repo.read("ls-remote", "--symref", remote, "HEAD", "refs/tags/*", bound=LS_REMOTE_SECONDS).splitlines()
    default = [line[len("ref: refs/heads/"):-len("\tHEAD")] for line in listing
               if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD")]
    if not default:
        raise Unresolved("the remote's HEAD can't be read")
    if default[0] == branch:
        raise Unresolved("the branch is the remote's default branch")
    present = {line.partition("\t")[2][len("refs/tags/"):].removesuffix("^{}") for line in listing
               if line.partition("\t")[2].startswith("refs/tags/")}
    if tags - present:
        raise Unresolved("a push would also add tags the remote lacks")


def allow_force_push(call, simple, context):
    repo = locate(call, simple, context)
    branch = task_branch(repo)
    word, specs = push_words(call.rest)
    remote = push_remote(repo, branch, word)
    for spec in specs:
        check_refspec(repo, remote, branch, spec)
    if not specs:
        check_default_push(repo, remote, branch)
    check_destinations(repo, remote)
    check_remote_head(repo, remote, branch, follow_tag_names(repo, branch))


def asks_force_push(name, args, simple, context):
    call = git_call(name, args)
    if call is None or call.subcommand != "push" or not forces(call.rest):
        return None
    return unless_allowed("a force push", lambda: allow_force_push(call, simple, context))


def deletes_with_force(words):
    shorts = "".join(word[1:] for word in words if re.fullmatch(r"-[A-Za-z]+", word))
    return ("--delete" in words or any(letter in shorts for letter in "dD")) and (
        "--force" in words or any(letter in shorts for letter in "fD"))


def rewrites(call):
    """Whether a git command rewrites the work tree, branches or history (case B)."""
    rest = call.rest
    return {"reset": "--hard" in rest, "checkout": "--" in rest, "restore": "--worktree" in rest,
            "stash": rest[:1] == ["pop"], "filter-branch": True,
            "branch": deletes_with_force(rest)}.get(call.subcommand, False)


def check_branch_names(words):
    """A force delete names only issue-<digits>-* branches, with listed options only."""
    names = [word for word in words if not word.startswith("-")]
    unlisted = [word for word in words if word.startswith("-")
                and not (word in ("--delete", "--force") or re.fullmatch(r"-[dDf]+", word))]
    if unlisted or not names or not all(TASK_BRANCH.fullmatch(name) for name in names):
        raise Unresolved("the delete has an unlisted option or names a branch other than issue-<digits>-*")


def filter_revisions(words):
    """The revision words of a filter-branch; an option the case doesn't list is Unresolved."""
    revisions, index = [], 0
    while index < len(words):
        word = words[index]
        if word == "--":
            return revisions + words[index + 1:]
        if word.startswith("-") and word not in FILTER_VALUE_OPTIONS | FILTER_FLAGS:
            raise Unresolved("filter-branch option %s isn't listed" % word)
        revisions += [] if word.startswith("-") else [word]
        index += 2 if word in FILTER_VALUE_OPTIONS else 1
    return revisions


def check_base(repo, branch, base):
    """The base names no branch but the checked-out one and the default one."""
    default = repo.read("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", ok=(0, 1)).strip()
    name = repo.read("rev-parse", "--symbolic-full-name", re.sub(r"([~^][0-9]*)+$", "", base)).strip()
    if name.startswith("refs/heads/"):
        found = name[len("refs/heads/"):]
    elif name.startswith("refs/remotes/"):
        found = name.split("/", 3)[3]
    else:
        return
    if found not in (branch, default.partition("/")[2] or None):
        raise Unresolved("the range base names the branch %s" % found)


def check_own_commits(repo, branch, base):
    """Every commit of <base>..HEAD is reachable from no other branch, remote-tracking branch or tag."""
    repo.read("rev-parse", "--verify", "--quiet", base + "^{commit}")
    selected = int(repo.read("rev-list", "--count", base + "..HEAD"))
    own = int(repo.read("rev-list", "--count", base + "..HEAD", "--not", "--exclude=" + branch, "--branches",
                        "--exclude=*/" + branch, "--remotes", "--tags"))
    if selected < 1 or selected != own:
        raise Unresolved("the range selects commits that another ref holds, or none")


def check_filter_branch(repo, branch, words):
    revisions = filter_revisions(words)
    base, dots, tip = revisions[0].partition("..") if len(revisions) == 1 else ("", "", "")
    if not base or not dots or tip not in ("HEAD", branch):
        raise Unresolved("the revisions aren't one range <base>..HEAD")
    check_base(repo, branch, base)
    check_own_commits(repo, branch, base)


def allow_rewrite(call, simple, context):
    repo = locate(call, simple, context)
    branch = task_branch(repo)
    gitdirs = repo.read("rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir").splitlines()
    if len(gitdirs) != 2 or os.path.realpath(gitdirs[0]) == os.path.realpath(gitdirs[1]):
        raise Unresolved("this is the main checkout, not a linked task worktree")
    if call.subcommand == "branch":
        check_branch_names(call.rest)
    if call.subcommand == "filter-branch":
        check_filter_branch(repo, branch, call.rest)


def asks_workspace_rewrite(name, args, simple, context):
    call = git_call(name, args)
    if call is None or not rewrites(call):
        return None
    return unless_allowed("a workspace rewrite", lambda: allow_rewrite(call, simple, context))


def gh_api_call(name, args):
    """(path, options) of a `gh api` command that isn't a help request, or None."""
    words = api_arguments(args) if name == "gh" else None
    return None if words is None else api_read(words)


def field_pairs(options):
    """(key, value) of each -f, -F, --field and --raw-field option."""
    return [tuple(value.partition("=")[::2]) for flag, value in options if flag in API_BODY_OPTIONS - {"--input"}]


def asks_api_expansion(name, args, simple, context):
    call = gh_api_call(name, args)
    if call is None:
        return None
    path, options = call
    read = [path or ""] + [value for flag, value in options if flag in API_METHOD_OPTIONS | API_BODY_OPTIONS]
    if any("$" in word for word in read):
        return "gh api: a shell expansion in the endpoint, method or a field, so the request can't be read"
    return None


def asks_rest_api(name, args, simple, context):
    call = gh_api_call(name, args)
    if call is None:
        return None
    path, options = call
    if path is None:
        return "gh api: no endpoint path can be read"
    if any(part in endpoint_path(path) for part in ("actions/", "git/refs", "protection")) and api_method(options) != "GET":
        return "gh api: a %s to %s changes actions, refs or protection" % (api_method(options), path)
    return None


def is_graphql(path):
    """Whether a `gh api` endpoint is GraphQL: graphql, /graphql, an absolute URL's /graphql, or an enterprise host's
    /api/graphql."""
    return path is not None and endpoint_path(path).strip("/") in ("graphql", "api/graphql")


def asks_graphql_body(name, args, simple, context):
    call = gh_api_call(name, args)
    if call is None or not is_graphql(call[0]):
        return None
    options = call[1]
    files = [value.partition("=")[2] for flag, value in options if flag in ("-F", "--field")]
    if any(flag == "--input" for flag, _ in options) or any(value.startswith("@") for value in files):
        return "gh api graphql: the request body comes from a file or stdin, which the command text doesn't show"
    return None


GRAPHQL_TOKEN = re.compile(r'(?P<ignored>[ \t\n\r,﻿]+|#[^\n\r]*)|(?P<string>"(?:[^"\\\n\r]|\\.)*")'
                           r'|(?P<name>[_A-Za-z][_0-9A-Za-z]*)|(?P<number>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)'
                           r'|(?P<punct>\.\.\.|[!$&():=@\[\]{|}])')


def graphql_tokens(text):
    """(kind, text) of each token of a GraphQL document (spec October 2021, 2.1), ignored tokens dropped; strings,
    block strings included, are one token. ValueError for text the grammar has no token for."""
    tokens, position = [], 0
    while position < len(text):
        if text.startswith('"""', position):
            end = position + 3
            while True:
                end = text.find('"""', end)
                if end < 0:
                    raise ValueError("unterminated block string")
                if text[end - 1] != "\\":
                    break
                end += 3
            tokens.append(("string", text[position:end + 3]))
            position = end + 3
            continue
        match = GRAPHQL_TOKEN.match(text, position)
        if match is None:
            raise ValueError("no token at offset %d" % position)
        if match.lastgroup != "ignored":
            tokens.append((match.lastgroup, match.group()))
        position = match.end()
    return tokens


def is_mutation(tokens):
    """Whether the operation keyword mutation stands at brace and parenthesis depth 0."""
    depth = 0
    for kind, value in tokens:
        if kind == "punct" and value in ("{", "("):
            depth += 1
        elif kind == "punct" and value in ("}", ")"):
            depth = max(depth - 1, 0)
        elif (kind, value) == ("name", "mutation") and depth == 0:
            return True
    return False


def sets_state_closed(tokens):
    """Whether a Name state is followed by : and then CLOSED or a $ variable."""
    for index, token in enumerate(tokens):
        if token == ("name", "state") and tokens[index + 1:index + 2] == [("punct", ":")] \
                and tokens[index + 2:index + 3] in ([("name", "CLOSED")], [("punct", "$")]):
            return True
    return False


def closing_field(fields):
    """Whether a field keyed state or ending [state] has the value CLOSED."""
    return any(key.lower() == "state" or key.lower().endswith("[state]") for key, value in fields
               if value.upper() == "CLOSED")


def asks_graphql_close(name, args, simple, context):
    call = gh_api_call(name, args)
    if call is None or not is_graphql(call[0]):
        return None
    fields = field_pairs(call[1])
    for query in [value for key, value in fields if key == "query" and "mutation" in value]:
        try:
            tokens = graphql_tokens(query.replace(LITERAL_DOLLAR, "$"))  # a $ quoting made literal is still a variable
        except ValueError:
            return "gh api graphql: the query can't be lexed, so its operation can't be resolved"
        if is_mutation(tokens) and (sets_state_closed(tokens) or closing_field(fields)):
            return "gh api graphql: a mutation that sets a state to CLOSED, or to a value the hook can't read"
    return None


ASKS = (asks_api_expansion, asks_rest_api, asks_graphql_body, asks_graphql_close, asks_force_push,
        asks_workspace_rewrite)


def scan(command):
    """(offset, text, quote) for each character of the command, quote being None outside quotes, '"' inside double
    quotes, and "'" for text that starts nothing: single-quoted or ANSI-C text, a backslash with the character it
    escapes (one text of two characters), and a comment (a # at the start of a word, as in lib/shell.py's tokenizer,
    which gives no quote state to reuse, to the end of the line)."""
    index, quote = 0, None  # quote: None, ', " or $' (an ANSI-C string)
    while index < len(command):
        char, step, state = command[index], 1, quote
        if quote == "'":
            quote = None if char == "'" else quote
        elif char == "\\":
            step, state = 2, "'"
        elif quote is None and char == "#" and (index == 0 or command[index - 1] in " \t\n;&|()<>"):
            end = command.find("\n", index)
            step, state = (len(command) if end < 0 else end) - index, "'"
        elif quote is not None and char == quote[-1]:
            quote = None
        elif quote is None and char in "'\"":
            quote = char
        elif quote is None and command[index:index + 2] == "$'":
            step, quote = 2, "$'"
        yield index, command[index:index + step], ("'" if state == "$'" else state)
        index += step


def marked(command):
    """The command with each backtick that starts a command substitution written as $, so the tokenizer's active $
    stands for it."""
    out = list(command)
    for index, text, quote in scan(command):
        if text == "`" and quote in (None, '"'):
            out[index] = "$"
    return "".join(out)


def substitutes(command):
    """Whether the command holds a command or process substitution that runs: $(, a backtick, or (outside double
    quotes) <( or >(; not in single quotes or a comment, and not after a backslash."""
    for index, text, quote in scan(command):
        following = command[index + 1:index + 2] == "("
        if quote in (None, '"') and (text == "`" or text == "$" and following or quote is None and text in "<>" and following):
            return True
    return False


def asking(command, cwd, deadline, seconds):
    """The reason of the first ask case a simple command in the text meets, or None. Each git read gets seconds."""
    context, simple = Context(cwd, seconds), []
    context.substituted = substitutes(command)
    words = shell.tokens(marked(command), deadline, LITERAL_DOLLAR, dollar_quotes=True)
    for kind, value in itertools.chain(words, [("s", "")]):  # "" ends the last simple command
        if kind != "s":
            simple.append((kind, value))
            continue
        name, args = shell.program(simple, PROGRAMS.__contains__)
        for ask in ASKS:
            reason = ask(name, args, simple, context)
            if reason is not None:
                return reason
        context.changed = context.changed or not keeps_repository(name, args)
        simple = []
    return None


def read_input():
    """(command, cwd) of a Bash call, or None for any other input; cwd is None unless it is a string."""
    root = hookio.read_payload(sys)
    tool_input = root.get("tool_input") if root is not None else None
    if not isinstance(tool_input, dict) or root.get("tool_name") != "Bash":
        return None
    command, cwd = tool_input.get("command"), root.get("cwd")
    return (command, cwd if isinstance(cwd, str) else None) if isinstance(command, str) else None


def main():
    request = read_input()
    if request is None:
        return
    command, cwd = request
    seconds = hookio.deadline_seconds("COMMAND_GUARD_DEADLINE_SECONDS", DEADLINE_SECONDS, os)
    deadline = time.monotonic() + seconds
    ask = None
    try:
        message = refusal(command, deadline)
        if message is None:
            ask = asking(command, cwd, deadline, seconds)
    except hookio.ProjectError as error:
        message = "command-guard hook: %s; blocking" % " ".join(str(error).split())
    except shell.SubstitutionError:  # where a substitution ends can't be told, so it can't be checked
        message = UNREADABLE
    except ValueError as error:  # a command the tokenizer can't split: one that names gh is refused, any other asks
        message = unparsable(command, error)
        ask = UNSPLITTABLE if message is None else None
    except TimeoutError:
        message = PAST_DEADLINE
    if message is not None:
        print(message, file=sys.stderr)
        sys.exit(2)
    if ask is not None:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                                 "permissionDecisionReason": ask}}))


if __name__ == "__main__":
    main()
