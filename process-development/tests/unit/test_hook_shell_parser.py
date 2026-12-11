"""The shell parser of the no-scripted-replace hook (lib/shell.py): tokens, heredoc bodies, substitutions, programs."""
import importlib.util
from pathlib import Path
import time
import unittest

HOOKS = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks"


def load_shell():
    spec = importlib.util.spec_from_file_location("hook_library", HOOKS / "lib/library.py")
    library = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(library)
    return library.load("shell")


class ShellParserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shell = load_shell()

    def tokens(self, text, **options):
        return list(self.shell.tokens(text, time.monotonic() + 30, **options))

    def test_tokens_split_words_operators_redirections_and_comments(self):
        w, s, r = "w", "s", "r"
        table = (
            ("echo hi", [(w, "echo"), (w, "hi")]),
            ("a && b | c;d", [(w, "a"), (s, "&&"), (w, "b"), (s, "|"), (w, "c"), (s, ";"), (w, "d")]),
            ("cat <in >out 2>&1", [(w, "cat"), (r, "<"), (w, "in"), (r, ">"), (w, "out"), (r, "2>&"), (w, "1")]),
            ("a 'b c' \"d e\" f\\ g", [(w, "a"), (w, "b c"), (w, "d e"), (w, "f g")]),
            ("echo a # note\nb", [(w, "echo"), (w, "a"), (s, "\n"), (w, "b")]),
            ("# only a comment", []),
            ("a#b a\\\nb", [(w, "a#b"), (w, "ab")]),
            ("diff <(a) >(b)", [(w, "diff"), (s, "<("), (w, "a"), (s, ")"), (s, ">("), (w, "b"), (s, ")")]),
            ("a &>> log", [(w, "a"), (r, "&>>"), (w, "log")]),
            ("(a)", [(s, "("), (w, "a"), (s, ")")]),
            ("''", [(w, "")]),
        )
        for text, expected in table:
            with self.subTest(text=text):
                self.assertEqual(self.tokens(text), expected)
        with self.subTest("a quoted number is not a file descriptor"):
            self.assertEqual(self.tokens("'2'>x"), [("w", "2"), ("r", ">"), ("w", "x")])
        for text in ("echo 'a", 'echo "a', "echo a\\", 'echo "$(a"'):
            with self.subTest(refused=text), self.assertRaises(ValueError):
                self.tokens(text)
        with self.assertRaises(TimeoutError):
            list(self.shell.tokens("echo hi", time.monotonic() - 1))

    def test_tokens_mark_literal_dollars_and_decode_dollar_quotes(self):
        marks = ("\x01", "\x02", "\x03")
        table = (
            ("echo $HOME", {}, ["echo", "$HOME"]),
            ("echo '$x' \"\\$y\" \\$z", {"literal": "\x00"}, ["echo", "\x00x", "\x00y", "\x00z"]),
            ("echo \"$x `y`\"", {"marks": marks}, ["echo", "\x01x \x03y\x03"]),
            ("echo '`y`' \"\\`z\\`\"", {"marks": marks}, ["echo", "\x02y\x02", "\x02z\x02"]),
            ("echo $'a\\tb' $\"c\"", {"dollar_quotes": True}, ["echo", "a\tb", "c"]),
            ("echo $'a' $\"c\"$", {}, ["echo", "$a", "$c$"]),
            ("echo $'x`y'", {"dollar_quotes": True, "marks": marks}, ["echo", "x\x02y"]),
            ("echo \"a$\"", {}, ["echo", "a$"]),
            ("echo \"a\\\nb\" \"x\\q\"", {}, ["echo", "ab", "x\\q"]),
            ("echo `ls` x", {"backticks": True}, None),
        )
        for text, options, expected in table:
            with self.subTest(text=text):
                words = [word for kind, word in self.tokens(text, **options) if kind == "w"]
                if expected is not None:
                    self.assertEqual(words, expected)
        self.assertEqual(self.tokens("echo `ls`", backticks=True),
                         [("w", "echo"), ("s", "`"), ("w", "ls"), ("s", "`")])
        self.assertEqual(self.tokens("echo `ls`"), [("w", "echo"), ("w", "`ls`")])

    def test_tokens_skip_heredoc_bodies_and_run_substitutions_as_commands(self):
        w, s, r = "w", "s", "r"
        table = (
            ("cat <<EOF\nrm -rf x; y\nEOF\necho z", {}, [(w, "cat"), (r, "<<"), (w, "EOF"), (s, "\n"),
                                                         (w, "echo"), (w, "z")]),
            ("cat <<-EOF\n\tbody\n\tEOF\n", {}, [(w, "cat"), (r, "<<"), (w, "EOF"), (s, "\n")]),
            ("cat <<'EOF'\n$(x)\nEOF\n", {"substitutions": True}, [(w, "cat"), (r, "<<"), (w, "EOF"), (s, "\n")]),
            ("cat <<EOF\n$(whoami)\nEOF\n", {"substitutions": True},
             [(w, "cat"), (r, "<<"), (w, "EOF"), (s, "\n"), (s, "$("), (w, "whoami"), (s, ")")]),
            ("cat <<EOF\nbody\n", {}, [(w, "cat"), (r, "<<"), (w, "EOF"), (s, "\n"), (w, "body"), (s, "\n")]),
            ("cat <<EOF\na\\\nEOF\nEOF\nx", {}, [(w, "cat"), (r, "<<"), (w, "EOF"), (s, "\n"), (w, "x")]),
            ("cat <<'EOF'\na\\\nEOF\nx", {}, [(w, "cat"), (r, "<<"), (w, "EOF"), (s, "\n"), (w, "x")]),
            ("cat <<A <<B\n1\nA\n2\nB\nx", {}, [(w, "cat"), (r, "<<"), (w, "A"), (r, "<<"), (w, "B"), (s, "\n"),
                                              (w, "x")]),
            ('echo "$(cat <<E\nhidden"\nE\n)" y', {}, [(w, "echo"), (w, "$(cat <<E\n)"), (w, "y")]),
            ('echo "$(date)" "`id`" \'$(no)\'', {"substitutions": True},
             [(w, "echo"), (w, "$(date)"), (w, "`id`"), (w, "$(no)"), (s, "$("), (w, "date"), (s, ")"),
              (s, "`"), (w, "id"), (s, "`")]),
            ('echo "$(echo "$(x)")"', {"substitutions": True},
             [(w, "echo"), (w, '$(echo "$(x)")'), (s, "$("), (w, "echo"), (w, "$(x)"), (s, "$("), (w, "x"),
              (s, ")"), (s, ")")]),
        )
        for text, options, expected in table:
            with self.subTest(text=text):
                self.assertEqual(self.tokens(text, **options), expected)

    def test_double_quoted_scans_substitutions_comments_and_literals(self):
        table = (
            ('"a $(echo ")") b" c', 'a $(echo ")") b', " c"),
            ('"x $(a # ) \n b) y" c', "x $(a # ) \n b) y", " c"),
            ('"$(echo \'"\' `\\``)" c', "$(echo '\"' `\\``)", " c"),
            ('"$(echo a#b)" c', "$(echo a#b)", " c"),
            ("\"$($'\\\"') x\" c", "$($'\\\"') x", " c"),
            ("\"$'\\\"'\" c", "$'\"'", " c"),
            ('"a\\\\b\\$c\\`d" c', "a\\b$c`d", " c"),
        )
        for text, expected, rest in table:
            with self.subTest(text=text):
                parts = []
                heredocs = self.shell.Heredocs(text)
                finish = self.shell.double_quoted(text, 1, parts, heredocs, time.monotonic() + 30)
                self.assertEqual("".join(parts), expected)
                self.assertEqual(text[finish:], rest)
        for text in ('"abc', '"$(abc"', '"abc\\'):
            with self.subTest(refused=text), self.assertRaises(ValueError):
                self.shell.double_quoted(text, 1, [], self.shell.Heredocs(text), time.monotonic() + 30)

    def test_heredocs_skip_only_when_every_terminator_is_present(self):
        text = "a\nbody\nEND\nrest\n"
        heredocs = self.shell.Heredocs(text)
        heredocs.pending = [("END", False, False)]
        self.assertEqual(heredocs.skip(2), text.index("rest"))
        self.assertEqual(heredocs.expanded, ["body\n"])
        self.assertEqual(heredocs.pending, [])
        heredocs.pending = [("END", False, True), ("NOPE", False, False)]
        self.assertEqual(heredocs.skip(2), 2)
        self.assertEqual(heredocs.expanded, [])
        heredocs.pending = [("END", False, True)]
        self.assertEqual(heredocs.skip(2), text.index("rest"))
        self.assertEqual(heredocs.expanded, [])
        self.assertTrue(self.shell.Heredocs("a\\\nb").continued(3))
        self.assertFalse(self.shell.Heredocs("a\\\\\nb").continued(4))
        tail = self.shell.Heredocs("x\nEND")
        self.assertEqual(tail.after_terminator("END", False, False, 2), (2, 5))

    def test_ansi_c_decodes_bash_escapes(self):
        text = "a\\n\\x41\\101\\u00e9\\cA\\q\\$\\x$'rest"
        decoded, end = self.shell.ansi_c(text, 0, literal="#")
        self.assertEqual(decoded, "a\nAA\u00e9\x01\\q\\#\\x#")
        self.assertEqual(text[end:], "rest")
        self.assertEqual(self.shell.ansi_c("\\U0001F600\\xZ'", 0)[0], "\U0001F600\\xZ")
        with self.assertRaises(ValueError):
            self.shell.ansi_c("abc", 0)

    def test_substitution_helpers_honor_quotes_and_report_unterminated_pairs(self):
        sh = self.shell
        self.assertEqual(sh.substitution_end("a b) c", 0), 4)
        self.assertEqual(sh.substitution_end("(x) y) z", 0), 6)
        self.assertEqual(sh.substitution_end("echo ')' \"x)\" `)` $')\\')' ) z", 0), 27)
        self.assertEqual(sh.substitution_end("a # ) \n b) z", 0), 10)
        self.assertEqual(sh.substitution_end("x $(y ) ) z", 0), 9)
        self.assertEqual(sh.substitution_end("\\) )", 0), 4)
        self.assertEqual(sh.substitution_end("a \"$(x)\" )", 0), 10)
        self.assertIsNone(sh.substitution_end("no close", 0))
        for text in ("'open", "$'open", "`open", "\"open"):
            with self.subTest(refused=text), self.assertRaises(sh.SubstitutionError):
                sh.substitution_end(text, 0)
        self.assertEqual(sh.substitution_texts('a $(b c) `d` \\$(no) $(open'),
                         [("$(", "b c"), ("`", "d"), ("$(", "open")])
        self.assertEqual(sh.skip_ticks("`a\\`b` c", 0), 6)
        self.assertEqual(sh.single_span_end("'a b' c", 0), 5)
        self.assertEqual(sh.single_span_end("$'a\\'b' c", 0), 7)
        with self.assertRaises(sh.SubstitutionError):
            sh.skip_ticks("`never", 0)
        with self.assertRaises(sh.SubstitutionError):
            sh.single_span_end("'never", 0)

    def test_comment_and_continuation_helpers(self):
        sh = self.shell
        self.assertEqual(sh.past_continuations("\\\n\\\nab", 0), 4)
        self.assertEqual(sh.past_continuations("ab", 0), 0)
        self.assertEqual(sh.backslashes_before("a\\\\\\#", 4), 3)
        table = (("a #b", 2, True), ("a#b", 1, False), ("#b", 0, False), ("a\\ #b", 3, False), ("a\\\\ #b", 4, True),
                 ("a\\\n#b", 3, False), ("a;#b", 2, True))
        for text, index, expected in table:
            with self.subTest(text=text):
                self.assertIs(sh.starts_comment(text, index), expected)
        sh.check_deadline(time.monotonic() + 10)
        with self.assertRaises(TimeoutError):
            sh.check_deadline(time.monotonic() - 1)

    def test_program_finds_the_command_behind_prefixes_and_assignments(self):
        sh = self.shell

        def simple(text):
            return [t for t in sh.tokens(text, time.monotonic() + 30)]

        def is_program(name):
            return name in ("sed", "gh")

        table = (
            ("sed -i x f", ("sed", ["-i", "x", "f"])),
            ("A=1 B+=2 C[1]=3 /usr/bin/sed x", ("sed", ["x"])),
            ("! { if sed x", ("sed", ["x"])),
            ("sudo -u root env -i gh a >out b", ("gh", ["a", "b"])),
            ("env -u gh sed y", ("sed", ["y"])),
            ("nice -n 5 sed y", ("sed", ["y"])),
            ("nice -n 5", ("", [])),
            ("nohup >log sed z", ("sed", ["z"])),
            ("command -v sed", ("", [])),
            ("command -pv sed", ("", [])),
            ("command -p sed q", ("sed", ["q"])),
            ("xargs -I {} sed {}", ("sed", ["{}"])),
            ("", ("", [])),
            ("A=1", ("", [])),
        )
        for text, expected in table:
            with self.subTest(text=text):
                self.assertEqual(sh.program(simple(text), is_program), expected)
        self.assertEqual(sh.arguments([("w", "a"), ("r", ">"), ("w", "out"), ("w", "b")]), ["a", "b"])
        options = {"-C", "--git-dir"}
        args = ["-C", "dir", "-p", "commit", "x"]
        self.assertEqual(sh.first_word_index(args, 0, options), 3)
        self.assertEqual(sh.first_word_index(["-c", "x"], 0, options, ends=("-c",)), 2)
        self.assertEqual(sh.first_word_index(["-v"], 0, options), 1)
        self.assertEqual(sh.first_word_index(["a", "b"], 1, options), 1)


if __name__ == "__main__":
    unittest.main()
