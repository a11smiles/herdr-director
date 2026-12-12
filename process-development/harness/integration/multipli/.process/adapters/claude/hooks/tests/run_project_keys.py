"""Contract tests for the optional project.json keys the Claude hooks read (#2035).

Usage: python3 -I -B run_project_keys.py
All hooks run as subprocesses against synthetic project data. The keys, their
meaning and their absence behavior are documented in project-keys.md.
"""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[5]
HOOKS = ROOT / ".process/adapters/claude/hooks"
MINIMAL = {"name": "sample", "owners": {}, "labels": {}, "matrix": []}
CONFIG = dict(MINIMAL, state={"file": "notes/team state é.md"},
              scripts={"state": "tools/record-event", "openPr": "tools/propose-change", "newIssue": "tools/file-issue",
                      "editIssue": "tools/change-issue", "setStatus": "tools/move-status"},
              tracker={"owner": "Example", "number": 9, "statusField": "Stage", "openStatuses": ["Building"]},
              repository={"slug": "Example/sample"})
STATE = """# State

## Session start

## Stack heads

## Running agents

| ID | Role | Task | Since |
|---|---|---|---|
| agent-a | developer | sample | now |

## Retired agents

## Decision queue

## Next step

CUSTOM_STATE_MARKER

## Pointers
"""
EVENTS = {
    "session-state": {"hook_event_name": "SessionStart", "source": "startup"},
    "registry-reminder": {"tool_name": "SendMessage", "tool_input": {"to": "agent-a"}},
    "dispatch-status": {"tool_name": "Agent", "tool_input": {
        "subagent_type": "typescript-developer", "prompt": "Task: #501\nChecked: fixture"}},
    "command-guard": {"tool_name": "Bash", "tool_input": {"command": "gh pr create"}},
}


