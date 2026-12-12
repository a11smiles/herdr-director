"""Tests for ../message-times.sh, the PreToolUse (Agent|SendMessage) hook that refuses an "about HH:MM" time in a
message or prompt (#433, P1-75), and a "received by HH:MM" time written after an agent message arrived without a new
lone `date` call (#453, P1-77, P1-78). Each test runs the hook with CLAUDE_PROJECT_DIR set to a fresh temporary
directory, never the live repository, and with synthetic transcripts only. Each TestCase class covers one function of
message-times.py (or the launcher, or the settings entry), named in its docstring. Tests labeled "mutation-red" are
pass cases, shown to fail against a core that always exits 2, unless the label names another mutant.

Usage: python3 -I run_message_times.py [path/to/message-times.sh]   (default: ../message-times.sh)
"""
import collections
import errno
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest.mock
import warnings

here = os.path.dirname(os.path.abspath(__file__))
hook = os.path.join(here, "..", "message-times.sh")

MESSAGE = "Write the time from a `date` call ('received by HH:MM:SS EST'), never 'about HH:MM'.\n"
UNREADABLE = "message-times hook: the input isn't a JSON object with an object tool_input; blocking\n"
NO_PYTHON = "message-times hook: python3 not found; blocking\n"
ARRIVAL_MESSAGE = ("An agent message arrived after your last `date` call made alone. Run `date '+%H:%M:%S %Z'` alone, "
                   "wait for its output, then write 'received by' with that time.\n")
TRANSCRIPT_UNREADABLE = ("Can't read the session transcript to check 'received by'; run `date '+%H:%M:%S %Z'` alone "
                         "and try again, or report this to the user.\n")
TAIL = 4194304
SESSION = "00000000-0000-4000-8000-000000000000"
DATE = "date '+%H:%M:%S %Z'"
RECEIVED = "received by 14:20:05 EST"
AGENT_MESSAGE = '<agent-message from="a1b2c3d4e5f6a7b8c">QA passed.</agent-message>'
CROSS_SESSION = '<cross-session-message from="s1" hop-chain="s0,s1">Rebased.</cross-session-message>'
TASK = "<task-notification><task-id>t1</task-id><status>completed</status></task-notification>"
TASK_QUOTING = '<task-notification><summary>Saw <agent-message from="x"> in the log.</summary></task-notification>'
ENTRY = {"matcher": "Agent|SendMessage",
         "hooks": [{"type": "command", "command": "\"$CLAUDE_PROJECT_DIR\"/.claude/hooks/message-times.sh",
                    "timeout": 10, "onFailure": "block"}]}
MISSING = object()
# `python3 -I -B -c FROZEN_CLOCK <core>` runs the core as launch.sh does, with time.monotonic fixed at 0, so the
# core's own deadline (message-times.py DEADLINE) can't expire on a loaded machine's elapsed time (#1256).
FROZEN_CLOCK = "import runpy, sys, time\ntime.monotonic = lambda: 0\nrunpy.run_path(sys.argv[1], run_name='__main__')\n"
Result =collections.namedtuple("Result", "code out err seconds cpu_seconds", defaults=(None,))

# R-PATTERN's fixed lists (spec-433 revision 4), copied as literals.
BLOCK_LIST = ("QA finished about 14:20.", "Started around 9:05 EST", "about 14:20:05 EST", "log: about 14:20 retry",
              "about 1:30 hours", "~14:20", "~ 14:20", "About 14:20", "ABOUT 14:20", "x~14:20", "~14:20:05",
              "about\n14:20", "about\t14:20", "about  14:20", "about14:20", "Think about\n\n14:20 is when",
              "about 14:20pm", "about 2:30pm", "around 9:05am", "about 14:20_x")
PASS_LIST = ("received by 14:20:05 EST", "about 5 minutes", "at 14:20", "1:30", "http://localhost:80/x",
             "https://example.com:8080/path", "roundabout 14:20", "about 14:205", "about 12:345", "about 123:45",
             "about 14:2", "around 14.20", "about ９:０５", "approx. 14:20", "c. 14:20",
             "T5 QA round 1 back estimate 12:35 to 12:45")


def agent(**fields):
    """A PreToolUse Agent tool_input with clean values; a keyword replaces a field, and MISSING leaves it out."""
    tool_input = {"description": "qa-x: check", "subagent_type": "qa-analyst", "prompt": "Check it.",
                  "run_in_background": True}
    return dict_with(tool_input, fields)


def send(**fields):
    """A PreToolUse SendMessage tool_input with clean values; a keyword replaces a field, and MISSING leaves it out."""
    tool_input = {"to": "a1b2c3d4e5f6a7b8c", "summary": "go on", "message": "Go on.", "type": "message",
                  "recipient": "a1b2c3d4e5f6a7b8c", "recipient_kind": "agent", "content": "Go on."}
    return dict_with(tool_input, fields)


def dict_with(base, fields):
    base.update(fields)
    for key in [key for key, value in base.items() if value is MISSING]:
        del base[key]
    return base


def payload(tool_name, tool_input, transcript_path="/synthetic/transcript.jsonl"):
    """A PreToolUse hook input, with synthetic session values."""
    return {"session_id": SESSION, "transcript_path": transcript_path,
            "cwd": "/synthetic", "permission_mode": "default", "hook_event_name": "PreToolUse",
            "tool_name": tool_name, "tool_input": tool_input, "tool_use_id": "toolu_synthetic"}


TOOLS = (("Agent", agent, "prompt"), ("SendMessage", send, "message"))


def bash(call_id, command=DATE, name="Bash"):
    """A synthetic tool_use block, by default the lone date command."""
    return {"type": "tool_use", "id": call_id, "name": name, "input": {"command": command, "description": "Clock"},
            "caller": {"type": "direct"}}


def assistant(message_id, *blocks, **fields):
    """A synthetic main-session assistant line holding blocks; a keyword replaces a field, and MISSING leaves it out."""
    line = {"parentUuid": "u0", "isSidechain": False, "type": "assistant", "uuid": "u1", "sessionId": SESSION,
            "message": {"model": "synthetic", "id": message_id, "type": "message", "role": "assistant",
                        "content": list(blocks)}}
    return dict_with(line, fields)


