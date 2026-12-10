"""The shell parser of no-scripted-replace (#484): POSIX-style tokens, heredoc bodies, and a simple command's program
and arguments. Load it with library.load("shell"). It imports only the standard library and loads no other library
module.

It sets no deadline of its own and never exits: the calling core passes its deadline in, and a command it can't split
(ValueError) or a check past that deadline (TimeoutError) is raised for the core to refuse. The tokenizer runs in
linear time.
"""
import bisect
import re
import time

PLAIN = re.compile(r"[^\s'\"\\#();<>|&]+")  # characters with no special meaning outside quotes
DOUBLE_PLAIN = re.compile(r"[^\"\\\n<$()]+")  # the same inside double quotes
DOUBLE_PLAIN_IN_SUBSTITUTION = re.compile(r"[^\"\\\n<$()#'`]+")  # and inside a $( ) in them, where a # may start a comment, a ' or ` a literal
COMMENT_STARTERS = " \t\n;&|()<>"  # the characters after which a # starts a comment
# one operator at a time, longest first: process substitution, redirections, then control operators
OPERATOR = re.compile(r"[<>]\(|&>>|&>|<<<|<<|<>|<&|>&|>>|>\||\|\||&&|;;&?|;&|\|&|[;|&()<>]")
REDIRECTIONS = {"&>>", "&>", "<<<", "<<", "<>", "<&", ">&", ">>", ">|", "<", ">"}  # every other operator separates
QUOTED_MARKER = re.compile(r"<<(-?)[ \t]*(['\"\\]?)([^\s'\"\\;&|()<>]+)")  # a heredoc inside "$( )"
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=")  # NAME=, NAME+= and NAME[i]= (#2301)
RESERVED = {"!", "{", "do", "then", "else", "elif", "if", "while", "until"}
PREFIXES = {"sudo", "env", "command", "time", "nohup", "nice", "xargs"}
# The prefix options that take the next word as their value, whatever it spells (QA F03). Another option's next word is
# the program only when is_program says so.
PREFIX_VALUE_OPTIONS = {
    "sudo": {"-u", "--user", "-g", "--group", "-C", "--close-from", "-D", "--chdir", "-p", "--prompt", "-r", "--role",
             "-t", "--type", "-U", "--other-user", "-T", "--command-timeout", "-R", "--chroot"},
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string", "-P"},
    "nice": {"-n", "--adjustment"},
    "xargs": {"-I", "-L", "-n", "--max-args", "-P", "--max-procs", "-s", "--max-chars", "-d", "--delimiter", "-E",
              "-a", "--arg-file", "-J", "-R", "-S"},
    "time": {"-f", "--format", "-o", "--output"},
}
LOOKUP = re.compile(r"-[pvV]*[vV][pvV]*")  # command -v or -V reports a command and runs nothing (QA F06)
# Bash's backslash escapes inside $'…' (QA F02); \x, \u, \U, \c and octal digits are read in ansi_c.
ANSI_ESCAPES = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t",
                "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}
HEX_DIGITS = "0123456789abcdefABCDEF"


def check_deadline(deadline):
    if time.monotonic() > deadline:
        raise TimeoutError("deadline")


