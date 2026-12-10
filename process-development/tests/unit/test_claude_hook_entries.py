"""Exercise the shipped Claude hook launchers with their actual event streams."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


HOOKS = Path(__file__).resolve().parents[2]/"kit/adapters/claude/hooks"


class ClaudeHookTests(unittest.TestCase):
    def test_registry_reminder_resolves_the_default_and_custom_state_programs(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / ".process/project.json"
            config.parent.mkdir()
            for extra, expected in (({}, str(HOOKS.parents[2] / "scripts/state.sh")),
                                    ({"scripts":{"state":"tools/custom-state"}}, "tools/custom-state")):
                config.write_text(json.dumps({"state":{"file":".plans/STATE.md"}, **extra}))
                result = self.invoke("registry-reminder.sh", {}, project=directory)
                self.assertEqual(result.returncode, 0, result.stderr)
                message = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
                self.assertIn(expected, message)
                self.assertNotIn("@process", message)

    def test_session_start_routes_the_existing_assignment_to_its_director(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/".process").mkdir()
            (root/".process/project.json").write_text("{}")
            reply = self.invoke("session-state.sh",{},project=root)
            self.assertEqual(reply.returncode,0,reply.stderr)
            context = json.loads(reply.stdout)["hookSpecificOutput"]
            self.assertEqual(context["hookEventName"],"SessionStart")
            self.assertIn("existing assignment",context["additionalContext"])
            self.assertIn("Governor",context["additionalContext"])
    def test_managed_hooks_use_release_commands_in_the_event_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(["git","init","-q",root],check=True)
            config = root/".process/project.json"
            config.parent.mkdir()
            config.write_text("{}")
            cases = (("done-guard","SessionStart","",{}),("hot-files","PreToolUse","Edit",{"file_path":"a.txt"}),
                     ("commit-check","PreToolUse","Bash",{"command":"git push"}))
            for hook, kind, tool, inputs in cases:
                with self.subTest(hook=hook):
                    event = dict(hook_event_name=kind,tool_name=tool,tool_input=inputs,cwd=str(root))
                    reply = self.invoke("launch.sh",event,hook,"block",project=root)
                    if hook=="commit-check":
                        self.assertEqual(reply.returncode,2)
                        self.assertIn("commit-check:",reply.stderr)
                    else:
                        self.assertEqual(reply.returncode,0,reply.stderr)
                        self.assertEqual(reply.stdout,"")
                    self.assertNotIn("missing or nonexecutable script",reply.stderr)
    def invoke(self, name, event, *arguments, project=None):
        return subprocess.run([HOOKS/name, *arguments], input=json.dumps(event), capture_output=True,
                              text=True, timeout=10, cwd=project,
                              env=dict(os.environ, CLAUDE_PROJECT_DIR=str(project)) if project else None)

    def test_integrity_denies_an_unverified_project_without_performing_the_tool(self):
        with tempfile.TemporaryDirectory() as directory:
            reply = self.invoke("guardrail-integrity.sh", {"hook_event_name":"PreToolUse"}, project=directory)
            self.assertEqual(reply.returncode, 0)
            output = json.loads(reply.stdout)
            self.assertFalse(output["continue"])
            self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_command_guard_identifies_force_push_before_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            event = dict(tool_name="Bash", cwd=directory, tool_input={"command":"git push --force origin main"})
            reply = self.invoke("launch.sh", event, "command-guard", "block", project=directory)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            decision = json.loads(reply.stdout)["hookSpecificOutput"]
            self.assertEqual(decision["permissionDecision"], "ask")
            self.assertIn("force push", decision["permissionDecisionReason"])

    def test_dispatch_and_registry_hooks_read_only_the_selected_project(self):
        event = dict(tool_name="Agent", tool_input={"subagent_type":"application-developer","prompt":"Implement it."})
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)/".process/project.json"
            config.parent.mkdir()
            config.write_text("{}")
            call = lambda: self.invoke("launch.sh",event,"dispatch-status","block",project=directory)
            self.assertEqual(call().returncode, 0)
            self.assertEqual(self.invoke("registry-reminder.sh",event,project=directory).stdout,"")
            config.write_text(json.dumps(dict(tracker={"owner":"sample","number":1,"statusField":"Status",
                                                      "openStatuses":["Planned"]},
                                              repository={"slug":"sample/project"},state={"file":"STATE.md"})))
            refused = call()
            self.assertEqual(refused.returncode, 2)
            self.assertIn("Task: #NNN", refused.stderr)
            reminder = self.invoke("registry-reminder.sh",event,project=directory)
            self.assertIn("STATE.md",json.loads(reminder.stdout)["hookSpecificOutput"]["additionalContext"])

    def test_brief_checks_the_dispatched_prompt(self):
        event = dict(tool_name="Agent", tool_input={"prompt":"Implement the written criterion"})
        missing = self.invoke("brief-checked.sh", event)
        self.assertEqual(missing.returncode, 2)
        self.assertIn("Checked:", missing.stderr)
        event["tool_input"]["prompt"] += "\nChecked: no file claims"
        self.assertEqual(self.invoke("brief-checked.sh", event).returncode, 0)

    def test_scripted_edit_refused_while_read_only_filter_passes(self):
        event = dict(tool_name="Bash", tool_input={"command":"sed -i s/a/b/ example.txt"})
        blocked = self.invoke("no-scripted-replace.sh", event)
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("use Edit", blocked.stderr)
        event["tool_input"]["command"] = "sed -n 1p example.txt"
        self.assertEqual(self.invoke("no-scripted-replace.sh", event).returncode, 0)

    def test_message_and_stop_apply_time_rule_without_repeating_stop(self):
        event = dict(tool_name="SendMessage", tool_input={"message":"received about 12:34"})
        self.assertEqual(self.invoke("message-times.sh", event).returncode, 2)
        event["tool_input"]["message"] = "All checks passed."
        self.assertEqual(self.invoke("message-times.sh", event).returncode, 0)
        stop = dict(hook_event_name="Stop", last_assistant_message="Finished about 12:34")
        reply = self.invoke("launch.sh", stop, "reply-times", "open")
        self.assertEqual(reply.returncode, 0)
        self.assertEqual(json.loads(reply.stdout)["decision"], "block")
        stop["stop_hook_active"] = True
        self.assertEqual(self.invoke("launch.sh", stop, "reply-times", "open").stdout, "")
