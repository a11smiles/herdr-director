"""Tests for ../registry-reminder.sh, the PostToolUse (Agent|SendMessage) hook that reminds the architect to keep
STATE.md and the event log current, naming the agent and whether it has a Running agents row. Each test runs the
hook with CLAUDE_PROJECT_DIR set to a fresh temporary directory, never the live repository. Each TestCase class
covers one function of registry-reminder.py (or the launcher), named in its docstring.

Usage: python3 -I run_registry_reminder.py [path/to/registry-reminder.sh]   (default: ../registry-reminder.sh)
"""
import collections
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

here = os.path.dirname(os.path.abspath(__file__))
hook = os.path.join(here, "..", "registry-reminder.sh")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("run_message_times", os.path.join(here, "run_message_times.py"))
run_message_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_message_times)

TZ = "Log the event with state.sh log, which stamps the line from the clock."
GENERIC_NOTE = "registry-reminder hook: context unavailable."
FALLBACK = ("State: update .plans/STATE.md with .claude/scripts/state.sh (agent-start, agent-stop, queue-add, "
            "queue-remove, set-section). Log the event with state.sh log, which stamps the line from the clock.")
ROW_A1 = ("State: a1b2c3d4e5f6a7b8c has a Running agents row (qa-analyst, qa-x: check). Log the event with state.sh "
          "log, which stamps the line from the clock.")
NOROW_A1 = ("State: a1b2c3d4e5f6a7b8c (qa-analyst, qa-x: check) has no Running agents row: run state.sh agent-start "
            "a1b2c3d4e5f6a7b8c <role> <task> <since>. Log the event with state.sh log, which stamps the line from the "
            "clock.")
ROW_B1 = ("State: a1b2c3d4e5f6a7b8c has a Running agents row. Log the event with state.sh log, which stamps the line "
          "from the clock.")
# 200 characters each: the display limit.
ALPHA_200 = ("abcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghij"
             "abcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghij")
DIGITS_200 = ("0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789"
              "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789")

# The STATE.md fixture, in state.py's format, in parts that the malformed variants recombine.
TITLE = "# State\n\n"
SESSION = "## Session start\nStarted 08:00:00 EST.\n\n## Stack heads\n\n"
RUNNING = ("## Running agents\n| ID | Role | Task | Since |\n|---|---|---|---|\n"
           "| a1b2c3d4e5f6a7b8c | qa-analyst | qa-x: check | 10:00:00 EST |\n\n")
RETIRED = ("## Retired agents\n| ID | Role | Task | Since | Stopped |\n|---|---|---|---|---|\n"
           "| affff0000aaaa1111 | qa-analyst | qa-old: done | 09:00:00 EST | 09:30:00 EST |\n\n")
REST = "## Decision queue\n\n## Next step\nCheck a2222222222222222 next.\n\n## Pointers\n"
STATE = TITLE + SESSION + RUNNING + RETIRED + REST
MISSING = object()
Result = collections.namedtuple("Result", "code out err seconds cpu_seconds", defaults=(None,))


def agent(agent_id="a1b2c3d4e5f6a7b8c", status="async_launched", subagent_type="qa-analyst",
          description="qa-x: check"):
    """A PostToolUse payload for an Agent call; MISSING leaves a field out."""
    tool_input = {"description": description, "prompt": "Check it.", "subagent_type": subagent_type,
                  "run_in_background": True}
    tool_response = {"isAsync": True, "status": status, "agentId": agent_id}
    for fields in (tool_input, tool_response):
        for key in [key for key, value in fields.items() if value is MISSING]:
            del fields[key]
    return {"session_id": "test", "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_input": tool_input,
            "tool_response": tool_response}


def send(to):
    """A PostToolUse payload for a SendMessage call; MISSING leaves `to` out."""
    tool_input = {"to": to, "summary": "go on", "message": "Go on."}
    if to is MISSING:
        del tool_input["to"]
    return {"session_id": "test", "hook_event_name": "PostToolUse", "tool_name": "SendMessage",
            "tool_input": tool_input, "tool_response": {"success": True}}