class Heredocs:
    """Skips heredoc bodies. Terminator lines are found through an index of line starts by line text."""

    def __init__(self, text):
        self.text, self.exact, self.stripped, self.unbroken = text, None, None, {}
        self.pending = []  # (delimiter, strips_tabs, quoted) of bodies that start at the next newline
        self.expanded = []  # the text of each unquoted body the last skip passed, which Bash expands (#2301, QA r2 N4)

    def skip(self, start):
        """The offset after the pending bodies that start at offset start. If any terminator is missing,
        nothing is skipped. self.expanded holds the text of each body skipped whose delimiter had no quote."""
        position, self.expanded = start, []
        for delimiter, strips_tabs, quoted in self.pending:
            found = self.after_terminator(delimiter, strips_tabs, quoted, position)
            if found is None:
                position, self.expanded = start, []
                break
            if not quoted:
                self.expanded.append(self.text[position:found[0]])
            position = found[1]
        self.pending = []
        return position

    def after_terminator(self, delimiter, strips_tabs, quoted, start):
        """(the offset of the terminator line, the offset after it) for the body that starts at offset start, or None."""
        if self.exact is None:
            self.exact, self.stripped, offset = {}, {}, 0
            for line in self.text.split("\n"):
                self.exact.setdefault(line, []).append(offset)
                self.stripped.setdefault(line.lstrip("\t"), []).append(offset)
                offset += len(line) + 1
        starts = (self.stripped if strips_tabs else self.exact).get(delimiter, [])
        k = bisect.bisect_left(starts, start)
        if k < len(starts) and (quoted or starts[k] == start):
            line_start = starts[k]  # in a quoted body, or on the first body line, no line continues
        else:
            # in an unquoted body, the candidates not continued by a backslash, computed once per delimiter
            key = (delimiter, strips_tabs)
            if key not in self.unbroken:
                self.unbroken[key] = [s for s in starts if not self.continued(s)]
            unbroken = self.unbroken[key]
            k = bisect.bisect_left(unbroken, start)
            if k == len(unbroken):
                return None
            line_start = unbroken[k]
        end = self.text.find("\n", line_start)
        return line_start, len(self.text) if end < 0 else end + 1

    def continued(self, line_start):
        """In an unquoted body, a line ending in an odd number of backslashes joins the next line."""
        count, j = 0, line_start - 2
        while j >= 0 and self.text[j] == "\\":
            count, j = count + 1, j - 1
        return count % 2 == 1


def past_continuations(text, i):
    """The offset after any backslash-newline pairs at i, which Bash removes before it reads the text."""
    while text.startswith("\\\n", i):
        i += 2
    return i


def backslashes_before(text, i):
    """How many backslashes run directly before offset i."""
    count = 0
    while i - count > 0 and text[i - count - 1] == "\\":
        count += 1
    return count


def starts_comment(text, i):
    """Whether the # at offset i starts a comment: it begins a word. Bash removes each backslash-newline pair before it
    reads, so a\\<newline># is the word a#, and an escaped separator (a\\ #) stays in the word (Copilot r1)."""
    while i >= 2 and text[i - 1] == "\n" and backslashes_before(text, i - 1) % 2 == 1:
        i -= 2
    return i >= 1 and text[i - 1] in COMMENT_STARTERS and backslashes_before(text, i - 1) % 2 == 0


def double_quoted(text, i, parts, heredocs, deadline, literal="$", marks=None):
    """Read a double-quoted string that starts after the quote at i - 1; return the offset after it.
    A << inside a $( ) in the string starts a heredoc; elsewhere in the string it's text. A \\$ becomes the text literal, as in tokens. With marks (tokens), an expanding $ or
    backquote becomes marks[0] or marks[2], and an escaped backquote marks[1]."""
    depth = 0  # how deep the scan is inside $( ) in this string
    while True:
        check_deadline(deadline)
        match = (DOUBLE_PLAIN_IN_SUBSTITUTION if depth else DOUBLE_PLAIN).match(text, i)
        if match:
            parts.append(match.group() if marks is None else match.group().replace("`", marks[2]))
            i = match.end()
        if i >= len(text):
            raise ValueError("unterminated double quote")
        c = text[i]
        if c == '"' and depth:  # inside a $( ) a quote opens a string of its own
            parts.append(c)
            i = double_quoted(text, i + 1, parts, heredocs, deadline, literal)
            parts.append(c)
        elif c == '"':
            return i + 1
        elif depth and (c in "'`" or text.startswith("$'", i)):  # a literal inside a $( ) hides its # " ( ) from the scan
            end = skip_ticks(text, i) if c == "`" else single_span_end(text, i)
            parts.append(text[i:end])
            i = end
        elif c == "#":  # only inside a $( ), where DOUBLE_PLAIN_IN_SUBSTITUTION stops at it
            end = i + 1
            if starts_comment(text, i):  # a comment runs to the newline, so a quote or ) in it is text
                newline = text.find("\n", i)
                end = len(text) if newline < 0 else newline
            parts.append(text[i:end])
            i = end
        elif c == "\\":
            following = text[i + 1:i + 2]
            if following == "\n":
                i += 2
            elif following and following in '$`"\\':
                parts.append(literal if following == "$" else marks[1] if marks and following == "`" else following)
                i += 2
            else:
                parts.append(c)
                i += 1
        elif c == "\n":
            parts.append(c)
            i = heredocs.skip(i + 1)
        elif c in "$()":
            step = 2 if text.startswith("$(", i) else 1
            if step == 2 or (c == "(" and depth):
                depth += 1
            elif c == ")" and depth:
                depth -= 1
            unexpanded = c == "$" and text.startswith('"', past_continuations(text, i + 1))  # "$" ends the string
            expanding = text[i:i + step] if not marks or c != "$" else marks[0] + text[i + 1:i + step]
            parts.append(literal if unexpanded else expanding)
            i += step
        else:
            j = i
            while j < len(text) and text[j] == "<":
                j += 1
            marker = QUOTED_MARKER.match(text, i) if j - i == 2 and depth else None
            if marker:
                heredocs.pending.append((marker.group(3), marker.group(1) == "-", bool(marker.group(2))))
            parts.append(text[i:j])
            i = j


