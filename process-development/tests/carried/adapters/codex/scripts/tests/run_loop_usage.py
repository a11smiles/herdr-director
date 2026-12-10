"""Tests for ../loop-usage (the bash wrapper) and ../loop-usage.py. Each test copies whichever of the two scripts exists
into a scratch project beside a project.json it writes, points HOME at a scratch folder holding fixture session files
the test writes under .codex/sessions, and runs the wrapper through bash. No real session is read. The data is
synthetic: loops named alpha-loop and beta-loop in two configured scheduler folders.
A script that is absent is not copied, so each test fails on its own expected value, never on a missing file in setUp.
Each TestCase class covers one output of acceptance criterion 3 of #2352, named in its docstring.

Usage: python3 -I -B run_loop_usage.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
from pathlib import Path
CODEX_SCRIPTS = Path(__file__).resolve().parents[6]/"kit/adapters/codex/scripts"
SCRIPT_NAMES = ("loop-usage", "loop-usage.py")
LOOPS = [
    {"scheduler": "Fixture", "cwd": r"worktrees/loop-(?P<loop>[a-z0-9-]+)-\d{8}"},
    {"scheduler": "Director Automations", "cwd": r"\.worktrees/auto-(?P<loop>[a-z0-9-]+)-\d{8}t\d{6}"},
]
ALPHA_CWD = "/home/example/projects/example/worktrees/loop-alpha-loop-20261118-0100"
DIRECTOR_BETA = "/home/example/projects/example/.worktrees/auto-beta-loop-20261120t030000"
OTHER_CWD = "/home/example/projects/example/worktrees/feature-gamma"


def record(kind, payload, stamp):
    return json.dumps({"timestamp": stamp, "type": kind, "payload": payload})


def count_line(total, last, stamp):
    """A token_count event: the session's cumulative usage so far and the last call's usage, each (input, cached,
    output)."""
    def usage(figures):
        return {"input_tokens": figures[0], "cached_input_tokens": figures[1], "output_tokens": figures[2]}
    info = {"total_token_usage": usage(total), "last_token_usage": usage(last)}
    return record("event_msg", {"type": "token_count", "info": info}, stamp)


def token_lines(calls, stamp, records=True):
    """One token_usage_record per call (unless records is False) and, as Codex writes, a token_count event with the
    cumulative usage for the same call; counting both would double every figure."""
    lines, total = [], (0, 0, 0)
    for input_tokens, cached, output_tokens in calls:
        usage = {"input_tokens": input_tokens, "cached_input_tokens": cached, "output_tokens": output_tokens}
        if records:
            lines.append(record("token_usage_record", {"usage": usage}, stamp))
        total = tuple(a + b for a, b in zip(total, (input_tokens, cached, output_tokens)))
        lines.append(count_line(total, (input_tokens, cached, output_tokens), stamp))
    return lines


def quoted(command):
    """A cmd value as Codex writes it: a string is double-quoted (JSON escapes); a (quote, text) pair is written
    with that quote, ' or a backtick, its backslashes and quote character escaped; a (quote, text, True) triple is
    written as is, so text may hold escapes of its own such as a backslash and n."""
    if isinstance(command, tuple):
        quote, text = command[:2]
        if len(command) == 3:
            return quote + text + quote
        return quote + text.replace("\\", "\\\\").replace(quote, "\\" + quote) + quote
    return json.dumps(command)


def tool_lines(tools, stamp):
    """tools: (kind, command, output characters); kind is custom (JS wrapper) or function (JSON arguments). A custom
    call's command may be a list: one exec_command per item in the same input, as Codex writes several commands."""
    lines = []
    for number, (kind, command, size) in enumerate(tools):
        call_id = "call_%d" % number
        if kind == "custom":
            commands = command if isinstance(command, list) else [command]
            call = {"type": "custom_tool_call", "name": "exec", "call_id": call_id,
                    "input": "".join("text(await tools.exec_command({cmd:%s,max_output_tokens:1000}));\n"
                                     % quoted(each) for each in commands)}
            output = {"type": "custom_tool_call_output", "call_id": call_id,
                      "output": [{"type": "input_text", "text": "x" * size}]}
        else:
            call = {"type": "function_call", "name": "exec_command", "call_id": call_id,
                    "arguments": json.dumps({"cmd": command})}
            output = {"type": "function_call_output", "call_id": call_id, "output": "x" * size}
        lines.append(record("response_item", call, stamp))
        lines.append(record("response_item", output, stamp))
    return lines


