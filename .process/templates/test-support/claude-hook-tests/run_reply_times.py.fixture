"""Tests for ../reply-times.py, the Stop hook core that refuses a stop when the architect's text this turn holds an
"about HH:MM" time (#465, T10, T11). check() reports a match and main() prints the refusal; what check decides runs in
process, and main's output also runs through ../launch.sh, as settings.json does, and as the core alone. Each run sets
CLAUDE_PROJECT_DIR to a fresh temporary directory, never the live repository, and every transcript is synthetic, in the
shape of a real one: assistant text and tool_use on separate lines, a tool_result as a user line with the turn's
promptId. Each TestCase class covers one function of reply-times.py (or the launcher), named in its docstring. Tests
labeled "mutation-red" pass against the red stub, whose read_input, has_time and earlier_texts are already real. The
temp folder, run_raw, the line builders and the time lists are run_message_times.py's (N1 a).

Usage: python3 -I -B run_reply_times.py
"""
import collections
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import unittest
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
hooks = os.path.dirname(here)
launch = os.path.join(hooks, "launch.sh")
core_path = os.path.join(hooks, "reply-times.py")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("run_message_times", os.path.join(here, "run_message_times.py"))
run_message_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_message_times)

ROOT = Path(__file__).resolve().parents[5]
# The one rule on agreement openings and minimal replies (#2315), in CLAUDE.md and AGENTS.md alike.
RULE_OPENING = 'Never open a reply with agreement or affirmation ("You\'re right.", "You\'re correct.", "Good point.").'
RULE_SCOPE = "Answer only what is asked, keep output minimal,"
RULE_AUDIENCE = "and tell the product owner only when direction is needed or a question is asked."
RULE_RESULT = "A reply that needs no direction and answers no question holds only the result."
TARGET = [launch, "reply-times", "open"]
CORE = [sys.executable, "-I", "-B", core_path]
TIMEOUT = 15
VARIABLE = "REPLY_TIMES_DEADLINE_SECONDS"
SKIP = '{"systemMessage": "reply-times hook failed; check skipped"}\n'
REFUSAL = ('{"decision": "block", "reason": "Your text this turn holds an \'about HH:MM\' time. Send a correction: a '
           "time that has passed is 'received by HH:MM:SS EST' from a `date '+%H:%M:%S %Z'` call made alone, and an "
           "expected time is labeled, such as 'T5 QA round 1 back estimate 12:35 to 12:45'.\"}\n")
AGREEMENT_REFUSAL = ('{"decision": "block", "reason": "Your reply opens with \\"You\'re right\\". Send a correction that '
                     'opens with the answer or the action, never agreement or affirmation."}\n')
TIME = "about 14:20"
FENCED = "```\nabout 14:20\n```"
PROMPT_ID = "11111111-1111-4111-8111-111111111111"
OLDER_ID = "00000000-0000-4000-8000-000000000001"
MISSING = run_message_times.MISSING
BLOCK_LIST = run_message_times.BLOCK_LIST
PASS_LIST = run_message_times.PASS_LIST
# Route 5's values of last_assistant_message: it counts as empty, so a time in a list isn't read.
NOT_A_MESSAGE = (("absent", MISSING), ("empty", ""), ("null", None), ("number", 7), ("list", [TIME]))
Result = collections.namedtuple("Result", "code out err")


def stop(**fields):
    """A Stop hook input with clean values and no transcript on disk; a keyword replaces a field, and MISSING leaves it
    out."""
    return run_message_times.dict_with({
        "session_id": run_message_times.SESSION, "transcript_path": "/synthetic/transcript.jsonl", "cwd": "/synthetic",
        "prompt_id": PROMPT_ID, "permission_mode": "default", "agent_type": "application-architect",
        "effort": {"level": "medium"}, "hook_event_name": "Stop", "stop_hook_active": False,
        "last_assistant_message": "done", "background_tasks": [], "session_crons": []}, fields)


def prompt(text="go", prompt_id=PROMPT_ID, **fields):
    """A user line with the turn's promptId; a keyword replaces a field."""
    return run_message_times.dict_with({"parentUuid": "u0", "isSidechain": False, "promptId": prompt_id, "type": "user",
                                        "message": {"role": "user", "content": text}, "uuid": "u1",
                                        "sessionId": run_message_times.SESSION}, fields)


