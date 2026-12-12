"""Tests for ../lib/shell.py (#484), the shell parser no-scripted-replace loads, and for that core's library bootstrap.
Each TestCase class covers one function, named in its docstring. Library rows test only the library's own contract
(F-ALL-5): the deadline and is_program parameters and the refusals it raises. Hook behavior stays in run.py. This
runner loads lib/shell.py only, never the core, which runs main() at import (F-T31-3); the bootstrap rows run the core
in a child Python, in a copy in a fresh temporary folder.

Usage: python3 -I -B run_shell.py
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
hooks = os.path.dirname(here)

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("library", os.path.join(hooks, "lib", "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
shell = library.load("shell")
spec = importlib.util.spec_from_file_location("run_hookio", os.path.join(here, "run_hookio.py"))
run_hookio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_hookio)

CORE = "no-scripted-replace.py"
PASSING = {"tool_name": "Bash", "tool_input": {"command": "ls"}}
TIMEOUT = 10


class HookCase(run_hookio.HookCase):
    prefix = "kit-shell-"


class ModuleTests(unittest.TestCase):
    """lib/shell.py itself: it sets no deadline at import, can't call sys.exit and isn't registered in sys.modules."""

    def test_takes_the_deadline_and_the_refusal_from_the_core(self):
        self.assertFalse(hasattr(shell, "DEADLINE"))
        self.assertNotIn("sys", vars(shell))
        self.assertFalse(any(value is shell for value in sys.modules.values()))


class CheckDeadlineTests(unittest.TestCase):
    """shell.check_deadline: TimeoutError("deadline") once time.monotonic() is past deadline; at it, nothing."""

    def test_past_the_deadline_raises(self):
        with unittest.mock.patch.object(shell, "time", run_hookio.fake_time(10.001)):
            with self.assertRaises(TimeoutError) as raised:
                shell.check_deadline(10.0)
        self.assertEqual(raised.exception.args, ("deadline",))

    def test_the_deadline_itself_passes(self):
        for now in (9.0, 10.0):
            with self.subTest(now=now):
                with unittest.mock.patch.object(shell, "time", run_hookio.fake_time(now)):
                    self.assertIsNone(shell.check_deadline(10.0))


class HeredocsTests(unittest.TestCase):
    """shell.Heredocs.skip: the offset after the pending bodies that start at start, or start when a terminator is
    missing; pending is emptied either way."""

    def test_skips_each_pending_body(self):
        heredocs = shell.Heredocs("cat <<A <<-B\nx\nA\n\ty\n\tB\nrest")
        heredocs.pending = [("A", False, False), ("B", True, False)]
        self.assertEqual((heredocs.skip(13), heredocs.pending), (23, []))

    def test_a_missing_terminator_skips_nothing(self):
        heredocs = shell.Heredocs("cat <<A <<Z\nx\nA\nrest")
        heredocs.pending = [("A", False, False), ("Z", False, False)]
        self.assertEqual((heredocs.skip(12), heredocs.pending), (12, []))

    def test_only_an_unquoted_body_continues_a_line_past_a_backslash(self):
        for quoted, expected in ((False, 15), (True, 13)):
            with self.subTest(quoted=quoted):
                heredocs = shell.Heredocs("cat <<A\nx\\\nA\nA\nrest")
                heredocs.pending = [("A", False, quoted)]
                self.assertEqual(heredocs.skip(8), expected)


class DoubleQuotedTests(unittest.TestCase):
    """shell.double_quoted: the offset after the closing quote, with the string's text after quote removal added to
    parts; ValueError when it's unterminated, TimeoutError past deadline."""

    def read(self, text):
        parts = []
        end = shell.double_quoted(text, 1, parts, shell.Heredocs(text), time.monotonic() + 100)
        return end, "".join(parts)

    def test_reads_to_the_closing_quote(self):
        for text, expected in (('"a\\$b\\x" rest', (8, "a$b\\x")), ('"x$(y)z"', (8, "x$(y)z")),
                               ('"a\\\nb"', (6, "ab")), ('"a<<E b"', (8, "a<<E b"))):
            with self.subTest(text=text):
                self.assertEqual(self.read(text), expected)

    def test_a_heredoc_inside_a_command_substitution_is_skipped(self):
        self.assertEqual(self.read('"$(cat <<E\n")\nE\n)" tail'), (18, "$(cat <<E\n)"))

    def test_an_unterminated_string_or_a_past_deadline_raises(self):
        with self.assertRaisesRegex(ValueError, "^unterminated double quote$"):
            self.read('"abc')
        with self.assertRaises(TimeoutError):
            shell.double_quoted('"abc"', 1, [], shell.Heredocs('"abc"'), time.monotonic() - 1)


