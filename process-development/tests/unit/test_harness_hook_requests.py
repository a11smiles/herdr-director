import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.hooks import hook_request


class HarnessHookRequests(unittest.TestCase):
    def test_recovery_for_each_harness_forwards_only_its_start_reason(self):
        for harness in ("claude", "codex", "copilot"):
            for source in ("startup", "resume", "clear", "compact"):
                with self.subTest(harness=harness, source=source):
                    payload = {"source": source, "transcript": "private"}
                    self.assertEqual(hook_request(harness, "SessionStart", payload),
                                     dict(harness=harness, event="SessionStart", operation="recover", reason=source))
        with self.assertRaises(Refused):
            hook_request("codex", "SessionStart", {"source": "dispatch"})
        self.assertEqual(hook_request("claude", "SessionStart", {})["reason"], "startup")
        for harness, event, payload in (("gemini", "SessionStart", {}), ("claude", "Unknown", {}), ("claude", "Stop", [])):
            with self.subTest(harness=harness, event=event), self.assertRaises(Refused):
                hook_request(harness, event, payload)

    def test_tool_admission_requests_the_broker_without_disclosing_arguments(self):
        accepted = hook_request("claude", "PreToolUse", {"tool_name":"Bash", "tool_input":"private"})
        self.assertEqual(accepted, dict(harness="claude", event="PreToolUse", operation="admit-tool",
                                        tool="Bash", requiresBroker=True))
        for name in (None, "", "x" * 101):
            with self.assertRaises(Refused):
                hook_request("claude", "PreToolUse", {"tool_name":name})

    def test_completion_hooks_report_the_event_without_copying_worker_output(self):
        for event, operation in (
            ("PostToolUse", "observe"), ("PostToolUseFailure", "observe-failure"),
            ("Stop", "record-stop"), ("SubagentStop", "worker-exit"),
        ):
            with self.subTest(event=event):
                self.assertEqual(hook_request("copilot", event, {"output":"private"}),
                                 dict(harness="copilot", event=event, operation=operation))