def said(*items, **fields):
    """An assistant line; a string item is a text block and anything else is the block itself. A keyword replaces a
    field, and MISSING leaves it out."""
    blocks = [{"type": "text", "text": item} if isinstance(item, str) else item for item in items]
    return run_message_times.assistant("msg_said", *blocks, **fields)


def tool_call():
    """An assistant line holding only a tool_use."""
    return run_message_times.assistant("msg_said", run_message_times.bash("toolu_read"))


def tool_result(prompt_id=PROMPT_ID):
    """A tool_result as a user line with the turn's promptId, its content holding a time."""
    block = {"tool_use_id": "toolu_read", "type": "tool_result", "content": TIME}
    return run_message_times.result("toolu_read", promptId=prompt_id, message={"role": "user", "content": [block]})


def feedback():
    """The isMeta user line that follows a refusal."""
    return prompt("Stop hook feedback:\n" + TIME, isMeta=True)


def core(**environ):
    """../reply-times.py as a new module object with exactly environ as os.environ while it loads; it runs nothing at
    import."""
    spec = importlib.util.spec_from_file_location("reply_times_under_test", core_path)
    module = importlib.util.module_from_spec(spec)
    with unittest.mock.patch.dict(os.environ, environ, clear=True):
        spec.loader.exec_module(module)
    return module


class HookCase(run_message_times.HookCase):
    hook = launch
    prefix = "reply-times-tests-"
    Result = Result
    message = ""

    def setUp(self):
        super().setUp()
        self.core = core()

    def turn(self, *lines, **fields):
        """A Stop input on a new transcript holding lines; a keyword replaces a field."""
        return stop(transcript_path=self.write_transcript(list(lines)), **fields)

    def run_hook(self, request, env=None, target=None):
        """A run of target (by default launch.sh) on request, a Stop input or stdin bytes."""
        data = request if isinstance(request, bytes) else json.dumps(request).encode("utf-8")
        return self.run_raw(data, env=env, target=target or TARGET, timeout=TIMEOUT)

    def folder(self):
        """A new folder in the temp folder; its path."""
        path = os.path.join(self.tmp, "folder")
        os.mkdir(path)
        return path

    def unreadable(self):
        """A mode 000 transcript; its path."""
        path = self.write_transcript([prompt(), said("done")])
        os.chmod(path, 0)
        return path

    def expired(self):
        """self.env with a deadline that has passed by the time the transcript is parsed."""
        return dict(self.env, **{VARIABLE: "0"})


class ReadInputTests(HookCase):
    """read_input: route 1 (stdin isn't a JSON object) and route 2 (the event isn't exactly Stop) give None (S465-3)."""

    def read(self, data):
        with unittest.mock.patch.object(self.core.sys, "stdin", io.TextIOWrapper(io.BytesIO(data))):
            return self.core.read_input()

    def test_stdin_that_is_not_a_json_object_gives_none(self):
        # Mutation-red: M17.
        rows = (("not JSON", b"about 14:20"), ("empty", b""), ("bad UTF-8", b'{"hook_event_name": "\xff"}'),
                ("array", b"[1]"), ("string", b'"Stop"'), ("null", b"null"), ("number", b"0"))
        for name, data in rows:
            with self.subTest(row=name):
                self.assertIsNone(self.read(data))

    def test_another_event_gives_none(self):
        # Mutation-red: M18.
        for name in ("SubagentStop", "StopFailure", "stop", "Stop ", "", None, 0, ["Stop"], MISSING):
            with self.subTest(event=repr(name)):
                self.assertIsNone(self.read(json.dumps(stop(hook_event_name=name)).encode("utf-8")))

    def test_a_stop_object_comes_back_whole(self):
        # Mutation-red: a read_input that always gives None.
        self.assertEqual(self.read(json.dumps(stop()).encode("utf-8")), stop())


class HasTimeTests(HookCase):
    """has_time, seen through check: the core's result follows the library's pattern and fence rule, and it defines
    neither (criterion c, S465-5)."""

    def test_the_result_follows_the_library_pattern(self):
        with unittest.mock.patch.object(self.core.times, "PATTERN", re.compile("zebra")):
            self.assertTrue(self.core.check(stop(last_assistant_message="zebra")))
            self.assertFalse(self.core.check(stop(last_assistant_message=TIME)))

    def test_the_result_follows_the_library_fence_rule(self):
        rows = (("adds a time", TIME, "clean", True), ("removes it", "clean", TIME, False))
        for name, returned, text, expected in rows:
            with self.subTest(row=name):
                with unittest.mock.patch.object(self.core.times, "unfenced", return_value=returned) as unfenced:
                    self.assertEqual(self.core.check(stop(last_assistant_message=text)), expected)
                unfenced.assert_called_once_with(text)

    def test_the_core_defines_no_pattern_or_fence_rule(self):
        # Mutation-red: an `import re` in the core.
        for name in ("re", "PATTERN", "FENCE", "unfenced"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(self.core, name))
        self.assertEqual(self.core.times.__file__, os.path.join(os.path.realpath(hooks), "lib", "times.py"))


