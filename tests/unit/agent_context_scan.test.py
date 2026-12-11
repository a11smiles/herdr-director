"""Run agent-context end to end against fake process listings and Codex/Copilot session logs."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

PROGRAM = Path(__file__).resolve().parents[2] / "director/bin/agent-context"
UUID = "0123abcd-0123-4abc-8abc-0123456789ab"


def token_event(tokens, window, stamp="2027-01-01T00:00:00Z"):
    return json.dumps({"timestamp": stamp, "type": "event_msg", "payload": {"type": "token_count", "info": {
        "model_context_window": window, "last_token_usage": {"total_tokens": tokens}}}})


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.commands = {}

    def scan(self):
        """Run the script with `ps`/`lsof` answers from self.commands: {(program, option): stdout}."""
        def fake(args, **kw):
            for pattern, text in self.commands.items():
                if pattern[0] == args[0] and all(p in args for p in pattern[1:]):
                    return Mock(stdout=text() if callable(text) else text)
            return Mock(stdout="")
        out = io.StringIO()
        env = dict(CODEX_HOME=str(self.root / "codex"), COPILOT_HOME=str(self.root / "copilot"))
        with patch.dict(os.environ, env), patch("subprocess.run", side_effect=fake), contextlib.redirect_stdout(out):
            namespace = runpy.run_path(str(PROGRAM))
        return json.loads(out.getvalue()), namespace


class HelperTests(Base):
    def test_timestamps_and_command_output_degrade_to_empty_values(self):
        _, ns = self.scan()
        self.assertEqual(ns["ms"]("1970-01-01T00:00:01Z"), 1000)
        self.assertIsNone(ns["ms"]("nope"))
        with patch.dict(ns["run"].__globals__, subprocess=Mock(run=Mock(side_effect=OSError))):
            self.assertEqual(ns["run"]("x"), "")
        with patch.dict(ns["terminal_of"].__globals__, run=lambda *a: "env A=1 HC_TERMINAL_ID=w/t7 B=2"):
            self.assertEqual(ns["terminal_of"](1), "w/t7")
        with patch.dict(ns["terminal_of"].__globals__, run=lambda *a: "nothing"):
            self.assertIsNone(ns["terminal_of"](1))
        with patch.dict(ns["proc_cwd"].__globals__, run=lambda *a: "p1\nfcwd\nn/work\n"):
            self.assertEqual(ns["proc_cwd"](1), "/work")
        with patch.dict(ns["proc_cwd"].__globals__, run=lambda *a: "p1\n"):
            self.assertIsNone(ns["proc_cwd"](1))
        with patch.dict(ns["proc_start"].__globals__, run=lambda *a: "Wed Nov 18 22:04:14 2026"):
            self.assertGreater(ns["proc_start"](1), 0)
        with patch.dict(ns["proc_start"].__globals__, run=lambda *a: "garbage"):
            self.assertEqual(ns["proc_start"](1), 0)

    def test_codex_context_uses_the_latest_event_and_the_codex_baseline(self):
        _, ns = self.scan()
        path = self.root / f"rollout-x-{UUID}.jsonl"
        path.write_text("\n".join([token_event(1000, 100000), "{bad", '{"token_count": 1, "model_context_window": 1}',
                                   token_event(56000, 100000, "2027-01-01T00:00:05Z")]))
        got = ns["codex_ctx"](str(path))
        self.assertEqual((got["pct"], got["tokens"], got["window"], got["session"], got["source"]),
                         (50.0, 56000, 100000, UUID, "codex"))
        self.assertEqual(got["at"], ns["ms"]("2027-01-01T00:00:05Z"))
        path.write_text(token_event(5000, 10000, "bad-stamp"))
        full = ns["codex_ctx"](str(path))
        self.assertEqual(full["pct"], 100.0)  # a window no larger than Codex's own baseline counts as full
        self.assertEqual(full["at"], int(os.path.getmtime(path) * 1000))
        path.write_text(token_event(12000, 20000))
        self.assertEqual(ns["codex_ctx"](str(path))["pct"], 0.0)
        path.write_text("no events here")
        self.assertIsNone(ns["codex_ctx"](str(path)))

    def test_copilot_context_prefers_usage_info_and_ignores_non_conversation_records(self):
        _, ns = self.scan()
        folder = self.root / "sess-1"
        folder.mkdir()
        path = folder / "events.jsonl"
        usage = lambda kind, **u: json.dumps({"type": "session.usage_record", "timestamp": "2027-01-01T00:00:00Z",
                                              "data": {"usage": dict(interactionType=kind, **u)}})
        path.write_text("\n".join([
            usage("conversation-turn", inputTokens=300, outputTokens=100, maxPromptTokens=1000),
            usage("title", inputTokens=999, outputTokens=1, maxPromptTokens=1000),
            usage("conversation", inputTokens=1, maxPromptTokens=0),
            "{bad json but mentions \"session.usage_record\"",
        ]))
        got = ns["copilot_ctx"](str(path))
        self.assertEqual((got["pct"], got["tokens"], got["window"], got["session"]), (40.0, 400, 1000, "sess-1"))
        info = json.dumps({"type": "session.usage_info", "data": {"currentTokens": 2000, "tokenLimit": 1000}})
        path.write_text(info)
        self.assertEqual(ns["copilot_ctx"](str(path))["pct"], 100.0)
        path.write_text(json.dumps({"type": "session.usage_record", "data": {}}))
        self.assertIsNone(ns["copilot_ctx"](str(path)))


class ScanTests(Base):
    def test_live_copilot_sessions_are_found_through_their_lock_files(self):
        live = self.root / "copilot/session-state/s1"
        live.mkdir(parents=True)
        (live / f"inuse.{os.getpid()}.lock").write_text("")
        (live / "events.jsonl").write_text(json.dumps({"type": "session.usage_info", "timestamp": "2027-01-01T00:00:00Z",
                                                       "data": {"currentTokens": 250, "tokenLimit": 1000}}))
        dead = self.root / "copilot/session-state/s2"
        dead.mkdir()
        (dead / "inuse.999999.lock").write_text("")
        (self.root / "copilot/session-state/s3").mkdir()
        (self.root / "copilot/session-state/s3/inuse.notapid.lock").write_text("")
        self.commands = {("ps", "eww"): "claude HC_TERMINAL_ID=w1/t1"}
        with patch("os.kill", side_effect=lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError) if pid == 999999 else None):
            out, _ = self.scan()
        self.assertEqual(list(out), ["w1/t1"])
        self.assertEqual((out["w1/t1"]["pct"], out["w1/t1"]["source"]), (25.0, "copilot"))

    def test_codex_processes_report_their_open_rollout_or_the_one_rollout_that_matches(self):
        day = self.root / "codex/sessions/2027/01/01"
        day.mkdir(parents=True)
        rollout = day / f"rollout-a-{UUID}.jsonl"
        rollout.write_text(token_event(62000, 112000))
        listing = "\n".join([
            " 11 /usr/bin/codex codex --full-auto", " 12 node node /x/bin/codex.js exec", " 13 vim vim codex-notes",
            " 14 /usr/bin/codex codex", "not a process line"])
        self.commands = {
            ("ps", "-axww"): listing,
            ("ps", "eww", "11"): "HC_TERMINAL_ID=t11", ("ps", "eww", "12"): "HC_TERMINAL_ID=t12",
            ("ps", "eww", "14"): "no terminal here",
            ("lsof", "-a", "-d", "cwd", "-p", "12"): "n/repo\n",
            ("lsof", "-p", "11"): f"p11\nn{rollout}\n",
            ("lsof", "-p", "12"): "p12\nn/dev/null\n",
            ("ps", "-o", "lstart=", "-p", "12"): time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(time.time() - 100)),
        }
        # the checkout's only recent rollout belongs to pid 12
        rollout2 = day / f"rollout-b-{UUID.replace('0123', '4567', 1)}.jsonl"
        rollout2.write_text(json.dumps({"payload": {"cwd": "/repo"}}) + "\n" + token_event(12000 + 1000, 112000))
        os.utime(rollout2, (time.time(), time.time()))
        out, _ = self.scan()
        self.assertEqual(sorted(out), ["t11", "t12"])
        self.assertEqual(out["t11"]["pct"], 50.0)
        self.assertEqual(out["t12"]["source"], "codex")

    def test_codex_discovery_without_an_open_file_refuses_ambiguity_and_stale_rollouts(self):
        _, ns = self.scan()
        day = self.root / "codex/sessions/2027/01/01"
        day.mkdir(parents=True)
        now = time.time()
        files = []
        for n, cwd in enumerate(["/repo", "/repo", "/other"]):
            p = day / f"rollout-{n}.jsonl"
            p.write_text(json.dumps({"payload": {"cwd": cwd}}) + "\n")
            os.utime(p, (now - n, now - n))
            files.append(p)
        (day / "rollout-bad.jsonl").write_text("{bad\n")
        locate = ns["codex_file"]
        scenarios = [("/repo", now - 100, None), ("/other", now - 100, str(files[2])), ("/other", now + 100, None),
                     ("", now, None)]
        for cwd, start, expected in scenarios:
            with self.subTest(cwd=cwd, start=start), patch.dict(
                    locate.__globals__, CODEX=str(self.root / "codex/sessions"), run=lambda *a: "",
                    proc_cwd=lambda _: cwd, proc_start=lambda _: start):
                self.assertEqual(locate(5), expected)
        for n in range(35):
            p = day / f"rollout-many-{n:02d}.jsonl"
            p.write_text(json.dumps({"payload": {"cwd": "/zzz"}}) + "\n")
            os.utime(p, (now + 10 + n, now + 10 + n))
        with patch.dict(locate.__globals__, CODEX=str(self.root / "codex/sessions"), run=lambda *a: "",
                        proc_cwd=lambda _: "/other", proc_start=lambda _: now - 100):
            self.assertIsNone(locate(5))


if __name__ == "__main__":
    unittest.main()