class HookCase(run_message_times.HookCase):
    hook = hook
    prefix = "registry-reminder-tests-"
    Result = Result
    expected_tail = TZ

    def setUp(self):
        super().setUp()
        os.mkdir(os.path.join(self.project, ".plans"))
        self.state = os.path.join(self.project, ".plans", "STATE.md")
        os.makedirs(os.path.join(self.project, ".process"), exist_ok=True)
        with open(os.path.join(self.project, ".process", "project.json"), "w", encoding="utf-8") as file:
            json.dump({"state": {"file": ".plans/STATE.md"},
                       "scripts": {"state": ".claude/scripts/state.sh"}}, file)

    def write_state(self, text, newline=None):
        with open(self.state, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)

    def context_of(self, data, **options):
        """The additionalContext of a run, after the checks every case shares."""
        return self.checked(self.run_raw(data, **options))

    def checked(self, result):
        """The additionalContext, after the checks every case shares: exit 0, exactly one JSON object on stdout,
        a context ending with TZ and at most 10,000 characters."""
        self.assertEqual(0, result.code, result.err)
        if result.out == "":
            self.assertEqual((result.out, result.err), ("", ""))
            return ""
        self.assertTrue(result.out.endswith("\n") and result.out.count("\n") == 1, repr(result.out[:300]))
        value = json.loads(result.out)
        self.assertEqual({"hookSpecificOutput"}, set(value))
        self.assertEqual({"hookEventName", "additionalContext"}, set(value["hookSpecificOutput"]))
        self.assertEqual("PostToolUse", value["hookSpecificOutput"]["hookEventName"])
        context = value["hookSpecificOutput"]["additionalContext"]
        self.assertIsInstance(context, str)
        self.assertTrue(context.endswith(self.expected_tail), repr(context[-300:]))
        self.assertLessEqual(len(context), 10000)
        return context

    def context(self, payload, **options):
        return self.context_of(json.dumps(payload).encode("utf-8"), **options)


class ReminderTests(unittest.TestCase):
    """registry-reminder.sh: the reminder text."""

    def test_the_reminder_names_state_md_its_commands_and_the_log(self):
        with tempfile.TemporaryDirectory(prefix="registry-reminder-tests-") as tmp:
            done = subprocess.run([hook], text=True, capture_output=True, input="{}", cwd=tmp, timeout=30,
                                  env={"PATH": "/usr/bin:/bin", "HOME": tmp})
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": FALLBACK}},
                         json.loads(done.stdout))


class AgentMatchTests(HookCase):
    """agent_context: a launched agent's ID is matched exactly against the Running agents ID column (A1, A2, A5)."""

    def test_a_launched_agent_with_a_running_row_names_its_id_type_and_description(self):
        self.write_state(STATE)
        self.assertEqual(ROW_A1, self.context(agent()))

    def test_a_launched_agent_without_a_running_row_asks_for_agent_start(self):
        self.write_state(STATE)
        self.assertEqual("State: a9999999999999999 (qa-analyst, qa-x: check) has no Running agents row: run state.sh "
                         "agent-start a9999999999999999 <role> <task> <since>. Log the event with state.sh log, which "
                         "stamps the line from the clock.",
                         self.context(agent(agent_id="a9999999999999999")))

    def test_a_prefix_or_a_case_variant_of_a_running_id_is_not_a_match(self):
        self.write_state(STATE)
        rows = [("a1b2c3d4e5f6a7b8", "State: a1b2c3d4e5f6a7b8 (qa-analyst, qa-x: check) has no Running agents row: run "
                 "state.sh agent-start a1b2c3d4e5f6a7b8 <role> <task> <since>. Log the event with state.sh log, which "
                 "stamps the line from the clock."),
                ("A1B2C3D4E5F6A7B8C", "State: A1B2C3D4E5F6A7B8C (qa-analyst, qa-x: check) has no Running agents row: "
                 "run state.sh agent-start A1B2C3D4E5F6A7B8C <role> <task> <since>. Log the event with state.sh log, "
                 "which stamps the line from the clock.")]
        for agent_id, expected in rows:
            with self.subTest(agent_id=agent_id):
                self.assertEqual(expected, self.context(agent(agent_id=agent_id)))


class AgentScopeTests(HookCase):
    """running_ids: only the Running agents table counts, never Retired agents or other text (A3, A4)."""

    def test_an_id_only_in_retired_agents_has_no_running_row(self):
        self.write_state(STATE)
        self.assertEqual("State: affff0000aaaa1111 (qa-analyst, qa-x: check) has no Running agents row: run state.sh "
                         "agent-start affff0000aaaa1111 <role> <task> <since>. Log the event with state.sh log, which "
                         "stamps the line from the clock.",
                         self.context(agent(agent_id="affff0000aaaa1111")))

    def test_an_id_only_in_other_text_has_no_running_row(self):
        self.write_state(STATE)
        self.assertEqual("State: a2222222222222222 (qa-analyst, qa-x: check) has no Running agents row: run state.sh "
                         "agent-start a2222222222222222 <role> <task> <since>. Log the event with state.sh log, which "
                         "stamps the line from the clock.",
                         self.context(agent(agent_id="a2222222222222222")))