class HookCase(unittest.TestCase):
    """Fixture uses the existing hook runner's synthetic-project pattern."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="hook-project-keys-")
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        self.project = self.folder / "project"
        (self.project / ".process").mkdir(parents=True)
        self.config = copy.deepcopy(CONFIG)
        self.bin = self.folder / "bin"
        self.bin.mkdir()
        self.calls = self.folder / "gh-called"
        self.env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.project),
                        PATH=str(self.bin) + os.pathsep + os.environ.get("PATH", ""))
        for key in ("SESSION_STATE_FAULT", "REGISTRY_REMINDER_FAULT",
                    "SESSION_STATE_DEADLINE_SECONDS", "COMMAND_GUARD_DEADLINE_SECONDS",
                    "DISPATCH_STATUS_DEADLINE_SECONDS"):
            self.env.pop(key, None)
        self.fake_status("Building")

    def write(self, relative, text):
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def fake_status(self, status):
        body = {"data": {"repository": {"issue": {"projectItems": {"nodes": [{
            "id": "ITEM", "project": {"number": 9, "owner": {"login": "Example"}},
            "fieldValueByName": {"name": status}}]}}}}}
        fake = self.bin / "gh"
        fake.write_text("#!/bin/sh\nprintf called > '" + str(self.calls)
                        + "'\nprintf '%s\\n' '" + json.dumps(body) + "'\n", encoding="utf-8")
        fake.chmod(0o755)

    def run_hook(self, name, event=None, raw_config=None, write_config=True):
        if write_config and raw_config is None:
            self.write(".process/project.json", json.dumps(self.config))
        elif write_config:
            (self.project / ".process/project.json").write_bytes(raw_config)
        return subprocess.run([sys.executable, "-I", "-B", str(HOOKS / (name + ".py"))],
                              input=json.dumps(EVENTS[name] if event is None else event).encode(),
                              capture_output=True, env=self.env, cwd=self.folder, timeout=8)

    def context(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        if not result.stdout:
            return ""
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]


class StateFileTests(HookCase):
    """The configured registry path, never the decoy default path, is read."""

    def test_session_state_reads_configured_file(self):
        self.write("notes/team state é.md", STATE)
        self.write(".plans/STATE.md", "DEFAULT_DECOY")
        text = self.context(self.run_hook("session-state"))
        self.assertIn("CUSTOM_STATE_MARKER", text)
        self.assertIn("notes/team state é.md", text)
        self.assertNotIn("DEFAULT_DECOY", text)

    def test_registry_reminder_reads_configured_file(self):
        self.write("notes/team state é.md", STATE)
        self.write(".plans/STATE.md", "DEFAULT_DECOY")
        text = self.context(self.run_hook("registry-reminder"))
        self.assertIn("agent-a has a Running agents row", text)

    def test_absent_state_key_skips_state_output(self):
        self.config.pop("state")
        self.write(".plans/STATE.md", "DEFAULT_DECOY")
        for name in ("session-state", "registry-reminder"):
            with self.subTest(hook=name):
                text = self.context(self.run_hook(name))
                self.assertNotIn(".plans/STATE.md", text)
                self.assertNotIn("DEFAULT_DECOY", text)
                self.assertNotIn("agent-start", text)


class StateScriptTests(HookCase):
    """All consumers use the configured state command only as message text."""

    def test_state_command_is_configured_in_every_consumer(self):
        for name in ("session-state", "registry-reminder", "command-guard"):
            with self.subTest(hook=name):
                event = ({"tool_name": "Bash", "tool_input": {
                    "command": "echo entry >> .plans/state-events.log"}}
                    if name == "command-guard" else None)
                result = self.run_hook(name, event)
                text = result.stderr.decode() if name == "command-guard" else self.context(result)
                self.assertIn("tools/record-event", text)
                self.assertNotIn("state.sh", text)

    def test_absent_state_command_is_omitted_from_every_consumer(self):
        del self.config["scripts"]["state"]
        for name in ("session-state", "registry-reminder", "command-guard"):
            with self.subTest(hook=name):
                event = ({"tool_name": "Bash", "tool_input": {
                    "command": "echo entry >> .plans/state-events.log"}}
                    if name == "command-guard" else None)
                result = self.run_hook(name, event)
                text = result.stderr.decode() if name == "command-guard" else self.context(result)
                self.assertNotIn("state.sh", text)
                self.assertNotIn("tools/record-event", text)
                if name == "command-guard":
                    self.assertEqual(result.returncode, 2)


class StatusTests(HookCase):
    """Configured open statuses select the dispatch permission."""

    def test_configured_status_is_accepted(self):
        result = self.run_hook("dispatch-status")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
        self.assertTrue(self.calls.exists())

    def test_default_status_is_not_implicitly_accepted(self):
        self.fake_status("In Progress")
        result = self.run_hook("dispatch-status")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"In Progress", result.stderr)
        self.assertEqual(result.stdout, b"")

    def test_absent_statuses_skips_query_and_prompt_validation(self):
        del self.config["tracker"]["openStatuses"]
        event = copy.deepcopy(EVENTS["dispatch-status"])
        event["tool_input"]["prompt"] = "No task line"
        result = self.run_hook("dispatch-status", event)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
        self.assertFalse(self.calls.exists())


class StatusBoundaryTests(HookCase):
    """An empty list and exact membership differ from missing configuration."""

    def test_empty_statuses_refuses_without_using_defaults(self):
        self.config["tracker"]["openStatuses"] = []
        self.fake_status("In Progress")
        result = self.run_hook("dispatch-status")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"In Progress", result.stderr)

    def test_partial_status_does_not_match(self):
        self.fake_status("Build")
        result = self.run_hook("dispatch-status")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"Build", result.stderr)


class RegistryCommandTests(HookCase):
    """Every registry branch takes state command wording from project data."""

    def test_command_changes_in_agent_and_send_branches(self):
        self.write("notes/team state é.md", STATE)
        events = [
            {"tool_name": "SendMessage", "tool_input": {"to": target}}
            for target in ("agent-a", "agent-b")]
        events += [{"tool_name": "Agent", "tool_input": {
            "subagent_type": "developer", "description": "sample"}, "tool_response": {
            "status": "async_launched", "agentId": target}} for target in ("agent-a", "agent-b")]
        for event in events + [{"tool_name": "Read"}]:
            with self.subTest(event=event):
                text = self.context(self.run_hook("registry-reminder", event))
                self.assertIn("record-event log", text)
                self.assertNotIn("state.sh", text)
                if "has no Running" in text:
                    self.assertIn("record-event agent-start", text)

    def test_absence_omits_commands_in_agent_and_send_branches(self):
        del self.config["scripts"]["state"]
        self.write("notes/team state é.md", STATE)
        for tool in ("Agent", "SendMessage"):
            for target in ("agent-a", "agent-b"):
                with self.subTest(tool=tool, target=target):
                    event = {"tool_name": tool, "tool_input": {"to": target,
                             "subagent_type": "developer", "description": "sample"},
                             "tool_response": {"status": "async_launched", "agentId": target}}
                    text = self.context(self.run_hook("registry-reminder", event))
                    self.assertNotIn("state.sh", text)
                    self.assertNotIn("record-event", text)
                    self.assertNotIn("agent-start", text)


class OpenPrTests(HookCase):
    """PR opening remains refused while its optional advice is configurable."""

    def test_pr_advice_uses_configured_command(self):
        result = self.run_hook("command-guard")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"tools/propose-change", result.stderr)
        self.assertNotIn(b"open-pr.sh", result.stderr)

    def test_absent_pr_command_is_omitted_without_allowing_the_command(self):
        del self.config["scripts"]["openPr"]
        result = self.run_hook("command-guard")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        self.assertNotIn(b"open-pr.sh", result.stderr)
        self.assertNotIn(b"tools/propose-change", result.stderr)


class IssueAdviceTests(HookCase):
    """Issue refusals name the configured scripts, and keep the refusal when a key is absent (#2314)."""

    def refused(self, command):
        result = self.run_hook("command-guard", {"tool_name": "Bash", "tool_input": {"command": command}})
        self.assertEqual((result.returncode, result.stdout), (2, b""))
        return result.stderr.decode()

    def test_advice_uses_the_configured_commands(self):
        self.assertIn("tools/file-issue", self.refused("gh issue create"))
        edit = self.refused("gh issue close 5")
        self.assertIn("tools/change-issue", edit)
        self.assertNotIn("tools/move-status", edit)
        both = self.refused("gh project item-edit --id x")
        self.assertIn("tools/change-issue", both)
        self.assertIn("tools/move-status", both)

    def test_absent_commands_are_omitted_without_allowing_the_commands(self):
        for key in ("newIssue", "editIssue", "setStatus"):
            del self.config["scripts"][key]
        for command in ("gh issue create", "gh issue close 5", "gh project item-edit --id x"):
            with self.subTest(command=command):
                text = self.refused(command)
                self.assertNotIn("tools/", text)
                self.assertNotIn(".sh", text)


class WrongTypeTests(HookCase):
    """Present malformed keys never silently opt out of a hook capability."""

    def test_nonblocking_hooks_name_the_invalid_key_in_one_context_line(self):
        for name, parent, field in (("session-state", "state", "file"),
                                    ("registry-reminder", "state", "file"),
                                    ("session-state", "scripts", "state"),
                                    ("registry-reminder", "scripts", "state")):
            for invalid in (None, False, 0, [], {}):
                with self.subTest(hook=name, key=parent + "." + field, value=invalid):
                    self.config = copy.deepcopy(CONFIG)
                    self.config[parent][field] = invalid
                    text = self.context(self.run_hook(name))
                    self.assertIn(parent + "." + field, text)
                    self.assertEqual(len(text.splitlines()), 1)

    def test_blocking_hooks_name_the_invalid_key(self):
        for name, parent, field, values in (
                ("command-guard", "scripts", "openPr", (None, False, 0, [], {})),
                ("command-guard", "scripts", "state", (None, False, 0, [], {})),
                ("command-guard", "scripts", "newIssue", (None, False, 0, [], {})),
                ("command-guard", "scripts", "editIssue", (None, False, 0, [], {})),
                ("command-guard", "scripts", "setStatus", (None, False, 0, [], {})),
                ("dispatch-status", "tracker", "openStatuses", (None, False, 0, {}, "Building", [1], [None]))):
            for invalid in values:
                with self.subTest(hook=name, key=parent + "." + field, value=invalid):
                    self.config = copy.deepcopy(CONFIG)
                    self.config[parent][field] = invalid
                    event = ({"tool_name": "Bash", "tool_input": {
                        "command": "echo entry >> .plans/state-events.log"}}
                        if field == "state" else {"tool_name": "Bash", "tool_input": {"command": "gh issue view 5"}}
                        if field.endswith("Issue") or field == "setStatus" else None)
                    result = self.run_hook(name, event)
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, b"")
                    self.assertIn((parent + "." + field).encode(), result.stderr)
                    self.assertEqual(len(result.stderr.splitlines()), 1)

    def test_wrong_parents_are_not_absence(self):
        for name, parent in (("session-state", "state"), ("session-state", "scripts"),
                             ("registry-reminder", "state"), ("registry-reminder", "scripts"),
                             ("dispatch-status", "tracker"), ("command-guard", "scripts")):
            for invalid in (None, False, 0, [], "bad"):
                with self.subTest(hook=name, parent=parent, value=invalid):
                    self.config = copy.deepcopy(CONFIG)
                    self.config[parent] = invalid
                    result = self.run_hook(name)
                    if name in ("session-state", "registry-reminder"):
                        text = self.context(result)
                    else:
                        self.assertEqual(result.returncode, 2)
                        self.assertEqual(result.stdout, b"")
                        text = result.stderr.decode()
                    self.assertIn(parent, text)
                    self.assertEqual(len(text.splitlines()), 1)


