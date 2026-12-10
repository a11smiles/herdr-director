"""The session-state hook core: the SessionStart context of the state file, the architect's coaching and the directive."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

CORE = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/session-state.py"
DIRECTIVE = ("Resume your existing assignment from its receipt. Route implementation decisions to the owning "
             "Director, who consults the Governor. Record application questions through the project backlog.")
COACHING = ".coaching/application-architect.md"
GUIDANCE, GRANT = "/run/process-guidance/instructions.json", "/run/process-grant/guidance/worker.md"


class SessionStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve()
        self.configure({"state": {"file": "STATE.md"}, "scripts": {"state": "tools/state.sh"}})

    def configure(self, config):
        path = self.project / ".process/project.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config))

    def context(self, env=None, present=(), patches=()):
        """Run the core in-process: (exit code, additionalContext). present lists the /run files that exist."""
        real = os.path.isfile
        out, code = io.StringIO(), 0
        with patch.object(sys, "dont_write_bytecode", True), contextlib.redirect_stdout(out), \
                patch.dict(os.environ, dict(CLAUDE_PROJECT_DIR=str(self.project), **(env or {}))), \
                patch.object(os.path, "isfile", lambda path: path in present or (path not in (GUIDANCE, GRANT) and real(path))), \
                contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            try:
                runpy.run_path(str(CORE), run_name="__main__")
            except SystemExit as stop:
                code = stop.code
        decision = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(decision["hookEventName"], "SessionStart")
        return code, decision["additionalContext"]

    def age_of(self, seconds):
        path = self.project / "STATE.md"
        path.write_text("# State\nbody\n")
        stamp = time.time() - seconds
        os.utime(path, (stamp, stamp))
        return self.context()[1]

    def test_state_and_coaching_are_loaded_in_order_with_the_directive_last(self):
        (self.project / ".coaching").mkdir()
        (self.project / COACHING).write_text("Be brief.\n")
        for seconds, expected in ((5, "under a minute ago"), (5 * 60 + 30, "5 min ago"), (2 * 3600 + 5 * 60 + 30, "2 h 5 min ago"),
                                  (25 * 3600 + 30, "1 d 1 h ago")):
            with self.subTest(seconds):
                text = self.age_of(seconds)
                self.assertTrue(text.startswith("STATE.md, last written "), text)
                self.assertIn("(%s):\n\n# State\nbody\n" % expected, text)
                self.assertTrue(text.endswith("Coaching, %s:\n\nBe brief.\n\n%s" % (COACHING, DIRECTIVE)), text)
        self.assertEqual(self.context()[0], 0)
        self.assertLess(text.index("STATE.md"), text.index("Coaching,"))
        self.assertLess(text.index("Coaching,"), text.index(DIRECTIVE))
        self.assertTrue(text.endswith(DIRECTIVE))

    def test_missing_unreadable_and_oversize_files_become_one_line_notes(self):
        code, text = self.context()
        self.assertEqual(code, 0)
        self.assertEqual(text.split("\n\n")[:2], ["No STATE.md yet; write it with tools/state.sh.", "No %s." % COACHING])
        self.assertTrue(text.endswith(DIRECTIVE))
        path = self.project / "STATE.md"
        path.mkdir()
        self.assertIn("STATE.md isn't a regular file, so it wasn't loaded.", self.context()[1])
        path.rmdir()
        path.write_text("x" * (64 * 1024 + 1))
        self.assertIn("STATE.md is over the 64 KiB cap (65537 bytes), so it wasn't loaded.", self.context()[1])
        path.write_text("x")
        path.chmod(0)
        self.addCleanup(lambda: path.exists() and path.chmod(0o644))
        self.assertIn("Couldn't read STATE.md: Permission denied", self.context()[1])
        self.configure({"scripts": {"state": "tools/state.sh"}})
        self.assertTrue(self.context()[1].startswith("No %s." % COACHING))
        self.configure({"state": {"file": "STATE.md"}})
        path.unlink()
        self.assertIn("No STATE.md yet; write it with ", self.context()[1])

    def test_managed_sessions_faults_and_deadlines_still_print_context_and_exit_zero(self):
        self.assertEqual(self.context(present=(GUIDANCE,)), (0, "Run process-director resume. Read the pending action and its recorded stage budget."))
        code, text = self.context(present=(GRANT,))
        self.assertEqual(code, 0)
        self.assertTrue(text.startswith("Resume the existing receipt. Read %s. " % GRANT))
        self.assertIn(DIRECTIVE, text)
        (self.project / "STATE.md").write_text("# State\n")
        code, text = self.context(env={"SESSION_STATE_DEADLINE_SECONDS": "0"})
        self.assertEqual(code, 0)
        self.assertIn("session-state hook ran out of time (0 s), so the rest of the context wasn't loaded.", text)
        self.assertNotIn("# State", text)
        self.assertTrue(text.endswith(DIRECTIVE))
        code, text = self.context(env={"SESSION_STATE_FAULT": "KeyError"})
        self.assertIn("session-state hook couldn't load the context (KeyError: 'simulated by SESSION_STATE_FAULT').", text)
        self.assertIn(DIRECTIVE, text)
        self.assertIn("(KeyboardInterrupt:", self.context(env={"SESSION_STATE_FAULT": "KeyboardInterrupt"})[1])
        self.configure({"state": {"file": 5}})
        code, text = self.context()
        self.assertEqual(text, "session-state hook couldn't load the context (ProjectError: invalid state.file).")
        failing = patch.object(importlib.util, "module_from_spec", side_effect=RuntimeError("library gone"))
        code, text = self.context(patches=[failing])
        self.assertEqual(code, 0)
        self.assertIn("couldn't load the context (RuntimeError: library gone).", text)
        self.assertIn(DIRECTIVE, text)


if __name__ == "__main__":
    unittest.main()