class AgentGuardTests(HookCase):
    """agent_context: anything but a usable async launch is the general reminder (A6, A7, A8)."""

    def test_a_completed_foreground_agent_is_the_general_reminder(self):
        self.write_state(STATE)
        self.assertEqual(FALLBACK, self.context(agent(status="completed")))

    def test_an_unusable_response_id_or_input_is_the_general_reminder(self):
        self.write_state(STATE)
        rows = [("agentId missing", agent(agent_id=MISSING)), ("agentId empty", agent(agent_id="")),
                ("agentId 123", agent(agent_id=123)), ("agentId null", agent(agent_id=None)),
                ("status missing", agent(status=MISSING))]
        for name, value in (("tool_response list", ["a1b2c3d4e5f6a7b8c"]), ("tool_response string", "async_launched"),
                            ("tool_input list", ["qa-analyst"]), ("tool_input string", "qa-x: check")):
            payload = agent()
            payload["tool_response" if name.startswith("tool_response") else "tool_input"] = value
            rows.append((name, payload))
        for name, payload in rows:
            with self.subTest(row=name):
                self.assertEqual(FALLBACK, self.context(payload))

    def test_an_unusable_type_or_description_is_the_general_reminder(self):
        self.write_state(STATE)
        for field in ("subagent_type", "description"):
            for value in (MISSING, "", 123, None):
                with self.subTest(field=field, value=repr(value) if value is not MISSING else "missing"):
                    self.assertEqual(FALLBACK, self.context(agent(**{field: value})))


class SendMatchTests(HookCase):
    """send_context: `to` is matched exactly against the Running agents ID column (B1, B2)."""

    def test_a_message_to_a_running_id_confirms_its_row(self):
        self.write_state(STATE)
        self.assertEqual(ROW_B1, self.context(send("a1b2c3d4e5f6a7b8c")))

    def test_a_message_to_an_unknown_id_asks_for_agent_start(self):
        self.write_state(STATE)
        self.assertEqual("State: a9999999999999999 has no Running agents row (SendMessage `to` may be a name; rows are "
                         "keyed by agent ID): if it is running, run state.sh agent-start <id> <role> <task> <since>. "
                         "Log the event with state.sh log, which stamps the line from the clock.",
                         self.context(send("a9999999999999999")))


class SendNameTests(HookCase):
    """send_context: a name never matches another column of the Running agents table (B3, B4)."""

    def test_a_name_found_only_in_a_task_cell_has_no_row(self):
        self.write_state(STATE)
        self.assertEqual("State: qa-x has no Running agents row (SendMessage `to` may be a name; rows are keyed by "
                         "agent ID): if it is running, run state.sh agent-start <id> <role> <task> <since>. Log the "
                         "event with state.sh log, which stamps the line from the clock.", self.context(send("qa-x")))

    def test_a_message_to_main_has_no_row(self):
        self.write_state(STATE)
        self.assertEqual("State: main has no Running agents row (SendMessage `to` may be a name; rows are keyed by "
                         "agent ID): if it is running, run state.sh agent-start <id> <role> <task> <since>. Log the "
                         "event with state.sh log, which stamps the line from the clock.", self.context(send("main")))


class SendGuardTests(HookCase):
    """send_context: an unusable `to` or tool_input is the general reminder (B5)."""

    def test_an_unusable_to_or_input_is_the_general_reminder(self):
        self.write_state(STATE)
        rows = [("to missing", send(MISSING)), ("to object", send({"id": "a1b2c3d4e5f6a7b8c"})),
                ("to list", send(["a1b2c3d4e5f6a7b8c"])), ("to empty", send(""))]
        for name, value in (("tool_input list", ["a1b2c3d4e5f6a7b8c"]), ("tool_input string", "a1b2c3d4e5f6a7b8c")):
            payload = send("a1b2c3d4e5f6a7b8c")
            payload["tool_input"] = value
            rows.append((name, payload))
        for name, payload in rows:
            with self.subTest(row=name):
                self.assertEqual(FALLBACK, self.context(payload))


class ShowTests(HookCase):
    """show: an echoed value is cut to 200 characters with line breaks replaced, for display only (B6)."""

    def test_unsafe_or_long_values_are_escaped_and_cut_for_display(self):
        self.write_state(STATE)
        tail = (" has no Running agents row (SendMessage `to` may be a name; rows are keyed by agent ID): if it is "
                "running, run state.sh agent-start <id> <role> <task> <since>. Log the event with state.sh log, which "
                "stamps the line from the clock.")
        rows = [("a1\nb2", "State: a1 b2" + tail), ("a1\r\nb2", "State: a1  b2" + tail),
                ('q"x', 'State: q"x' + tail), ("back\\slash", "State: back\\slash" + tail),
                ("café", "State: café" + tail)]
        for to, expected in rows:
            with self.subTest(to=to):
                self.assertEqual(expected, self.context(send(to)))
        with self.subTest(row="non-ASCII is escaped"):
            result = self.run_raw(json.dumps(send("café")).encode("utf-8"))
            self.assertIn("caf\\u00e9", result.out)
        with self.subTest(row="20,000-character description"):
            self.assertEqual(200, len(ALPHA_200))
            self.assertEqual("State: a9999999999999999 (qa-analyst, " + ALPHA_200 + ") has no Running agents row: "
                             "run state.sh agent-start a9999999999999999 <role> <task> <since>. Log the event with "
                             "state.sh log, which stamps the line from the clock.",
                             self.context(agent(agent_id="a9999999999999999", description="abcdefghij" * 2000)))

    def test_matching_uses_the_whole_value_not_the_displayed_one(self):
        self.write_state(TITLE + SESSION + "## Running agents\n| ID | Role | Task | Since |\n|---|---|---|---|\n| "
                         + "0123456789" * 30 + " | qa-analyst | qa-long: check | 10:00:00 EST |\n\n" + RETIRED + REST)
        self.assertEqual(200, len(DIGITS_200))
        with self.subTest(tool="SendMessage"):
            self.assertEqual("State: " + DIGITS_200 + " has a Running agents row. Log the event with state.sh log, "
                             "which stamps the line from the clock.", self.context(send("0123456789" * 30)))
        with self.subTest(tool="Agent"):
            self.assertEqual("State: " + DIGITS_200 + " has a Running agents row (qa-analyst, qa-x: check). Log the "
                             "event with state.sh log, which stamps the line from the clock.",
                             self.context(agent(agent_id="0123456789" * 30)))