class ProjectInputTests(HookCase):
    """Malformed project data is distinguished from absent opt-in values."""

    def test_invalid_project_encoding_syntax_or_root_is_named(self):
        for name in EVENTS:
            for raw in (b"", b"{", b"\xff", b"null", b"[]", b"false", b"0", b'"string"'):
                with self.subTest(hook=name, data=raw):
                    result = self.run_hook(name, raw_config=raw)
                    if name in ("session-state", "registry-reminder"):
                        text = self.context(result)
                    else:
                        self.assertEqual(result.returncode, 2)
                        self.assertEqual(result.stdout, b"")
                        text = result.stderr.decode()
                    self.assertIn("project.json", text)
                    self.assertEqual(len(text.splitlines()), 1)
                    self.assertNotIn("Traceback", text)
                    self.assertFalse(self.calls.exists())

    def test_crlf_project_uses_configured_values(self):
        raw = json.dumps(self.config, indent=2).encode()
        # JSON whitespace is generated as CRLF by joining parsed lines, not by editing source text.
        raw = b"\r\n".join(raw.splitlines()) + b"\r\n"
        result = self.run_hook("command-guard", raw_config=raw)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"tools/propose-change", result.stderr)


class ReadOnlyTests(HookCase):
    """Configured key reads and command suggestions never execute or write."""

    def test_configured_commands_are_display_text_only(self):
        self.config["scripts"]["openPr"] = "tools/propose $(touch SHOULD_NOT_EXIST)"
        result = self.run_hook("command-guard")
        self.assertEqual(result.returncode, 2)
        self.assertIn(self.config["scripts"]["openPr"].encode(), result.stderr)
        self.assertFalse((self.folder / "SHOULD_NOT_EXIST").exists())
        self.assertFalse((self.project / "SHOULD_NOT_EXIST").exists())

    def test_configured_files_are_unchanged_on_success_and_refusal(self):
        self.write("notes/team state é.md", STATE)
        self.write(".process/project.json", json.dumps(self.config))
        before = {path.relative_to(self.project): path.read_bytes() for path in self.project.rglob("*") if path.is_file()}
        for name in EVENTS:
            self.run_hook(name)
        after = {path.relative_to(self.project): path.read_bytes() for path in self.project.rglob("*") if path.is_file()}
        self.assertEqual(before, after)


