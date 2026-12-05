"""PreToolUse hook (Bash): block an in-place file edit, or a filter moved back over its input, as plain commands,
and a decisive command whose exit code a pipe to tail or head hides before &&.

It stops honest mistakes; it isn't a security boundary. It blocks (exit 2) when a simple command's
program is sed or gsed with -i, -I, -i<suffix>, --in-place or i/I in a short-flag cluster; perl with
-i (alone or bundled); awk or gawk with -i inplace; or ex, vi, vim or nvim with -c, -s or a +<cmd>
other than a +<digits> line jump. It also blocks a filter written to a file and moved back over its
input: sed, gsed, awk, gawk, or grep with v in a short-option cluster or --invert-match, truncating
a word T with > or >| (no fd, or fd 1), then a later mv whose two operands are T and one of the
filter's operands, with every separator between them being &&, ; or a newline (commands between
them are allowed). The latest command that truncates T decides: a later filter replaces the
earlier one, any other truncating write to T (even a bare > T) clears it, and >> does neither.
A simple command starts the line or follows ; && || | & ( ) or a newline. Its program may follow
assignments, redirections, reserved words (do, then, !, {, ...) and the prefixes sudo, env,
command, time, nohup, nice and xargs, with their options. Programs match by basename, after POSIX
quote removal; words match literally, with no path normalization.
Everything else passes: quoted text, heredoc bodies, comments, other programs' arguments, and a
filter's output that isn't moved back over its input, or whose output another command truncated.
These print MESSAGE.

It also blocks, printing PIPE_MESSAGE, a decisive command piped with | (not |& or ||) straight to a
command whose program is tail or head, when the separator right after that tail or head is &&, unless
an earlier set command has a single-dash option word containing o followed by the word pipefail
(set's options end at -- or -). Decisive: git whose first non-option argument is commit (-C, -c,
--git-dir, --work-tree, --namespace, --config-env and --attr-source take the next word); dotnet
whose first argument is test or build; pnpm whose first non-option argument is test, test:e2e,
build, lint or typecheck (--filter, -F, --dir and -C take the next word); python3 or python whose
first non-option argument is run.py or run_<name>.py directly inside a folder named tests (-W and
-X take the next word; -c, -m or - make it not decisive); gh whose first two non-option arguments are stack and
submit (-R and --repo take the next word; any other -x or --x word is skipped). A --x=v option is one word.
When both rules apply, the first violation in command order decides the message.
Unreadable input, a command the tokenizer can't split, or a check past its 2 s deadline is blocked.
The tokenizer runs in linear time; it is lib/shell.py (#484), which this core loads and passes its deadline.
"""
import importlib.util
import itertools
import json
import os
import re
import sys
import time

# The hook library, loaded by path beside this file's real path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location(
    "library", os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib", "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
shell = library.load("shell")

DEADLINE = time.monotonic() + 2.0
MESSAGE = "CLAUDE.md: no scripted search-and-replace; use Edit"
PIPE_MESSAGE = ("A pipe hides this command's exit code. "
                "Run `<cmd> > <log> 2>&1` alone, check its reported exit status, "
                "then read the log with `tail -3 <log>` in a separate command.")
SEQUENCE = {"&&", ";", "\n"}  # separators that keep a filter's output pending for a later mv; others clear it
EDITORS = {"sed", "gsed", "awk", "gawk", "ex", "vi", "vim", "nvim"}  # and perl, matched by PERL
FILTERS = {"sed", "gsed", "awk", "gawk"}  # and grep when grep_inverts
PERL = re.compile(r"perl[0-9.]*")
PERL_SWITCHES = "0123456789aclnpsStTuUwWX"  # switches that don't take the rest of the word
LINE_JUMP = re.compile(r"\+[0-9]*")
GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--attr-source"}
PNPM_VALUE_OPTIONS = {"--filter", "-F", "--dir", "-C"}  # options that take the next word
PNPM_DECISIVE = {"test", "test:e2e", "build", "lint", "typecheck"}
PYTHON_VALUE_OPTIONS = {"-W", "-X"}
GH_VALUE_OPTIONS = {"-R", "--repo"}
PYTHON_SCRIPT = re.compile(r"(?:\A|/)tests/run(?:_[^/]+)?\.py\Z")  # searched: a test runner directly inside tests/


def block(message=MESSAGE):
    print(message, file=sys.stderr)
    sys.exit(2)


def sed_in_place(args):
    """Options end at --; -e and -f take the rest of their cluster, or the next word."""
    takes_next = False
    for arg in args:
        if takes_next:
            takes_next = False
        elif arg == "--":
            return False
        elif arg.startswith("--"):
            if arg.startswith("--in-place"):
                return True
        elif arg.startswith("-"):
            for position, flag in enumerate(arg[1:], 2):
                if flag in "iI":
                    return True
                if flag in "ef":
                    takes_next = position == len(arg)
                    break
    return False


