"""Tests for ../delegate. A fake OpenAI-compatible server runs on 127.0.0.1 in a thread; each test writes its own
machine.json and state folder in a temporary directory and runs the script as a child process (-I -B). No test
reaches another host.

Usage: python3 -I -B run_delegate.py
"""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

here = os.path.dirname(os.path.abspath(__file__))
from pathlib import Path
WRAPPER = str(Path(__file__).resolve().parents[4]/"kit/scripts/delegate")
KEY = "test-key-123"


class Fake(http.server.BaseHTTPRequestHandler):
    reply = "OK"
    delay = 0
    status = 200
    seen = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._send(401, {"error": "key"})
        self._send(Fake.status if Fake.status != 200 else 200, {"status": "ok"})

    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._send(401, {"error": "key"})
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.seen.append(body)
        time.sleep(Fake.delay)
        self._send(200, {"choices": [{"message": {"content": Fake.reply}}], "usage": {"prompt_tokens": 11, "completion_tokens": 3}})


def serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class DelegateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = serve()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Fake.reply, Fake.delay, Fake.status, Fake.seen = "OK", 0, 200, []
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        with open(os.path.join(self.d, "k.key"), "w") as f:
            f.write(KEY + "\n")
        self.endpoints([{"id": "fast", "url": self.url, "model": "m", "tiers": ["local"], "keyFile": os.path.join(self.d, "k.key"), "hours": None}])

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def closed_window():
        """A one-hour window starting two hours from now (local time), so it is closed whenever the test runs."""
        h = (time.localtime().tm_hour + 2) % 24
        return {"start": f"{h:02d}:00", "end": f"{(h + 1) % 24:02d}:00"}

    def endpoints(self, eps):
        with open(os.path.join(self.d, "machine.json"), "w") as f:
            json.dump({"schemaVersion": 1, "endpoints": eps}, f)

    def run_it(self, *args, stdin=None):
        env = {**os.environ, "PROCESS_MACHINE_JSON": os.path.join(self.d, "machine.json"), "PROCESS_STATE_DIR": os.path.join(self.d, "state"),
               "PROCESS_ROLE": "developer"}
        return subprocess.run([WRAPPER, *args], input=stdin, capture_output=True, text=True, env=env, cwd=self.d, timeout=60)

    def usage(self):
        d = os.path.join(self.d, "state", "usage")
        lines = []
        for n in sorted(os.listdir(d)):
            with open(os.path.join(d, n)) as f:
                lines += [json.loads(x) for x in f]
        return lines

    def test_summarize_reads_files_and_logs_without_content(self):
        p = os.path.join(self.d, "in.log")
        with open(p, "w") as f:
            f.write("secret-ish line\nFAILED test_x\n")
        r = self.run_it("summarize", p)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "OK")
        self.assertIn("FAILED test_x", Fake.seen[0]["messages"][1]["content"])
        u = self.usage()[0]
        self.assertEqual((u["result"], u["endpoint"], u["promptTokens"], u["outputTokens"], u["caller"]["role"]), ("ok", "fast", 11, 3, "developer"))
        self.assertNotIn("secret-ish", json.dumps(self.usage()))

    def test_think_tags_are_removed_and_thinking_is_off(self):
        Fake.reply = "<think>hmm</think>\nDigest"
        r = self.run_it("summarize", "-", stdin="x")
        self.assertEqual(r.stdout.strip(), "Digest")
        self.assertFalse(Fake.seen[0]["chat_template_kwargs"]["enable_thinking"])

    def test_no_endpoint_is_not_run_exit_4(self):
        self.endpoints([])
        r = self.run_it("summarize", "-", stdin="x")
        self.assertEqual(r.returncode, 4)
        self.assertIn("do this task yourself", r.stderr)
        self.assertEqual(self.usage()[0]["result"], "not-run")

    def test_outside_hours_and_down_endpoints_are_skipped(self):
        down = {"id": "down", "url": "http://127.0.0.1:9", "model": "x", "tiers": ["local"], "hours": None}
        closed = {"id": "closed", "url": self.url, "model": "x", "tiers": ["local"], "keyFile": os.path.join(self.d, "k.key"),
                  "hours": self.closed_window()}
        ok = {"id": "fast", "url": self.url, "model": "m", "tiers": ["local"], "keyFile": os.path.join(self.d, "k.key"), "hours": None}
        self.endpoints([down, closed, ok])
        r = self.run_it("summarize", "-", stdin="x")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.usage()[0]["endpoint"], "fast")

    def test_timeout_is_not_run(self):
        Fake.delay = 3
        r = self.run_it("summarize", "--timeout", "1", "-", stdin="x")
        self.assertEqual(r.returncode, 4)

    def test_wrong_key_is_not_run(self):
        with open(os.path.join(self.d, "k.key"), "w") as f:
            f.write("wrong\n")
        self.assertEqual(self.run_it("summarize", "-", stdin="x").returncode, 4)

    def test_classify_refuses_a_label_not_allowed(self):
        Fake.reply = "banana\nbecause"
        self.assertEqual(self.run_it("classify", "--labels", "bug,docs", "-", stdin="x").returncode, 4)
        Fake.reply = "bug\nbecause"
        r = self.run_it("classify", "--labels", "bug,docs", "-", stdin="x")
        self.assertEqual((r.returncode, r.stdout.splitlines()[0]), (0, "bug"))

    def test_too_large_refused_except_summarize_which_splits(self):
        big = "line of text\n" * 200
        self.assertEqual(self.run_it("explain-error", "--max-chars", "1000", "-", stdin=big).returncode, 2)
        r = self.run_it("summarize", "--max-chars", "1000", "-", stdin=big)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertGreaterEqual(len(Fake.seen), 4)  # three or more parts and the combine

    def test_bad_arguments(self):
        for a in (["nope"], ["extract", "-"], ["classify", "-"], ["summarize", "--max-chars", "10", "-"], []):
            self.assertEqual(self.run_it(*a, stdin="x").returncode, 1, a)

    def test_no_input_refused(self):
        self.assertEqual(self.run_it("summarize", "-", stdin="  \n").returncode, 2)

    def test_json_output(self):
        r = self.run_it("summarize", "--json", "-", stdin="x")
        d = json.loads(r.stdout)
        self.assertEqual((d["text"], d["endpoint"], d["tokens"]), ("OK", "fast", {"prompt": 11, "output": 3}))

    def test_list(self):
        r = self.run_it("--list")
        self.assertIn("endpoint fast m tiers=local always", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=1)
