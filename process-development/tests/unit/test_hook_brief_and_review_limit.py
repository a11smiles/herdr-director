"""The brief-checked hook core and the review-limit hook core."""
import contextlib
import io
import json
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import unittest
from unittest.mock import patch

HOOKS = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks"


def run_brief(event):
    stdin = event if isinstance(event, bytes) else json.dumps(event).encode()
    return subprocess.run([sys.executable, "-B", str(HOOKS / "brief-checked.py")], input=stdin, capture_output=True,
                          timeout=20, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))


class BriefCheckedTests(unittest.TestCase):
    def test_an_agent_brief_needs_a_checked_line_and_unreadable_input_is_refused(self):
        def agent(prompt):
            return {"tool_name": "Agent", "tool_input": {"prompt": prompt}}

        unreadable = b"brief-checked hook: the input isn't a JSON object"
        table = (
            (agent("Do it.\nChecked: no file claims"), 0, b""), (agent("Checked: x"), 0, b""),
            (agent("Do it."), 2, b"end every brief with a Checked: line"),
            (agent("  Checked: x\nchecked: y\nx Checked:"), 2, b"Checked:"),
            (agent("```\nChecked: x\n```"), 0, b""), (agent("a\rChecked: x"), 2, b"Checked:"),
            ({"tool_name": "Agent", "tool_input": {}}, 2, unreadable),
            ({"tool_name": "Agent", "tool_input": {"prompt": 5}}, 2, unreadable),
            ({"tool_name": "Bash", "tool_input": {"prompt": "no checked line"}}, 0, b""),
            ({"tool_name": "Bash", "tool_input": {}}, 0, b""),
            ({"tool_name": 3, "tool_input": {"prompt": "x"}}, 2, unreadable),
            ({"tool_name": "Agent", "tool_input": []}, 2, unreadable),
            ({"tool_input": {"prompt": "x"}}, 2, unreadable),
            (b"not json", 2, unreadable), (b"[]", 2, unreadable),
        )
        for event, code, message in table:
            with self.subTest(event=event):
                reply = run_brief(event)
                self.assertEqual(reply.returncode, code, reply.stderr)
                self.assertIn(message, reply.stderr)
                self.assertEqual(reply.stdout, b"")


class ReviewLimitTests(unittest.TestCase):
    def load(self, run_name="review_limit_under_test"):
        return runpy.run_path(str(HOOKS / "review-limit.py"), run_name=run_name)

    def test_a_refused_admission_becomes_a_value_error_and_the_entry_exits_2(self):
        hook = self.load()

        class Refused(Exception):
            pass

        seen = []

        def admit(event):
            seen.append(event)
            if event["tool_input"]["command"] == "refuse":
                raise Refused("native review stage limit reached")

        fake = type("Runpy", (), {"run_path": staticmethod(lambda path: {"hook_admission": admit, "Refused": Refused})})
        with patch.dict(hook["main"].__globals__, {"runpy": fake}):
            for command in ("git status", "refuse"):
                event = {"tool_input": {"command": command}}
                with patch.object(sys, "stdin", io.StringIO(json.dumps(event))):
                    if command == "refuse":
                        with self.assertRaisesRegex(ValueError, "stage limit reached") as raised:
                            hook["main"]()
                        self.assertIsInstance(raised.exception.__cause__, Refused)
                    else:
                        self.assertIsNone(hook["main"]())
            self.assertEqual(len(seen), 2)

    def test_the_entry_exits_2_with_the_reason_for_input_it_cannot_read(self):
        for raw in ("{", ""):
            err = io.StringIO()
            with patch.object(sys, "stdin", io.StringIO(raw)), contextlib.redirect_stderr(err), \
                    self.assertRaises(SystemExit) as stop:
                self.load("__main__")
            self.assertEqual(stop.exception.code, 2)
            self.assertNotEqual(err.getvalue(), "")
        with patch.object(sys, "stdin", io.StringIO(json.dumps({"tool_input": {"command": "git status"}}))):
            self.load("__main__")


if __name__ == "__main__":
    unittest.main()