def session_text(cwd, stamp, calls=(), tools=(), duration_ms=None, bad_lines=0, records=True, extra=()):
    lines = [record("session_meta", {"cwd": cwd, "timestamp": stamp}, stamp),
             record("event_msg", {"type": "task_started"}, stamp)]
    lines += token_lines(calls, stamp, records) + list(extra) + tool_lines(tools, stamp)
    lines += ["{this line is not json"] * bad_lines
    if duration_ms is not None:
        lines.append(record("event_msg", {"type": "task_complete", "duration_ms": duration_ms}, stamp))
    return "\n".join(lines) + "\n"


def default_sessions():
    """alpha-loop: three runs (one with no token records); beta-loop: one run; one session outside every pattern."""
    return {
        "2026/11/18/a1.jsonl": session_text(
            ALPHA_CWD, "2026-11-18T23:59:59Z", calls=[(1000, 600, 50), (2000, 1500, 70)], duration_ms=120000,
            tools=[("custom", "cat docs/a.md", 100), ("custom", "cat docs/a.md docs/b.md", 40),
                   ("function", "sleep 45", 10)]),
        "2026/11/19/a2.jsonl": session_text(
            ALPHA_CWD, "2026-11-19T23:59:59Z", calls=[(3000, 1000, 10)], duration_ms=240000, bad_lines=1,
            tools=[("function", "sed -n 1,5p docs/b.md", 60)]),
        "2026/11/19/a3.jsonl": session_text(ALPHA_CWD, "2026-11-19T00:00:00Z", duration_ms=60000),
        "2026/11/20/b1.jsonl": session_text(
            DIRECTOR_BETA, "2026-11-20T06:00:00Z", calls=[(500, 0, 5)], duration_ms=30000),
        "2026/11/20/g1.jsonl": session_text(
            OTHER_CWD, "2026-11-20T07:00:00Z", calls=[(9, 9, 9)], tools=[("custom", "cat docs/g.md", 999)]),
    }


ALPHA = """loop alpha-loop (Fixture): 3 runs, 1 without token records
  average wall minutes: 3.0
  average model calls per run: 1.5
  average tool calls per run: 2.0
  input tokens: 6000 (cached 3100, uncached 2900)
  output tokens: 130
  first model call context: average 2000
  peak context: average 2500, maximum 3000
  files into context (characters):
    1. docs/a.md 140 (alone 100 in 1 calls, with other files 40 in 1 calls)
    2. docs/b.md 100 (alone 60 in 1 calls, with other files 40 in 1 calls)
"""
BETA = """loop beta-loop (Director Automations): 1 runs, 0 without token records
  average wall minutes: 0.5
  average model calls per run: 1.0
  average tool calls per run: 0.0
  input tokens: 500 (cached 0, uncached 500)
  output tokens: 5
  first model call context: average 500
  peak context: average 500, maximum 500
  files into context (characters):
    none
"""


