"""The no-scripted-replace hook core: in-place edits, filters moved back over their input and hidden exit codes."""
import contextlib
import io
import json
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

CORE = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/no-scripted-replace.py"


class Reply:
    def __init__(self, returncode, stderr):
        self.returncode, self.stderr = returncode, stderr


def run_core(stdin):
    """Run the hook core in-process on stdin (text, bytes or an event), as its launcher does: (exit code, stderr)."""
    text = stdin if isinstance(stdin, (str, bytes)) else json.dumps(stdin)
    raw = text.encode() if isinstance(text, str) else text
    err = io.StringIO()
    code = 0
    stdin_stream = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="replace")
    with patch.object(sys, "stdin", stdin_stream), patch.object(sys, "dont_write_bytecode", True), \
            contextlib.redirect_stderr(err):
        try:
            runpy.run_path(str(CORE), run_name="no_scripted_replace_under_test")
        except SystemExit as stop:
            code = stop.code
    return Reply(code, err.getvalue().encode())


def verdict(command):
    reply = run_core({"tool_input": {"command": command}})
    return reply.returncode, reply.stderr.decode()


class NoScriptedReplaceTests(unittest.TestCase):
    def assertRefused(self, command, message="use Edit"):
        code, error = verdict(command)
        self.assertEqual(code, 2, command)
        self.assertIn(message, error, command)

    def assertAllowed(self, command):
        code, error = verdict(command)
        self.assertEqual((code, error), (0, ""), command)

    def test_in_place_editors_are_refused_and_read_only_forms_pass(self):
        refused = (
            "sed -i s/a/b/ f", "gsed --in-place=.bak s/a/b/ f", "sed -ne p -i f", "sed -Ei s/a/b/ f",
            "sudo -u root sed -i x f", "A=1 env -i /bin/sed -i x f", "perl -pi -e s/a/b/ f", "perl5.30 -i f",
            "perl -I lib -i f", "perl -e x -i f", "awk -i inplace '{}' f", "gawk --include=inplace x f",
            "awk -iinplace x f", "ex -s f", "vim -c ':%s/a/b/' f", "nvim +%s/a/b/ f", "true && sed -i x f",
            "echo a | sed -i x f", "(sed -i x f)", "time command sed -i x f", "echo $(true) ; sed -i x f",
        )
        for command in refused:
            with self.subTest(command):
                self.assertRefused(command)
        allowed = (
            "sed -n 1p f", "sed -e i f", "sed -f i f", "sed -- -i f", "sed --quiet f", "echo sed -i x",
            "echo 'sed -i x'", "cat <<EOF\nsed -i x f\nEOF", "# sed -i x f", "perl -e 'x' f", "perl -- -i", "perl -ex -i",
            "perl script.pl -i", "perl -Ilib f", "perl -Mstrict f", "awk -i include f", "awk '{}' f", "vim +10 f", "vim f",
            "git status", "command -v sed", "", "ls -i",
        )
        for command in allowed:
            with self.subTest(command):
                self.assertAllowed(command)

    def test_filter_written_to_a_file_then_moved_over_its_input_is_refused(self):
        refused = (
            "sed s/a/b/ f > t && mv t f", "awk '{}' f >| t; mv t f", "grep -v x f 1> t\nmv -- t f",
            "gsed s/a/b/ f > t && echo ok && mv t f", "grep --invert-match x f > t && mv t f",
            "sed s/a/b/ f > t && mv -f t f", "sed a f > t && sed b f > t && mv t f",
        )
        for command in refused:
            with self.subTest(command):
                self.assertRefused(command)
        allowed = (
            "sed s/a/b/ f > t && mv t g", "sed s/a/b/ f > t || mv t f", "sed s/a/b/ f > t; echo > t; mv t f",
            "sed s/a/b/ f > t && cat x > t && mv t f", "sed s/a/b/ f >> t && mv t f", "sed s/a/b/ f 2> t && mv t f",
            "grep x f > t && mv t f", "grep -e v f > t && mv t f", "grep -- -v f > t && mv t f",
            "cat f > t && mv t f", "sed s/a/b/ f > t && mv t f2 f", "sed a f > t | cat && mv t f",
            "sed a f > t\nmv -n t f x", "grep -fv x f > t && mv t f", "mv t f",
        )
        for command in allowed:
            with self.subTest(command):
                self.assertAllowed(command)

    def test_a_pipe_that_hides_a_decisive_exit_code_before_and_and_is_refused(self):
        pipe = "A pipe hides this command's exit code"
        refused = (
            "git commit -m x | tail -3 && echo ok", "git -C dir -c a=b commit | head && x",
            "dotnet test | tail && x", "dotnet build | tail && x", "pnpm -F app test | tail && x",
            "pnpm --dir x lint | tail && x", "python3 tests/run.py | tail -3 && x", "python x/tests/run_unit.py | head && x",
            "python3 -W error tests/run.py | tail && x", "gh stack submit | tail && x",
            "gh -R a/b stack --flag submit | tail && x", "set -e; git commit | tail && x",
            "set -- o pipefail; git commit | tail && x", "set -o nopipefail; git commit | tail && x",
            "set -- -o pipefail; git commit | tail && x",
        )
        for command in refused:
            with self.subTest(command):
                self.assertRefused(command, pipe)
        allowed = (
            "set -o pipefail; git commit | tail && x", "set -eo pipefail\ngit commit | tail && x",
            "git commit | tail ; x", "git commit | tail || x", "git commit |& tail && x", "git commit > log && x",
            "git status | tail && x", "git -C | tail && x", "dotnet run | tail && x", "dotnet | tail && x",
            "pnpm install | tail && x", "pnpm | tail && x", "python3 -c x tests/run.py | tail && x",
            "python3 -m tests/run.py | tail && x", "python3 - tests/run.py | tail && x", "python3 other.py | tail && x",
            "python3 | tail && x", "gh stack list | tail && x", "gh pr submit | tail && x", "gh | tail && x",
            "gh stack | tail && x", "git commit | cat | tail && x", "git log | tail && x", "echo hi",
        )
        for command in allowed:
            with self.subTest(command):
                code, error = verdict(command)
                self.assertEqual((code, error), (0, ""), command)
        both = verdict("sed -i x f | git commit | tail && x")
        self.assertEqual(both[0], 2)
        self.assertIn("use Edit", both[1])
        both = verdict("git commit | tail && sed -i x f")
        self.assertIn("A pipe hides", both[1])

    def test_unreadable_input_and_unsplittable_commands_are_refused(self):
        for stdin in ("not json", b"\xff", "[]", json.dumps({"tool_input": {"command": 3}}), "{", "null"):
            with self.subTest(stdin=stdin):
                reply = run_core(stdin)
                self.assertEqual(reply.returncode, 2)
                self.assertIn(b"use Edit", reply.stderr)
        for command in ("echo 'open", 'echo "open', "echo \\", "echo " + "(" * 3 + "$(" * 5000 + "'"):
            with self.subTest(command=command[:12]):
                self.assertRefused(command)
        self.assertEqual(run_core({}).returncode, 0)
        self.assertEqual(run_core({"tool_input": {}}).returncode, 0)


if __name__ == "__main__":
    unittest.main()