class TurnTextsTests(HookCase):
    """turn_texts: where the current turn starts and ends, and which blocks count (criterion d, S465-1)."""

    def test_the_turn_runs_from_the_first_line_with_the_id_to_the_end(self):
        rows = (("every text in order", [prompt(), said("a"), tool_call(), tool_result(), said("b")], ["a", "b"]),
                ("an older turn before it", [prompt("x", OLDER_ID), said("older"), prompt(), said("a")], ["a"]),
                ("the start is any line with the id", [said("older"), tool_result(), said("a")], ["a"]),
                ("another id after the start", [prompt(), said("a"), prompt("x", OLDER_ID), said("b")], ["a", "b"]),
                ("no id after the start", [prompt(), said("a"), {"type": "system"}, said("b")], ["a", "b"]),
                ("stop feedback in the turn", [prompt(), said("a"), feedback(), said("b")], ["a", "b"]),
                ("a compact summary in the turn",
                 [prompt(), said("a"), prompt("summary", isCompactSummary=True), said("b")], ["a", "b"]))
        for name, lines, expected in rows:
            with self.subTest(row=name):
                self.assertEqual(self.core.turn_texts(lines, PROMPT_ID), expected)

    def test_only_text_blocks_of_main_session_assistant_lines_count(self):
        counted = (("isSidechain false", said("a", isSidechain=False)),
                   ("isSidechain absent", said("a", isSidechain=MISSING)),
                   ("isSidechain not exactly true", said("a", isSidechain=1)),
                   ("among other blocks", said({"type": "thinking", "thinking": "x"}, "a")))
        for name, line in counted:
            with self.subTest(row=name):
                self.assertEqual(self.core.turn_texts([prompt(), line], PROMPT_ID), ["a"])
        ignored = (("user prompt, string", prompt(TIME)),
                   ("user prompt, list", prompt([{"type": "text", "text": TIME}])),
                   ("tool_result", tool_result()), ("stop feedback", feedback()),
                   ("sidechain", said(TIME, isSidechain=True)),
                   ("another line type", dict(said(TIME), type="system")),
                   ("Assistant", dict(said(TIME), type="Assistant")),
                   ("no type", run_message_times.dict_with(said(TIME), {"type": MISSING})),
                   ("thinking", said({"type": "thinking", "text": TIME, "thinking": TIME})),
                   ("tool_use", said({"type": "tool_use", "name": "Bash", "input": {"text": TIME}, "text": TIME})),
                   ("Text", said({"type": "Text", "text": TIME})),
                   ("no message", {"type": "assistant"}), ("message a string", {"type": "assistant", "message": TIME}),
                   ("content a string", {"type": "assistant", "message": {"content": TIME}}),
                   ("a block that isn't an object", said(7, None, [TIME])), ("no text", said({"type": "text"})),
                   ("text not a string", said({"type": "text", "text": 5})))
        for name, line in ignored:
            with self.subTest(row=name):
                self.assertEqual(self.core.turn_texts([prompt(), line], PROMPT_ID), [])

    def test_no_line_with_the_id_gives_nothing(self):
        # Mutation-red: M6 and M7.
        rows = (("no lines", []), ("the turn start unwritten", [prompt("x", OLDER_ID), said(TIME)]),
                ("text with no id at all", [said(TIME)]))
        for name, lines in rows:
            with self.subTest(row=name):
                self.assertEqual(self.core.turn_texts(lines, PROMPT_ID), [])


