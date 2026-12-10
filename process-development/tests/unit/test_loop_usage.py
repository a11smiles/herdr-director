"""loop-usage: what each scheduled Codex loop costs, measured from synthetic Codex session logs."""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPT = Path(settings.__file__).resolve().parents[1] / "adapters/codex/scripts/loop-usage.py"
LOOPS = [{"scheduler": "Herdr", "cwd": r"/work/(?P<loop>review|merge)\b"}]


def meta(cwd="/work/review", stamp="2026-01-01T01:00:00Z"):
    return {"timestamp": stamp, "type": "session_meta", "payload": {"cwd": cwd}}


def usage(response, input_tokens, cached, output):
    return {"type": "token_usage_record", "payload": {"response_id": response, "usage": {
        "input_tokens": input_tokens, "cached_input_tokens": cached, "output_tokens": output}}}


def counted(total, last=None):
    return {"type": "event_msg", "payload": {"type": "token_count", "info": {
        "total_token_usage": dict(zip(("input_tokens", "cached_input_tokens", "output_tokens"), total)),
        "last_token_usage": dict(zip(("input_tokens", "cached_input_tokens", "output_tokens"), last or ()))}}}


def call(identifier, command, kind="function_call"):
    return {"type": "response_item", "payload": {"type": kind, "call_id": identifier,
                                                 "arguments": json.dumps({"cmd": command})}}


def output(identifier, text, kind="function_call_output"):
    return {"type": "response_item", "payload": {"type": kind, "call_id": identifier, "output": text}}


def done(milliseconds):
    return {"type": "event_msg", "payload": {"type": "task_complete", "duration_ms": milliseconds}}


class LoopUsageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = runpy.run_path(str(SCRIPT), run_name="loop_usage_under_test")

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.root = Path(self.home.name)
        (self.root / ".process").mkdir()
        self.project({"loops": LOOPS})

    def project(self, value):
        (self.root / ".process/project.json").write_text(value if isinstance(value, str) else json.dumps(value))

    def session(self, name, lines, raw=""):
        path = self.root / ".codex/sessions/2026/01" / (name + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(line) + "\n" for line in lines) + raw)
        return path

    def main(self, *arguments):
        out, err = io.StringIO(), io.StringIO()
        environment = {"HOME": str(self.root), "PROCESS_PROJECT_ROOT": str(self.root)}
        with patch.dict(os.environ, environment), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = self.script["main"](list(arguments))
            except self.script["UsageError"] as error:
                code = 2
                err.write(str(error))
        return code, out.getvalue(), err.getvalue()

    def test_a_loop_is_reported_with_its_tokens_calls_wall_time_and_files(self):
        self.session("a", [
            meta(), usage("r1", 100, 40, 10), usage("r1", 999, 999, 999), usage("r2", 300, 100, 20),
            {"type": "token_usage_record", "payload": {"usage": {"input_tokens": "x"}}},
            done(60000), done(60000),
            call("c1", "cat /work/review/docs/a.md"), output("c1", "12345"),
            call("c2", "cat docs/a.md docs/b.json"), output("c2", [{"text": "abc"}, {"text": 5}, "x"]),
            call("c3", "ls", "custom_tool_call"), output("c3", {"unexpected": 1}, "custom_tool_call_output"),
        ])
        self.session("b", [meta("/work/REVIEW/x"), usage("r1", 50, 0, 5), call("c1", "cat ~/n.md"),
                           output("c1", "zz")])
        self.session("c", [meta(), call("c1", "cat a.md"), output("c1", "q")])
        self.session("out-of-range", [meta(stamp="2025-12-31T23:00:00Z"), usage("r1", 1, 1, 1)])
        self.session("other-loop", [meta("/elsewhere"), usage("r1", 1, 1, 1)])
        self.session("merge", [meta("/work/merge/x"), counted((10, 2, 1)), counted((25, 4, 3)), counted((25, 4, 3)),
                               counted((5, 1, 1), (7, 1, 2))])
        code, stdout, stderr = self.main("--since", "2026-01-01")
        self.assertEqual((code, stderr), (0, "loop-usage: skipped 1 malformed line\n"))
        review = stdout.split("\n\n")[1]
        self.assertEqual(review.splitlines()[:9], [
            "loop review (Herdr): 3 runs, 1 without token records",
            "  average wall minutes: 2.0",
            "  average model calls per run: 1.5",
            "  average tool calls per run: 2.0",
            "  input tokens: 450 (cached 140, uncached 310)",
            "  output tokens: 35",
            "  first model call context: average 75",
            "  peak context: average 175, maximum 300",
            "  files into context (characters):"])
        self.assertIn("1. docs/a.md 8 (alone 5 in 1 calls, with other files 3 in 1 calls)", review)
        self.assertIn("docs/b.json 3 (alone 0 in 0 calls, with other files 3 in 1 calls)", review)
        merge = stdout.split("\n\n")[0]
        self.assertIn("loop merge (Herdr): 1 runs, 0 without token records", merge)
        self.assertIn("average model calls per run: 3.0", merge)
        self.assertIn("input tokens: 32 (cached 5, uncached 27)", merge)
        self.assertIn("    none", merge)
        self.assertIn("average wall minutes: n/a", merge)

    def test_arguments_projects_and_session_folders_end_with_their_exit_codes(self):
        for arguments in (["--since"], ["--since", "2026-13-01"], ["--since", "2026-01-02", "--until", "2026-01-01"],
                          ["--since", "2026-01-01", "--since", "2026-01-01"], ["--until"], ["x"]):
            with self.subTest(arguments):
                code, _, error = self.main(*arguments)
                self.assertEqual(code, 2)
                self.assertIn("usage: loop-usage", error)
        problem = "loops must be a list of {scheduler, cwd}"
        for value in ([], {}, "x", [1], [{"scheduler": "a"}], [{"scheduler": 1, "cwd": "(?P<loop>x)"}],
                      [{"scheduler": "a", "cwd": "("}], [{"scheduler": "a", "cwd": "x"}],
                      [{"scheduler": "a", "cwd": "(?P<loop>x)", "extra": 1}]):
            with self.subTest(loops=value):
                self.project({"loops": value})
                code, _, error = self.main()
                self.assertEqual(code, 2)
                self.assertIn(problem, error)
        for content in ("{", ""):
            self.project(content)
            code, _, error = self.main()
            self.assertEqual(code, 2, content)
            self.assertIn("can't read project.json", error)
        self.project({})
        self.assertEqual(self.main(), (0, "loop-usage: project.json has no loops key; nothing to measure\n", ""))
        self.project({"loops": LOOPS})
        code, _, error = self.main()
        self.assertEqual((code, error), (1, "loop-usage: no session folder at ~/.codex/sessions\n"))
        self.session("x", [meta("/elsewhere")])
        self.assertEqual(self.main(), (0, "loop-usage: no runs of any loop in range\n", ""))
        with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": "relative"}):
            with self.assertRaises(self.script["UsageError"]):
                self.script["read_loops"]()

    def test_malformed_sessions_are_skipped_and_counted(self):
        self.session("bad", [meta(), usage("r1", 10, 0, 1)], raw="not json\n[1]\n{\"type\": \"event_msg\", \"payload\": 3}\n\n")
        self.session("empty", [])
        (self.root / ".codex/sessions/2026/01/first-bad.jsonl").write_text("oops\n")
        self.session("no-meta", [{"type": "event_msg", "payload": {"type": "task_complete"}, "timestamp": "x"}])
        self.session("bad-stamp", [meta(stamp="soon")])
        self.session("nan", [meta(), {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": "many"}}}}])
        code, stdout, stderr = self.main("--until", "2026-01-01")
        self.assertEqual(code, 0)
        self.assertIn("loop review (Herdr): 2 runs, 1 without token records", stdout)
        self.assertEqual(stderr, "loop-usage: skipped 6 malformed lines\n")
        unreadable = self.session("unreadable", [meta()])
        unreadable.chmod(0)
        self.addCleanup(unreadable.chmod, 0o644)
        self.assertEqual(self.main()[0], 0)

    @unittest.expectedFailure  # defect: a project.json holding a JSON array crashes with AttributeError (settings.expand_qa) instead of exit 2
    def test_a_project_file_that_is_not_an_object_is_a_usage_error(self):
        self.project("[]")
        code, _, error = self.main()
        self.assertEqual(code, 2)
        self.assertIn("can't read project.json", error)

    def test_value_helpers_parse_dates_commands_paths_and_cumulative_usage(self):
        s = self.script
        self.assertEqual(s["parse_date"]("2026-02-03"), datetime.date(2026, 2, 3))
        for stamp, expected in (("2026-01-01T23:30:00-02:00", datetime.date(2026, 1, 2)),
                                ("2026-01-01T00:30:00Z", datetime.date(2026, 1, 1)),
                                ("2026-01-01T00:30:00", datetime.date(2026, 1, 1)), ("nope", None), (None, None)):
            with self.subTest(stamp=stamp):
                self.assertEqual(s["session_date"](stamp), expected)
        patterns = s["read_loops"].__globals__["re"]
        self.assertEqual(s["match_loop"]("/w/Merge/x", [("S", patterns.compile("/w/(?P<loop>merge)", patterns.I))]),
                         ("merge", "S"))
        self.assertIsNone(s["match_loop"]("/w", []))
        commands = (
            ({"input": 'exec(cmd: "cat \\"a b\\".md")'}, 'cat "a b".md'),
            ({"input": "x cmd: 'cat it\\'s.md\\nq' y"}, "cat it's.md\nq"),
            ({"input": "cmd: `ls \\`x\\``"}, "ls `x`"),
            ({"input": 'cmd:"a" cmd: "b"'}, "a\nb"),
            ({"input": 'cmd: "bad \\q"'}, "bad q"),
            ({"arguments": json.dumps({"command": "git x"})}, "git x"),
            ({"arguments": json.dumps({"cmd": 4})}, json.dumps({"cmd": 4})),
            ({"arguments": json.dumps([1])}, "[1]"), ({"arguments": "plain text"}, "plain text"),
            ({"arguments": 4}, ""), ({}, ""),
        )
        for payload, expected in commands:
            with self.subTest(payload=payload):
                self.assertEqual(s["command_text"](payload), expected)
        names = (("./a.md", "/w", "/h", "a.md"), ("/w/x/a.md", "/w/", "/h", "x/a.md"), ("/h/a.md", "/w", "/h/", "~/a.md"),
                 ("/tmp/a.md", "/w", None, "<tmp>/a.md"), ("/private/var/folders/z/a.md", "/w", "/h", "<tmp>/z/a.md"),
                 ("/private/etc/a.md", "/w", "/h", "<private>/etc/a.md"), ("/Users/bob/a/b.md", "/w", "/h", "<home>/a/b.md"),
                 ("/home/bob/a.md", "/w", "/h", "<home>/a.md"), ("/Users/bob", "/w", "/h", "/Users/bob"),
                 ("lib/a.md", "/w", "/h", "lib/a.md"))
        for path, cwd, home, expected in names:
            with self.subTest(path=path):
                self.assertEqual(s["relative_name"](path, cwd, home), expected)
        self.assertEqual(s["output_size"]({"output": "abc"}), 3)
        self.assertEqual(s["output_size"]({"output": [{"text": "ab"}, {"text": 1}, 7]}), 2)
        self.assertEqual(s["output_size"]({"output": 5}), 0)
        run = s["Run"]("/w")
        self.assertEqual(s["count_call"](run, {"total_token_usage": {"input_tokens": 10, "output_tokens": 2}}),
                         (10, 0, 2))
        self.assertEqual(s["count_call"](run, {"total_token_usage": {"input_tokens": 15, "output_tokens": 2}}),
                         (5, 0, 0))
        self.assertIsNone(s["count_call"](run, {"total_token_usage": {"input_tokens": 15, "output_tokens": 2}}))
        self.assertEqual(s["count_call"](run, {"total_token_usage": {"input_tokens": 1}, "last_token_usage": {
            "input_tokens": 4}}), (4, 0, 0))
        self.assertIsNone(s["count_call"](run, None))
        self.assertIsNone(s["count_call"](run, {"total_token_usage": []}))
        self.assertEqual(s["average"]([]), "n/a")
        self.assertEqual(s["average"]([1, 2]), "1.5")


if __name__ == "__main__":
    unittest.main()