def result(call_id, is_error=False, **fields):
    """A synthetic tool_result line for call_id; a keyword replaces a field, and MISSING leaves it (or is_error) out."""
    block = dict_with({"tool_use_id": call_id, "type": "tool_result", "content": "14:20:05 EST", "is_error": is_error},
                      {})
    line = {"parentUuid": "u1", "isSidechain": False, "type": "user", "uuid": "u2", "sessionId": SESSION,
            "message": {"role": "user", "content": [block]}}
    return dict_with(line, fields)


def enqueue(content=AGENT_MESSAGE, **fields):
    """A synthetic queue-operation enqueue line; a keyword replaces a field, and MISSING leaves it out."""
    return dict_with({"type": "queue-operation", "operation": "enqueue", "sessionId": SESSION, "content": content},
                     fields)


def lone_date(call_id="toolu_date", message_id="msg_date"):
    """A lone date's assistant line and its clean result line."""
    return [assistant(message_id, bash(call_id)), result(call_id)]


def own_call(tool_name, message_id="msg_call"):
    """The assistant line of the call the hook checks (tool_use_id toolu_synthetic)."""
    return assistant(message_id, {"type": "tool_use", "id": "toolu_synthetic", "name": tool_name, "input": {},
                                  "caller": {"type": "direct"}})


def review_77(tool_name):
    """The review #77 miss shape: a lone date, an agent message, then the call. No line has an isSidechain key, and the
    message's timestamp is before the date's, against line order."""
    lines = lone_date() + [enqueue(), own_call(tool_name)]
    for line, stamp in zip(lines, ("12:00:10", "12:00:11", "12:00:05", "12:00:12")):
        line.pop("isSidechain", None)
        line["timestamp"] = "2026-11-03T%s.000Z" % stamp
    return lines


def filler(size):
    """One JSON object line of exactly size bytes, newline included, that is neither a date nor an arrival."""
    head, tail = b'{"type": "system", "content": "', b'"}\n'
    return head + b"f" * (size - len(head) - len(tail)) + tail


def jsonl(lines, newline=b"\n"):
    """Transcript bytes: each object on one JSON line, with an ascending timestamp unless it has one."""
    return b"".join(json.dumps(dict({"timestamp": "2026-11-03T13:%02d:%02d.000Z" % divmod(index, 60)}, **line))
                    .encode("utf-8") + newline for index, line in enumerate(lines))


def children_cpu():
    """The user and system CPU seconds of this process's finished children so far, their own children included. The
    difference across a run is what a bound on a hook's work compares: other processes' load doesn't add to it, as it
    does to elapsed time. A hook blocked or asleep adds nothing, so a bound on blocking still compares elapsed time."""
    times = os.times()
    return times.children_user + times.children_system


