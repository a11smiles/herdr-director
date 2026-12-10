import base64
import io
import json
import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import mock_open, patch


PLAN = Path(__file__).resolve().parents[2] / "director/bin/director-plan"


class PlanHookTests(unittest.TestCase):
    def send(self, event, terminal="t1"):
        main = runpy.run_path(str(PLAN))["main"]
        tty = mock_open()
        with patch.dict(os.environ, {"HC_TERMINAL_ID": terminal}), patch("sys.stdin", io.StringIO(json.dumps(event))), patch("builtins.open", tty):
            self.assertEqual(main(["claude-todos"]), 0)
        return [call.args[0] for call in tty.return_value.write.call_args_list]

    def test_the_plan_view_receives_ordered_task_states_and_titles(self):
        todos = [{"status": "completed", "content": "Verified"}, {"status": "in_progress", "activeForm": "Reviewing"}, {"status": "pending"}]
        records = self.send({"tool_name": "TodoWrite", "tool_input": {"todos": todos}})
        self.assertIn("state=clear:id=plan", records[0])
        self.assertEqual(len(records), 4)
        for index, (state, title) in enumerate([("done", "Verified"), ("working", "Reviewing"), ("idle", "Step 3")], 1):
            encoded = base64.b64encode(title.encode()).decode()
            self.assertIn(f"state={state}:id=plan/{index}:title={encoded}", records[index])

    def test_only_an_explicit_empty_list_clears_the_existing_plan(self):
        for event in [{"tool_name": "Read"}, {"tool_name": "TodoWrite", "tool_input": {}},
                      {"tool_name": "TodoWrite", "tool_input": {"todos": [{"content": "partial"}, None]}}]:
            with self.subTest(event=event):
                self.assertEqual(self.send(event), [])
        cleared = self.send({"tool_name": "TodoWrite", "tool_input": {"todos": []}})
        self.assertEqual(cleared, ["\x1b]7501;state=clear:id=plan\x1b\\"])

    def test_outside_herdr_the_hook_never_writes_to_a_terminal(self):
        self.assertEqual(self.send({"tool_name": "TodoWrite", "tool_input": {"todos": []}}, terminal=""), [])


if __name__ == "__main__":
    unittest.main()