class ProjectFileTests(HookCase):
    """Only readable regular project files enable configured capabilities."""

    def test_a_missing_project_is_an_optional_capability_skip(self):
        for name in EVENTS:
            with self.subTest(hook=name):
                result = self.run_hook(name, write_config=False)
                self.assertEqual(result.returncode, 2 if name == "command-guard" else 0)
                text = result.stdout + result.stderr
                for value in (b".plans/STATE.md", b"state.sh", b"open-pr.sh"):
                    self.assertNotIn(value, text)
                if name in ("registry-reminder", "dispatch-status"):
                    self.assertEqual(text, b"")
        self.assertFalse(self.calls.exists())

    def test_an_unreadable_or_nonregular_config_has_one_named_error(self):
        path = self.project / ".process/project.json"
        for kind in ("folder", "symlink", "broken-link", "fifo", "unreadable"):
            if kind == "folder":
                path.mkdir()
            elif kind in ("symlink", "broken-link"):
                target = self.folder / ("valid.json" if kind == "symlink" else "absent.json")
                if kind == "symlink":
                    target.write_text(json.dumps(self.config), encoding="utf-8")
                path.symlink_to(target)
            elif kind == "fifo":
                os.mkfifo(path)
            else:
                path.write_text(json.dumps(self.config), encoding="utf-8")
                path.chmod(0)
            try:
                for name in EVENTS:
                    with self.subTest(kind=kind, hook=name):
                        result = self.run_hook(name, write_config=False)
                        if name in ("session-state", "registry-reminder"):
                            text = self.context(result)
                        else:
                            self.assertEqual(result.returncode, 2)
                            self.assertEqual(result.stdout, b"")
                            text = result.stderr.decode()
                        self.assertIn("project.json", text)
                        self.assertEqual(len(text.splitlines()), 1)
                        self.assertFalse(self.calls.exists())
            finally:
                if kind == "folder":
                    path.rmdir()
                else:
                    path.unlink()