class TokensTests(unittest.TestCase):
    """shell.tokens: ("w", word), ("r", redirection) and ("s", separator) tokens, with POSIX quote removal; ValueError
    for a command it can't split, TimeoutError past deadline."""

    def split(self, text):
        return list(shell.tokens(text, time.monotonic() + 100))

    def test_yields_words_redirections_and_separators(self):
        self.assertEqual(self.split("a'b c'\"d\" e\\ f 2>/dev/null x&&y|z;\nw # c\nv#u"),
                         [("w", "ab cd"), ("w", "e f"), ("r", "2>"), ("w", "/dev/null"), ("w", "x"), ("s", "&&"),
                          ("w", "y"), ("s", "|"), ("w", "z"), ("s", ";"), ("s", "\n"), ("w", "w"), ("s", "\n"),
                          ("w", "v#u")])
        literal_dollars = "'$a' \\$b \"\\$c\" \"$\"d $'e' \"$f\""
        self.assertEqual(self.split(literal_dollars), [("w", "$a"), ("w", "$b"), ("w", "$c"), ("w", "$d"), ("w", "$e"),
                                                       ("w", "$f")])
        self.assertEqual(list(shell.tokens(literal_dollars, time.monotonic() + 100, "!")),
                         [("w", "!a"), ("w", "!b"), ("w", "!c"), ("w", "!d"), ("w", "!e"), ("w", "$f")])
        # With dollar_quotes, $'…' and $"…" words are checked against Bash itself (QA F02): Bash prints each word it
        # would pass on.
        for text in ("$'gh' pr create", "gh pr cr$'eate'", "gh pr $'cr\\x65ate'", "gh $'cr\\145ate'", "x$'a\\'b'y",
                     "$'\\t\\n\\\\\\\"\\a'", "$'\\$x' $'a$b'", "$'\\q'", 'gh pr $"create"', '$"a b"c', "'$'x", "\\$'x'"):
            with self.subTest(text=text):
                printed = subprocess.run(["bash", "-c", "printf '%s\\0' " + text], capture_output=True, check=True)
                found = shell.tokens(text, time.monotonic() + 100, dollar_quotes=True)
                self.assertEqual([word for kind, word in found if kind == "w"],
                                 printed.stdout.decode("utf-8").split("\0")[:-1])

    def test_skips_heredoc_bodies(self):
        self.assertEqual(self.split("cat <<-'E' >o\n\tsed -i x\n\tE\nmv a b"),
                         [("w", "cat"), ("r", "<<"), ("w", "E"), ("r", ">"), ("w", "o"), ("s", "\n"), ("w", "mv"),
                          ("w", "a"), ("w", "b")])

    def test_a_backtick_ends_a_command_only_when_asked(self):
        ticks = lambda text: list(shell.tokens(text, time.monotonic() + 100, backticks=True))
        self.assertEqual(ticks("echo `S=foo cmd`"), [("w", "echo"), ("s", "`"), ("w", "S=foo"), ("w", "cmd"), ("s", "`")])
        self.assertEqual(ticks("S=`date` cmd"), [("w", "S="), ("s", "`"), ("w", "date"), ("s", "`"), ("w", "cmd")])
        self.assertEqual(self.split("echo `S=foo cmd`"), [("w", "echo"), ("w", "`S=foo"), ("w", "cmd`")])
        for text in ('echo "`a b`"', "echo '`a b`'", "echo \\`a b\\`"):  # quoted or escaped: text, not a substitution
            with self.subTest(text=text):
                self.assertEqual(ticks(text), self.split(text))

    def test_a_substitution_in_double_quotes_is_a_command_only_when_asked(self):
        subs = lambda text: list(shell.tokens(text, time.monotonic() + 100, substitutions=True))
        self.assertEqual(subs('echo "$(S=foo cmd)"'), [("w", "echo"), ("w", "$(S=foo cmd)"), ("s", "$("), ("w", "S=foo"),
                                                       ("w", "cmd"), ("s", ")")])
        self.assertEqual(subs('echo "`S=foo cmd`"'), [("w", "echo"), ("w", "`S=foo cmd`"), ("s", "`"), ("w", "S=foo"),
                                                      ("w", "cmd"), ("s", "`")])
        self.assertEqual(subs('echo "a $(b c) d" > f'),  # the command ends first; the substitution follows it
                         [("w", "echo"), ("w", "a $(b c) d"), ("r", ">"), ("w", "f"), ("s", "$("), ("w", "b"), ("w", "c"),
                          ("s", ")")])
        self.assertEqual(self.split('echo "$(S=foo cmd)"'), [("w", "echo"), ("w", "$(S=foo cmd)")])
        for text in ('bash -c "S=foo cmd"', 'sh -c "A=1 B=2 cmd"', 'eval "S=foo cmd"', 'echo "\\$(S=foo cmd)"',
                     'echo "\\`S=foo cmd\\`"', "echo '\"$(S=foo cmd)\"'", 'echo "no substitution"'):  # text, not a command
            with self.subTest(text=text):
                self.assertEqual(subs(text), self.split(text))

    def test_a_quoted_substitution_is_read_right_after_the_separator_that_ends_its_command(self):
        """Each release point of tokens(substitutions=True): the text of "$(a)" follows the ;, && or | operator, the newline
        or the backtick separator that ends echo, before the next command (QA r2, N2)."""
        subs = lambda text: list(shell.tokens(text, time.monotonic() + 100, backticks=True, substitutions=True))
        inner = [("s", "$("), ("w", "a"), ("s", ")")]
        for text, separator in (('echo "$(a)" ; ls', ("s", ";")), ('echo "$(a)" && ls', ("s", "&&")),
                                ('echo "$(a)" | ls', ("s", "|")), ('echo "$(a)"\nls', ("s", "\n")),
                                ('echo "$(a)" `ls`', ("s", "`"))):
            with self.subTest(text=text):
                found = subs(text)
                after = found.index(separator) + 1
                self.assertEqual(found[after:after + 3], inner)
                self.assertEqual(found.count(("s", "$(")), 1)

    def test_a_substitution_in_an_unquoted_heredoc_body_is_a_command_only_when_the_delimiter_is_unquoted(self):
        """Bash expands an unquoted heredoc's body, so its $( ) and backtick pairs run (QA r2, N4); a delimiter with any
        quote or backslash makes the body text, as does a body with no substitution."""
        subs = lambda text: list(shell.tokens(text, time.monotonic() + 100, backticks=True, substitutions=True))
        head = [("w", "cat"), ("r", "<<"), ("w", "EOF"), ("s", "\n")]
        self.assertEqual(subs("cat <<EOF\n$(a b)\nEOF"), head + [("s", "$("), ("w", "a"), ("w", "b"), ("s", ")")])
        self.assertEqual(subs("cat <<EOF\nx `a b` y\nEOF"), head + [("s", "`"), ("w", "a"), ("w", "b"), ("s", "`")])
        self.assertEqual(subs("cat <<-EOF\n\t$(a)\n\tEOF"), [("w", "cat"), ("r", "<<"), ("w", "EOF"), ("s", "\n"),
                                                           ("s", "$("), ("w", "a"), ("s", ")")])
        self.assertEqual(subs("cat <<EOF\n$(a)\n`b`\nEOF\nls"), head + [("s", "$("), ("w", "a"), ("s", ")"), ("s", "`"),
                                                                       ("w", "b"), ("s", "`"), ("w", "ls")])
        plain = lambda text: list(shell.tokens(text, time.monotonic() + 100, backticks=True))
        for text in ("cat <<'EOF'\n$(a b)\nEOF", 'cat <<"EOF"\n$(a b)\nEOF', "cat <<\\EOF\n$(a b)\nEOF",
                     "cat <<'EOF'\n`a b`\nEOF", "cat <<EOF\nno substitution\nEOF", "cat <<EOF\n\\$(a b)\nEOF",
                     "cat <<EOF\n\\`a b\\`\nEOF", "cat <<EOF\n$(a b)\n",  # no terminator, so no body
                     "cat <<A <<B\n$(a b)\nA\nrest"):  # B has no terminator: nothing is skipped, and A's body is no command
            with self.subTest(text=text):
                self.assertEqual(subs(text), plain(text))

    def test_a_quote_inside_a_substitution_hides_its_parentheses_from_the_scan(self):
        """Copilot r1 (4683447066): the pair ends at the ) that closes it, not at one inside single quotes, double quotes,
        $'…' or a backtick pair of its own."""
        for body, inner in (("$(printf '%s' ')'; A=1 printf ok)", "printf '%s' ')'; A=1 printf ok"),
                            ("$(printf '(' ; A=1 cmd) tail", "printf '(' ; A=1 cmd"),
                            ("$(echo \")\"; A=1 cmd)", "echo \")\"; A=1 cmd"),
                            ("$(echo \"$(echo ')')\"; A=1 cmd)", "echo \"$(echo ')')\"; A=1 cmd"),
                            ("$(echo $'\\')'; A=1 cmd)", "echo $'\\')'; A=1 cmd"),
                            ("$(echo `echo ')'`; A=1 cmd)", "echo `echo ')'`; A=1 cmd"),
                            ("$(echo \\); A=1 cmd)", "echo \\); A=1 cmd")):
            with self.subTest(body=body):
                self.assertEqual(shell.substitution_texts(body)[:1], [("$(", inner)])

    def test_a_quote_that_never_closes_inside_a_substitution_raises_its_own_error(self):
        for body in ("$(printf ')", "$(echo \"x)", "$(echo $'x)", "$(echo `x)"):
            with self.subTest(body=body):
                with self.assertRaises(shell.SubstitutionError):
                    shell.substitution_texts(body)
        self.assertTrue(issubclass(shell.SubstitutionError, ValueError))

    def test_an_unsplittable_command_or_a_past_deadline_raises(self):
        for text, message in (("a'b", "unterminated single quote"), ('a"b', "unterminated double quote"),
                              ("a\\", "trailing backslash")):
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, "^%s$" % message):
                    self.split(text)
        with self.assertRaises(TimeoutError):
            list(shell.tokens("x", time.monotonic() - 1))
        with unittest.mock.patch.object(shell, "time", run_hookio.fake_time(0.0, 11.0)):  # past it inside the quoted string
            with self.assertRaises(TimeoutError):
                list(shell.tokens('"\\a', 10.0))