class HookCase(unittest.TestCase):
    """The shared hook test helpers (N1 a). Another runner subclasses this and sets hook (the launcher), prefix (of
    the temp folder), Result (a namedtuple of some of code, out, err, seconds and cpu_seconds) and message
    (assert_refused's default err), as run_brief_checked.py does."""
    hook = hook
    prefix = "message-times-tests-"
    Result = Result
    message = MESSAGE

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix=self.prefix)
        self.addCleanup(shutil.rmtree, self.tmp)
        self.project = os.path.join(self.tmp, "project")
        os.mkdir(self.project)
        bin_dir = os.path.join(self.tmp, "bin")
        os.mkdir(bin_dir)
        os.symlink(sys.executable, os.path.join(bin_dir, "python3"))
        self.env = {"PATH": os.pathsep.join([bin_dir, "/usr/bin", "/bin"]), "HOME": self.tmp,
                    "CLAUDE_PROJECT_DIR": self.project}
        self.transcript = os.path.join(self.tmp, "transcript.jsonl")
        open(self.transcript, "wb").close()

    def write_transcript(self, data):
        """A new transcript file in the temp folder holding data (bytes, or a list of lines for jsonl); its path."""
        path = os.path.join(self.tmp, "transcript-%d.jsonl" % len(os.listdir(self.tmp)))
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else jsonl(data))
        return path

    def check_received(self, rows, refused, err=ARRIVAL_MESSAGE, seconds=None):
        """For each (name, transcript) or (name, transcript, payload fields) row, a 'received by' time in Agent prompt
        and SendMessage message is refused with err, or passed, in under seconds of CPU when given. A transcript is
        bytes, lines, or a function of the tool name that returns either; a payload field replaces that key, and
        MISSING leaves it out."""
        for row in rows:
            name, data, fields = row if len(row) == 3 else row + ({},)
            for tool_name, build, field in TOOLS:
                with self.subTest(row=name, tool=tool_name):
                    path = self.write_transcript(data(tool_name) if callable(data) else data)
                    request = dict_with(payload(tool_name, build(**{field: RECEIVED}), path), fields)
                    result = self.run_raw(json.dumps(request).encode("utf-8"))
                    os.unlink(path)
                    if seconds is not None:
                        self.assertLess(result.cpu_seconds, seconds)
                    if refused:
                        self.assert_refused(result, err)
                    else:
                        self.assert_passed(result)

    def load_core(self, **environ):
        """message-times.py loaded in-process as a new module, writing no bytecode, with environ added to os.environ
        while it loads."""
        self.addCleanup(setattr, sys, "dont_write_bytecode", sys.dont_write_bytecode)
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(
            "message_times_under_test", os.path.join(os.path.dirname(os.path.abspath(hook)), "message-times.py"))
        module = importlib.util.module_from_spec(spec)
        with unittest.mock.patch.dict(os.environ, environ):
            spec.loader.exec_module(module)
        return module

    def watched(self, fifo, run):
        """(run(), what opened the FIFO at fifo for reading while run ran). A writer's O_NONBLOCK open fails with
        ENXIO until a reader has the FIFO open or is blocked opening it, and then lets that reader through, so polling
        it catches a hook that blocks on the FIFO however slowly a loaded machine runs the hook: a bound on blocking
        that compares no elapsed time. Any other error is listed too. A path that isn't a FIFO when run starts can't
        block a reader, so it isn't polled."""
        opened, done = [], threading.Event()
        is_fifo = stat.S_ISFIFO(os.lstat(fifo).st_mode)

        def poll():
            while is_fifo and not done.wait(0.01):
                try:
                    os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
                except OSError as error:
                    if error.errno != errno.ENXIO:
                        opened.append(errno.errorcode.get(error.errno, str(error)))
                    continue
                opened.append("a reader")

        watcher = threading.Thread(target=poll, daemon=True)
        watcher.start()
        try:
            return run(), opened
        finally:
            done.set()
            watcher.join()

    def in_process(self, original=None, fstat=None, fdopen=None):
        """(Result, paths passed to os.open, descriptors os.open returned that the core left open) for a "received by"
        SendMessage run of the core on self.transcript, with private copies of os and sys. With original, the core's
        os.lstat reports that for the transcript; with fstat or fdopen, the core's os.fstat or os.fdopen is that
        function. Every descriptor the core left open is closed here before returning, even when a check fails."""
        module = self.load_core()
        own_os = types.ModuleType("os")
        own_os.__dict__.update(os.__dict__)
        lstats, opens, descriptors = [], [], []  # descriptors: (descriptor, st_dev, st_ino) of each os.open

        def lstat(path, *args, **kwargs):
            if path == self.transcript:
                lstats.append(path)
                if original is not None:
                    return original
            return os.lstat(path, *args, **kwargs)

        def opened(path, *args, **kwargs):
            opens.append(path)
            descriptor = os.open(path, *args, **kwargs)
            status = os.fstat(descriptor)
            descriptors.append((descriptor, status.st_dev, status.st_ino))
            return descriptor

        own_os.lstat, own_os.open = lstat, opened
        if fstat is not None:
            own_os.fstat = fstat
        if fdopen is not None:
            own_os.fdopen = fdopen
        own_sys = types.ModuleType("sys")
        own_sys.__dict__.update(sys.__dict__)
        data = json.dumps(payload("SendMessage", send(message=RECEIVED), self.transcript)).encode("utf-8")
        own_sys.stdin = io.TextIOWrapper(io.BytesIO(data))
        own_sys.stdout, own_sys.stderr = io.StringIO(), io.StringIO()
        module.os, module.sys = own_os, own_sys
        box = {}

        def run():
            try:
                module.main()
                box["code"] = 0
            except SystemExit as stop:
                box["code"] = stop.code

        try:
            worker = threading.Thread(target=run, daemon=True)
            started = time.monotonic()
            worker.start()
            worker.join(2)
            seconds = time.monotonic() - started
            if worker.is_alive():
                # The open is blocked on the FIFO: open it for writing once so the thread gets through and ends.
                os.close(os.open(self.transcript, os.O_WRONLY | os.O_NONBLOCK))
                worker.join(2)
            if original is not None:
                # Without this, a core that stopped calling lstat would pass every swap row without being raced.
                self.assertGreaterEqual(len(lstats), 1, "the core never called lstat on the transcript")
            result = Result(box.get("code"), own_sys.stdout.getvalue(), own_sys.stderr.getvalue(), seconds)
        finally:
            leaked = []
            for descriptor, device, inode in descriptors:
                try:
                    status = os.fstat(descriptor)
                except OSError as error:
                    if error.errno != errno.EBADF:
                        raise
                    continue  # the core closed it
                if (status.st_dev, status.st_ino) == (device, inode):  # still the core's, not a reused number
                    leaked.append(descriptor)
                    os.close(descriptor)
        return result, opens, leaked

    def run_raw(self, data, env=None, target=None, timeout=30):
        """Run the launcher, or target (another launcher path or a command list), on stdin bytes; a self.Result of
        the fields it has."""
        started = time.monotonic()
        cpu_started = children_cpu()
        command = target if isinstance(target, list) else [target or self.hook]
        try:
            done = subprocess.run(command, input=data, capture_output=True, env=env or self.env, cwd=self.tmp,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            values = (None, "", "the hook didn't finish in %s s" % timeout)
        else:
            values = (done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))
        values += (time.monotonic() - started, children_cpu() - cpu_started)
        fields = dict(zip(("code", "out", "err", "seconds", "cpu_seconds"), values))
        return self.Result(**{name: fields[name] for name in self.Result._fields})

    def run_tool(self, tool_name, tool_input, transcript_path=None, **options):
        """Run the launcher on a payload whose transcript_path is the given path, or the empty transcript."""
        data = payload(tool_name, tool_input, transcript_path or self.transcript)
        return self.run_raw(json.dumps(data).encode("utf-8"), **options)

    def assert_refused(self, result, err=None):
        self.assertEqual((2, "", self.message if err is None else err), (result.code, result.out, result.err))

    def assert_passed(self, result):
        self.assertEqual((0, "", ""), (result.code, result.out, result.err))


class RealPayloadTests(HookCase):
    """main: the issue's acceptance criteria on PreToolUse payload shapes, and 2 MB prompts in under 1 s."""

    def test_the_issue_refusals_print_the_message(self):
        rows = (("AC 1", "SendMessage", send(message="QA finished about 14:20.")),
                ("AC 2", "Agent", agent(prompt="Started around 9:05 EST")),
                ("AC 4", "SendMessage", send(message="about 14:20:05 EST")))
        for name, tool_name, tool_input in rows:
            with self.subTest(row=name):
                self.assert_refused(self.run_tool(tool_name, tool_input))

    def test_received_by_and_a_rewritten_message_pass(self):
        # Mutation-red: AC 3 and AC 5.
        with self.subTest(row="AC 3"):
            self.assert_passed(self.run_tool("SendMessage", send(message="received by 14:20:05 EST")))
        with self.subTest(row="AC 5"):
            self.assert_refused(self.run_tool("SendMessage", send(message="QA finished about 14:20.")))
            self.assert_passed(self.run_tool("SendMessage", send(message="QA finished received by 14:20:05 EST.")))

    def test_2_mb_prompt_finishes_in_under_1_second(self):
        for name, prompt, refused in (("clean", "p" * (2 * 1024 * 1024), False),
                                      ("time at the end", "p" * (2 * 1024 * 1024) + " about 14:20", True)):
            with self.subTest(row=name):
                result = self.run_tool("Agent", agent(prompt=prompt))
                self.assertLess(result.cpu_seconds, 1.0)
                (self.assert_refused if refused else self.assert_passed)(result)


class PatternTests(HookCase):
    """PATTERN: R-PATTERN's fixed block and pass lists, in each checked (tool, field) pair."""

    PAIRS = (("Agent", agent, "prompt"), ("Agent", agent, "description"), ("SendMessage", send, "message"),
             ("SendMessage", send, "summary"), ("SendMessage", send, "content"))

    def test_the_block_list_is_refused(self):
        for tool_name, build, field in self.PAIRS:
            for text in BLOCK_LIST:
                with self.subTest(tool=tool_name, field=field, text=text):
                    self.assert_refused(self.run_tool(tool_name, build(**{field: text})))

    def test_the_pass_list_passes(self):
        # Mutation-red.
        for tool_name, build, field in self.PAIRS:
            for text in PASS_LIST:
                with self.subTest(tool=tool_name, field=field, text=text):
                    self.assert_passed(self.run_tool(tool_name, build(**{field: text})))