class EarlierTextsTests(HookCase):
    """earlier_texts: routes 6 and 7 give nothing, a read error exits 1, and it reads once and never waits (S465-2,
    S465-3)."""

    def read(self, payload):
        """earlier_texts(payload), failing on a second open or any sleep; (its value, each file it opened)."""
        files = []

        def recording(path, os_module):
            opened = hookio_open(path, os_module)
            files.append(opened[0])
            return opened

        hookio_open = self.core.hookio.open_regular
        with unittest.mock.patch.object(self.core.hookio, "open_regular", side_effect=recording) as opens:
            with unittest.mock.patch.object(self.core.time, "sleep", side_effect=AssertionError("slept")):
                value = self.core.earlier_texts(payload)
        self.assertLessEqual(opens.call_count, 1)
        return value, files

    def test_the_turn_text_comes_from_the_transcript_in_one_read(self):
        path = self.write_transcript(run_message_times.jsonl([prompt(), said("a"), tool_result()]) + b"{not json\n"
                                     + run_message_times.jsonl([said("b")]))
        with self.subTest(row="the id is found"):
            value, files = self.read(stop(transcript_path=path))
            self.assertEqual(value, ["a", "b"])
            self.assertEqual([file.closed for file in files], [True])
        with self.subTest(row="the id isn't found: no retry"):
            self.assertEqual(self.read(stop(transcript_path=path, prompt_id=OLDER_ID))[0], [])

    def test_an_id_or_path_it_cannot_use_gives_nothing(self):
        # Mutation-red: M12, M19 and M20. The transcript's line has no promptId, which a None prompt_id would match.
        transcript = self.write_transcript([said(TIME)])
        rows = (("prompt_id missing", {"transcript_path": transcript, "prompt_id": MISSING}),
                ("prompt_id null", {"transcript_path": transcript, "prompt_id": None}),
                ("prompt_id a number", {"transcript_path": transcript, "prompt_id": 5}),
                ("route 6 before route 8", {"transcript_path": self.folder(), "prompt_id": MISSING}),
                ("path missing", {"transcript_path": MISSING}), ("path null", {"transcript_path": None}),
                ("path a number", {"transcript_path": 5}),
                ("a served call", {"transcript_path": "", "prompt_id": MISSING}),
                ("path empty", {"transcript_path": ""}),
                ("file absent", {"transcript_path": os.path.join(self.tmp, "nothing.jsonl")}))
        for name, fields in rows:
            with self.subTest(row=name):
                self.assertEqual(self.read(stop(**fields))[0], [])

    def test_a_read_error_exits_1(self):
        # Mutation-red: drop the `tail is None` guard. A read error can only be made in process.
        with unittest.mock.patch.object(self.core.hookio, "tail_lines", return_value=None):
            with self.assertRaises(SystemExit) as stopped:
                self.core.earlier_texts(self.turn(prompt(), said("a")))
        self.assertEqual(stopped.exception.code, 1)


