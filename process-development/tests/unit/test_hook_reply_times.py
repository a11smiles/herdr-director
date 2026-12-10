"""The reply-times hook core (Stop) and the agreement phrases it refuses: a stop is blocked for an "about HH:MM" time or an
agreement opening, in the final message or in the turn's text read from the transcript."""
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

CORE = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/reply-times.py"
TIME_MESSAGE = "Your text this turn holds an 'about HH:MM' time."
OPENING = 'Your reply opens with "%s". Send a correction that opens with the answer or the action, never agreement or affirmation.'


def assistant(*texts, prompt="p1", **extra):
    content = [{"type": "text", "text": text} if isinstance(text, str) else text for text in texts]
    return {"type": "assistant", "promptId": prompt, "message": {"content": content}, **extra}


class ReplyTimesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.transcript = Path(self.temp.name) / "transcript.jsonl"

    def stop(self, event, lines=None, env=None):
        """Run the core in-process on a Stop event; lines (objects or raw text) become the transcript: (exit code, stdout)."""
        if lines is not None:
            self.transcript.write_text("\n".join(line if isinstance(line, str) else json.dumps(line) for line in lines) + "\n")
        raw = event if isinstance(event, bytes) else json.dumps(event).encode()
        out, code = io.StringIO(), 0
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")), \
                patch.object(sys, "dont_write_bytecode", True), contextlib.redirect_stdout(out), \
                patch.dict(os.environ, env or {}):
            try:
                runpy.run_path(str(CORE), run_name="__main__")
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue()

    def event(self, final="Done.", **extra):
        return {"hook_event_name": "Stop", "last_assistant_message": final, "transcript_path": str(self.transcript),
                "prompt_id": "p1", **extra}

    def assertBlocks(self, reply, reason):
        code, out = reply
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"decision": "block", "reason": reason})

    def test_the_final_message_is_checked_for_a_time_or_an_agreement_opening(self):
        for final in ("Finished about 12:34", "around 9:05 maybe", "ETA ~1:30", "ABOUT 12:34.", "done about\t12:34\nmore"):
            with self.subTest(final):
                code, out = self.stop(self.event(final))
                self.assertEqual(code, 0)
                self.assertTrue(json.loads(out)["reason"].startswith(TIME_MESSAGE), final)
        for final, phrase in (("You're right, fixing it", "You're right"), ("  **Good point.** Next", "Good point"),
                              ("you’re correct!", "You're correct"), ("> _Good point_", "Good point")):
            with self.subTest(final):
                self.assertBlocks(self.stop(self.event(final)), OPENING % phrase)
        for final in ("Done.", "Good pointer", "Good point-blank", "You're rightful", "at about 12:345", "about 12", "```\nabout 12:34\n```",
                      "Ok, you're right", "", 5, None):
            with self.subTest(final):
                self.assertEqual(self.stop(self.event(final), lines=[]), (0, ""))
        self.assertEqual(self.stop(self.event("Good point.", stop_hook_active=True)), (0, ""))
        self.assertTrue(json.loads(self.stop(self.event("about 1:00", stop_hook_active=False))[1])["reason"])

    def test_the_turn_text_in_the_transcript_is_checked_when_the_final_message_is_clean(self):
        before = assistant("about 1:11", prompt="p0")
        mine = {"type": "user", "promptId": "p1"}
        cases = (
            ("a time in the turn", [before, mine, assistant("fine", "later about 12:34")], TIME_MESSAGE),
            ("a time in a later line", [mine, assistant("fine"), {"type": "user"}, assistant("around 8:15")], TIME_MESSAGE),
            ("an agreement opening of the first text", [mine, assistant("You're right, so", "second")], OPENING % "You're right"),
            ("a time wins over an opening", [mine, assistant("Good point", "about 12:34")], TIME_MESSAGE),
        )
        for name, lines, reason in cases:
            with self.subTest(name):
                code, out = self.stop(self.event(), lines)
                self.assertEqual(code, 0)
                self.assertTrue(json.loads(out)["reason"].startswith(reason))
        ignored = (
            ("an earlier turn", [before, mine, assistant("fine")]),
            ("a sidechain", [mine, assistant("about 12:34", isSidechain=True)]),
            ("a fenced time", [mine, assistant("```\nabout 12:34\n```")]),
            ("a user line", [mine, {"type": "user", "promptId": "p1", "message": {"content": [{"type": "text", "text": "about 12:34"}]}}]),
            ("no line for the prompt", [assistant("about 12:34", prompt="other")]),
            ("odd shapes", [mine, {"type": "assistant", "message": "x"}, {"type": "assistant", "message": {"content": "about 12:34"}},
                           assistant({"type": "tool_use", "text": "about 12:34"}, {"type": "text", "text": 5}, "a b")]),
            ("lines that are not objects", ["not json", "", "[1]", "\"about 12:34\""] + [mine]),
            ("an opening later in the turn", [mine, assistant("Fine.", "You're right")]),
        )
        for name, lines in ignored:
            with self.subTest(name):
                self.assertEqual(self.stop(self.event(), lines), (0, ""))

    def test_unusable_transcripts_are_skipped_or_fail_the_core(self):
        for name, extra in (("a non-string path", {"transcript_path": 5}), ("no prompt id", {"prompt_id": None}),
                            ("a missing file", {"transcript_path": str(self.transcript) + ".none"})):
            with self.subTest(name):
                self.assertEqual(self.stop(self.event(**extra), lines=[assistant("about 12:34")]), (0, ""))
        for name, event in (("another event", {"hook_event_name": "SubagentStop"}), ("no event", {}), ("not json", b"nope"),
                            ("a list", b"[]")):
            with self.subTest(name):
                self.assertEqual(self.stop(event if isinstance(event, bytes) else {**event, "last_assistant_message": "about 12:34"}), (0, ""))
        folder = Path(self.temp.name) / "folder"
        folder.mkdir()
        self.assertEqual(self.stop(self.event(transcript_path=str(folder))), (1, ""))  # not a regular file
        self.transcript.write_text(json.dumps(assistant("fine")) + "\n")
        self.assertEqual(self.stop(self.event(), env={"REPLY_TIMES_DEADLINE_SECONDS": "0"}), (1, ""))  # parsing ran out of time
        self.transcript.write_bytes(b"\xff\xfe\n" + json.dumps({"type": "user", "promptId": "p1"}).encode() + b"\n")
        self.assertEqual(self.stop(self.event()), (0, ""))
        self.transcript.write_text(json.dumps(assistant("about 3:03")) + "\n")
        self.transcript.chmod(0)
        self.addCleanup(lambda: self.transcript.exists() and self.transcript.chmod(0o644))
        with self.assertRaises(PermissionError):  # an unreadable transcript raises; launch.sh open turns it into its note
            self.stop(self.event())