class ProjectRootTests(HookCase):
    """The established environment-selected root wins over event cwd and process cwd."""

    def test_environment_root_wins_over_other_config_locations(self):
        decoy = self.folder / ".process"
        decoy.mkdir()
        (decoy / "project.json").write_text(json.dumps(dict(MINIMAL, scripts={"openPr": "DECOY"})), encoding="utf-8")
        event = dict(EVENTS["command-guard"], cwd=str(self.folder))
        result = self.run_hook("command-guard", event)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"tools/propose-change", result.stderr)
        self.assertNotIn(b"DECOY", result.stderr)

    def test_environment_root_can_be_a_directory_symlink(self):
        link = self.folder / "linked-root"
        link.symlink_to(self.project, target_is_directory=True)
        self.env["CLAUDE_PROJECT_DIR"] = str(link)
        result = self.run_hook("command-guard")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"tools/propose-change", result.stderr)

    def test_invalid_config_in_a_root_with_newline_has_one_diagnostic_line(self):
        target = self.project.with_name("project\nline")
        self.project.rename(target)
        self.project = target
        self.env["CLAUDE_PROJECT_DIR"] = str(target)
        result = self.run_hook("command-guard", raw_config=b"{")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"project.json", result.stderr)
        self.assertEqual(len(result.stderr.splitlines()), 1)


class MinimalProjectTests(HookCase):
    """Absence removes only optional output, retaining independent behavior."""

    def test_all_four_affected_hooks_accept_minimal_project(self):
        self.config = copy.deepcopy(MINIMAL)
        for name in EVENTS:
            with self.subTest(hook=name):
                event = {"tool_name": "Bash", "tool_input": {"command": "ls"}} if name == "command-guard" else None
                result = self.run_hook(name, event)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, b"")
                if name == "session-state":
                    text = self.context(result)
                    self.assertIn("Resume your existing assignment from its receipt", text)
                    self.assertIn("coaching", text)
                    self.assertNotIn(".plans/STATE.md", text)
                    self.assertNotIn("state.sh", text)
                else:
                    self.assertEqual(result.stdout, b"")
        self.assertFalse(self.calls.exists())