class CheckTests(HookCase):
    """check: criteria (a), (b), (d) and routes 4, 5, 9 and 10, and the final message before the transcript (S465-4).
    Each row's expected value is a literal."""

    def test_a_time_outside_fenced_lines_matches(self):
        final = [("final: " + repr(text), stop(last_assistant_message=text)) for text in BLOCK_LIST]
        earlier = [("earlier: " + repr(text), self.turn(prompt(), said(text), tool_call(), tool_result(), said("done")))
                   for text in BLOCK_LIST]
        rows = final + earlier + [
            ("final, unterminated fence", stop(last_assistant_message="```\nabout 14:20")),
            ("earlier, unterminated fence", self.turn(prompt(), said("```\nabout 14:20"))),
            ("a fence isn't joined across texts", self.turn(prompt(), said("```"), said(TIME), said("```"))),
            ("the final message opens no fence for earlier text",
             self.turn(prompt(), said(TIME), last_assistant_message="```\nclean\n```")),
            ("text before a tool call, with stop feedback after",
             self.turn(prompt(), said(TIME), tool_call(), tool_result(), feedback(), said("done"))),
            ("before a compact summary", self.turn(prompt(), said(TIME), prompt("summary", isCompactSummary=True),
                                                   said("done"))),
            ("the newest lines unwritten", self.turn(prompt(), said(TIME), tool_call())),
            ("a bad line in the turn", stop(transcript_path=self.write_transcript(
                run_message_times.jsonl([prompt()]) + b"{not json\n" + run_message_times.jsonl([said(TIME)]))))]
        rows += [("final %r, earlier match" % (name,), self.turn(prompt(), said(TIME), last_assistant_message=value))
                 for name, value in NOT_A_MESSAGE]
        for name, request in rows:
            with self.subTest(row=name):
                self.assertIs(self.core.check(request), True)

    def test_text_without_a_time_does_not_match(self):
        # Mutation-red: a check that always returns True (the stub returns False); M1, M6, M7 and M9.
        final = [("final: " + repr(text), stop(last_assistant_message=text)) for text in PASS_LIST]
        earlier = [("earlier: " + repr(text), self.turn(prompt(), said(text), tool_call(), tool_result(), said("done")))
                   for text in PASS_LIST]
        rows = final + earlier + [
            ("final fenced", stop(last_assistant_message=FENCED)),
            ("earlier fenced", self.turn(prompt(), said(FENCED), said("done"))),
            ("the older turn has a time", self.turn(prompt("x", OLDER_ID), said(TIME), prompt(), said("done"))),
            ("the turn start unwritten", self.turn(prompt("x", OLDER_ID), said(TIME))),
            ("a time in the user's prompt", self.turn(prompt(TIME), said("done"))),
            ("a time in a tool result", self.turn(prompt(), tool_call(), tool_result(), said("done"))),
            ("a time in stop feedback", self.turn(prompt(), feedback(), said("done"))),
            ("a time in a field never read", stop(
                background_tasks=[{"id": "t", "type": "shell", "status": "running", "description": TIME}],
                session_crons=[{"id": "c", "schedule": "0 9 * * *", "recurring": True, "prompt": TIME}],
                permission_mode=TIME, agent_type=TIME, effort={"level": TIME}, cwd=TIME, session_id=TIME))]
        rows += [("final %r" % (name,), stop(last_assistant_message=value)) for name, value in NOT_A_MESSAGE]
        for name, request in rows:
            with self.subTest(row=name):
                self.assertIs(self.core.check(request), False)

    def test_a_final_match_never_reads_the_transcript(self):
        late = core(**{VARIABLE: "0"})
        rows = (("a folder", self.core, self.folder()), ("mode 000", self.core, self.unreadable()),
                ("past the deadline", late, self.write_transcript([prompt(), said("done")])))
        for name, module, path in rows:
            with self.subTest(row=name):
                with unittest.mock.patch.object(module.hookio, "open_regular") as opens:
                    self.assertIs(module.check(stop(last_assistant_message=TIME, transcript_path=path)), True)
                opens.assert_not_called()


class MainTests(HookCase):
    """main: a match refuses with one exact line (D1 A, S465-6), a stop_hook_active stop is allowed at once (TD-5), and
    every other route but a failure exits 0 silently (S465-3). Every row asserts exit 0 (TD-6)."""

    def test_a_match_refuses_with_one_exact_line(self):
        rows = (("final match", stop(last_assistant_message=TIME), None),
                ("earlier match", self.turn(prompt(), said(TIME)), None),
                ("final match past the deadline", self.turn(prompt(), last_assistant_message=TIME), self.expired()),
                ("final match over a folder", stop(last_assistant_message=TIME, transcript_path=self.folder()), None))
        for name, request, env in rows:
            for run, target in (("launch.sh", TARGET), ("core", CORE)):
                with self.subTest(row=name, run=run):
                    self.assertEqual(self.run_hook(request, env=env, target=target), (0, REFUSAL, ""))

    def test_every_route_but_a_match_or_a_failure_prints_nothing(self):
        # M17, M18, M24, M25, M29 to M31 and the `payload is None` guard dropped each fail here. The events' folder, and
        # the active rows' folder and deadline, would fail the check if it ran.
        folder = self.folder()
        rows = [("no match", stop(), None), ("earlier, no match", self.turn(prompt(), said("a")), None),
                ("transcript absent", stop(transcript_path=os.path.join(self.tmp, "nothing.jsonl")), None),
                ("transcript_path empty", stop(transcript_path=""), None),
                ("a served call", stop(transcript_path="", prompt_id=MISSING), None),
                ("not JSON", b"about 14:20", None), ("empty", b"", None), ("array", b"[1]", None),
                ("bad UTF-8", b"\xff{}", None),
                ("active, final match", stop(stop_hook_active=True, last_assistant_message=TIME), None),
                ("active, earlier match, after stop feedback",
                 self.turn(prompt(), said(TIME), feedback(), said("corrected"), stop_hook_active=True), None),
                ("active, no match", stop(stop_hook_active=True), None),
                ("active, a folder", stop(stop_hook_active=True, transcript_path=folder), None),
                ("active, past the deadline", self.turn(prompt(), said("a"), stop_hook_active=True), self.expired())]
        rows += [(repr(name), stop(hook_event_name=name, transcript_path=folder), None)
                 for name in ("SubagentStop", "StopFailure", MISSING)]
        for name, request, env in rows:
            for run, target in (("launch.sh", TARGET), ("core", CORE)):
                with self.subTest(row=name, run=run):
                    self.assert_passed(self.run_hook(request, env=env, target=target))

    def test_one_run_reads_the_transcript_at_most_once_and_never_waits(self):
        # Mutation-red, but for the active row: a sleep or a second read in check or main (S465-2), and Q14, Q15 and
        # Q35: a read through open or os.open, which open_regular's count alone wouldn't see.
        path = self.write_transcript([prompt(), said("a")])
        rows = (("a final match", TIME, PROMPT_ID, False, 0), ("the id is found", "done", PROMPT_ID, False, 1),
                ("the id isn't found: no retry", "done", OLDER_ID, False, 1),
                ("active: no read", "done", PROMPT_ID, True, 0))
        for name, final, prompt_id, active, reads in rows:
            with self.subTest(row=name):
                data = json.dumps(stop(transcript_path=path, prompt_id=prompt_id, last_assistant_message=final,
                                       stop_hook_active=active))
                with unittest.mock.patch.object(self.core.sys, "stdin", io.TextIOWrapper(io.BytesIO(data.encode()))):
                    with unittest.mock.patch.object(self.core.sys, "stdout", io.StringIO()):
                        with unittest.mock.patch.object(self.core.os, "open", wraps=self.core.os.open) as opens:
                            with unittest.mock.patch("builtins.open", wraps=open) as plain_opens:
                                with unittest.mock.patch.object(self.core.time, "sleep",
                                                                side_effect=AssertionError("slept")):
                                    self.core.main()
                self.assertEqual(opens.call_count + plain_opens.call_count, reads)


