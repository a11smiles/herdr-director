"""The registry-reminder hook core: the PostToolUse reminder to keep the state file's Running agents rows current."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

CORE = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/registry-reminder.py"
SECTIONS = ("Session start", "Stack heads", "Running agents", "Retired agents", "Decision queue", "Next step", "Pointers")
TABLE = ["| ID | Role | Task | Since |", "|---|---|---|---|", "| agent-1 | dev | #5 | 10:00 |"]
CONFIG = {"state": {"file": "STATE.md"}, "scripts": {"state": "tools/state.sh"}}
FALLBACK = "State: update STATE.md with tools/state.sh (agent-start, agent-stop, queue-add, queue-remove, set-section). " \
           "Log the event with state.sh log, which stamps the line from the clock."


def state_text(running=TABLE):
    lines = ["# State", ""]
    for title in SECTIONS:
        lines += ["## " + title] + (running if title == "Running agents" else []) + [""]
    return "\n".join(lines[:-1]) + "\n"


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve()
        self.configure(CONFIG)
        (self.project / "STATE.md").write_text(state_text())

    def configure(self, config):
        path = self.project / ".process/project.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config))

    def remind(self, event, env=None, patches=()):
        """Run the core in-process: (exit code, the additionalContext it printed or None)."""
        raw = event if isinstance(event, bytes) else json.dumps(event).encode()
        out, code = io.StringIO(), 0
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")), \
                patch.object(sys, "dont_write_bytecode", True), contextlib.redirect_stdout(out), \
                patch.dict(os.environ, dict(CLAUDE_PROJECT_DIR=str(self.project), **(env or {}))), contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            try:
                runpy.run_path(str(CORE), run_name="__main__")
            except SystemExit as stop:
                code = stop.code
        text = out.getvalue()
        if not text:
            return code, None
        decision = json.loads(text)["hookSpecificOutput"]
        self.assertEqual(decision["hookEventName"], "PostToolUse")
        return code, decision["additionalContext"]

    @staticmethod
    def launched(agent="agent-1", kind="dev", description="Do it", status="async_launched"):
        return {"tool_name": "Agent", "tool_input": {"subagent_type": kind, "description": description},
                "tool_response": {"status": status, "agentId": agent}}

    def test_agents_and_messages_are_matched_against_the_running_agents_rows(self):
        stamp = "Log the event with state.sh log, which stamps the line from the clock."
        self.assertEqual(self.remind(self.launched()), (0, "State: agent-1 has a Running agents row (dev, Do it). " + stamp))
        code, text = self.remind(self.launched(agent="agent-2"))
        self.assertEqual(code, 0)
        self.assertIn("State: agent-2 (dev, Do it) has no Running agents row: run state.sh agent-start agent-2 <role> "
                      "<task> <since>.", text)
        self.assertEqual(self.remind({"tool_name": "SendMessage", "tool_input": {"to": "agent-1"}}),
                         (0, "State: agent-1 has a Running agents row. " + stamp))
        code, text = self.remind({"tool_name": "SendMessage", "tool_input": {"to": "reviewer"}})
        self.assertIn("State: reviewer has no Running agents row (SendMessage `to` may be a name", text)
        self.assertIn("agent-start <id> <role> <task> <since>.", text)
        long = self.remind(self.launched(agent="x" * 300, description="a\r\nb" + "y" * 300))[1]
        self.assertIn("x" * 200 + " (dev, a  b" + "y" * 196 + ")", long)
        self.assertNotIn("x" * 201, long)
        (self.project / "STATE.md").write_text(state_text([]))
        self.assertIn("has no Running agents row", self.remind(self.launched())[1])

    def test_input_and_state_that_cannot_name_a_row_give_the_general_reminder(self):
        broken_states = {
            "missing": None, "not utf-8": b"\xff\xfe", "wrong title": "# Other\n", "oversize": "x" * (64 * 1024 + 1),
            "no sections": "# State\n", "text before the first section": state_text().replace("# State\n", "# State\nstray\n", 1),
            "bad header": state_text(["| ID |", "|---|"]), "bad row": state_text(TABLE[:2] + ["not a row"]),
            "short row": state_text(TABLE[:2] + ["| a | b |"]),
        }
        for name, content in broken_states.items():
            with self.subTest(name):
                path = self.project / "STATE.md"
                path.unlink(missing_ok=True)
                if content is not None:
                    path.write_bytes(content if isinstance(content, bytes) else content.encode())
                self.assertEqual(self.remind(self.launched()), (0, FALLBACK))
        directory = self.project / "STATE.md"
        directory.unlink()
        directory.mkdir()
        self.assertEqual(self.remind(self.launched()), (0, FALLBACK))
        directory.rmdir()
        (self.project / "STATE.md").write_text(state_text())
        bad_inputs = (self.launched(status="running"), self.launched(agent=""), self.launched(kind=""), self.launched(description=5),
                      {"tool_name": "Agent", "tool_input": [], "tool_response": {"status": "async_launched", "agentId": "a"}},
                      {"tool_name": "Agent", "tool_input": {}, "tool_response": "x"},
                      {"tool_name": "SendMessage", "tool_input": {"to": ""}}, {"tool_name": "SendMessage"},
                      {"tool_name": "Bash"}, {}, b"not json", b"[]")
        for event in bad_inputs:
            with self.subTest(event):
                self.assertEqual(self.remind(event), (0, FALLBACK))

    def test_configuration_faults_and_a_broken_stdout_never_block(self):
        self.configure({"state": {"file": "STATE.md"}})
        code, text = self.remind(self.launched())
        self.assertEqual(code, 0)
        self.assertIn("has a Running agents row (dev, Do it).", text)  # the kit's default state script supplies the advice
        self.configure({})
        self.assertEqual(self.remind(self.launched()), (0, None))  # no state.file: no reminder
        self.configure({"state": {"file": 5}})
        self.assertEqual(self.remind(self.launched()), (0, "registry-reminder hook: invalid state.file"))
        self.configure({"state": {"file": "STATE.md"}, "scripts": {"state": []}})
        self.assertEqual(self.remind(self.launched()), (0, "registry-reminder hook: invalid scripts.state"))
        (self.project / ".process/project.json").write_text("{bad")
        self.assertIn("registry-reminder hook: can't read", self.remind(self.launched())[1])
        self.configure(CONFIG)
        for fault in ("KeyError", "MemoryError"):
            with self.subTest(fault):
                self.assertEqual(self.remind(self.launched(), env={"REGISTRY_REMINDER_FAULT": fault}), (0, FALLBACK))
        with self.assertRaises(KeyboardInterrupt):
            self.remind(self.launched(), env={"REGISTRY_REMINDER_FAULT": "KeyboardInterrupt"})
        failing = patch.object(importlib.util, "module_from_spec", side_effect=RuntimeError("library gone"))
        self.assertEqual(self.remind(self.launched(), patches=[failing]), (0, "registry-reminder hook: context unavailable."))

        class Broken(io.StringIO):
            def write(self, text):
                raise BrokenPipeError()

        redirected = []
        with patch.object(sys, "dont_write_bytecode", True), patch.object(os, "dup2", lambda *pair: redirected.append(pair)), \
                patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(self.launched()).encode()), encoding="utf-8")), \
                patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(self.project)), patch.object(sys, "stdout", Broken()):
            with self.assertRaises(SystemExit) as stop:
                runpy.run_path(str(CORE), run_name="__main__")
        self.assertEqual(stop.exception.code, 0)
        self.assertEqual([pair[1] for pair in redirected], [1])  # stdout is pointed at /dev/null so the exit flush is silent


if __name__ == "__main__":
    unittest.main()