class ProgramTests(unittest.TestCase):
    """shell.program: the basename of a simple command's program and its arguments. is_program(name) says whether a
    prefix option's value is the program."""

    def test_skips_assignments_reserved_words_prefixes_and_redirections(self):
        simple = [("w", "A=1"), ("w", "!"), ("r", "2>"), ("w", "log"), ("w", "sudo"), ("w", "-u"), ("w", "root"),
                  ("w", "/usr/bin/sed"), ("w", "-i"), ("r", ">"), ("w", "o"), ("w", "f")]
        self.assertEqual(shell.program(simple, lambda name: name == "sed"), ("sed", ["-i", "f"]))

    def test_a_subscripted_or_appended_assignment_is_skipped(self):
        for word in ("A[0]=1", "A[i]=x/y", "A+=1", "A[0]+=1", "A[a b]=1"):
            with self.subTest(word=word):
                self.assertEqual(shell.program([("w", word), ("w", "sed"), ("w", "f")], lambda name: name == "sed"),
                                 ("sed", ["f"]))
        self.assertEqual(shell.program([("w", "A[0"), ("w", "sed")], lambda name: False), ("A[0", ["sed"]))

    def test_a_prefix_option_value_is_the_program_only_when_is_program_says_so(self):
        simple = [("w", "nice"), ("w", "--unlisted"), ("w", "/bin/sed"), ("w", "-i"), ("w", "f")]
        seen = []
        self.assertEqual(shell.program(simple, lambda name: seen.append(name) or name == "sed"), ("sed", ["-i", "f"]))
        self.assertEqual(seen, ["sed"])
        self.assertEqual(shell.program(simple, lambda name: False), ("", []))
        # QA F03: a listed value option, such as env -u or sudo -u, takes the next word whatever it names.
        for words, found in ((["env", "-u", "sed", "sed", "-i"], ("sed", ["-i"])),
                             (["env", "-u", "sed", "awk"], ("awk", [])), (["sudo", "-u", "tee", "tee", "x"], ("tee", ["x"])),
                             (["nice", "-n", "5", "sed"], ("sed", [])), (["xargs", "-I", "sed", "sed", "-i"], ("sed", ["-i"]))):
            with self.subTest(words=words):
                self.assertEqual(shell.program([("w", word) for word in words], lambda name: True), found)

    def test_no_program_is_empty(self):
        for simple in ([], [("w", "A=1"), ("r", ">"), ("w", "o"), ("w", "then")],
                       [("w", "command"), ("w", "-v"), ("w", "sed"), ("w", "-i")],  # QA F06: a lookup runs nothing
                       [("w", "command"), ("w", "-V"), ("w", "sed")], [("w", "command"), ("w", "-pv"), ("w", "sed")]):
            with self.subTest(simple=simple):
                self.assertEqual(shell.program(simple, lambda name: True), ("", []))