class BootstrapTests(HookCase):
    """The library bootstrap: it finds the library beside the core's real path and writes no bytecode."""

    def test_a_core_run_through_a_symlink_finds_the_library(self):
        # Mutation-red: abspath for realpath.
        link = os.path.join(self.tmp, "link.py")
        os.symlink(core_path, link)
        self.assert_passed(self.run_hook(stop(), target=[sys.executable, "-I", "-B", link]))

    def test_a_run_without_b_writes_no_bytecode(self):
        # Mutation-red: delete `sys.dont_write_bytecode = True`. launch.sh passes -B, so only this run can see it.
        cache = os.path.join(self.tmp, "cache")
        command = [sys.executable, "-I", "-X", "pycache_prefix=" + cache, core_path]
        self.assert_passed(self.run_hook(stop(), target=command))
        self.assertTrue(os.path.isdir(cache))  # the interpreter's own imports wrote there, so the prefix was honored
        self.assertFalse(os.path.exists(cache + os.path.realpath(hooks)))


class LauncherTests(HookCase):
    """launch.sh reply-times open: a failure is exit 1 with no output from the core, never exit 2 and never its own
    systemMessage, and launch.sh turns it into one line (route 8, S465-4)."""

    def test_a_failure_exits_1_and_launch_sh_prints_the_skip_line(self):
        fifo = os.path.join(self.tmp, "fifo")
        os.mkfifo(fifo)
        link = os.path.join(self.tmp, "link.jsonl")
        os.symlink(self.write_transcript([prompt(), said("done")]), link)
        rows = (("a folder", self.folder(), None), ("a symlink", link, None), ("a FIFO", fifo, None),
                ("mode 000", self.unreadable(), None),
                ("under a regular file", os.path.join(self.write_transcript([prompt()]), "x.jsonl"), None),
                ("past the deadline", self.write_transcript([prompt(), said("done")]), self.expired()))
        for name, path, env in rows:
            request = stop(transcript_path=path)
            with self.subTest(row=name, run="core"):
                # Code and stdout only: S465-4 allows an uncaught exception, whose traceback goes to stderr.
                self.assertEqual(self.run_hook(request, env=env, target=CORE)[:2], (1, ""))
            with self.subTest(row=name, run="launch.sh"):
                self.assertEqual(self.run_hook(request, env=env), (0, SKIP, ""))