class Fixture(unittest.TestCase):
    """A scratch project and HOME; run(args) returns (exit code, stdout, stderr)."""

    projects = {"loops": LOOPS}

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="loop-usage-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.root = os.path.join(self.tmp, "project")
        scripts = os.path.join(self.root, ".process", "adapters", "codex", "scripts")
        os.makedirs(scripts)
        for name in SCRIPT_NAMES:
            source = os.path.join(CODEX_SCRIPTS, name)
            if os.path.exists(source):
                shutil.copy2(source, os.path.join(scripts, name))
        self.wrapper = os.path.join(scripts, "loop-usage")
        with open(os.path.join(self.root, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump(self.projects, f)
        self.sessions = os.path.join(self.home, ".codex", "sessions")
        self.write_sessions(default_sessions())

    def write_sessions(self, sessions):
        for relative, text in sessions.items():
            path = os.path.join(self.sessions, relative)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)

    def run_script(self, *args):
        env = {"HOME": self.home, "PATH": self.bin + os.pathsep + os.environ.get("PATH", os.defpath)}
        done = subprocess.run(["bash", self.wrapper] + list(args), capture_output=True, text=True, env=env)
        return done.returncode, done.stdout, done.stderr

    def block(self, out, loop):
        """The text of one loop's block of the output, from its header to the next header."""
        blocks = (part.rstrip("\n") + "\n" for part in re.split(r"(?m)^(?=loop )", out) if part)
        return next((b for b in blocks if b.startswith("loop %s " % loop)), "")

    def header_count(self, out):
        return len(re.findall(r"(?m)^loop ", out))


class RunsAndSchedulers(Fixture):
    """Criterion 3: runs, average wall minutes, model and tool calls per run, the scheduler named for each loop."""

    def test_two_loops_each_named_with_its_scheduler_and_figures(self):
        code, out, _ = self.run_script()
        self.assertEqual(code, 0)
        self.assertEqual(self.block(out, "alpha-loop"), ALPHA)
        self.assertEqual(self.block(out, "beta-loop"), BETA)

    def test_session_outside_every_pattern_is_not_counted(self):
        _, out, _ = self.run_script()
        self.assertEqual(self.header_count(out), 2)
        self.assertNotIn("feature-gamma", out)
        self.assertNotIn("docs/g.md", out)

    def test_a_loop_name_differing_only_in_case_is_one_loop_in_lower_case(self):
        self.write_sessions({
            "2026/11/21/c1.jsonl": session_text(
                "/home/example/projects/example/worktrees/loop-case-loop-20261121-0100", "2026-11-21T06:00:00Z",
                calls=[(1, 0, 1)]),
            "2026/11/21/c2.jsonl": session_text(
                "/home/example/projects/example/worktrees/loop-Case-Loop-20261121-0200", "2026-11-21T07:00:00Z",
                calls=[(1, 0, 1)])})
        _, out, _ = self.run_script("--since", "2026-11-21")
        self.assertEqual(self.header_count(out), 1)
        self.assertIn("loop case-loop (Fixture): 2 runs", out)

    def test_pane_cwd_with_a_time_suffix_is_matched_without_an_end_anchor(self):
        _, out, _ = self.run_script()
        self.assertIn("loop alpha-loop (Fixture): 3 runs", out)


class Tokens(Fixture):
    """Criterion 3: input tokens (cached and uncached), output tokens, first-call context and the peak."""

    def test_cached_uncached_and_output_tokens_are_summed_once_per_call(self):
        _, out, _ = self.run_script()
        self.assertIn("  input tokens: 6000 (cached 3100, uncached 2900)\n  output tokens: 130\n", out)

    def test_first_call_context_and_peak(self):
        _, out, _ = self.run_script()
        self.assertIn("  first model call context: average 2000\n  peak context: average 2500, maximum 3000\n", out)

    def test_a_session_with_only_token_count_events_is_measured_from_their_cumulative_growth(self):
        self.write_sessions({"2026/11/21/t1.jsonl": session_text(
            "/home/example/projects/example/worktrees/loop-count-loop-20261121-0100", "2026-11-21T06:00:00Z",
            calls=[(1000, 600, 50), (2000, 1500, 70)], records=False, duration_ms=120000)})
        _, out, _ = self.run_script("--since", "2026-11-21")
        self.assertEqual(self.block(out, "count-loop"), """loop count-loop (Fixture): 1 runs, 0 without token records
  average wall minutes: 2.0
  average model calls per run: 2.0
  average tool calls per run: 0.0
  input tokens: 3000 (cached 2100, uncached 900)
  output tokens: 120
  first model call context: average 1000
  peak context: average 2000, maximum 2000
  files into context (characters):
    none
""")

    def test_a_session_with_both_formats_is_counted_once_from_its_token_usage_records(self):
        extra = [count_line((999, 0, 9), (999, 0, 9), "2026-11-21T06:00:00Z")]
        self.write_sessions({"2026/11/21/t2.jsonl": session_text(
            "/home/example/projects/example/worktrees/loop-both-loop-20261121-0100", "2026-11-21T06:00:00Z",
            calls=[(100, 0, 1)], extra=extra)})
        _, out, _ = self.run_script("--since", "2026-11-21")
        both = self.block(out, "both-loop")
        self.assertIn("  average model calls per run: 1.0\n  average tool calls per run: 0.0\n"
                      "  input tokens: 100 (cached 0, uncached 100)\n  output tokens: 1\n", both)

    def test_token_count_growth_falls_back_to_the_last_call_when_the_total_drops_and_skips_a_zero_step(self):
        stamp = "2026-11-21T06:00:00Z"
        extra = [count_line((1000, 600, 50), (1000, 600, 50), stamp), count_line((300, 100, 10), (300, 100, 10), stamp),
                 count_line((800, 400, 30), (500, 300, 20), stamp), count_line((800, 400, 30), (0, 0, 0), stamp)]
        self.write_sessions({"2026/11/21/t3.jsonl": session_text(
            "/home/example/projects/example/worktrees/loop-drop-loop-20261121-0100", stamp, records=False,
            extra=extra)})
        _, out, _ = self.run_script("--since", "2026-11-21")
        self.assertIn("  average model calls per run: 3.0\n  average tool calls per run: 0.0\n"
                      "  input tokens: 1800 (cached 1000, uncached 800)\n  output tokens: 80\n"
                      "  first model call context: average 1000\n  peak context: average 1000, maximum 1000\n",
                      self.block(out, "drop-loop"))

    def test_token_count_growth_after_a_drop_is_measured_from_the_lower_total(self):
        stamp = "2026-11-21T06:00:00Z"
        extra = [count_line((1000, 600, 50), (1000, 600, 50), stamp), count_line((300, 100, 10), (300, 100, 10), stamp),
                 count_line((1200, 700, 60), (777, 0, 0), stamp)]
        self.write_sessions({"2026/11/21/t4.jsonl": session_text(
            "/home/example/projects/example/worktrees/loop-rise-loop-20261121-0100", stamp, records=False,
            extra=extra)})
        _, out, _ = self.run_script("--since", "2026-11-21")
        self.assertIn("  average model calls per run: 3.0\n  average tool calls per run: 0.0\n"
                      "  input tokens: 2200 (cached 1300, uncached 900)\n  output tokens: 110\n"
                      "  first model call context: average 1000\n  peak context: average 1000, maximum 1000\n",
                      self.block(out, "rise-loop"))

    def test_token_usage_records_sharing_a_response_id_count_once_and_records_without_one_count_each(self):
        stamp = "2026-11-21T06:00:00Z"

        def usage_record(response_id, figures):
            usage = {"input_tokens": figures[0], "cached_input_tokens": figures[1], "output_tokens": figures[2]}
            payload = {"usage": usage} if response_id is None else {"response_id": response_id, "usage": usage}
            return record("token_usage_record", payload, stamp)

        extra = [usage_record("resp-1", (100, 0, 1)), usage_record("resp-1", (100, 0, 1)),
                 usage_record(None, (200, 0, 2)), usage_record(None, (200, 0, 2))]
        self.write_sessions({"2026/11/21/t5.jsonl": session_text(
            "/home/example/projects/example/worktrees/loop-dedupe-loop-20261121-0100", stamp, extra=extra)})
        _, out, _ = self.run_script("--since", "2026-11-21")
        self.assertIn("  average model calls per run: 3.0\n  average tool calls per run: 0.0\n"
                      "  input tokens: 500 (cached 0, uncached 500)\n  output tokens: 5\n"
                      "  first model call context: average 100\n  peak context: average 200, maximum 200\n",
                      self.block(out, "dedupe-loop"))

    def test_the_same_response_id_in_two_sessions_counts_once_in_each(self):
        stamp = "2026-11-21T06:00:00Z"
        usage = {"input_tokens": 100, "cached_input_tokens": 0, "output_tokens": 1}
        shared = [record("token_usage_record", {"response_id": "resp-1", "usage": usage}, stamp)]
        cwd = "/home/example/projects/example/worktrees/loop-resume-loop-20261121-0100"
        self.write_sessions({"2026/11/21/t6.jsonl": session_text(cwd, stamp, extra=shared),
                             "2026/11/21/t7.jsonl": session_text(cwd, stamp, extra=shared)})
        _, out, _ = self.run_script("--since", "2026-11-21")
        resume = self.block(out, "resume-loop")
        self.assertIn("loop resume-loop (Fixture): 2 runs, 0 without token records\n", resume)
        self.assertIn("  average model calls per run: 1.0\n  average tool calls per run: 0.0\n"
                      "  input tokens: 200 (cached 0, uncached 200)\n  output tokens: 2\n", resume)

    def test_peak_is_the_largest_call_even_when_it_is_not_the_last(self):
        self.write_sessions({"2026/11/21/p1.jsonl": session_text(
            "/home/example/projects/example/worktrees/loop-peak-loop-20261121-0100", "2026-11-21T06:00:00Z",
            calls=[(500, 0, 1), (4000, 0, 1), (1000, 0, 1)])})
        _, out, _ = self.run_script("--since", "2026-11-21")
        self.assertIn("  first model call context: average 500\n  peak context: average 4000, maximum 4000\n",
                      self.block(out, "peak-loop"))


class NoTokenRecords(Fixture):
    """Criterion 3: a session with no token records is counted as a run, listed, and left out of every average."""

    def test_counted_in_runs_and_left_out_of_the_averages(self):
        _, out, _ = self.run_script()
        alpha = self.block(out, "alpha-loop")
        self.assertIn("3 runs, 1 without token records", alpha)
        self.assertIn("average model calls per run: 1.5", alpha)
        self.assertIn("average wall minutes: 3.0", alpha)

    def test_a_loop_whose_runs_all_lack_token_records_prints_n_a(self):
        self.write_sessions({"2026/11/21/z1.jsonl": session_text(
            "/home/example/projects/example/worktrees/loop-zeta-loop-20261121-0100", "2026-11-21T06:00:00Z")})
        _, out, _ = self.run_script()
        zeta = self.block(out, "zeta-loop")
        self.assertIn("1 runs, 1 without token records", zeta)
        self.assertIn("average model calls per run: n/a", zeta)
        self.assertIn("input tokens: n/a", zeta)


class MalformedLine(Fixture):
    """Criterion 3: a malformed line is skipped and counted, and the rest of its file is still read."""

    def test_skipped_counted_on_stderr_and_the_rest_of_the_file_read(self):
        _, out, err = self.run_script()
        self.assertEqual(err, "loop-usage: skipped 1 malformed line\n")
        self.assertIn("  input tokens: 6000 (cached 3100, uncached 2900)", out)

    def test_no_malformed_line_prints_nothing_on_stderr(self):
        self.write_sessions({"2026/11/19/a2.jsonl": session_text(
            ALPHA_CWD, "2026-11-19T23:59:59Z", calls=[(3000, 1000, 10)], duration_ms=240000)})
        _, _, err = self.run_script()
        self.assertEqual(err, "")

    def test_an_empty_session_file_is_skipped_and_counted_like_a_malformed_line(self):
        self.write_sessions({"2026/11/18/empty.jsonl": ""})
        code, out, err = self.run_script()
        self.assertEqual((code, err), (0, "loop-usage: skipped 2 malformed lines\n"))
        self.assertEqual(self.block(out, "alpha-loop"), ALPHA)

    def test_a_token_record_with_a_non_numeric_value_is_skipped_and_counted(self):
        bad = json.dumps({"timestamp": "2026-11-19T12:00:00Z", "type": "token_usage_record",
                          "payload": {"usage": {"input_tokens": "abc", "cached_input_tokens": 0}}})
        path = os.path.join(self.sessions, "2026/11/19/a2.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(bad + "\n")
        code, out, err = self.run_script()
        self.assertEqual((code, err), (0, "loop-usage: skipped 2 malformed lines\n"))
        self.assertEqual(self.block(out, "alpha-loop"), ALPHA)


class DateBounds(Fixture):
    """Criterion 3: --since and --until bound the runs, both days included, by each session's own start date (UTC)."""

    def test_since_includes_its_own_day_from_midnight(self):
        _, out, _ = self.run_script("--since", "2026-11-19")
        self.assertIn("loop alpha-loop (Fixture): 2 runs, 1 without token records", out)
        self.assertIn("loop beta-loop", out)

    def test_until_includes_its_own_day_to_the_last_second(self):
        _, out, _ = self.run_script("--until", "2026-11-19")
        self.assertIn("loop alpha-loop (Fixture): 3 runs", out)
        self.assertNotIn("beta-loop", out)

    def test_both_bounds(self):
        _, out, _ = self.run_script("--since", "2026-11-19", "--until", "2026-11-19")
        self.assertIn("loop alpha-loop (Fixture): 2 runs, 1 without token records", out)
        self.assertNotIn("beta-loop", out)

    def test_a_bad_date_is_refused_with_usage(self):
        code, out, err = self.run_script("--since", "19-11-2026")
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith("usage: loop-usage"), err)

    def test_since_later_than_until_is_refused_with_usage(self):
        code, out, err = self.run_script("--since", "2026-11-19", "--until", "2026-11-18")
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith("usage: loop-usage"), err)

    def test_a_timestamp_with_an_offset_is_dated_in_utc(self):
        self.write_sessions({"2026/11/17/o1.jsonl": session_text(
            "/home/example/projects/example/worktrees/loop-offset-loop-20261117-2330", "2026-11-17T23:30:00-05:00",
            calls=[(1, 0, 1)])})
        _, out, _ = self.run_script("--since", "2026-11-18", "--until", "2026-11-18")
        self.assertIn("loop offset-loop (Fixture): 1 runs", out)
        _, out, _ = self.run_script("--until", "2026-11-17")
        self.assertNotIn("offset-loop", out)