class WrapperTests(HookCase):
    """Launcher results cover intentional silence and generic context failures."""

    def wrapper(self, name, body=None):
        folder = self.folder / "wrapper-bin"
        folder.mkdir(exist_ok=True)
        for tool in ("bash", "dirname"):
            target = folder / tool
            if not target.exists():
                target.symlink_to(shutil.which(tool, path="/usr/bin:/bin"))
        python = folder / "python3"
        if python.exists():
            python.unlink()
        if body is not None:
            python.write_text("#!/bin/sh\n" + body, encoding="utf-8")
            python.chmod(0o755)
        return subprocess.run([str(HOOKS / (name + ".sh"))], input=b"{}", capture_output=True,
                              env=dict(self.env, PATH=str(folder)), cwd=self.folder, timeout=8)

    def test_empty_success_stays_silent(self):
        for name in ("session-state", "registry-reminder"):
            with self.subTest(hook=name):
                result = self.wrapper(name, "exit 0\n")
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def test_interpreter_and_core_failures_are_generic_context(self):
        for name in ("session-state", "registry-reminder"):
            for body in (None, "exit 1\n", "printf garbage\nexit 1\n", "exit 139\n",
                         "printf 'Traceback: synthetic failure\\n' >&2\nexit 1\n"):
                with self.subTest(hook=name, body=body):
                    result = self.wrapper(name, body)
                    self.assertEqual(result.returncode, 0)
                    self.assertEqual(result.stderr, b"")
                    self.assertTrue(result.stdout)
                    self.assertEqual(len(result.stdout.splitlines()), 1)
                    for value in (b".plans/STATE.md", b"state.sh", b"open-pr.sh", b"In Progress", b"Not Ready"):
                        self.assertNotIn(value, result.stdout)


class SchemaTests(unittest.TestCase):
    """Issue-specified schema and project defaults; not the future discovery guard."""

    def test_every_new_key_has_type_meaning_default_and_absence_documented(self):
        schema = json.loads((ROOT / ".process/project.schema.json").read_text())
        for parent, field, kind in (("state", "file", "string"),
                                    ("tracker", "openStatuses", "array"),
                                    ("scripts", "state", "string"), ("scripts", "openPr", "string"),
                                    ("scripts", "newIssue", "string"), ("scripts", "editIssue", "string"),
                                    ("scripts", "setStatus", "string")):
            with self.subTest(key=parent + "." + field):
                properties = schema["properties"].get(parent, {}).get("properties", {})
                self.assertIn(field, properties)
                entry = properties[field]
                self.assertEqual(entry["type"], kind)
                self.assertTrue(entry.get("description"))
                self.assertTrue("default" in entry or "default" in entry["description"].lower())
                self.assertRegex(entry["description"].lower(), "absent|omit|leave.*out|missing")
                if kind == "array":
                    self.assertEqual(entry["items"]["type"], "string")

    def test_project_sets_the_exact_four_issue_defaults(self):
        project = json.loads((ROOT / ".process/project.json").read_text())
        for parent, field, expected in (("state", "file", ".plans/STATE.md"),
                                        ("tracker", "openStatuses", ["In Progress", "Not Ready"]),
                                        ("scripts", "state", ".claude/scripts/state.sh"),
                                        ("scripts", "openPr", ".claude/scripts/open-pr.sh"),
                                        ("scripts", "newIssue", ".claude/scripts/new-issue.sh"),
                                        ("scripts", "editIssue", ".claude/scripts/edit-issue.sh"),
                                        ("scripts", "setStatus", ".claude/scripts/set-status.sh")):
            with self.subTest(key=parent + "." + field):
                self.assertEqual(project.get(parent, {}).get(field), expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