class DeadlineTests(unittest.TestCase):
    """DEADLINE: 2 seconds from the hook's start, and the test variable can only shorten it (S465-4, TD-18)."""

    def test_the_deadline_is_2_seconds_and_the_variable_only_shortens_it(self):
        # Mutation-red: a longer DEADLINE_SECONDS, or another variable. Seen under a fixed clock.
        rows = (("no variable", {}, 102.0), ("shorter", {VARIABLE: "0.5"}, 100.5), ("longer", {VARIABLE: "5"}, 102.0))
        for name, environ, expected in rows:
            with self.subTest(row=name):
                with unittest.mock.patch("time.monotonic", return_value=100.0):
                    self.assertEqual(core(**environ).DEADLINE, expected)


class AgreementOpeningTests(HookCase):
    """agreement.opening: the phrase a text opens with (#2315, criterion 2)."""

    def test_a_listed_phrase_opening_is_returned(self):
        # The last row is a phrase with nothing after it (QA G1); what may follow a phrase is may_follow's.
        rows = (("You're right. Done.", "You're right"), ("You're correct. Done.", "You're correct"),
                ("Good point", "Good point"))
        for text, expected in rows:
            with self.subTest(row=text):
                self.assertEqual(self.core.agreement.opening(text), expected)

    def test_an_answer_or_action_opening_returns_nothing(self):
        # Criterion 3: a text that opens with an answer, or with a word that only starts like a phrase, is not one.
        for text in ("Done. The fix is in.", "Good pointer on the cache.", "Good point-blank range."):
            with self.subTest(row=text):
                self.assertIsNone(self.core.agreement.opening(text))

    def assert_seed_phrases(self, source):
        """Each of the three phrases of criterion 1 is an entry line of source, the text of lib/agreement.py; other
        entry lines may follow, since a phrase is added by one more line."""
        entries = [line.strip() for line in source.splitlines() if re.fullmatch(r'    "[^"]+",', line)]
        seed = ['"You\'re right",', '"You\'re correct",', '"Good point",']
        self.assertEqual([entry for entry in seed if entry not in entries], [])

    def test_one_edit_adds_a_phrase(self):
        # Criterion 6: PHRASES is read when opening is called, matched without case or trailing punctuation, and holds
        # the three phrases of criterion 1, one per line, so one more line is the one edit that adds a phrase.
        agreement = self.core.agreement
        with open(os.path.join(hooks, "lib", "agreement.py"), encoding="utf-8") as source:
            text = source.read()
        with self.subTest(row="a phrase added to PHRASES is matched"):
            with unittest.mock.patch.object(agreement, "PHRASES", agreement.PHRASES + ("Fair enough",)):
                self.assertEqual(agreement.opening("FAIR ENOUGH."), "Fair enough")
        with self.subTest(row="the file holds the three phrases"):
            self.assert_seed_phrases(text)
        with self.subTest(row="the file with a fourth entry line still does"):
            self.assert_seed_phrases(text.replace('    "Good point",\n', '    "Good point",\n    "Fair enough",\n', 1))


class NormalizeTests(HookCase):
    """agreement.normalize: a text read the way phrases are matched (#2315, criterion 6)."""

    def test_leading_whitespace_case_and_apostrophe_are_normalized(self):
        rows = (("  \n Good point", "good point"), ("YOU'RE RIGHT", "you're right"),
                ("You’re right", "you're right"))
        for text, expected in rows:
            with self.subTest(row=text):
                self.assertEqual(self.core.agreement.normalize(text), expected)

    def test_leading_markdown_markers_are_skipped(self):
        # QA F3 (criterion 2): markers before the phrase don't hide it. Each row is one class of marker, its texts
        # read together in one assertion.
        rows = (("emphasis * and _", ("**Good point.** yes", "__You're right__"),
                 ("good point.** yes", "you're right__")),
                ("quote > and heading #", ("> You're right.", "## Good point"), ("you're right.", "good point")))
        for name, texts, expected in rows:
            with self.subTest(row=name):
                self.assertEqual(tuple(self.core.agreement.normalize(text) for text in texts), expected)