class FieldsTests(HookCase):
    """FIELDS and strings: Agent prompt and description; SendMessage message, summary and content (R-FIELDS)."""

    def test_each_checked_field_alone_is_refused(self):
        rows = [("Agent", agent, field) for field in ("prompt", "description")]
        rows += [("SendMessage", send, field) for field in ("message", "summary", "content")]
        for tool_name, build, field in rows:
            with self.subTest(tool=tool_name, field=field):
                self.assert_refused(self.run_tool(tool_name, build(**{field: "about 14:20"})))
        with self.subTest(row="the time in the field after a missing one"):
            self.assert_refused(self.run_tool("SendMessage", send(message=MISSING, summary="about 14:20")))

    def test_absent_clean_and_unchecked_fields_pass(self):
        # Mutation-red.
        rows = [("Agent", agent(**{field: MISSING})) for field in ("prompt", "description")]
        rows += [("SendMessage", send(**{field: MISSING})) for field in ("message", "summary", "content")]
        rows += [("Agent", {}), ("SendMessage", {}),
                 ("Agent", agent(subagent_type="about 14:20", message="about 14:20", summary="about 14:20",
                                 content="about 14:20")),
                 ("SendMessage", send(to="about 14:20", prompt="about 14:20", description="about 14:20"))]
        for tool_name, tool_input in rows:
            with self.subTest(tool=tool_name, tool_input=sorted(tool_input)):
                self.assert_passed(self.run_tool(tool_name, tool_input))

    def test_strings_inside_objects_and_arrays_are_checked(self):
        refused = (("object reason", {"type": "shutdown_response", "request_id": "r1", "approve": False,
                                      "reason": "about 14:20"}),
                   ("array", ["ok", {"reason": "about 14:20"}]),
                   ("array, time first", ["about 14:20", "ok"]),
                   ("array, number first", [1, "about 14:20"]),
                   ("nested", {"a": [{"b": "around 9:05"}], "c": 2}),
                   ("nested 10 levels", {"a": [{"b": [{"c": [{"d": [{"e": ["about 14:20"]}]}]}]}]}))
        for name, message in refused:
            with self.subTest(row=name):
                self.assert_refused(self.run_tool("SendMessage", send(message=message)))
        passed = (("object, clean reason", {"type": "shutdown_response", "request_id": "r1", "approve": False,
                                            "reason": "Done."}),
                  ("number", 1420), ("boolean", True), ("null", None),
                  ("array of scalars", [1.5, False, None, {"n": 1420}]))
        for name, message in passed:
            with self.subTest(row=name):
                self.assert_passed(self.run_tool("SendMessage", send(message=message)))


class UnfencedTests(HookCase):
    """unfenced: text between a fence line and the next fence line is exempt; nothing else is (R-QUOTED)."""

    def test_fenced_text_is_exempt(self):
        # Mutation-red.
        rows = (("closed", "Log:\n```\nabout 14:20 retry\n```\nDone."),
                ("info-string opener", "```text\nabout 14:20\n```\n"),
                ("closer with an info string", "```\nabout 14:20\n```text\nDone, received by 14:20:05 EST."),
                ("closer with trailing spaces", "```\nabout 14:20\n```   \nDone."),
                ("CRLF", "```\r\nabout 14:20\r\n```\r\nDone."),
                ("two blocks", "```\nabout 1:00\n```\nmid\n```\nabout 2:00\n```"),
                ("tildes inside a block", "```\nx\n~~~\nabout 14:20\n```\nDone."))
        for name, text in rows:
            with self.subTest(row=name):
                self.assert_passed(self.run_tool("SendMessage", send(message=text)))

    def test_unfenced_text_is_checked(self):
        rows = (("unterminated", "Log:\n```\nabout 14:20 retry"),
                ("before a block", "about 14:20\n```\nx\n```"),
                ("after a block", "```\nx\n```\nabout 14:20"),
                ("third fence unterminated", "```\na\n```\nb\n```\nabout 14:20"),
                ("between a block and an unterminated fence", "```\nx\n```\nabout 14:20\n```"),
                ("time on the opener line", "```about 14:20\nx\n```"),
                ("time on the closer line", "```\nx\n```about 14:20"),
                ("indented", "  ```\nabout 14:20\n  ```"),
                ("tildes", "~~~\nabout 14:20\n~~~"),
                ("inline backticks", "`about 14:20`"),
                ("backticks mid-line", "x ```\nabout 14:20\n```"),
                ("CRLF", "about\r\n14:20"),
                ("non-breaking space", "about 14:20"),
                ("one-line fence", "``` about 14:20 ```"),
                ("CR-only lines", "```\rabout 14:20\r```"),
                ("U+2028 lines", "```\u2028about 14:20\u2028```"),
                ("U+2029 lines", "```\u2029about 14:20\u2029```"))
        for name, text in rows:
            with self.subTest(row=name):
                self.assert_refused(self.run_tool("SendMessage", send(message=text)))
        with self.subTest(row="a fence in another field"):
            self.assert_refused(self.run_tool("SendMessage", send(message="```\nx\n```", summary="about 14:20")))