class ReadStateTests(HookCase):
    """read_state: a missing, unreadable or non-regular STATE.md is the general reminder (C1, C2, C3)."""

    def test_a_missing_state_file_is_the_general_reminder(self):
        self.assertEqual(FALLBACK, self.context(agent()))

    def test_an_unreadable_state_file_is_the_general_reminder(self):
        self.write_state(STATE)
        os.chmod(self.state, 0)
        self.assertEqual(FALLBACK, self.context(agent()))

    def test_a_directory_symlink_or_fifo_is_the_general_reminder_quickly(self):
        def symlink():
            target = os.path.join(self.tmp, "elsewhere.md")
            with open(target, "w", encoding="utf-8") as f:
                f.write(STATE)
            os.symlink(target, self.state)

        for name, make in (("directory", lambda: os.mkdir(self.state)), ("symlink", symlink),
                           ("fifo", lambda: os.mkfifo(self.state))):
            with self.subTest(kind=name):
                if os.path.isdir(self.state) and not os.path.islink(self.state):
                    os.rmdir(self.state)
                elif os.path.lexists(self.state):
                    os.unlink(self.state)
                make()
                context, opened = self.watched(self.state, lambda: self.context(agent(), timeout=5))
                self.assertEqual(FALLBACK, context)
                # Blocking is seen, not timed: under load a healthy hook can take over a second (#1212).
                self.assertEqual([], opened, "the hook opened STATE.md for reading")


class ReadStateLimitTests(HookCase):
    """read_state: STATE.md must be strict UTF-8 and at most 64 KiB (C8, C9)."""

    def test_an_invalid_utf8_byte_is_the_general_reminder(self):
        with open(self.state, "wb") as f:
            f.write((TITLE + SESSION + RUNNING + RETIRED).encode("utf-8")
                    + b"## Decision queue\n\n## Next step\nCheck \xff next.\n\n## Pointers\n")
        self.assertEqual(FALLBACK, self.context(agent()))

    def test_64_kib_parses_and_one_byte_more_is_the_general_reminder(self):
        fill = 64 * 1024 - len(STATE.encode("utf-8"))
        for size, line, expected in ((65536, "x" * (fill - 1) + "\n", ROW_A1), (65537, "x" * fill + "\n", FALLBACK)):
            with self.subTest(size=size):
                self.write_state(STATE + line)
                self.assertEqual(size, os.path.getsize(self.state))
                self.assertEqual(expected, self.context(agent()))