class ArgumentsTests(unittest.TestCase):
    """shell.arguments: the words after a program, without redirections and their targets."""

    def test_drops_redirections_and_their_targets(self):
        self.assertEqual(shell.arguments([("w", "a"), ("r", "2>"), ("w", "b"), ("w", "c"), ("r", ">"), ("w", "d")]),
                         ["a", "c"])
        self.assertEqual(shell.arguments([]), [])


class BootstrapPathTests(HookCase):
    """The library bootstrap in no-scripted-replace: lib/shell.py is found beside the core's real path, not beside a
    link to it, and no lib/__pycache__ is written. The core runs main() at import, so each row feeds it a passing
    payload and catches SystemExit(0) (F-T31-3)."""

    def copy_core(self, name):
        copy = self.copy_hooks(name)
        shutil.copy(os.path.join(hooks, CORE), os.path.join(copy, CORE))
        return copy

    def test_a_linked_core_loads_the_library_beside_its_real_path(self):
        code = ("import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('core', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "try:\n"
                "    spec.loader.exec_module(module)\n"
                "except SystemExit as stop:\n"
                "    print(stop.code, module.shell.__file__)\n")
        copy = self.copy_core("real")
        link = os.path.join(self.tmp, "link")
        os.mkdir(link)
        os.symlink(os.path.join(copy, CORE), os.path.join(link, CORE))
        result = self.run_raw(json.dumps(PASSING).encode("utf-8"),
                              target=[sys.executable, "-I", "-B", "-c", code, os.path.join(link, CORE)], timeout=TIMEOUT)
        self.assertEqual((result.code, result.out, result.err), (0, "0 " + os.path.join(copy, "lib", "shell.py") + "\n",
                                                                 ""))

    def test_writes_no_library_bytecode(self):
        code = ("import importlib.util, sys\n"
                "sys.dont_write_bytecode = False\n"
                "spec = importlib.util.spec_from_file_location('__main__', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "try:\n"
                "    spec.loader.exec_module(module)\n"
                "except SystemExit as stop:\n"
                "    sys.exit(stop.code)\n")
        copy = self.copy_core("hooks")
        result = self.run_raw(json.dumps(PASSING).encode("utf-8"),
                              target=[sys.executable, "-I", "-c", code, os.path.join(copy, CORE)], timeout=TIMEOUT)
        self.assertEqual((result.code, result.out, result.err), (0, "", ""))
        self.assertFalse(os.path.exists(os.path.join(copy, "lib", "__pycache__")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
