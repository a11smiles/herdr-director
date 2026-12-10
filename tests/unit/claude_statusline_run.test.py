"""Drive claude-statusline's main() with Claude Code status JSON and check the files and bar text it produces."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

HELPER = Path(__file__).resolve().parents[2] / "director/bin/claude-statusline"


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def load(self, **env):
        base = {"HOME": str(self.root), "HERDR_APP_HOME": str(self.root / "app")}
        with patch.dict(os.environ, {**base, **env}):
            return runpy.run_path(str(HELPER))

    def call(self, helper, event, **env):
        out = io.StringIO()
        text = event if isinstance(event, str) else json.dumps(event)
        with patch.dict(os.environ, env), patch("sys.stdin", io.StringIO(text)), contextlib.redirect_stdout(out):
            helper["main"]()
        return out.getvalue().strip()

    def read(self, *parts):
        return json.loads((self.root / "app/director" / Path(*parts)).read_text())


class StatusLineTests(Base):
    def test_context_and_both_usage_windows_are_published_and_summarised_in_the_bar(self):
        helper = self.load(DIRECTOR_IDENTITY="")
        event = {"model": {"display_name": "Opus [1m]", "id": "claude-opus[1m]"}, "session_id": "s1", "version": "9",
                 "context_window": {"used_percentage": 12.34, "current_usage": {"input_tokens": 100, "cache_read_input_tokens": 50}},
                 "rate_limits": {"five_hour": {"used_percentage": 20, "resets_at": 5}, "seven_day": {"used_percentage": 0}}}
        self.assertEqual(self.call(helper, event, HC_TERMINAL_ID="w/t1", DIRECTOR_IDENTITY=""), "Opus [1m] · ctx 12%")
        meter = self.read("context", "w__t1.json")
        self.assertEqual((meter["pct"], meter["tokens"], meter["window"], meter["session"]), (12.3, 150, 1_000_000, "s1"))
        windows = self.read("usage", "claude.json")["windows"]
        self.assertEqual([(w["name"], w["used_pct"]) for w in windows], [("5h", 20), ("7d", 0)])
        beat = self.read("usage", "claude-statusline.json")
        self.assertEqual((beat["in_herdr"], beat["context"], beat["rate_limits"], beat["version"]), (True, True, True, "9"))
        self.assertIn("rate_limits", beat["keys"])

    def test_context_falls_back_to_the_transcript_and_a_missing_one_leaves_no_meter(self):
        helper = self.load(DIRECTOR_IDENTITY="")
        transcript = self.root / "t.jsonl"
        transcript.write_text("\n".join(["{bad", json.dumps({"message": "text"}),
                                         json.dumps({"message": {"role": "assistant", "usage": {"input_tokens": 10, "cache_creation_input_tokens": 90_000}}})]))
        self.assertEqual(helper["from_transcript"](str(transcript)), 90_010)
        self.assertIsNone(helper["from_transcript"](str(self.root / "missing")))
        text = self.call(helper, {"transcript_path": str(transcript)}, HC_TERMINAL_ID="t2", DIRECTOR_IDENTITY="")
        self.assertEqual(text, "Claude · ctx 45%")
        self.assertEqual(self.read("context", "t2.json")["tokens"], 90_010)
        self.assertEqual(self.call(helper, {"transcript_path": "/nowhere"}, HC_TERMINAL_ID="t3", DIRECTOR_IDENTITY=""), "Claude")
        self.assertFalse((self.root / "app/director/context/t3.json").exists())
        self.assertFalse(self.read("usage", "claude-statusline.json")["context"])

    def test_invalid_input_and_internal_failures_never_break_the_status_bar(self):
        helper = self.load(DIRECTOR_IDENTITY="")
        self.assertEqual(self.call(helper, "not json", HC_TERMINAL_ID="", DIRECTOR_IDENTITY=""), "Claude")
        self.assertEqual(self.read("usage", "claude-statusline.json")["keys"], [])
        with patch.dict(helper["main"].__globals__, run=lambda d: 1 / 0):
            self.assertEqual(self.call(helper, {}, DIRECTOR_IDENTITY=""), "Claude")
        self.assertEqual(self.read("usage", "claude-statusline.json")["error"], "ZeroDivisionError: division by zero")
        with patch.dict(helper["heartbeat"].__globals__, write=lambda *a: 1 / 0):
            helper["heartbeat"]({}, None, [])  # a failed heartbeat is swallowed


class IdentityTests(Base):
    def test_an_unmanaged_claude_is_filed_under_the_identity_whose_config_dir_it_uses(self):
        other = self.root / "other-claude"
        other.mkdir()
        config = self.root / "app/director/config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"identities": [{"key": "a"}, {"key": "work", "configDir": str(other)}]}))
        helper = self.load(CLAUDE_CONFIG_DIR=str(other), DIRECTOR_IDENTITY="")
        self.assertEqual(helper["ident"], "work")
        self.assertEqual(helper["suffix"], "-work")
        usage = {"rate_limits": {"five_hour": {"used_percentage": 1}}}
        self.call(helper, usage, DIRECTOR_IDENTITY="work")
        self.assertTrue((self.root / "app/director/usage/claude-work.json").exists())

    def test_default_unknown_and_unreadable_identity_sources_resolve_to_none(self):
        default = self.root / ".claude"
        default.mkdir()
        cases = [({"CLAUDE_CONFIG_DIR": str(default)}, None), ({"CLAUDE_CONFIG_DIR": str(self.root / "x")}, None),
                 ({}, None), ({"DIRECTOR_IDENTITY": "given"}, "given")]
        for env, expected in cases:
            with self.subTest(env=env):
                env = {"DIRECTOR_IDENTITY": "", **env}
                self.assertEqual(self.load(**env)["ident"], expected)
        config = self.root / "app/director/config.json"
        config.parent.mkdir(parents=True)
        config.write_text("{bad")
        self.assertIsNone(self.load(CLAUDE_CONFIG_DIR=str(self.root / "x"), DIRECTOR_IDENTITY="")["ident"])
        with patch.dict(os.environ, {"HOME": str(self.root), "CLAUDE_CONFIG_DIR": str(self.root / "x"), "DIRECTOR_IDENTITY": ""}), \
                patch("os.path.realpath", side_effect=RuntimeError):
            self.assertIsNone(runpy.run_path(str(HELPER))["ident"])


if __name__ == "__main__":
    unittest.main()
