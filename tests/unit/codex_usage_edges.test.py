"""codex-usage: odd rollouts, window labels, unreadable files and absent data."""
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


class CodexUsageEdgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.day = self.root / "sessions/2027/01/02"
        self.day.mkdir(parents=True)

    def write(self, name, lines, mtime=None):
        path = self.day / f"rollout-{name}.jsonl"
        path.write_text("\n".join(lines) + "\n")
        if mtime:
            os.utime(path, (mtime, mtime))
        return path

    def event(self, limits, stamp="2027-01-02T00:00:10Z"):
        return json.dumps({"timestamp": stamp, "payload": {"type": "token_count", "rate_limits": limits}})

    def usage(self):
        out = io.StringIO()
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root)}), contextlib.redirect_stdout(out):
            namespace = runpy.run_path(str(HELPER), run_name="__main__")
        return (json.loads(out.getvalue()) if out.getvalue() else None), namespace

    def test_window_lengths_become_labels_and_malformed_lines_and_stamps_are_tolerated(self):
        limits = {"primary": {"used_percent": 1, "window_minutes": 180}, "secondary": {"used_percent": 2},
                  "credits": {"unlimited": True}, "rate_limit_reached_type": "primary"}
        path = self.write("a", ["{bad but token_count and rate_limits", self.event({"primary": {}}, "not-a-time"),
                                self.event(limits, "also bad")], mtime=1_800_000_000)
        result, namespace = self.usage()
        self.assertEqual([w["name"] for w in result["windows"]], ["3h", None])
        self.assertEqual((result["at"], result["reached"], result["credits"]["unlimited"]), (1_800_000_000_000, "primary", True))
        self.assertEqual([namespace["label"]({"window_minutes": m}) for m in (300, 10080, 90, 0)], ["5h", "7d", "2h", None])
        self.assertTrue(path.exists())

    def test_files_without_usable_limits_or_that_cannot_be_read_yield_no_output(self):
        self.write("empty", [self.event({"primary": {"used_percent": None}}), json.dumps({"payload": {"type": "other"}})])
        self.assertIsNone(self.usage()[0])
        unreadable = self.write("locked", [self.event({"primary": {"used_percent": 3}})])
        with patch("builtins.open", side_effect=OSError("denied")):
            self.assertIsNone(self.usage()[0])
        self.assertIsNotNone(self.usage()[0])
        unreadable.unlink()
        for child in self.day.iterdir():
            child.unlink()
        self.assertIsNone(self.usage()[0])


if __name__ == "__main__":
    unittest.main()