def ansi_c(text, i, literal="$"):
    """Read a $'…' string that starts after the quote at i - 1, decoding its escapes as Bash does; return (text, the
    offset after it). Its $ is literal. An escape Bash doesn't know keeps its backslash."""
    parts, n = [], len(text)
    while i < n and text[i] != "'":
        c = text[i]
        if c != "\\" or i + 1 >= n:
            parts.append(literal if c == "$" else c)
            i += 1
            continue
        e = text[i + 1]
        i += 2
        if e in ANSI_ESCAPES:
            parts.append(ANSI_ESCAPES[e])
        elif e in "01234567":
            j = i
            while j < n and j < i + 2 and text[j] in "01234567":
                j += 1
            parts.append(chr(int(e + text[i:j], 8) & 0xFF))
            i = j
        elif e in "xuU" and i < n and text[i] in HEX_DIGITS:
            j, most = i, {"x": 2, "u": 4, "U": 8}[e]
            while j < n and j < i + most and text[j] in HEX_DIGITS:
                j += 1
            parts.append(chr(min(int(text[i:j], 16), 0x10FFFF)))
            i = j
        elif e == "c" and i < n:
            parts.append(chr(ord(text[i]) & 0x1F))
            i += 1
        else:
            parts.append("\\" + (literal if e == "$" else e))
    if i >= n:
        raise ValueError("unterminated single quote")
    return "".join(parts), i + 1


PLAIN_TICKS = re.compile(r"[^\s'\"\\#();<>|&`]+")  # PLAIN without the backtick, for tokens(backticks=True)


class SubstitutionError(ValueError):
    """A $( ) pair whose quotes never close, so where it ends can't be told; the guard refuses it (Copilot r1)."""


def skip_ticks(body, i):
    """The offset after the backtick pair that opens at i; SubstitutionError when it never closes."""
    j = i + 1
    while j < len(body) and body[j] != "`":
        j += 2 if body[j] == "\\" else 1
    if j >= len(body):
        raise SubstitutionError("unterminated backtick")
    return j + 1


def single_span_end(body, i):
    """The offset after the '…' or $'…' span that opens at i (a $'…' backslash escapes the next character);
    SubstitutionError when it never closes."""
    ansi = body.startswith("$'", i)
    j, n = i + (2 if ansi else 1), len(body)
    while j < n and body[j] != "'":
        j += 2 if ansi and body[j] == "\\" else 1
    if j >= n:
        raise SubstitutionError("unterminated $' string" if ansi else "unterminated single quote")
    return j + 1


def substitution_end(body, start):
    """The offset after the ) that closes the $( whose text starts at start in body, or None when none does. Quotes hide
    parentheses: single quotes, $'…', double quotes (with $( ) pairs of their own) and backtick pairs, and a backslash
    escapes the next character. A quote or backtick that never closes raises SubstitutionError."""
    stack, j, n = [0], start, len(body)  # a command context holds its open bare ( count; "d" is a double-quoted string
    while j < n:
        top, c = stack[-1], body[j]
        if c == "\\":
            j += 2
        elif c == "`":
            j = skip_ticks(body, j)
        elif top == "d":
            if c == '"':
                stack.pop()
            if c == "$" and body.startswith("$(", j):
                stack.append(0)
                j += 1
            j += 1
        elif c == "#" and starts_comment(body, j):  # a comment runs to the newline, whatever it holds
            end = body.find("\n", j)
            j = n if end < 0 else end
        elif c == "'" or body.startswith("$'", j):
            j = single_span_end(body, j)
        elif body.startswith("$(", j):
            stack.append(0)
            j += 2
        elif c == '"':
            stack.append("d")
            j += 1
        elif c == "(":
            stack[-1] += 1
            j += 1
        elif c == ")":
            j += 1
            if top:
                stack[-1] -= 1
            else:
                stack.pop()
                if not stack:
                    return j
        else:
            j += 1
    if "d" in stack:
        raise SubstitutionError("unterminated double quote")
    return None


