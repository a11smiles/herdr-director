import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch


PROGRAM = Path(__file__).resolve().parents[2] / "director/bin/agent-context"


class AgentContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        with patch.dict(os.environ, dict(CODEX_HOME=temp.name, COPILOT_HOME=temp.name)):
            with patch("subprocess.run", return_value=Mock(stdout="")), contextlib.redirect_stdout(io.StringIO()):
                self.functions = runpy.run_path(str(PROGRAM))

    def test_codex_cannot_attribute_another_tabs_rollout_just_because_it_shares_a_checkout(self):
        folder = self.root / "sessions/2026/12/09"
        folder.mkdir(parents=True)
        paths = []
        locate = self.functions["codex_file"]
        with patch.dict(locate.__globals__, run=Mock(return_value=""), proc_cwd=lambda _: "/repo", proc_start=lambda _: 100):
            for name in ["first", "second"]:
                path = folder / f"rollout-{name}.jsonl"
                path.write_text(json.dumps({"payload": {"cwd": "/repo"}}))
                os.utime(path, (110, 110))
                paths.append(path)
                if name == "first":
                    self.assertEqual(locate(123), str(path))
            self.assertIsNone(locate(123))
            with patch.dict(locate.__globals__, run=Mock(return_value=f"n{paths[0]}\n")):
                self.assertEqual(locate(123), str(paths[0]))

    def test_codex_meter_uses_the_last_turn_and_preserves_the_session_identity(self):
        session = "12345678-1234-1234-1234-123456789abc"
        path = self.root / f"rollout-{session}.jsonl"
        def event(tokens):
            return json.dumps(dict(timestamp="2026-12-09T01:02:03Z", payload=dict(type="token_count",
                info=dict(model_context_window=32000, last_token_usage=dict(total_tokens=tokens)))))
        path.write_text(event(18000) + "\n" + event(22000) + "\n{}\n")
        measured = self.functions["codex_ctx"](str(path))
        self.assertEqual((measured["source"], measured["session"], measured["pct"]), ("codex", session, 50.0))

    def test_copilot_reports_the_latest_session_usage_without_counting_background_interactions(self):
        path = self.root / "events.jsonl"
        def event(kind, data):
            return json.dumps(dict(type=kind, timestamp="2026-12-09T01:02:03Z", data=data))
        path.write_text("\n".join([
            event("session.usage_info", dict(tokenLimit=100, currentTokens=10)),
            event("session.usage_record", dict(usage=dict(interactionType="conversation", maxPromptTokens=100, inputTokens=45, outputTokens=5))),
            event("session.usage_record", dict(usage=dict(interactionType="background", maxPromptTokens=100, inputTokens=98))),
        ]))
        measured = self.functions["copilot_ctx"](str(path))
        self.assertEqual((measured["source"], measured["session"], measured["pct"]), ("copilot", self.root.name, 50.0))


if __name__ == "__main__":
    unittest.main()