class ReadInputTests(HookCase):
    """read_input: anything but a JSON object with an object tool_input exits 2 (R-FIELDS)."""

    def test_unreadable_input_exits_2(self):
        # A valid object, so only the except clause refuses it (TD-3): 5,000,000 levels inside the prompt.
        deep = b'{"tool_name": "Agent", "tool_input": {"prompt": ' + b"[" * 5000000 + b"]" * 5000000 + b"}}"
        with self.subTest(row="deeply nested raises RecursionError under this interpreter"):
            with self.assertRaises(RecursionError):
                json.loads(deep)
        rows = [("not JSON", b"about 14:20"), ("empty", b""), ("invalid UTF-8", b'{"tool_input": {"x": "\xff"}}'),
                ("deeply nested", deep)]
        rows += [("root " + name, json.dumps(root).encode("utf-8"))
                 for name, root in (("array", [payload("Agent", agent(), self.transcript)]), ("string", "x"),
                                    ("null", None), ("number", 0))]
        missing = payload("SendMessage", send(), self.transcript)
        del missing["tool_input"]
        rows.append(("tool_input missing", json.dumps(missing).encode("utf-8")))
        rows += [("tool_input " + name, json.dumps(payload("SendMessage", value, self.transcript)).encode("utf-8"))
                 for name, value in (("array", ["about 14:20"]), ("string", "x"), ("null", None), ("number", 0))]
        for name, data in rows:
            with self.subTest(row=name):
                self.assert_refused(self.run_raw(data), err=UNREADABLE)

    def test_a_repeated_key_keeps_its_last_value(self):
        # Mutation-red: a first-wins parse. The tool receives the last value, as JSON.parse keeps it.
        data = ('{"hook_event_name": "PreToolUse", "tool_name": "SendMessage", "tool_input": '
                '{"to": "a1b2c3d4e5f6a7b8c", "message": %s, "message": %s}}')
        with self.subTest(row="time first"):
            self.assert_passed(self.run_raw((data % ('"about 14:20"', '"ok"')).encode("utf-8")))
        with self.subTest(row="time last"):
            self.assert_refused(self.run_raw((data % ('"ok"', '"about 14:20"')).encode("utf-8")))


class MainTests(HookCase):
    """main: a tool other than exactly Agent or SendMessage exits 0 (AC 6 at the core level, R-WRITE)."""

    def test_another_tool_passes(self):
        # Mutation-red.
        rows = (("Bash", {"command": "echo about 14:20", "description": "about 14:20"}),
                ("Edit", {"file_path": "/x", "old_string": "a", "new_string": "about 14:20"}),
                ("Read", {"file_path": "/x/about 14:20.md"}),
                ("Write", {"file_path": "/x", "content": "about 14:20"}),
                ("AgentX", agent(prompt="about 14:20")), ("SendMessages", send(message="about 14:20")),
                ("agent", agent(prompt="about 14:20")), (None, agent(prompt="about 14:20")),
                (["Agent"], agent(prompt="about 14:20")), ({"Agent": 1}, agent(prompt="about 14:20")),
                (MISSING, send(message="about 14:20")))
        for tool_name, tool_input in rows:
            with self.subTest(tool=repr(tool_name)):
                data = payload(tool_name, tool_input, self.transcript)
                if tool_name is MISSING:
                    del data["tool_name"]
                self.assert_passed(self.run_raw(json.dumps(data).encode("utf-8")))


class LauncherTests(HookCase):
    """message-times.sh: without python3, or when the core exits other than 0 or 2, the call is blocked (R-ONFAILURE)."""

    def test_without_python3_it_blocks(self):
        with self.subTest(row="the temp PATH's python3 is this interpreter"):
            # Mutation-red: a HookCase without its python3 symlink finds /usr/bin/python3 first.
            self.assertEqual(os.path.realpath(sys.executable),
                             os.path.realpath(shutil.which("python3", path=self.env["PATH"])))
        self.assert_refused(self.run_tool("SendMessage", send(), env=dict(self.env, PATH="/bin")), err=NO_PYTHON)

    def test_pythonpath_is_ignored(self):
        # Mutation-red: a core run without -I would import this json.py and exit 0.
        fake = os.path.join(self.tmp, "fake")
        os.mkdir(fake)
        with open(os.path.join(fake, "json.py"), "w", encoding="utf-8") as f:
            f.write("import sys\nsys.exit(0)\n")
        self.assert_refused(self.run_tool("SendMessage", send(message="about 14:20"),
                                          env=dict(self.env, PYTHONPATH=fake)))

    def test_the_core_status_decides(self):
        fakebin = os.path.join(self.tmp, "fakebin")
        os.mkdir(fakebin)
        rows = ((0, 0, ""), (2, 2, "core line\n"), (1, 2, "core line\nmessage-times hook: check failed (exit 1); "
                                                      "blocking\n"),
                (139, 2, "core line\nmessage-times hook: check failed (exit 139); blocking\n"))
        for status, code, err in rows:
            with self.subTest(status=status):
                with open(os.path.join(fakebin, "python3"), "w", encoding="utf-8") as f:
                    f.write("#!/bin/sh\n" + ("" if status == 0 else "echo 'core line' >&2\n") + "exit %d\n" % status)
                os.chmod(os.path.join(fakebin, "python3"), 0o755)
                env = dict(self.env, PATH=os.pathsep.join([fakebin, "/usr/bin", "/bin"]))
                result = self.run_tool("SendMessage", send(), env=env)
                self.assertEqual((code, "", err), (result.code, result.out, result.err))
        with self.subTest(status="2 with stdout"):
            # Mutation-red: HookCase.assert_refused without its out comparison accepts this refusal.
            with open(os.path.join(fakebin, "python3"), "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\necho 'core out'\necho 'core line' >&2\nexit 2\n")
            result = self.run_tool("SendMessage", send(), env=env)
            self.assertEqual((2, "core out\n", "core line\n"), (result.code, result.out, result.err))
            with self.assertRaises(AssertionError):
                self.assert_refused(result, err="core line\n")


class ReadOnlyTests(HookCase):
    """main: the hook writes nothing and leaves no __pycache__, refused or passed."""

    def snapshot(self):
        found = {}
        for top in (self.tmp, os.path.dirname(os.path.abspath(hook))):
            for root, dirs, files in os.walk(top):
                for name in dirs + files:
                    path = os.path.join(root, name)
                    status = os.lstat(path)
                    found[path] = (status.st_mode, status.st_size, status.st_mtime_ns)
        return found

    def test_the_hook_writes_nothing(self):
        for name, message, check in (("refused", "about 14:20", self.assert_refused),
                                     ("passed", "Go on.", self.assert_passed)):
            with self.subTest(row=name):
                before = self.snapshot()
                check(self.run_tool("SendMessage", send(message=message)))
                self.assertEqual(before, self.snapshot())
                self.assertFalse(os.path.exists(os.path.join(os.path.dirname(os.path.abspath(hook)), "__pycache__")))