class FilesIntoContext(Fixture):
    """Criterion 3: the 15 files that put the most text into context, by the characters of every call that names
    them, alone and with other files, each figure measured and never shared out."""

    def one_run(self, name, tools):
        self.write_sessions({"2026/11/21/%s.jsonl" % name: session_text(
            "/home/example/projects/example/worktrees/loop-%s-20261121-0100" % name, "2026-11-21T06:00:00Z",
            calls=[(1, 0, 1)], tools=tools)})
        _, out, _ = self.run_script("--since", "2026-11-21")
        return self.block(out, name).splitlines()

    def test_fifteen_largest_in_descending_order(self):
        lines = self.one_run("files-loop", [("custom", "cat docs/f%02d.md" % n, 10 * n) for n in range(1, 17)])
        self.assertIn("  files into context (characters):", lines)
        shown = lines[lines.index("  files into context (characters):") + 1:]
        self.assertEqual(shown, ["    %d. docs/f%02d.md %d (alone %d in 1 calls, with other files 0 in 0 calls)"
                                 % (rank, 17 - rank, 10 * (17 - rank), 10 * (17 - rank)) for rank in range(1, 16)])

    def test_a_command_naming_two_files_shows_both_figures_for_each_file(self):
        _, out, _ = self.run_script()
        self.assertIn("    1. docs/a.md 140 (alone 100 in 1 calls, with other files 40 in 1 calls)\n"
                      "    2. docs/b.md 100 (alone 60 in 1 calls, with other files 40 in 1 calls)\n", out)

    def test_files_are_ranked_by_the_sum_of_both_figures(self):
        lines = self.one_run("sum-loop", [("custom", "cat docs/r.md", 100), ("custom", "cat docs/q.md", 10),
                                          ("custom", "cat docs/q.md docs/s.md", 200)])
        self.assertEqual(lines[-3:], [
            "    1. docs/q.md 210 (alone 10 in 1 calls, with other files 200 in 1 calls)",
            "    2. docs/s.md 200 (alone 0 in 0 calls, with other files 200 in 1 calls)",
            "    3. docs/r.md 100 (alone 100 in 1 calls, with other files 0 in 0 calls)"])

    def test_a_path_under_the_session_folder_is_shown_relative_to_it(self):
        lines = self.one_run("rel-loop", [("function", "cat /home/example/projects/example/worktrees/"
                                           "loop-rel-loop-20261121-0100/.process/x.md", 25)])
        self.assertEqual(lines[-1], "    1. .process/x.md 25 (alone 25 in 1 calls, with other files 0 in 0 calls)")

    def test_a_path_under_home_is_shown_as_tilde_and_a_temporary_or_other_user_path_has_no_local_prefix(self):
        lines = self.one_run("path-loop", [
            ("function", "cat %s/.agents/skills/x/SKILL.md" % self.home, 50),
            ("function", "cat /tmp/example-run/batch.json", 40),
            ("function", "cat /private/tmp/example-run/list.json", 30),
            ("function", "cat /Users/someone/notes/a.md", 20),
            ("function", "cat /usr/share/doc/b.md", 10),
            ("function", "cat /private/var/folders/ab/T/x.json", 8),
            ("function", "cat /var/folders/cd/T/y.json", 6),
            ("function", "cat /private/etc/hosts.txt", 4),
            ("function", "cat /home/colleague/notes/h.md", 2)])
        self.assertEqual([line.split(" (")[0] for line in lines[-9:]], [
            "    1. ~/.agents/skills/x/SKILL.md 50", "    2. <tmp>/example-run/batch.json 40",
            "    3. <tmp>/example-run/list.json 30", "    4. <home>/notes/a.md 20", "    5. /usr/share/doc/b.md 10",
            "    6. <tmp>/ab/T/x.json 8", "    7. <tmp>/cd/T/y.json 6", "    8. <private>/etc/hosts.txt 4",
            "    9. <home>/notes/h.md 2"])
        self.assertEqual([p for p in ("/Users/", "/home/", "/private/", "/tmp/", "/var/folders/")
                          if p in "\n".join(lines)], [])

    def test_a_file_named_only_in_a_backtick_command_beside_a_double_quoted_one_is_credited(self):
        lines = self.one_run("quote-loop", [("custom", ["date", ("`", "cat q/only-in-backtick.md")], 70)])
        self.assertEqual(lines[-1], "    1. q/only-in-backtick.md 70 (alone 70 in 1 calls, with other files 0 in 0 calls)")

    def test_a_file_named_in_a_single_quoted_command_is_credited(self):
        lines = self.one_run("single-loop", [("custom", ["date", ("'", "cat q/single.md")], 60),
                                             ("custom", [("'", "cat q/lone.md")], 20)])
        self.assertEqual(lines[-2:], [
            "    1. q/single.md 60 (alone 60 in 1 calls, with other files 0 in 0 calls)",
            "    2. q/lone.md 20 (alone 20 in 1 calls, with other files 0 in 0 calls)"])

    def test_a_backslash_n_escape_directly_before_a_path_in_a_backtick_command_is_decoded(self):
        lines = self.one_run("newline-bt-loop", [("custom", [("`", "cat q/a.md\\nq/b.md", True)], 40)])
        self.assertEqual(lines[-2:], [
            "    1. q/a.md 40 (alone 0 in 0 calls, with other files 40 in 1 calls)",
            "    2. q/b.md 40 (alone 0 in 0 calls, with other files 40 in 1 calls)"])

    def test_a_backslash_n_escape_directly_before_a_path_in_a_single_quoted_command_is_decoded(self):
        lines = self.one_run("newline-sq-loop", [("custom", ["date", ("'", "cat q/c.md\\nq/d.md", True)], 30)])
        self.assertEqual(lines[-2:], [
            "    1. q/c.md 30 (alone 0 in 0 calls, with other files 30 in 1 calls)",
            "    2. q/d.md 30 (alone 0 in 0 calls, with other files 30 in 1 calls)"])

    def test_escaped_quote_characters_inside_a_command_do_not_end_it(self):
        lines = self.one_run("escape-loop", [
            ("custom", [("`", "echo `date`; cat q/after-backtick.md")], 50),
            ("custom", [("'", "echo 'it'; cat q/after-single.md")], 40),
            ("custom", ['echo "x"; cat q/after-double.md'], 30)])
        self.assertEqual(lines[-3:], [
            "    1. q/after-backtick.md 50 (alone 50 in 1 calls, with other files 0 in 0 calls)",
            "    2. q/after-single.md 40 (alone 40 in 1 calls, with other files 0 in 0 calls)",
            "    3. q/after-double.md 30 (alone 30 in 1 calls, with other files 0 in 0 calls)"])

    def test_a_file_named_only_in_a_later_command_of_one_call_is_credited(self):
        lines = self.one_run("multi-loop", [("custom", ["date", "cat docs/m.md"], 70),
                                            ("custom", ["cat docs/n.md", "cat docs/o.md"], 30)])
        self.assertEqual(lines[-3:], [
            "    1. docs/m.md 70 (alone 70 in 1 calls, with other files 0 in 0 calls)",
            "    2. docs/n.md 30 (alone 0 in 0 calls, with other files 30 in 1 calls)",
            "    3. docs/o.md 30 (alone 0 in 0 calls, with other files 30 in 1 calls)"])


class ProjectAndSessionFolder(Fixture):
    """Criterion 3: the loops key names the loops; the session folder is only read."""

    def test_no_loops_key_prints_one_line_and_exits_zero(self):
        with open(os.path.join(self.root, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "example"}, f)
        code, out, err = self.run_script()
        self.assertEqual((code, out.count("\n"), err), (0, 1, ""))
        self.assertIn("no loops key", out)

    def test_a_missing_session_folder_is_said_on_stderr_with_exit_one(self):
        shutil.rmtree(os.path.join(self.home, ".codex"))
        code, out, err = self.run_script()
        self.assertEqual((code, out, err), (1, "", "loop-usage: no session folder at ~/.codex/sessions\n"))

    def test_session_files_are_unchanged_after_a_run(self):
        def snapshot():
            found = {}
            for folder, _, names in os.walk(self.sessions):
                for name in names:
                    path = os.path.join(folder, name)
                    with open(path, "rb") as f:
                        found[path] = (f.read(), os.stat(path).st_mtime_ns)
            return found
        before = snapshot()
        code, out, _ = self.run_script()
        self.assertEqual((code, self.header_count(out)), (0, 2))
        self.assertEqual(snapshot(), before)


if __name__ == "__main__":
    unittest.main()
