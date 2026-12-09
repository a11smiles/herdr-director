import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch


HELPER = Path(__file__).resolve().parents[2] / "director/bin/claude-statusline"


class ClaudeStatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, {"HOME":temp.name, "HERDR_APP_HOME":temp.name, "HC_TERMINAL_ID":"t1", "DIRECTOR_IDENTITY":"fixture"})
        env.start()
        self.addCleanup(env.stop)
        self.helper = runpy.run_path(str(HELPER))

    def test_the_terminal_meter_uses_current_context_even_if_the_previous_reply_was_larger(self):
        transcript = self.root / "transcript"
        transcript.write_text(json.dumps({"message":{"role":"assistant","usage":{"input_tokens":750}}}))
        for tokens in [0, 250]:
            with self.subTest(tokens=tokens), contextlib.redirect_stdout(io.StringIO()):
                self.helper["run"]({"transcript_path":str(transcript),"session_id":"session-1",
                    "context_window":{"context_window_size":1000,"current_usage":{"input_tokens":tokens}}})
                measurement = json.loads((self.root/"director/context/t1.json").read_text())
                self.assertEqual((measurement["session"],measurement["tokens"],measurement["pct"]), ("session-1",tokens,tokens/10))

    def test_usage_windows_belong_to_the_reporting_identity(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.helper["run"]({"rate_limits":{"five_hour":{"used_percentage":0,"resets_at":5000},
                                             "seven_day":{"used_percentage":90,"resets_at":7000}}})
        folder = self.root/"director/usage"
        data = json.loads((folder/"claude-fixture.json").read_text())
        self.assertEqual([(w["name"],w["used_pct"]) for w in data["windows"]], [("5h",0),("7d",90)])
        self.assertFalse((folder/"claude.json").exists())

    def test_concurrent_sessions_can_both_publish_an_intact_account_snapshot(self):
        target = self.root/"usage/account.json"
        replace = os.replace
        ready = Barrier(2)
        def publish(source, dest):
            ready.wait(timeout=4)
            replace(source, dest)
        readings = [{"windows":[i],"session":str(i)} for i in (1, 2)]
        with patch("os.replace", side_effect=publish), ThreadPoolExecutor(2) as pool:
            writes = [pool.submit(self.helper["write"], str(target), row) for row in readings]
            for future in writes:
                future.result(timeout=6)
        self.assertIn(json.loads(target.read_text()), readings)
        self.assertEqual(list(target.parent.iterdir()), [target])


if __name__ == "__main__":
    unittest.main()