class TriggerTests(HookCase):
    """trigger: a "received by HH:MM" time outside a fence, in any checked field, starts the transcript check
    (R-TRIGGER); the "about HH:MM" check runs first and keeps priority."""

    def test_a_received_by_time_is_checked(self):
        rows = [(text, tool_name, build(**{field: text})) for text in ("Received By 9:05", "received by\n14:20")
                for tool_name, build, field in TOOLS]
        rows += [("description", "Agent", agent(description=RECEIVED)),
                 ("summary", "SendMessage", send(summary=RECEIVED)),
                 ("content", "SendMessage", send(content=RECEIVED)),
                 ("nested", "SendMessage", send(message={"type": "note", "lines": ["ok", {"text": RECEIVED}]}))]
        for name, tool_name, tool_input in rows:
            with self.subTest(row=name, tool=tool_name):
                path = self.write_transcript(review_77(tool_name))
                self.assert_refused(self.run_tool(tool_name, tool_input, path), err=ARRIVAL_MESSAGE)

    def test_an_about_time_keeps_priority(self):
        # Mutation-red: a core that runs the transcript check before the "about HH:MM" check.
        missing = os.path.join(self.tmp, "no-transcript.jsonl")
        refusing = self.write_transcript(review_77("SendMessage"))
        rows = [("same text, missing transcript", tool_name, build(**{field: "about 14:20, then " + RECEIVED}),
                 missing) for tool_name, build, field in TOOLS]
        rows += [("about in a later field, missing transcript", "SendMessage",
                  send(message=RECEIVED, summary="about 14:20"), missing),
                 ("same text, refusing transcript", "SendMessage", send(message="about 14:20, " + RECEIVED), refusing)]
        for name, tool_name, tool_input, path in rows:
            with self.subTest(row=name, tool=tool_name):
                self.assert_refused(self.run_tool(tool_name, tool_input, path))

    def test_other_text_never_opens_the_transcript(self):
        # Mutation-red. The transcript path names no file, so opening it would refuse.
        missing = os.path.join(self.tmp, "no-transcript.jsonl")
        for text in ("received by 14:2", "received by14:20", "notreceived by 14:20", "```\nreceived by 14:20\n```",
                     "Check it."):
            for tool_name, build, field in TOOLS:
                with self.subTest(text=text, tool=tool_name):
                    self.assert_passed(self.run_tool(tool_name, build(**{field: text}), missing))


