"""director-plan's command line: step and clear records, usage text, tty failures and malformed hook input."""
import base64
import contextlib
import io
import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import mock_open, patch

PLAN = Path(__file__).resolve().parents[2] / "director/bin/director-plan"


class PlanCliTests(unittest.TestCase):
    def run_cli(self, argv, stdin="", terminal="t1", tty=None):
        namespace = runpy.run_path(str(PLAN))
        tty = tty or mock_open()
        err = io.StringIO()
        with patch.dict(os.environ, {"HC_TERMINAL_ID": terminal}), patch("builtins.open", tty), \
                patch("sys.stdin", io.StringIO(stdin)), contextlib.redirect_stderr(err):
            code = namespace["main"](argv)
        return code, [c.args[0] for c in tty.return_value.write.call_args_list], err.getvalue()

    def test_step_records_carry_state_and_encoded_title_and_unknown_states_become_idle(self):
        title = base64.b64encode(b"Write the tests").decode()
        for state, expected in (("working", "working"), ("done", "done"), ("idle", "idle"), ("bogus", "idle")):
            with self.subTest(state=state):
                code, records, _ = self.run_cli(["step", "3", state, "Write", "the", "tests"])
                self.assertEqual((code, records), (0, [f"\x1b]7501;state={expected}:id=plan/3:title={title}\x1b\\"]))
        self.assertEqual(self.run_cli(["clear"])[1], ["\x1b]7501;state=clear:id=plan\x1b\\"])

    def test_usage_is_printed_for_unknown_commands_and_short_step_arguments(self):
        for argv in ([], ["step", "1", "done"], ["nothing"]):
            with self.subTest(argv=argv):
                code, records, err = self.run_cli(argv)
                self.assertEqual((code, records), (2, []))
                self.assertIn("director-plan step N STATE TITLE", err)

    def test_a_missing_terminal_or_malformed_hook_input_is_ignored_quietly(self):
        self.assertEqual(self.run_cli(["clear"], terminal="")[:2], (0, []))
        broken = mock_open()
        broken.side_effect = OSError("no tty")
        self.assertEqual(self.run_cli(["clear"], tty=broken)[:2], (0, []))
        self.assertEqual(self.run_cli(["claude-todos"], stdin="{broken")[:2], (0, []))
        self.assertEqual(self.run_cli(["claude-todos"], stdin="[1]")[:2], (0, []))


if __name__ == "__main__":
    unittest.main()