def grep_inverts(args):
    """-v in a short-option cluster or exactly --invert-match. Options end at --; -e, -f, -m, -A, -B, -C, -d and -D
    take the rest of their cluster, or the next word."""
    takes_next = False
    for arg in args:
        if takes_next:
            takes_next = False
        elif arg == "--":
            return False
        elif arg.startswith("--"):
            if arg == "--invert-match":
                return True
        elif arg.startswith("-"):
            for position, flag in enumerate(arg[1:], 2):
                if flag == "v":
                    return True
                if flag in "efmABCdD":
                    takes_next = position == len(arg)
                    break
    return False


def perl_in_place(args):
    """Switches end at -- and at the first word that isn't a switch (perlrun). -e and -E at the end of a
    word take the next word as program text, and -I the next word as its directory; switch parsing
    continues after either."""
    takes_next = False
    for arg in args:
        if takes_next:
            takes_next = False
            continue
        if arg == "--" or arg == "-" or not arg.startswith("-"):
            return False
        for position, flag in enumerate(arg[1:], 2):
            if flag == "i":
                return True
            if flag in "eE":
                if position < len(arg):
                    return False  # program text attached to -e: perlrun doesn't say; parsing stops
                takes_next = True
                break
            if flag == "I":
                takes_next = position == len(arg)  # a separate directory word (measured with perl 5.34)
                break
            if flag not in PERL_SWITCHES:
                break  # the switch takes the rest of the word
    return False


def edits_in_place(name, args):
    if name in ("sed", "gsed"):
        return sed_in_place(args)
    if PERL.fullmatch(name):
        return perl_in_place(args)
    if name in ("awk", "gawk"):
        return any(re.fullmatch(r"-i|--include", arg) and value.startswith("inplace")
                   or re.match(r"(-i|--include=)inplace", arg) for arg, value in zip(args, args[1:] + [""]))
    if name in ("ex", "vi", "vim", "nvim"):
        return any(arg == "-s" or arg.startswith("-c") or (arg.startswith("+") and not LINE_JUMP.fullmatch(arg))
                   for arg in args)
    return False


def decisive(name, args):
    """A command whose exit code decides what to do next: git commit, dotnet test or build, a listed pnpm script, a
    python test runner directly inside a tests folder, or gh stack submit. Options start with -; a value option also
    takes the next word."""
    if name == "dotnet":
        return bool(args) and args[0] in ("test", "build")
    if name == "gh":
        index = shell.first_word_index(args, 0, GH_VALUE_OPTIONS)
        if index >= len(args) or args[index] != "stack":
            return False
        index = shell.first_word_index(args, index + 1, GH_VALUE_OPTIONS)
        return index < len(args) and args[index] == "submit"
    if name == "git":
        values = GIT_VALUE_OPTIONS
    elif name == "pnpm":
        values = PNPM_VALUE_OPTIONS
    elif name in ("python3", "python"):
        values = PYTHON_VALUE_OPTIONS
    else:
        return False
    # For python, -c, -m or - ends the scan with no word: the program comes from the command line, a module or stdin.
    index = shell.first_word_index(args, 0, values, ("-c", "-m", "-") if values is PYTHON_VALUE_OPTIONS else ())
    if index >= len(args):
        return False
    if name == "git":
        return args[index] == "commit"
    if name == "pnpm":
        return args[index] in PNPM_DECISIVE
    return bool(PYTHON_SCRIPT.search(args[index]))


def main():
    try:
        command = json.load(sys.stdin).get("tool_input", {}).get("command", "")
    except Exception:
        block()
    if not isinstance(command, str):
        block()
    simple = []
    pending = {}  # {T: the operands of a filter whose output went to T}, while only SEQUENCE separators follow
    pipefail = piped = False  # an earlier set -o pipefail; the previous command was decisive and piped with |
    try:
        for kind, value in itertools.chain(shell.tokens(command, DEADLINE), [("s", "")]):  # "" ends the last simple command
            if kind != "s":
                simple.append((kind, value))
                continue
            name, args = shell.program(simple, lambda name: name in EDITORS or PERL.fullmatch(name) is not None)
            if edits_in_place(name, args):
                block()
            if name == "mv":
                operands, options_end = [], False
                for arg in args:
                    if options_end or not arg.startswith("-"):
                        operands.append(arg)
                    elif arg == "--":
                        options_end = True
                if len(operands) == 2 and operands[1] in pending.get(operands[0], ()):
                    block()
            if piped and name in ("tail", "head") and value == "&&":
                block(PIPE_MESSAGE)
            piped = value == "|" and not pipefail and decisive(name, args)
            if name == "set":
                for arg, following in zip(args, args[1:] + [""]):
                    if arg in ("--", "-"):
                        break  # set's options end here; the rest are positional arguments
                    if arg.startswith("-") and not arg.startswith("--") and "o" in arg and following == "pipefail":
                        pipefail = True
            filtered = name in FILTERS or (name == "grep" and grep_inverts(args))
            operands = {arg for arg in args if not arg.startswith("-")}
            for (operator_kind, operator), (target_kind, target) in zip(simple, simple[1:]):
                if operator_kind == "r" and operator in (">", ">|", "1>", "1>|") and target_kind == "w":
                    if filtered:
                        pending[target] = operands  # the latest command that truncates T decides
                    else:
                        pending.pop(target, None)
            if value not in SEQUENCE:
                pending.clear()
            simple = []
    except (ValueError, TimeoutError):
        block()
    sys.exit(0)


main()
