"""The dispatch-status hook core: a developer dispatch needs one Task line naming a task whose Status is open."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

CORE = Path(__file__).resolve().parents[2] / "kit/adapters/claude/hooks/dispatch-status.py"
BOARD = {"tracker": {"owner": "acme", "number": 7, "statusField": "Status", "openStatuses": ["Planned", "In Progress"]},
         "repository": {"slug": "acme/widgets"}}


def item(status, number=7, owner="acme"):
    """The gh reply of the item query: one project item whose Status field holds status (None for unset)."""
    field = None if status is None else {"name": status}
    node = {"id": "I1", "project": {"number": number, "owner": {"login": owner}}, "fieldValueByName": field}
    return json.dumps({"data": {"repository": {"issue": {"projectItems": {"nodes": [node]}}}}}).encode()


class DispatchStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        self.calls = []

    def configure(self, config):
        path = self.project / ".process/project.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config))

    def dispatch(self, event, gh=None, env=None):
        """Run the core in-process with gh's reply (bytes, or an exception to raise): (exit code, stderr)."""
        def fake(command, **options):
            self.calls.append((command, options))
            if isinstance(gh, BaseException):
                raise gh
            return subprocess.CompletedProcess(command, 0, gh, b"")

        raw = event if isinstance(event, bytes) else json.dumps(event).encode()
        err, code = io.StringIO(), 0
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")), \
                patch.object(sys, "dont_write_bytecode", True), patch.object(subprocess, "run", fake), \
                patch.dict(os.environ, dict(CLAUDE_PROJECT_DIR=str(self.project), **(env or {}))), \
                contextlib.redirect_stderr(err):
            try:
                runpy.run_path(str(CORE), run_name="__main__")
            except SystemExit as stop:
                code = stop.code
        return code, err.getvalue()

    @staticmethod
    def agent(prompt="Task: #12\nDo it.", kind="application-developer"):
        return {"tool_name": "Agent", "tool_input": {"subagent_type": kind, "prompt": prompt}}

    def test_only_developer_agent_calls_are_checked(self):
        self.configure(BOARD)
        other = ({"tool_name": "Bash", "tool_input": {"subagent_type": "x-developer", "prompt": "x"}},
                 {"tool_name": "Agent", "tool_input": {"subagent_type": "reviewer", "prompt": "x"}},
                 {"tool_name": "Agent", "tool_input": {"subagent_type": 5, "prompt": "x"}},
                 {"tool_name": "Agent", "tool_input": "x"}, b"not json", b"[1]")
        for event in other:
            with self.subTest(event):
                self.assertEqual(self.dispatch(event), (0, ""))
        self.assertEqual(self.calls, [])
        # a prompt that is not a string reads as empty, so the brief has no Task line
        event = self.agent()
        event["tool_input"]["prompt"] = 5
        code, err = self.dispatch(event)
        self.assertEqual(code, 2)
        self.assertIn('exactly one line that is only "Task: #NNN"', err)

    def test_project_configuration_decides_whether_the_board_is_checked(self):
        absent = (None, {}, {"tracker": BOARD["tracker"]}, {"repository": BOARD["repository"]},
                  {**BOARD, "tracker": {k: v for k, v in BOARD["tracker"].items() if k != "openStatuses"}})
        for config in absent:
            with self.subTest(config):
                if config is not None:
                    self.configure(config)
                self.assertEqual(self.dispatch(self.agent(), gh=item("Done")), (0, ""))
        self.assertEqual(self.calls, [])
        unusable = {
            "tracker without a repository slug": ({**BOARD, "repository": {"slug": "nohost"}}, "can't read .process/project.json"),
            "repository not an object": ({**BOARD, "repository": "x"}, "can't read .process/project.json"),
            "tracker not an object": ({"tracker": 5, "repository": BOARD["repository"]}, "invalid tracker.openStatuses"),
            "no owner": ({**BOARD, "tracker": {**BOARD["tracker"], "owner": ""}}, "can't read .process/project.json"),
            "boolean number": ({**BOARD, "tracker": {**BOARD["tracker"], "number": True}}, "can't read .process/project.json"),
            "zero number": ({**BOARD, "tracker": {**BOARD["tracker"], "number": 0}}, "can't read .process/project.json"),
            "no status field": ({**BOARD, "tracker": {**BOARD["tracker"], "statusField": None}}, "can't read .process/project.json"),
            "bad open statuses": ({**BOARD, "tracker": {**BOARD["tracker"], "openStatuses": [1]}}, "invalid tracker.openStatuses"),
        }
        for name, (config, message) in unusable.items():
            with self.subTest(name):
                self.configure(config)
                code, err = self.dispatch(self.agent(), gh=item("Planned"))
                self.assertEqual(code, 2)
                self.assertIn(message, err)
                self.assertTrue(err.endswith("blocking\n"))
        (self.project / ".process/project.json").write_text("{broken")
        self.assertEqual(self.dispatch(self.agent())[0], 2)
        self.assertEqual(self.calls, [])

    def test_the_task_status_on_the_board_decides_the_dispatch(self):
        self.configure(BOARD)
        start = "Run .claude/scripts/start-task.sh 12 first."
        table = (
            ("Planned", 0, ""), ("In Progress", 0, ""),
            ("Done", 2, "Task #12 is Done, not open for development.\n"),
            ("Needs Review", 2, "Task #12 is Needs Review, not open for development.\n"),
            ("Backlog", 2, "Task #12 is Backlog. " + start + "\n"),
            (None, 2, "Task #12 has no Status. " + start + "\n"),
        )
        for status, code, message in table:
            with self.subTest(status):
                self.assertEqual(self.dispatch(self.agent(), gh=item(status)), (code, message))
        self.assertEqual(self.dispatch(self.agent(), gh=item("Planned", number=8))[1],
                         "Task #12 has no Status. " + start + "\n")  # the item is on another project
        self.assertEqual(self.dispatch(self.agent(), gh=item("Planned", owner="other"))[0], 2)
        call = self.calls[0][0]
        self.assertEqual(call[:3], ["gh", "api", "graphql"])
        self.assertIn("owner=acme", call)
        self.assertIn("name=widgets", call)
        self.assertIn("number=12", call)
        self.assertIn("statusField=Status", call)
        self.assertLessEqual(self.calls[0][1]["timeout"], 5.0)

    def test_brief_and_gh_failures_refuse_the_dispatch(self):
        self.configure(BOARD)
        for prompt in ("", "No task line", "Task: #12\nTask: #13", "Task: #012", "task: #12", " Task: #12", "Task: #0"):
            with self.subTest(prompt):
                code, err = self.dispatch(self.agent(prompt), gh=item("Planned"))
                self.assertEqual(code, 2)
                self.assertIn('exactly one line that is only "Task: #NNN"', err)
        unreadable = "dispatch-status hook: can't read task #12's Status; blocking\n"
        failures = (FileNotFoundError("gh"), subprocess.CalledProcessError(1, "gh"), subprocess.TimeoutExpired("gh", 5),
                    b"not json", b"[]", json.dumps({"data": {"repository": {"issue": None}}}).encode())
        for failure in failures:
            with self.subTest(failure):
                self.assertEqual(self.dispatch(self.agent(), gh=failure), (2, unreadable))
        self.assertEqual(self.dispatch(self.agent(), gh=item("Planned"), env={"DISPATCH_STATUS_DEADLINE_SECONDS": "0.5"})[0], 0)
        self.assertEqual(self.calls[-1][1]["timeout"], 0.5)
        self.assertEqual(self.dispatch(self.agent(), gh=item("Planned"), env={"DISPATCH_STATUS_DEADLINE_SECONDS": "60"})[0], 0)
        self.assertEqual(self.calls[-1][1]["timeout"], 5.0)


if __name__ == "__main__":
    unittest.main()
