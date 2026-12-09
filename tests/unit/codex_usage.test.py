import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


HELPER = Path(__file__).resolve().parents[2] / "director/bin/codex-usage"


class CodexUsageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.rollouts = self.root / "sessions/2026/12/09"
        self.rollouts.mkdir(parents=True)

    def rollout(self, name, timestamp, used, mtime):
        path = self.rollouts / f"rollout-{name}.jsonl"
        limits = {"primary": {"used_percent": used, "window_minutes": 300, "resets_at": 3000},
                  "secondary": {"used_percent": 50, "window_minutes": 10080},
                  "plan_type": "team", "credits": {"has_credits": True, "balance": "45"}}
        path.write_text(json.dumps({"timestamp": timestamp, "payload": {"type": "token_count", "rate_limits": limits}}) + "\n")
        os.utime(path, (mtime, mtime))

    def usage(self):
        output = io.StringIO()
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root)}), contextlib.redirect_stdout(output):
            try:
                runpy.run_path(str(HELPER), run_name="__main__")
            except SystemExit as exit_status:
                self.assertEqual(exit_status.code, 0)
        return json.loads(output.getvalue()) if output.getvalue() else None

    def test_meters_report_the_latest_reply_even_if_an_older_rollout_was_touched_later(self):
        self.rollout("old", "2026-12-08T10:00:00Z", 15, 2000)
        self.rollout("new", "2026-12-09T10:00:00Z", 85, 1000)
        result = self.usage()
        self.assertEqual(result["windows"], [{"name":"5h","used_pct":85,"resets_at":3000},
                                            {"name":"7d","used_pct":50,"resets_at":None}])
        self.assertEqual(result["plan"], "team")
        self.assertEqual(result["credits"], {"has":True,"unlimited":False,"balance":"45"})

    def test_empty_or_unreadable_events_leave_the_meter_unavailable(self):
        (self.rollouts / "rollout-empty.jsonl").write_text('{"type":"message"}\n{"token_count":"rate_limits"\n')
        self.assertIsNone(self.usage())


if __name__ == "__main__":
    unittest.main()