class MayFollowTests(HookCase):
    """agreement.may_follow: whether the text after a phrase may follow it (#2315, criteria 2 and 3, QA F2 and G1).
    Each row is one class of text, all of it read in one assertion."""

    def check_rows(self, rows):
        for name, rests, expected in rows:
            with self.subTest(row=name):
                self.assertEqual(tuple(self.core.agreement.may_follow(rest) for rest in rests),
                                 (expected,) * len(rests))

    def test_the_end_of_the_text_and_whitespace_follow(self):
        self.check_rows((("the end of the text", ("",), True), ("whitespace", (" ok", "\nok", "\tok"), True)))

    def test_sentence_punctuation_and_emphasis_follow(self):
        self.check_rows((("sentence punctuation", tuple(mark + "ok" for mark in ".,!?;:"), True),
                         ("an ellipsis and emphasis", ("…ok", "*ok", "_ok"), True)))

    def test_a_letter_a_hyphen_or_an_apostrophe_does_not_follow(self):
        self.check_rows((("a letter", ("er on the cache", "fully upset"), False),
                         ("a hyphen or an apostrophe", ("-blank range", "'s view"), False)))


class OpeningPhraseTests(HookCase):
    """opening_phrase: the phrase the final message or the turn's text opens with (#2315, criterion 2)."""

    def test_an_opening_of_the_final_message_or_first_block_is_returned(self):
        rows = (("final message", stop(last_assistant_message="You're right. Done."), "You're right"),
                ("first block", self.turn(prompt(), said("Good point. Checking."), last_assistant_message="Done."),
                 "Good point"),
                ("a bold phrase", stop(last_assistant_message="**Good point.** yes"), "Good point"))
        for name, request, expected in rows:
            with self.subTest(row=name):
                self.assertEqual(self.core.opening_phrase(request), expected)

    def test_a_phrase_after_the_opening_is_not_returned(self):
        # Criterion 5: only the opening of the final message and of the turn's first text block is checked.
        rows = (("later in the final message", stop(last_assistant_message="Fixed it. You're right that it was slow."),
                 None),
                ("a second block", self.turn(prompt(), said("Checking."), said("Good point."),
                                             last_assistant_message="Done."), None))
        for name, request, expected in rows:
            with self.subTest(row=name):
                self.assertEqual(self.core.opening_phrase(request), expected)


class RefusalTests(HookCase):
    """refusal: the reason a stop is refused, naming the matched phrase (#2315, criterion 2)."""

    def test_the_reason_names_the_matched_phrase(self):
        rows = (("final message", stop(last_assistant_message="You're right. Done."), 'opens with "You\'re right"'),
                ("first block", self.turn(prompt(), said("Good point. Checking."), last_assistant_message="Done."),
                 'opens with "Good point"'),
                ("a time", stop(last_assistant_message=TIME), self.core.MESSAGE))
        for name, request, expected in rows:
            with self.subTest(row=name):
                self.assertIn(expected, str(self.core.refusal(request)))


class RefusalLineTests(HookCase):
    """refusal_line: the one JSON line that refuses a stop, carrying refusal's own reason (#2315, QA F1)."""

    def test_the_line_carries_the_reason_of_the_refusal(self):
        rows = (("an agreement opening", stop(last_assistant_message="You're right. Done."), AGREEMENT_REFUSAL.strip()),
                ("a time", stop(last_assistant_message=TIME), REFUSAL.strip()),
                ("no match", stop(), None))
        for name, request, expected in rows:
            with self.subTest(row=name):
                self.assertEqual(self.core.refusal_line(request), expected)


class InstructionRuleTests(unittest.TestCase):
    """The rule on agreement openings and minimal replies in the agent instructions (#2315, criteria 1, 4 and 7); they
    read the live CLAUDE.md and AGENTS.md of the repository, as run_project_keys.py reads its files."""

    def test_claude_md_states_the_rule(self):
        text = " ".join((ROOT / "CLAUDE.md").read_text(encoding="utf-8").split())
        for name, words in (("no opening agreement", RULE_OPENING), ("answer only what is asked", RULE_SCOPE),
                            ("inform only for direction or a question", RULE_AUDIENCE)):
            with self.subTest(row=name):
                self.assertIn(words, text)

    def test_agents_md_states_the_same_rule(self):
        # The mirror check itself is the project check `check-mirrors`; this reads only the rule's words.
        text = " ".join((ROOT / "AGENTS.md").read_text(encoding="utf-8").split())
        self.assertIn(" ".join((RULE_OPENING, RULE_SCOPE, RULE_AUDIENCE)), text)

    def test_both_files_state_the_result_only_reply(self):
        for name in ("CLAUDE.md", "AGENTS.md"):
            with self.subTest(row=name):
                self.assertIn(RULE_RESULT, " ".join((ROOT / name).read_text(encoding="utf-8").split()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