class RaceCase(HookCase):
    """Runs the core in-process with private copies of os and sys, so its own os.lstat or os.fstat reports the
    original regular file while the real file is now something else."""

    def raced(self, replace, fstat_size=None):
        """A Result for A1's input, with STATE.md replaced by replace(path) after the lstat the core sees, and
        optionally its fstat size reported as fstat_size."""
        self.write_state(STATE)
        original = os.lstat(self.state)
        os.unlink(self.state)
        replace(self.state)
        self.addCleanup(setattr, sys, "dont_write_bytecode", sys.dont_write_bytecode)
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(
            "registry_reminder_under_test", os.path.join(os.path.dirname(os.path.abspath(hook)), "registry-reminder.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        own_os = types.ModuleType("os")
        own_os.__dict__.update(os.__dict__)
        own_os.environ = dict(os.environ, CLAUDE_PROJECT_DIR=self.project)
        calls = []

        def lstat(path, *args, **kwargs):
            if path == self.state:
                calls.append(path)
                return original
            return os.lstat(path, *args, **kwargs)

        def fstat(descriptor):
            real = os.fstat(descriptor)
            if fstat_size is None:
                return real
            return os.stat_result((real.st_mode, real.st_ino, real.st_dev, real.st_nlink, real.st_uid, real.st_gid,
                                   fstat_size, int(real.st_atime), int(real.st_mtime), int(real.st_ctime)))

        own_os.lstat = lstat
        own_os.fstat = fstat
        own_sys = types.ModuleType("sys")
        own_sys.__dict__.update(sys.__dict__)
        own_sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps(agent()).encode("utf-8")))
        own_sys.stdout = io.StringIO()
        module.os, module.sys = own_os, own_sys
        box = {}
        worker = threading.Thread(target=lambda: box.update(code=module.main()), daemon=True)
        started = time.monotonic()
        worker.start()
        worker.join(2)
        seconds = time.monotonic() - started
        if worker.is_alive():
            # The open is blocked on the FIFO: open it for writing once so the thread gets through and ends.
            os.close(os.open(self.state, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(2)
        # Without this, a core that stopped calling lstat would pass every race test without being raced.
        self.assertGreaterEqual(len(calls), 1, "the core never called lstat on STATE.md")
        return Result(box.get("code"), own_sys.stdout.getvalue(), "", seconds)


class FifoRaceTests(RaceCase):
    """read_state: a FIFO swapped in after the lstat is the general reminder, never read as STATE.md."""

    def test_a_fifo_after_the_lstat_is_the_general_reminder_quickly(self):
        result = self.raced(os.mkfifo)
        self.assertLess(result.seconds, 1.0)
        self.assertEqual(FALLBACK, self.checked(result))

    def test_a_fifo_holding_valid_state_text_after_the_lstat_is_the_general_reminder(self):
        fifo = os.path.join(self.tmp, "fed.fifo")
        os.mkfifo(fifo)
        # O_RDWR opens a FIFO without a reader and without blocking; the writer stays open during the whole run. The
        # FIFO, already holding the state text, is renamed over STATE.md after the core's lstat.
        with open(fifo, "r+b", buffering=0, opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as writer:
            writer.write(STATE.encode("utf-8"))
            result = self.raced(lambda path: os.rename(fifo, path))
            self.assertLess(result.seconds, 1.0)
            self.assertEqual(FALLBACK, self.checked(result))


class RaceTests(RaceCase):
    """read_state: a symlink after the lstat, or a file over the cap that fstat reports small, is the general
    reminder."""

    def test_a_symlink_after_the_lstat_is_the_general_reminder(self):
        def planted(path):
            target = os.path.join(self.tmp, "planted.md")
            with open(target, "w", encoding="utf-8") as f:
                f.write(STATE)
            os.symlink(target, path)

        self.assertEqual(FALLBACK, self.checked(self.raced(planted)))

    def test_a_file_over_the_cap_that_fstat_reports_small_is_the_general_reminder(self):
        def grown(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(STATE + "x" * (64 * 1024 - len(STATE.encode("utf-8"))) + "\n")

        self.assertEqual(FALLBACK, self.checked(self.raced(grown, fstat_size=100)))


class RunningIdsTests(HookCase):
    """running_ids: the Running agents table must be the one state.py writes; an empty one has no rows (C4-C6)."""

    def test_a_changed_header_is_the_general_reminder(self):
        self.write_state(TITLE + SESSION + "## Running agents\n| ID | Role | Task |\n|---|---|---|---|\n"
                         "| a1b2c3d4e5f6a7b8c | qa-analyst | qa-x: check | 10:00:00 EST |\n\n" + RETIRED + REST)
        self.assertEqual(FALLBACK, self.context(agent()))

    def test_a_row_with_3_cells_or_no_closing_pipe_is_the_general_reminder(self):
        head = "## Running agents\n| ID | Role | Task | Since |\n|---|---|---|---|\n"
        for name, row in (("3 cells", "| a1b2c3d4e5f6a7b8c | qa-analyst | qa-x: check |\n"),
                          ("no closing pipe", "| a1b2c3d4e5f6a7b8c | qa-analyst | qa-x: check | 10:00:00 EST\n")):
            with self.subTest(row=name):
                self.write_state(TITLE + SESSION + head + row + "\n" + RETIRED + REST)
                self.assertEqual(FALLBACK, self.context(agent()))

    def test_an_empty_running_section_has_no_rows(self):
        self.write_state(TITLE + SESSION + "## Running agents\n\n" + RETIRED + REST)
        self.assertEqual(NOROW_A1, self.context(agent()))


class LoadTests(HookCase):
    """load: STATE.md must have the title and the seven sections in order; CRLF reads like LF (C7, C10)."""

    def test_a_file_without_the_fixed_layout_is_the_general_reminder(self):
        rows = [("sections out of order", TITLE + SESSION + RETIRED + RUNNING + REST),
                ("sections out of order, Running agents intact", TITLE + "## Stack heads\n\n## Session start\nStarted "
                 "08:00:00 EST.\n\n" + RUNNING + RETIRED + REST),
                ("title missing", SESSION + RUNNING + RETIRED + REST),
                ("text before the first section", TITLE + "Stray text.\n\n" + SESSION + RUNNING + RETIRED + REST)]
        for name, text in rows:
            with self.subTest(row=name):
                self.write_state(text)
                self.assertEqual(FALLBACK, self.context(agent()))

    def test_crlf_line_endings_read_like_lf(self):
        self.write_state(STATE, newline="\r\n")
        with open(self.state, "rb") as f:
            self.assertIn(b"# State\r\n\r\n## Session start\r\n", f.read())
        self.assertEqual(ROW_A1, self.context(agent()))


class StateScriptTests(HookCase):
    """running_ids and load, differential with state.sh: a row it writes matches; after agent-stop it doesn't (C11)."""

    def test_rows_written_by_state_sh_are_read_back(self):
        scripts = os.path.join(self.project, ".claude", "scripts")
        os.makedirs(scripts)
        for name in ("state.sh", "state.py"):
            shutil.copy2(os.path.join(os.path.dirname(os.path.abspath(hook)), "..", "..", "..", "..", ".claude", "scripts",
                                      name),
                         os.path.join(scripts, name))
        # state.py loads ../hooks/lib/ beside its real path (#485).
        shutil.copytree(os.path.join(os.path.dirname(os.path.abspath(hook)), "lib"),
                        os.path.join(self.project, ".claude", "hooks", "lib"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        state_sh = os.path.join(scripts, "state.sh")
        for command, expected in ((["agent-start", "a1b2c3d4e5f6a7b8c", "qa-analyst", "qa-x: check", "10:00:00 EST"],
                                   ROW_A1), (["agent-stop", "a1b2c3d4e5f6a7b8c", "10:05:00 EST"], NOROW_A1)):
            with self.subTest(command=command[0]):
                done = subprocess.run([state_sh] + command, capture_output=True, text=True, env=self.env,
                                      cwd=self.tmp, timeout=30)
                self.assertEqual(0, done.returncode, done.stderr)
                self.assertEqual(expected, self.context(agent()))


class ProjectTests(HookCase):
    """project_dir: without CLAUDE_PROJECT_DIR, the repository that holds the hook (C12)."""

    def test_without_claude_project_dir_it_reads_the_hooks_repository(self):
        copy = os.path.join(self.tmp, "copy")
        copied = os.path.join(copy, ".process", "adapters", "claude", "hooks")
        os.makedirs(copied)
        shutil.copy2(os.path.join(self.project, ".process", "project.json"), os.path.join(copy, ".process"))
        os.makedirs(os.path.join(copy, ".plans"))
        for name in ("registry-reminder.sh", "registry-reminder.py"):
            shutil.copy2(os.path.join(os.path.dirname(os.path.abspath(hook)), name), os.path.join(copied, name))
        shutil.copytree(os.path.join(os.path.dirname(os.path.abspath(hook)), "lib"),
                        os.path.join(copied, "lib"), ignore=shutil.ignore_patterns("__pycache__"))
        with open(os.path.join(copy, ".plans", "STATE.md"), "w", encoding="utf-8") as f:
            f.write(STATE)
        env = dict(self.env)
        del env["CLAUDE_PROJECT_DIR"]
        self.assertEqual(ROW_A1, self.context(agent(), env=env,
                                              target=os.path.join(copied, "registry-reminder.sh")))


class ReadInputTests(HookCase):
    """read_input: stdin that isn't a JSON object is the general reminder (D1, D2, D3)."""

    def test_empty_stdin_is_the_general_reminder(self):
        self.write_state(STATE)
        self.assertEqual(FALLBACK, self.context_of(b""))

    def test_stdin_that_is_not_json_is_the_general_reminder(self):
        self.write_state(STATE)
        self.assertEqual(FALLBACK, self.context_of(b"not json"))

    def test_json_that_is_not_an_object_is_the_general_reminder(self):
        self.write_state(STATE)
        for data in (b"[]", b'"x"', b"null"):
            with self.subTest(stdin=data):
                self.assertEqual(FALLBACK, self.context_of(data))


class ReadInputBytesTests(HookCase):
    """read_input: stdin is read as strict UTF-8 (D4)."""

    def test_invalid_utf8_on_stdin_is_the_general_reminder(self):
        self.write_state(STATE)
        self.assertEqual(FALLBACK, self.context_of(b'{"session_id": "test", "hook_event_name": "PostToolUse", '
                                                   b'"tool_name": "SendMessage", "tool_input": {"to": '
                                                   b'"a1b2c3d4e5f6a7b8c\xff"}, "tool_response": {"success": true}}'))


class ContextTests(HookCase):
    """context: a tool other than Agent or SendMessage is the general reminder (D5)."""

    def test_another_tool_is_the_general_reminder(self):
        self.write_state(STATE)
        payload = agent()
        payload["tool_name"] = "Bash"
        self.assertEqual(FALLBACK, self.context(payload))


# D0: the shape of a captured background Agent call and a SendMessage call (tool_use input and toolUseResult),
# with every ID, path and text replaced by synthetic values.
REAL_AGENT = {"session_id": "00000000-0000-4000-8000-000000000000", "hook_event_name": "PostToolUse",
              "tool_name": "Agent",
              "tool_input": {"description": "qa-x: check", "subagent_type": "qa-analyst",
                             "prompt": "Synthetic prompt text.", "run_in_background": "true"},
              "tool_response": {"isAsync": True, "status": "async_launched", "agentId": "a1b2c3d4e5f6a7b8c",
                                "description": "qa-x: check", "resolvedModel": "synthetic-model",
                                "prompt": "Synthetic prompt text.", "outputFile": "/synthetic/output/file.output",
                                "canReadOutputFile": True, "canContinueAgent": True}}
REAL_SEND = {"session_id": "00000000-0000-4000-8000-000000000000", "hook_event_name": "PostToolUse",
             "tool_name": "SendMessage",
             "tool_input": {"to": "a1b2c3d4e5f6a7b8c", "summary": "Synthetic summary", "message": "Synthetic message.",
                            "type": "message", "recipient": "a1b2c3d4e5f6a7b8c", "recipient_kind": "agent",
                            "content": "Synthetic message."},
             "tool_response": {"success": True, "message": "Synthetic delivery note.",
                               "resumedAgentId": "a1b2c3d4e5f6a7b8c", "revivedAgentId": "a1b2c3d4e5f6a7b8c",
                               "pin": {"id": "synthetic-pin", "name": "synthetic", "ref": "synthetic-ref"}}}


class RealPayloadTests(HookCase):
    """main: real payload shapes, and 2 MB payloads in under 1 s (D0, D6)."""

    def test_captured_payload_shapes_give_the_row_results(self):
        self.write_state(STATE)
        for name, payload, expected in (("Agent", REAL_AGENT, ROW_A1), ("SendMessage", REAL_SEND, ROW_B1)):
            with self.subTest(tool=name):
                self.assertEqual(expected, self.context(payload))

    def test_2_mb_prompt_and_content_finish_in_under_1_second(self):
        self.write_state(STATE)
        payload = agent()
        payload["tool_input"]["prompt"] = "p" * (2 * 1024 * 1024)
        payload["tool_response"]["content"] = [{"type": "text", "text": "c" * (2 * 1024 * 1024)}]
        data = json.dumps(payload).encode("utf-8")
        result = self.run_raw(data)
        self.assertLess(result.cpu_seconds, 1.0)
        self.assertEqual(ROW_A1, self.context_of(data))


class GuardTests(HookCase):
    """main: an ordinary exception is the general reminder and exit 0; KeyboardInterrupt, SystemExit and
    GeneratorExit propagate (E3, product owner approval Q-2125)."""

    def test_an_unexpected_exception_is_the_general_reminder(self):
        self.write_state(STATE)
        core = os.path.join(os.path.dirname(os.path.abspath(hook)), "registry-reminder.py")
        for fault in ("KeyError", "MemoryError", "RecursionError"):
            env = dict(self.env, REGISTRY_REMINDER_FAULT=fault)
            # Through the launcher, and the core alone, since the launcher would also hide a core that crashed.
            for name, target in (("launcher", None), ("core", ["python3", "-I", "-B", core])):
                with self.subTest(fault=fault, run=name):
                    self.assertEqual(FALLBACK, self.context(agent(), env=env, target=target))

    def test_an_interrupt_or_exit_propagates_out_of_main(self):
        self.write_state(STATE)
        core = os.path.join(os.path.dirname(os.path.abspath(hook)), "registry-reminder.py")
        env = dict(self.env, REGISTRY_REMINDER_FAULT="KeyboardInterrupt")
        with self.subTest(run="core alone: the interrupt ends the process, with no reminder"):
            result = self.run_raw(json.dumps(agent()).encode("utf-8"), env=env, target=["python3", "-I", "-B", core])
            self.assertNotEqual(0, result.code)
            self.assertEqual("", result.out)
            self.assertIn("KeyboardInterrupt: simulated by REGISTRY_REMINDER_FAULT", result.err)
        with self.subTest(run="launcher: a failed core is still the generic note and exit 0"):
            self.expected_tail = GENERIC_NOTE
            self.assertEqual(GENERIC_NOTE, self.context(agent(), env=env))
        self.addCleanup(setattr, sys, "dont_write_bytecode", sys.dont_write_bytecode)
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location("registry_reminder_guard_under_test", core)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for error in (KeyboardInterrupt, SystemExit, GeneratorExit):
            with self.subTest(run="in process: raised by context(), main()'s guarded call", error=error.__name__):
                def context(error=error):
                    raise error("raised in the guarded call")
                module.context = context
                with self.assertRaises(error), contextlib.redirect_stdout(io.StringIO()) as out:
                    module.main()
                self.assertEqual("", out.getvalue())


class LauncherTests(HookCase):
    """registry-reminder.sh: without python3, or when the core fails, the general reminder, and always exit 0
    (E1, E2, E6)."""
    expected_tail = GENERIC_NOTE

    def test_without_python3_it_prints_the_general_reminder_json(self):
        with self.subTest(row="the temp folder is this runner's, and HOME and CLAUDE_PROJECT_DIR are inside it"):
            # Mutation-red: a HookCase without its prefix, HOME or CLAUDE_PROJECT_DIR.
            self.assertEqual((True, self.tmp, os.path.join(self.tmp, "project"), hook),
                             (os.path.basename(self.tmp).startswith("registry-reminder-tests-"), self.env.get("HOME"),
                              self.env.get("CLAUDE_PROJECT_DIR"), self.hook))
        self.write_state(STATE)
        result = self.run_raw(json.dumps(agent()).encode("utf-8"), env=dict(self.env, PATH="/bin"))
        self.assertEqual("", result.err)
        self.assertEqual(GENERIC_NOTE, self.checked(result))

    def test_the_general_reminder_line_is_printed_exactly_as_written(self):
        """The launcher keeps its general-reminder line byte for byte, leading and trailing blanks and backslashes
        included (#2301: the line's reading must not trim it). The line is swapped, in a copy of the launcher, for one
        with a leading space and tab, a backslash and a trailing space, and the copy runs with no python3."""
        with open(self.hook, encoding="utf-8") as file:
            text = file.read()
        general = '{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "%s"}}' % GENERIC_NOTE
        self.assertEqual(1, text.count(general))
        line = " \t\\n  " + general + " \\ "
        copy = os.path.join(self.tmp, "registry-reminder-copy.sh")
        with open(copy, "w", encoding="utf-8") as file:
            file.write(text.replace(general, line))
        result = self.run_raw(json.dumps(agent()).encode("utf-8"), env=dict(self.env, PATH="/bin"),
                              target=["/bin/bash", copy])
        self.assertEqual(("", 0), (result.err, result.code))
        self.assertEqual(line + "\n", result.out)

    def test_a_broken_core_gives_the_general_reminder(self):
        self.write_state(STATE)
        fakebin = os.path.join(self.tmp, "fakebin")
        os.mkdir(fakebin)
        line = '{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "x"}}'
        rows = [("garbage, exit 0", "printf 'garbage\\n'\nexit 0\n", GENERIC_NOTE),
                ("garbage, exit 1", "printf 'garbage\\n'\nexit 1\n", GENERIC_NOTE),
                ("two JSON lines, exit 0", "printf '%s\\n%s\\n' '" + line + "' '" + line + "'\nexit 0\n", GENERIC_NOTE),
                ("exit 139", "exit 139\n", GENERIC_NOTE), ("nothing, exit 0", "exit 0\n", "")]
        for name, body, expected in rows:
            with self.subTest(fake=name):
                with open(os.path.join(fakebin, "python3"), "w", encoding="utf-8") as f:
                    f.write("#!/bin/sh\n" + body)
                os.chmod(os.path.join(fakebin, "python3"), 0o755)
                env = dict(self.env, PATH=os.pathsep.join([fakebin, "/usr/bin", "/bin"]))
                self.assertEqual(expected, self.context(agent(), env=env))

    def test_a_closed_or_broken_stdout_still_exits_0_silently(self):
        self.write_state(STATE)
        data = json.dumps(agent()).encode("utf-8")
        core = os.path.join(os.path.dirname(os.path.abspath(hook)), "registry-reminder.py")
        with self.subTest(row="launcher, stdout closed"):
            done = subprocess.run(["/bin/bash", "-c", 'exec 1>&-; exec "$0"', hook], input=data,
                                  stderr=subprocess.PIPE, env=self.env, cwd=self.tmp, timeout=30)
            self.assertEqual(0, done.returncode)
            self.assertNotIn(b"Traceback", done.stderr)
            self.assertEqual(b"", done.stderr)
        for name, command in (("launcher, broken pipe", [hook]), ("core, broken pipe", ["python3", "-I", "-B", core])):
            with self.subTest(row=name):
                reader, writer = os.pipe()
                os.close(reader)
                try:
                    done = subprocess.run(command, input=data, stdout=writer, stderr=subprocess.PIPE, env=self.env,
                                          cwd=self.tmp, timeout=30)
                finally:
                    os.close(writer)
                self.assertEqual(0, done.returncode)
                self.assertNotIn(b"Traceback", done.stderr)
                self.assertEqual(b"", done.stderr)


class ReadOnlyTests(HookCase):
    """main: the hook writes nothing and leaves no __pycache__, with or without a state file (E4)."""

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
        for present, expected in ((False, FALLBACK), (True, ROW_A1)):
            with self.subTest(present=present):
                if present:
                    self.write_state(STATE)
                before = self.snapshot()
                self.assertEqual(expected, self.context(agent()))
                self.assertEqual(before, self.snapshot())
                self.assertFalse(os.path.exists(os.path.join(os.path.dirname(os.path.abspath(hook)), "__pycache__")))


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        hook = sys.argv.pop(1)
    hook = HookCase.hook = os.path.abspath(hook)
    print("hook " + hook, file=sys.stderr)
    unittest.main(verbosity=2)
