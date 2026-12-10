"""The message-times hook core: 'about HH:MM' refusals and the 'received by' check against the session transcript."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

CORE = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/message-times.py"
DATE = "date '+%H:%M:%S %Z'"
RECEIVED = "received by 12:34:56 EST"


class Reply:
    def __init__(self, returncode, stderr):
        self.returncode, self.stderr = returncode, stderr


def run_core(event, environment=None):
    """Run the hook core in-process on the event (bytes or an object) as its launcher does."""
    raw = event if isinstance(event, bytes) else json.dumps(event).encode()
    stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")
    err = io.StringIO()
    code = 0
    with patch.object(sys, "stdin", stdin), patch.object(sys, "dont_write_bytecode", True), \
            patch.dict(os.environ, environment or {}), contextlib.redirect_stderr(err):
        if "MESSAGE_TIMES_DEADLINE_SECONDS" not in (environment or {}):
            os.environ.pop("MESSAGE_TIMES_DEADLINE_SECONDS", None)
        try:
            runpy.run_path(str(CORE), run_name="__main__")
        except SystemExit as stop:
            code = stop.code
    return Reply(code, err.getvalue().encode())


def date_call(message, call):
    return {"type": "assistant", "message": {"id": message, "content": [
        {"type": "tool_use", "id": call, "name": "Bash", "input": {"command": DATE}}]}}


def date_result(call, error=False):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": call,
                                                     "is_error": error}]}}


def arrival(kind="<agent-message"):
    return {"type": "queue-operation", "operation": "enqueue", "content": kind + " from='x'>hello"}


def send(text, path, tool="SendMessage", call_id="call-1"):
    return {"tool_name": tool, "tool_use_id": call_id, "transcript_path": path, "tool_input": {"message": text}}


class MessageTimesTests(unittest.TestCase):
    def transcript(self, lines, padding=0):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "t.jsonl"
        body = "".join(json.dumps(line) + "\n" for line in lines)
        path.write_text(("x" * 1000 + "\n") * padding + body)
        return str(path)

    def test_an_approximate_time_is_refused_in_each_message_field_unless_fenced(self):
        message = "Write the time from a `date` call"
        table = (
            ("SendMessage", {"message": "done about 12:34"}, 2), ("SendMessage", {"summary": "around 9:05"}, 2),
            ("SendMessage", {"content": {"a": ["x", {"b": "~ 10:10"}]}}, 2),
            ("Agent", {"prompt": "ABOUT 12:34"}, 2), ("Agent", {"description": "about 12:34"}, 2),
            ("SendMessage", {"message": "about 12:345"}, 0), ("SendMessage", {"message": "about 12:34:56"}, 2),
            ("SendMessage", {"message": "```\nabout 12:34\n```\nok"}, 0),
            ("SendMessage", {"message": "```\nabout 12:34\nunterminated"}, 2),
            ("SendMessage", {"message": "a\r```\nabout 12:34\n```"}, 2),
            ("SendMessage", {"message": 5, "summary": None, "content": [True, 1.5]}, 0),
            ("SendMessage", {"prompt": "about 12:34"}, 0), ("Agent", {"message": "about 12:34"}, 0),
            ("Bash", {"message": "about 12:34"}, 0), ("SendMessage", {}, 0),
        )
        for tool, fields, code in table:
            with self.subTest(tool=tool, fields=fields):
                reply = run_core({"tool_name": tool, "tool_input": fields})
                self.assertEqual(reply.returncode, code, reply.stderr)
                if code:
                    self.assertIn(message, reply.stderr.decode())
                else:
                    self.assertEqual(reply.stderr, b"")
        self.assertEqual(run_core({"tool_input": {"message": "about 12:34"}}).returncode, 0)
        self.assertEqual(run_core({"tool_name": 5, "tool_input": {}}).returncode, 0)

    def test_unreadable_input_and_transcripts_are_refused_with_their_reasons(self):
        for stdin in (b"nope", b"\xff", b"[]", json.dumps({"tool_name": "Agent"}).encode(),
                      json.dumps({"tool_input": []}).encode()):
            with self.subTest(stdin=stdin):
                reply = run_core(stdin)
                self.assertEqual(reply.returncode, 2)
                self.assertIn(b"isn't a JSON object with an object tool_input", reply.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "link"
            link.symlink_to(self.transcript([]))
            fifo = Path(tmp) / "fifo"
            os.mkfifo(fifo)
            paths = (None, 5, "", "\0", str(Path(tmp) / "missing"), tmp, str(link), str(fifo))
            for path in paths:
                with self.subTest(path=path):
                    reply = run_core(send(RECEIVED, path))
                    self.assertEqual(reply.returncode, 2)
                    self.assertIn(b"Can't read the session transcript", reply.stderr)
        self.assertEqual(run_core({"tool_name": "SendMessage", "tool_input": {"message": RECEIVED}}).returncode, 2)
        slow = run_core(send(RECEIVED, self.transcript([date_call("m", "d"), date_result("d")])),
                        {"MESSAGE_TIMES_DEADLINE_SECONDS": "0"})
        self.assertEqual(slow.returncode, 2)
        self.assertIn(b"Can't read the session transcript", slow.stderr)
        ignored = run_core(send(RECEIVED, self.transcript([date_call("m", "d"), date_result("d")])),
                           {"MESSAGE_TIMES_DEADLINE_SECONDS": "oops"})
        self.assertEqual(ignored.returncode, 0, ignored.stderr)

    def test_received_by_needs_a_lone_date_result_after_the_last_arrival(self):
        sidechain = dict(arrival(), isSidechain=True)
        batch_call = {"type": "assistant", "message": {"id": "m-batch", "content": [
            {"type": "tool_use", "id": "call-1", "name": "SendMessage", "input": {}}]}}
        mixed = {"type": "assistant", "message": {"id": "m9", "content": [
            {"type": "tool_use", "id": "d9", "name": "Bash", "input": {"command": DATE}},
            {"type": "text", "text": "two blocks"}]}}
        table = (
            ("date after arrival", [arrival(), date_call("m1", "d1"), date_result("d1")], 0, 0),
            ("cross-session arrival", [arrival("<cross-session-message"), date_call("m1", "d1"),
                                       date_result("d1")], 0, 0),
            ("arrival after date", [date_call("m1", "d1"), date_result("d1"), arrival()], 0, 2),
            ("no date, no arrival, whole file", [{"type": "user", "message": "x"}], 0, 0),
            ("no date with an arrival", [arrival()], 0, 2),
            ("date error ignored", [arrival(), date_call("m1", "d1"), date_result("d1", True)], 0, 2),
            ("sidechain arrival ignored", [date_call("m1", "d1"), date_result("d1"), sidechain], 0, 0),
            ("result without its call", [arrival(), date_result("d1")], 0, 2),
            ("date in the call's own batch", [arrival(), date_call("m-batch", "d1"), date_result("d1"),
                                              batch_call], 0, 2),
            ("date of an earlier message", [arrival(), date_call("m1", "d1"), date_result("d1"), batch_call], 0, 0),
            ("date after the call", [arrival(), batch_call, date_call("m1", "d1"), date_result("d1")], 0, 2),
            ("two blocks are not lone", [arrival(), mixed, date_result("d9")], 0, 2),
            ("other queue operation", [dict(arrival(), operation="dequeue"), {"type": "queue-operation",
                                       "operation": "enqueue", "content": "plain"}], 0, 0),
            ("old arrival beyond the tail", [arrival(), date_call("m1", "d1")], 5000, 2),
            ("date within the tail", [arrival(), date_call("m1", "d1"), date_result("d1")], 5000, 0),
        )
        for label, lines, padding, code in table:
            with self.subTest(label):
                reply = run_core(send(RECEIVED, self.transcript(lines, padding)))
                self.assertEqual(reply.returncode, code, reply.stderr)
                if code:
                    self.assertIn(b"An agent message arrived after your last `date` call", reply.stderr)
        self.assertEqual(run_core(send("no time here", self.transcript([arrival()]))).returncode, 0)

    def test_event_helpers_report_dates_arrival_and_batches(self):
        core = runpy.run_path(str(CORE), run_name="message_times_under_test")
        events, outside, decide, strings = core["events"], core["outside_batch"], core["arrival_after_date"], core["strings"]
        lines = [arrival(), date_call("m1", "d1"), date_result("d1"), {"type": "assistant", "message": {
            "id": "m2", "content": [{"type": "tool_use", "id": "c", "name": "SendMessage"}, "stray"]}}, {}]
        dates, last, call = events(lines, "c")
        self.assertEqual((dates, last, call), ([(2, "m1")], 0, (3, "m2")))
        self.assertEqual(outside(dates, call), [(2, "m1")])
        self.assertEqual(outside([(5, "m2"), (1, "m1")], (3, "m2")), [(1, "m1")])
        self.assertEqual(outside(dates, None), dates)
        self.assertEqual(events(lines, 7)[2], None)
        self.assertFalse(decide(True, 3, 1))
        self.assertTrue(decide(True, 3, 5))
        self.assertTrue(decide(False, None, None))
        self.assertFalse(decide(True, None, None))
        self.assertTrue(decide(True, None, 2))
        self.assertEqual(sorted(strings({"a": ["x", {"b": "y"}], "c": 3, "d": None})), ["x", "y"])
        self.assertEqual(list(strings("only")), ["only"])


if __name__ == "__main__":
    unittest.main()