def substitution_texts(body):
    """(opening, text) of each $( ) and backtick pair in the body of a double-quoted word, in order: "$(" or "`" and what
    the pair holds. A backslash escapes the next character, and a $( closes at its own ), which substitution_end finds
    with its quotes honored."""
    found, i, n = [], 0, len(body)
    while i < n:
        if body[i] == "\\":
            i += 2
        elif body.startswith("$(", i):
            end = substitution_end(body, i + 2)
            found.append(("$(", body[i + 2:end - 1] if end is not None else body[i + 2:]))
            i = n if end is None else end
        elif body[i] == "`":
            j = i + 1
            while j < n and body[j] != "`":
                j += 2 if body[j] == "\\" else 1
            found.append(("`", body[i + 1:j]))
            i = j + 1
        else:
            i += 1
    return found


def tokens(text, deadline, literal="$", dollar_quotes=False, backticks=False, substitutions=False, marks=None):
    """Yield ("w", word), ("r", redirection) and ("s", separator) tokens, with POSIX quote removal. Each $ that single
    quotes or a backslash make literal becomes the text literal ("$" by default), so a caller that passes another text
    can tell it from a $ that expands. That text must be one no command holds: a heredoc delimiter gets its $ back so it
    still meets its terminator line. With dollar_quotes, $'…' and $"…" are read as Bash reads them (command-guard, QA
    F02); without it the $ stays a literal $, which no-scripted-replace's cases record. With marks, a tuple of three
    texts no command holds, the expansions are told apart by quoting: a $ or backquote in double quotes that expands
    becomes marks[0] or marks[2], and a backquote that single quotes or a backslash make literal becomes marks[1]; an
    unquoted expansion stays $ or a backquote (command-guard, #2314). With backticks, an unquoted,
    unescaped backtick is a ("s", "`") separator, as $( is one (command-guard, #2301); quoted ones stay text, and without
    it a backtick is a character of a word, which no-scripted-replace's cases record. With substitutions, each $( ) and
    backtick pair inside a double-quoted word is also a command, as Bash runs it (command-guard, #2301, QA r1 F8): once
    the command that holds the word ends, its text is yielded between ("s", "$(") and ("s", ")") (or two ("s", "`")),
    read with the same options; so is each pair in the body of a heredoc whose delimiter has no quote or backslash (QA r2
    N4), right after the newline that ends the command holding the heredoc. Single quotes, an escaped $ or backtick, the
    body of a heredoc with a quoted delimiter and the text after bash -c, sh -c or eval stay text. Without it the quoted word is text, which no-scripted-replace's cases record."""
    plain_pattern = PLAIN_TICKS if backticks else PLAIN
    deferred = []  # the ("$(" or "`", text) of each substitution in a double-quoted word, read after the command holding it

    def release():
        while deferred:
            opening, inner = deferred.pop(0)
            yield "s", opening
            yield from tokens(inner, deadline, literal, dollar_quotes, backticks, substitutions, marks)
            yield "s", ")" if opening == "$(" else opening

    heredocs = Heredocs(text)
    i, n = 0, len(text)
    parts, quoted, delimiter = None, False, None  # the current word, and the <<-flag when it is a delimiter
    ansi = False  # whether the next single quote opens a $'…' string
    while True:
        check_deadline(deadline)
        c = text[i] if i < n else ""
        match = plain_pattern.match(text, i) if c else None
        if match:
            parts = [] if parts is None else parts
            plain, i = match.group(), match.end()
            following = past_continuations(text, i)
            if dollar_quotes and plain.endswith("$") and text[following:following + 1] in ("'", '"'):
                plain, ansi = plain[:-1], text[following] == "'"  # $'…' and $"…" drop the $, as Bash does
            elif plain.endswith("$") and text[following:following + 1] in ("'", '"', "\\"):  # a $ before a quote stays
                plain = plain[:-1] + literal
            parts.append(plain)
            continue
        if c == "'":
            parts, quoted = [] if parts is None else parts, True
            if ansi:
                decoded, i = ansi_c(text, i + 1, literal)
                parts.append(decoded if marks is None else decoded.replace("`", marks[1]))
                ansi = False
                continue
            end = text.find("'", i + 1)
            if end < 0:
                raise ValueError("unterminated single quote")
            quoted_text = text[i + 1:end].replace("$", literal)
            parts.append(quoted_text if marks is None else quoted_text.replace("`", marks[1]))
            i = end + 1
            continue
        if c == '"':
            parts, quoted = [] if parts is None else parts, True
            start = i + 1
            i = double_quoted(text, start, parts, heredocs, deadline, literal, marks)
            if substitutions:
                deferred.extend(substitution_texts(text[start:i - 1]))
            continue
        if c == "\\":
            if i + 1 >= n:
                raise ValueError("trailing backslash")
            if text[i + 1] != "\n":
                parts, quoted = [] if parts is None else parts, True
                parts.append(literal if text[i + 1] == "$" else marks[1] if marks and text[i + 1] == "`"
                             else text[i + 1])
            i += 2
            continue
        if c == "#":
            if parts is None:  # a comment starts only at the start of a word
                end = text.find("\n", i)
                i = n if end < 0 else end
            else:
                parts.append(c)
                i += 1
            continue
        operator = OPERATOR.match(text, i) if c else None
        fd = ""
        if operator and c in "<>" and parts is not None and not quoted and "".join(parts).isdigit():
            fd, parts = "".join(parts), None  # a file descriptor number, such as the 2 in 2>/dev/null, belongs to the redirection
        if parts is not None:
            word = "".join(parts)
            if delimiter is not None:
                heredocs.pending.append((word.replace(literal, "$"), delimiter, quoted))  # the terminator's real text
                delimiter = None
            yield "w", word
            parts, quoted = None, False
        if not c:
            yield from release()
            return
        if c == "\n":
            delimiter = None
            yield "s", c
            yield from release()
            i = heredocs.skip(i + 1)
            if substitutions:  # Bash expands an unquoted heredoc's body, so its pairs run as commands
                deferred.extend(pair for body in heredocs.expanded for pair in substitution_texts(body))
                yield from release()
        elif backticks and c == "`":
            delimiter = None
            yield "s", c
            yield from release()
            i += 1
        elif operator:
            op, i, delimiter = operator.group(), operator.end(), None
            if op not in REDIRECTIONS:
                yield "s", op
                yield from release()
                continue
            yield "r", fd + op
            if op == "<<":
                delimiter = text.startswith("-", i)
                i += delimiter
        else:
            i += 1  # whitespace