class TailLinesTests(HookCase):
    """tail_lines: only the transcript's last TAIL bytes are read, without the first line when the read starts after
    byte 0 (R-TAIL)."""

    def test_a_read_after_byte_0_needs_a_date_in_the_tail(self):
        # 48 MiB: an old date, 2 KiB lines, then an arrival.
        big = jsonl(lone_date()) + filler(2048) * (48 * 1024 * 1024 // 2048) + jsonl([enqueue()])
        one_over = jsonl(lone_date())
        rows = (("an arrival and a date before the tail", jsonl([enqueue()] + lone_date()) + filler(TAIL + 1000)),
                ("a lone-date fragment at the cut", b" " * TAIL + jsonl(lone_date()[:1]) + jsonl(lone_date()[1:])),
                ("one byte over the tail", one_over + filler(TAIL + 1 - len(one_over))),
                ("48 MiB, an arrival at the end", big))
        self.check_received(rows, refused=True, seconds=1.0)

    def test_the_tail_decides(self):
        # Mutation-red.
        big = jsonl([enqueue()]) + filler(2048) * (48 * 1024 * 1024 // 2048) + jsonl(lone_date())
        rows = (("a date in the tail of a file over 4 MiB", jsonl([enqueue()]) + filler(TAIL + 1000)
                 + jsonl(lone_date())),
                ("exactly 4 MiB, no arrival, no date", filler(TAIL)),
                ("48 MiB, a date at the end", big))
        self.check_received(rows, refused=False, seconds=1.0)

    def test_a_read_error_is_refused(self):
        # Mutation-red: t01, tail_lines without its OSError handler. The second fstat call is tail_lines' own.
        calls = []

        def fstat(descriptor):
            calls.append(descriptor)
            if len(calls) > 1:
                raise OSError("simulated read error")
            return os.fstat(descriptor)

        result = self.in_process(fstat=fstat)[0]
        self.assertEqual(2, len(calls))
        self.assert_refused(result, err=TRANSCRIPT_UNREADABLE)


class ParseLinesTests(HookCase):
    """parse_lines: blank lines are skipped before parsing, lines that aren't JSON objects are skipped, and parsing
    stops at the deadline (R-TAIL, SEC-F1)."""

    def blank_tail(self):
        head = jsonl(lone_date())
        return self.write_transcript(head + b"\n" * (TAIL - len(head)))

    def test_lines_that_arent_json_objects_are_skipped(self):
        # Mutation-red.
        crlf = jsonl([enqueue()] + lone_date(), newline=b"\r\n")
        skipped = (jsonl([enqueue()]) + jsonl(lone_date()[:1]) + b'not json\n[]\n"x"\n\xff\n\n'
                   + b"[" * 1000000 + b"]" * 1000000 + b"\n" + jsonl(lone_date()[1:]))  # json raises RecursionError
        self.check_received((("CRLF line endings", crlf), ("lines that aren't JSON objects", skipped)),
                            refused=False, seconds=1.0)

    def test_a_parse_past_the_deadline_is_refused(self):
        path = self.blank_tail()
        for tool_name, build, field in TOOLS:
            with self.subTest(tool=tool_name):
                env = dict(self.env, MESSAGE_TIMES_DEADLINE_SECONDS="0")
                result = self.run_tool(tool_name, build(**{field: RECEIVED}), path, env=env)
                self.assert_refused(result, err=TRANSCRIPT_UNREADABLE)

    def test_a_4_mib_tail_of_blank_lines_passes_in_under_1_second(self):
        # Under FROZEN_CLOCK, so only the CPU bound decides, never load; the row above runs the real deadline.
        path = self.blank_tail()
        core = os.path.join(os.path.dirname(os.path.abspath(self.hook)), "message-times.py")
        target = [sys.executable, "-I", "-B", "-c", FROZEN_CLOCK, core]
        for tool_name, build, field in TOOLS:
            with self.subTest(tool=tool_name):
                result = self.run_tool(tool_name, build(**{field: RECEIVED}), path, target=target)
                self.assertLess(result.cpu_seconds, 1.0)
                self.assert_passed(result)


class DeadlineSecondsTests(HookCase):
    """deadline_seconds: DEADLINE_SECONDS is 2 s, and MESSAGE_TIMES_DEADLINE_SECONDS can only shorten it; a value
    that isn't a finite number from 0 to 2 is ignored (SEC-F1)."""

    def test_a_deadline_value_out_of_range_is_ignored(self):
        # Mutation-red.
        path = self.write_transcript(lone_date())
        for value in ("x", "", "-1", "nan"):
            with self.subTest(value=value):
                env = dict(self.env, MESSAGE_TIMES_DEADLINE_SECONDS=value)
                self.assert_passed(self.run_tool("SendMessage", send(message=RECEIVED), path, env=env))

    def test_the_deadline_is_2_seconds_and_a_longer_value_is_ignored(self):
        # Mutation-red: q17, a seam without its upper bound.
        for name, environ in (("unset", {}), ("3", {"MESSAGE_TIMES_DEADLINE_SECONDS": "3"}),
                              ("1000", {"MESSAGE_TIMES_DEADLINE_SECONDS": "1000"})):
            with self.subTest(value=name):
                module = self.load_core(**environ)
                left = module.DEADLINE - time.monotonic()
                self.assertGreater(left, 1.0)
                self.assertLess(left, 2.0)


class EventsTests(HookCase):
    """events: only a main-session lone date with a clean result counts; only a main-session agent or cross-session
    message enqueue is an arrival; the call's own line is found only for a string tool_use_id (R-DATE, R-ARRIVAL,
    R-BATCH)."""

    def test_only_a_lone_date_with_a_clean_result_counts(self):
        text = {"type": "text", "text": "Reading the clock."}
        rows = (("is_error true", [enqueue(), assistant("msg_date", bash("toolu_date")),
                                   result("toolu_date", is_error=True)]),
                ("is_error absent", [enqueue(), assistant("msg_date", bash("toolu_date")),
                                     result("toolu_date", is_error=MISSING)]),
                ("is_error null", [enqueue(), assistant("msg_date", bash("toolu_date")),
                                   result("toolu_date", is_error=None)]),
                ("compound", [enqueue()] + [assistant("msg_date", bash("toolu_date", DATE + " && echo done")),
                                            result("toolu_date")]),
                ("$(date)", [enqueue(), assistant("msg_date", bash("toolu_date", "echo $(%s)" % DATE)),
                             result("toolu_date")]),
                ("without %Z", [enqueue(), assistant("msg_date", bash("toolu_date", "date '+%H:%M:%S'")),
                                result("toolu_date")]),
                ("another tool", [enqueue(), assistant("msg_date", bash("toolu_date", name="Monitor")),
                                  result("toolu_date")]),
                ("a server_tool_use block", [enqueue(), assistant("msg_date", dict(bash("toolu_date"),
                                                                                  type="server_tool_use")),
                                             result("toolu_date")]),
                ("text, then the date", [enqueue(), assistant("msg_date", text, bash("toolu_date")),
                                         result("toolu_date")]),
                ("the date, then text", [enqueue(), assistant("msg_date", bash("toolu_date"), text),
                                         result("toolu_date")]),
                ("a string, then the date", [enqueue(), assistant("msg_date", "note", bash("toolu_date")),
                                             result("toolu_date")]),
                ("in a user line", [enqueue(), assistant("msg_date", bash("toolu_date"), type="user"),
                                    result("toolu_date")]),
                ("sidechain", [enqueue(), assistant("msg_date", bash("toolu_date"), isSidechain=True),
                               result("toolu_date")]),
                ("no result yet", [assistant("msg_date", bash("toolu_date")), enqueue(), result("toolu_other")]))
        self.check_received(rows, refused=True)

    def test_agent_and_cross_session_enqueues_are_arrivals(self):
        rows = (("hop-chain", lone_date() + [enqueue(CROSS_SESSION)]),
                ("isSidechain false", lone_date() + [enqueue(CROSS_SESSION, isSidechain=False)]),
                ('isSidechain "true"', lone_date() + [enqueue(isSidechain="true")]))
        self.check_received(rows, refused=True)

    def test_other_lines_arent_dates_arrivals_or_the_call(self):
        # Mutation-red.
        id_less = [enqueue(), assistant("msg_read", {"type": "tool_use", "name": "Read", "input": {}})] + lone_date()
        rows = (("no tool_use_id, an id-less tool_use earlier", id_less, {"tool_use_id": MISSING}),
                ("null tool_use_id, an id-less tool_use earlier", id_less, {"tool_use_id": None}),
                ("task notification", lone_date() + [enqueue(TASK)]),
                ("task notification quoting an agent message", lone_date() + [enqueue(TASK_QUOTING)]),
                ("sidechain enqueue", lone_date() + [enqueue(isSidechain=True)]),
                ("a sidechain line before the date", [enqueue(), enqueue(isSidechain=True)] + lone_date()),
                ("dequeue", lone_date() + [enqueue(operation="dequeue")]),
                ("not a queue operation", lone_date() + [enqueue(type="attachment")]),
                ("content not a string", lone_date() + [enqueue([AGENT_MESSAGE])]),
                ("malformed lines after the date", [enqueue()] + lone_date()
                 + [assistant("msg_other", "x"), result([]), {"type": "user", "message": "x"},
                    {"type": "assistant", "message": {"id": "m", "content": None}},
                    {"type": "user", "message": {"role": "user", "content": "hi"}},
                    {"type": "user", "message": {"content": ["x", {"type": "tool_result", "tool_use_id": {}}]}},
                    {"type": "assistant", "message": {"id": "m", "content": [{"type": "tool_use", "id": [],
                                                                              "name": "Bash",
                                                                              "input": {"command": DATE}}]}},
                    {"type": "assistant", "message": {"id": "m", "content": [{"type": "tool_use", "id": "t",
                                                                              "name": "Bash", "input": "x"}]}}]))
        self.check_received(rows, refused=False)


class OutsideBatchTests(HookCase):
    """outside_batch: a date in the call's own batch, or with its result after the call's line, doesn't count
    (R-BATCH)."""

    def test_a_date_in_the_calls_batch_doesnt_count(self):
        rows = (("the same batch", lambda tool_name: [enqueue(), assistant("msg_call", bash("toolu_date")),
                                                      result("toolu_date"), own_call(tool_name)]),
                ("a result after the call's line", lambda tool_name: [enqueue(), assistant("msg_date",
                                                                                           bash("toolu_date")),
                                                                      own_call(tool_name), result("toolu_date")]))
        self.check_received(rows, refused=True)


class RuleTests(HookCase):
    """arrival_after_date: pass when the last counted date's result follows every arrival, or a read from byte 0 holds
    no arrival; refuse otherwise (R-RULE, R-ORDER)."""

    def test_an_arrival_after_the_last_date_is_refused(self):
        rows = (("review #77 miss", review_77),
                ("a first-line arrival and no date", [enqueue()]),
                ("two dates, then an arrival", lone_date("toolu_d1", "msg_d1") + lone_date("toolu_d2", "msg_d2")
                 + [enqueue()]),
                ("an arrival, a date, then another arrival", [enqueue()] + lone_date() + [enqueue()]))
        self.check_received(rows, refused=True)

    def test_a_date_after_the_last_arrival_passes(self):
        # Mutation-red.
        tool_use, done = lone_date()
        rows = (("a lone date after the arrival", [enqueue(), tool_use, done]),
                ("tool_use, arrival, result", [tool_use, enqueue(), done]),
                ("several dates, the last after the arrival", lone_date("toolu_d1", "msg_d1") + [enqueue()]
                 + lone_date("toolu_d2", "msg_d2")),
                ("no arrival and no date", []),
                ("only other lines", [{"type": "system", "content": "x"}]))
        self.check_received(rows, refused=False)


class OpenTranscriptTests(HookCase):
    """open_transcript: the transcript must be a string path to a regular file, never a link; a link, folder or FIFO
    swapped in after the lstat the core sees is refused, and a FIFO at the path is never opened (R-PATH). The race
    tests run the core in-process with private copies of os and sys."""

    def test_an_unreadable_transcript_is_refused(self):
        folder = os.path.join(self.tmp, "folder")
        os.mkdir(folder)
        fifo = os.path.join(self.tmp, "fifo")
        os.mkfifo(fifo)
        links = {}
        for name, target in (("broken", os.path.join(self.tmp, "nowhere")), ("file", self.transcript),
                             ("folder", folder)):
            links[name] = os.path.join(self.tmp, "link-to-" + name)
            os.symlink(target, links[name])
        locked = self.write_transcript([])
        os.chmod(locked, 0)
        rows = (("absent", MISSING), ("number", 1), ("null", None), ("array", [self.transcript]),
                ("object", {"path": self.transcript}), ("boolean", True), ("empty", ""),
                ("no file", os.path.join(self.tmp, "nowhere")), ("folder", folder), ("FIFO", fifo),
                ("broken link", links["broken"]), ("link to a file", links["file"]),
                ("link to a folder", links["folder"]), ("mode 000", locked), ("NUL byte", self.transcript + "\0"))
        for name, value in rows:
            for tool_name, build, field in TOOLS:
                with self.subTest(row=name, tool=tool_name):
                    data = payload(tool_name, build(**{field: RECEIVED}), value)
                    if value is MISSING:
                        del data["transcript_path"]
                    result = self.run_raw(json.dumps(data).encode("utf-8"), timeout=5)
                    self.assert_refused(result, err=TRANSCRIPT_UNREADABLE)

    def raced(self, replace):
        """A Result for the core with self.transcript replaced by replace(path) after the lstat the core sees."""
        original = os.lstat(self.transcript)
        os.unlink(self.transcript)
        replace(self.transcript)
        return self.in_process(original)[0]

    def test_a_link_folder_or_fifo_swapped_in_is_refused_quickly(self):
        def link(path):
            target = os.path.join(self.tmp, "planted.jsonl")
            open(target, "wb").close()
            os.symlink(target, path)

        # The FIFO row is what fails without the fstat check; on macOS, reading a folder's descriptor already raises
        # IsADirectoryError, so the folder row is a second layer there.
        for name, replace, remove in (("link", link, os.unlink), ("folder", os.mkdir, os.rmdir),
                                      ("FIFO", os.mkfifo, os.unlink)):
            with self.subTest(row=name):
                try:
                    result = self.raced(replace)
                finally:
                    remove(self.transcript)
                    open(self.transcript, "wb").close()
                self.assertLess(result.seconds, 1.0)
                self.assert_refused(result, err=TRANSCRIPT_UNREADABLE)

    def test_a_fifo_is_never_opened_and_a_failed_open_closes_its_descriptor(self):
        def fdopen_fails(*args, **kwargs):
            raise OSError("simulated fdopen failure")

        def fstat_fails(descriptor):
            raise OSError("simulated fstat failure")

        with self.subTest(row="a FIFO at the path"):
            os.unlink(self.transcript)
            os.mkfifo(self.transcript)
            result, opens, _ = self.in_process()
            os.unlink(self.transcript)
            open(self.transcript, "wb").close()
            self.assertLess(result.seconds, 1.0)
            self.assert_refused(result, err=TRANSCRIPT_UNREADABLE)
            self.assertEqual([], [path for path in opens if path == self.transcript])
        for name, faults in (("fdopen raises", {"fdopen": fdopen_fails}), ("fstat raises", {"fstat": fstat_fails})):
            with self.subTest(row=name):
                # A file object left for garbage collection closes its descriptor too, but with a ResourceWarning.
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always", ResourceWarning)
                    result, opens, leaked = self.in_process(**faults)
                self.assertEqual([], [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)])
                self.assert_refused(result, err=TRANSCRIPT_UNREADABLE)
                self.assertEqual([self.transcript], opens)
                # in_process closes what the core left open, so it reports those descriptors instead.
                self.assertEqual([], leaked, "the core left these descriptors open")


class SettingsTests(unittest.TestCase):
    """.claude/settings.json: the committed PreToolUse entry runs the hook only for Agent and SendMessage (AC 6 at the
    matcher level, S-433)."""

    def test_the_committed_entry_runs_the_hook_only_for_agent_and_send_message(self):
        path = os.path.join(os.path.dirname(os.path.abspath(hook)), "..", "..", "..", "..", ".claude", "settings.json")
        with open(path, encoding="utf-8") as f:
            hooks = json.load(f)["hooks"]
        naming = [(event, entry) for event, entries in hooks.items() for entry in entries
                  if any("message-times" in item.get("command", "") for item in entry.get("hooks", []))]
        self.assertEqual([("PreToolUse", ENTRY)], naming)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        hook = sys.argv.pop(1)
    hook = HookCase.hook = os.path.abspath(hook)
    print("hook " + hook, file=sys.stderr)
    unittest.main(verbosity=2)
