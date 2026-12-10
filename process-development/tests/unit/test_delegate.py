import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import runpy
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from kit.runtime import settings


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.server.seen.append(("GET", self.path, self.headers.get("Authorization"), None))
        self._send(*self.server.health)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(("POST", self.path, self.headers.get("Authorization"), body))
        self._send(*self.server.replies.pop(0))


def reply(text, p=3, c=2):
    return 200, {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": p, "completion_tokens": c}}


class DelegateTests(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.d = runpy.run_path(str(scripts / "delegate.py"))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = {"PROCESS_STATE_DIR": str(self.root / "state"), "PROCESS_MACHINE_JSON": str(self.root / "machine.json")}
        p = patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.srv = HTTPServer(("127.0.0.1", 0), _Handler)
        self.srv.seen, self.srv.replies, self.srv.health = [], [], (200, {})
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close(), t.join()))
        self.url = f"http://127.0.0.1:{self.srv.server_port}/"

    def machine(self, *eps):
        (self.root / "machine.json").write_text(json.dumps({"endpoints": list(eps)}))

    def ep(self, **kw):
        return {"id": "e1", "url": self.url, "model": "m", "tiers": ["local"], **kw}

    def invoke(self, argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.object(sys, "stdin", io.StringIO(stdin)):
            code = self.d["main"](argv)
        return code, out.getvalue(), err.getvalue()

    def usage_lines(self):
        files = list((self.root / "state" / "usage").glob("*.jsonl"))
        return [json.loads(x) for f in files for x in f.read_text().splitlines()]

    # machine_json / key_of / hm / in_hours
    def test_machine_json_reads_missing_and_broken_files(self):
        self.assertEqual(self.d["machine_json"](), {"endpoints": []})
        (self.root / "machine.json").write_text("{nope")
        with self.assertRaises(self.d["NotRun"]):
            self.d["machine_json"]()
        self.machine(self.ep())
        self.assertEqual(self.d["machine_json"]()["endpoints"][0]["id"], "e1")

    def test_key_of_reads_trimmed_key_or_none(self):
        key = self.root / "k"
        key.write_text(" secret \n")
        self.assertEqual(self.d["key_of"]({"keyFile": str(key)}), "secret")
        key.write_text("  \n")
        self.assertIsNone(self.d["key_of"]({"keyFile": str(key)}))
        self.assertIsNone(self.d["key_of"]({"keyFile": str(self.root / "absent")}))
        self.assertIsNone(self.d["key_of"]({}))

    def test_hm_and_in_hours_windows(self):
        self.assertEqual(self.d["hm"]("9:05"), 545)
        with self.assertRaises(ValueError):
            self.d["hm"]("25:00")
        at = lambda h, m: datetime(2026, 1, 1, h, m)
        ih = self.d["in_hours"]
        self.assertTrue(ih(None))
        self.assertTrue(ih({"start": "08:00", "end": "17:00"}, at(8, 0)))
        self.assertFalse(ih({"start": "08:00", "end": "17:00"}, at(17, 0)))
        self.assertTrue(ih({"start": "22:00", "end": "06:00", "timeZone": "No/Such"}, at(23, 0)))
        self.assertTrue(ih({"start": "22:00", "end": "06:00"}, at(5, 59)))
        self.assertFalse(ih({"start": "22:00", "end": "06:00"}, at(12, 0)))
        self.assertFalse(ih({"start": "bad", "end": "06:00"}, at(1, 0)))
        self.assertIsInstance(ih({"start": "00:00", "end": "23:59", "timeZone": "UTC"}), bool)

    # request / pick / complete
    def test_request_sends_bearer_key_and_method(self):
        key = self.root / "k"
        key.write_text("tok")
        e = self.ep(keyFile=str(key))
        self.assertEqual(self.d["request"](e, "/health"), {})
        self.srv.replies.append((200, {"ok": 1}))
        self.assertEqual(self.d["request"](e, "/x", {"a": 1}), {"ok": 1})
        self.assertEqual([(s[0], s[1], s[2]) for s in self.srv.seen],
                         [("GET", "/health", "Bearer tok"), ("POST", "/x", "Bearer tok")])

    def test_pick_chooses_first_usable_endpoint_and_explains_failures(self):
        pick = self.d["pick"]
        self.machine({"id": "other", "url": self.url, "tiers": ["big"]})
        with self.assertRaisesRegex(self.d["NotRun"], "no endpoint serves tier"):
            pick("local")
        self.machine(self.ep(id="a", url="ftp://x"), self.ep(id="b", hours={"start": "bad", "end": "bad"}),
                     self.ep(id="c", url="http://127.0.0.1:1/"))
        with self.assertRaises(self.d["NotRun"]) as cm:
            pick("local")
        msg = str(cm.exception)
        self.assertIn("a: not an http(s) URL", msg)
        self.assertIn("b: outside its hours", msg)
        self.assertIn("c: ", msg)
        self.machine(self.ep(id="a", url="ftp://x"), self.ep(id="good"))
        self.assertEqual(pick("local")["id"], "good")

    def test_complete_strips_thinking_and_maps_failures_to_not_run(self):
        e = self.ep()
        self.srv.replies.append(reply("<think>hmm</think>\n answer ", 7, 5))
        self.assertEqual(self.d["complete"](e, "sys", "usr", 50, 5), ("answer", 7, 5))
        body = self.srv.seen[-1][3]
        self.assertEqual(body["max_tokens"], 50)
        self.assertEqual(body["messages"][1]["content"], "usr")
        NotRun = self.d["NotRun"]
        for replies, pattern in (((500, {}), "HTTP 500"), ((200, {"choices": []}), "no message")):
            with self.subTest(pattern=pattern):
                self.srv.replies.append(replies)
                with self.assertRaisesRegex(NotRun, pattern):
                    self.d["complete"](e, "s", "u", 5, 5)
        with self.assertRaisesRegex(NotRun, "URLError"):
            self.d["complete"](self.ep(url="http://127.0.0.1:1/"), "s", "u", 5, 2)

    # read_input / chunks / caller / log
    def test_read_input_single_multiple_stdin_and_none(self):
        a, b = self.root / "a.txt", self.root / "b.txt"
        a.write_text("A")
        b.write_text("B")
        ri = self.d["read_input"]
        self.assertIsNone(ri([]))
        self.assertEqual(ri([str(a)]), "A")
        self.assertEqual(ri([str(a), str(b)]), f"===== {a} =====\nA\n===== {b} =====\nB")
        with patch.object(sys, "stdin", io.StringIO("piped")):
            self.assertEqual(ri(["-"]), "piped")

    def test_chunks_splits_on_lines_and_huge_lines(self):
        ch = self.d["chunks"]
        self.assertEqual(ch("aa\nbb\ncc\n", 6), ["aa\nbb\n", "cc\n"])
        self.assertEqual(ch("x" * 10, 4), ["xxxx", "xxxx", "xx"])
        self.assertEqual(ch("", 4), [])

    def test_caller_identifies_harness_and_role(self):
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith(("CODEX_", "COPILOT_")) and k not in ("CLAUDECODE", "HC_TERMINAL_ID", "CLAUDE_CODE_SESSION_ID", "PROCESS_ROLE")}
        for extra, harness in (({"CLAUDECODE": "1", "HC_TERMINAL_ID": "t1", "PROCESS_ROLE": "dev"}, "claude-code"),
                               ({"CODEX_HOME": "x"}, "codex"), ({"COPILOT_X": "1"}, "copilot-cli"), ({}, "unknown")):
            with self.subTest(harness=harness), patch.dict(os.environ, {**clean, **extra}, clear=True):
                c = self.d["caller"]()
                self.assertEqual(c["harness"], harness)
                self.assertEqual(c["role"], extra.get("PROCESS_ROLE", "unknown"))
                self.assertEqual(c["session"], extra.get("HC_TERMINAL_ID"))
                self.assertTrue(c["folder"])
        with patch.dict(self.d["caller"].__globals__["subprocess"].__dict__, {"run": lambda *a, **k: (_ for _ in ()).throw(OSError())}):
            self.assertEqual(self.d["caller"]()["folder"], os.getcwd())

    def test_log_appends_by_day_and_swallows_errors(self):
        self.d["log"]({"at": "2026-01-02T03:04:05Z", "n": 1})
        self.d["log"]({"at": "2026-01-02T03:04:06Z", "n": 2})
        f = self.root / "state" / "usage" / "2026-01-02.jsonl"
        self.assertEqual([json.loads(x)["n"] for x in f.read_text().splitlines()], [1, 2])
        (self.root / "blocked").write_text("file")
        with patch.dict(os.environ, {"PROCESS_STATE_DIR": str(self.root / "blocked")}):
            self.d["log"]({"at": "2026-01-02T03:04:05Z"})

    # parse
    def test_parse_options_and_refusals(self):
        parse = self.d["parse"]
        o = parse(["extract", "--what", "flags", "--tier", "big", "--max-chars", "2000", "--timeout", "9", "--json", "f1", "f2"])
        self.assertEqual((o["task"], o["what"], o["tier"], o["max"], o["timeout"], o["json"], o["files"]),
                         ("extract", "flags", "big", 2000, 9, True, ["f1", "f2"]))
        self.assertEqual(parse(["classify", "--labels", "a,b"])["labels"], "a,b")
        for bad in (["summarize", "--tier"], ["summarize", "--bogus"], ["nope"], ["summarize", "--max-chars", "10"],
                    ["summarize", "--timeout", "0"], ["extract"], ["classify"]):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                parse(bad)

    # run / main
    def test_main_list_prints_tasks_and_endpoints(self):
        code, out, _ = self.invoke(["--list"])
        self.assertEqual(code, 0)
        self.assertIn("task summarize (up to 700 output tokens)", out)
        self.assertIn("no endpoints on this machine", out)
        self.machine(self.ep(), self.ep(id="n", hours={"start": "01:00", "end": "02:00"}))
        _, out, _ = self.invoke(["--list"])
        self.assertIn("endpoint e1 m tiers=local always", out)
        self.assertIn("endpoint n m tiers=local 01:00-02:00", out)

    def test_main_usage_errors_exit_one(self):
        for argv in ([], ["bogus"], ["summarize", "--max-chars", "x"]):
            with self.subTest(argv=argv):
                code, _, err = self.invoke(argv)
                self.assertEqual(code, 1)
                self.assertIn("usage: delegate", err)

    def test_run_summarize_json_logs_usage_without_input(self):
        self.machine(self.ep())
        self.srv.replies.append(reply("digest", 11, 4))
        f = self.root / "in.txt"
        f.write_text("secret input")
        code, out, err = self.invoke(["summarize", "--json", str(f)])
        self.assertEqual(code, 0)
        j = json.loads(out)
        self.assertEqual((j["text"], j["endpoint"], j["tokens"]), ("digest", "e1", {"prompt": 11, "output": 4}))
        self.assertIn("check it before using it", err)
        (entry,) = self.usage_lines()
        self.assertEqual((entry["result"], entry["promptTokens"], entry["task"]), ("ok", 11, "summarize"))
        self.assertNotIn("secret input", json.dumps(entry))

    def test_run_summarize_splits_large_input_then_combines(self):
        self.machine(self.ep())
        self.srv.replies.extend([reply("d1"), reply("d2"), reply("final")])
        f = self.root / "big.txt"
        f.write_text("a" * 1000 + "\n" + "b" * 1000 + "\n")
        code, out, _ = self.invoke(["summarize", "--max-chars", "1500", str(f)])
        self.assertEqual((code, out), (0, "final\n"))
        posts = [s[3]["messages"][1]["content"] for s in self.srv.seen if s[0] == "POST"]
        self.assertTrue(posts[0].startswith("(part 1)") and posts[1].startswith("(part 2)"))
        self.assertIn("d1\n\nd2", posts[2])

    def test_run_refusals_and_not_run_paths(self):
        self.machine(self.ep())
        empty = self.root / "empty.txt"
        empty.write_text("  \n")
        code, _, err = self.invoke(["summarize", str(empty)])
        self.assertEqual((code, "no input" in err), (2, True))
        big = self.root / "big.txt"
        big.write_text("x" * 1500)
        code, _, err = self.invoke(["explain-error", "--max-chars", "1000", str(big)])
        self.assertEqual((code, "over 1000" in err), (2, True))
        self.srv.replies.append(reply("maybe\nbecause"))
        ok = self.root / "ok.txt"
        ok.write_text("data")
        code, _, err = self.invoke(["classify", "--labels", "yes, no", str(ok)])
        self.assertEqual(code, 4)
        self.assertIn("not an allowed label", err)
        self.machine()
        code, _, err = self.invoke(["summarize", str(ok)])
        self.assertEqual(code, 4)
        self.assertIn("do this task yourself", err)
        code, _, err = self.invoke(["summarize", str(self.root / "missing.txt")])
        self.assertEqual(code, 1)
        self.assertEqual([e["result"] for e in self.usage_lines()], ["refused", "refused", "not-run", "not-run", "error"])

    def test_run_classify_and_extract_embed_their_options_in_the_prompt(self):
        self.machine(self.ep())
        self.srv.replies.extend([reply("yes\nbecause"), reply("--flag (a.py:1)")])
        f = self.root / "in.txt"
        f.write_text("data")
        code, out, _ = self.invoke(["classify", "--labels", "yes, no", str(f)])
        self.assertEqual((code, out), (0, "yes\nbecause\n"))
        code, out, _ = self.invoke(["extract", "--what", "CLI flags", str(f)])
        self.assertEqual(code, 0)
        systems = [s[3]["messages"][0]["content"] for s in self.srv.seen if s[0] == "POST"]
        self.assertIn("Allowed labels: yes, no", systems[0])
        self.assertIn("Extract: CLI flags", systems[1])

    def test_run_commit_msg_without_files_uses_staged_diff(self):
        self.machine(self.ep())
        self.srv.replies.append(reply("Add thing"))
        done = type("R", (), {"stdout": "diff --git a b\n+x\n"})()
        with patch.dict(self.d["run"].__globals__["subprocess"].__dict__, {"run": lambda *a, **k: done}):
            code, out, _ = self.invoke(["commit-msg"])
        self.assertEqual((code, out), (0, "Add thing\n"))
        self.assertIn("diff --git", self.srv.seen[-1][3]["messages"][1]["content"])