def program(simple, is_program):
    """The basename of a simple command's program, and its arguments. A prefix option in PREFIX_VALUE_OPTIONS takes the
    next word; after another prefix option, is_program(name) says whether a word is the program rather than the
    option's value. A command -v or -V lookup has no program."""
    prefix, option_value, value = None, False, False
    index = 0
    while index < len(simple):
        kind, word = simple[index]
        index += 1
        if kind == "r":
            index += 1  # a redirection and its target
            continue
        if value:
            value = False  # the value of a listed prefix option, such as the gh in env -u gh
            continue
        name = word.rsplit("/", 1)[-1]
        if ASSIGNMENT.match(word) or word in RESERVED:
            continue
        if name in PREFIXES:
            prefix, option_value = name, False
        elif prefix and word.startswith("-"):
            if prefix == "command" and LOOKUP.fullmatch(word):
                return "", []
            value = word in PREFIX_VALUE_OPTIONS.get(prefix, ())
            option_value = not value
        elif option_value and not is_program(name):
            option_value = False  # the value of a prefix option, such as the 5 in nice -n 5
        else:
            return name, arguments(simple[index:])
    return "", []


def arguments(items):
    """The words of a simple command after its program, without redirections and their targets."""
    words, skip = [], False
    for kind, word in items:
        if skip:
            skip = False
        elif kind == "r":
            skip = True
        else:
            words.append(word)
    return words


def first_word_index(args, start, value_options, ends=()):
    """The index of the first non-option word at or after start, or len(args) when there is none. Options start with -;
    a word in value_options also takes the next word. A word in ends stops the scan with no word."""
    index = start
    while index < len(args) and args[index].startswith("-"):
        if args[index] in ends:
            return len(args)
        index += 2 if args[index] in value_options else 1
    return index
