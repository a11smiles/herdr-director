import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.runtime import settings

SID = "11111111-2222-3333-4444-555555555555"
T0 = "2026-01-01T10:00:00.000Z"


def jl(*entries):
    return "".join(json.dumps(e, separators=(",", ":")) + "\n" for e in entries)


def git(cwd, *args, check=True):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=check,
                          capture_output=True, text=True).stdout.strip()


class AgentNoteBase(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.an = runpy.run_path(str(scripts / "agent_note.py"))
        self.logs = self.an["parse"].__globals__["agent_logs"]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("CODEX_", "COPILOT_", "CLAUDE", "AGENT_NOTE"))
                 and k not in ("HC_TERMINAL_ID", "PROCESS_ROLE", "PROCESS_PROJECT_ROOT")}
        clean.update(HOME=str(self.root / "home"), PROCESS_STATE_DIR=str(self.root / "state"),
                     PATH="%s:%s" % (self.root / "bin", os.environ["PATH"]),
                     GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        p = patch.dict(os.environ, clean, clear=True)
        p.start()
        self.addCleanup(p.stop)
        (self.root / "bin").mkdir()
        self.old_handler = signal.getsignal(signal.SIGALRM)
        self.addCleanup(lambda: (signal.setitimer(signal.ITIMER_REAL, 0), signal.signal(signal.SIGALRM, self.old_handler)))

    def claude_log(self, sid=SID, *, role="business-analyst", model="claude-opus-9", version="2.0.7", effort="high"):
        path = self.root / "home" / ".claude" / "projects" / "proj" / (sid + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(jl(
            {"type": "agent-setting", "agentSetting": role, "timestamp": T0, "cwd": "/x", "version": version},
            {"type": "assistant", "timestamp": "2026-01-01T10:00:30.000Z", "message": {
                "id": "m1", "model": model, "usage": {"input_tokens": 5, "output_tokens": 7}}, "effort": effort},
            {"type": "assistant", "timestamp": "2026-01-01T10:01:00.000Z", "message": {"id": "m2", "model": model}}))
        return path

    def codex_log(self, thread="aaaa", cwd="/work", age=0, extra=()):
        path = self.root / "home" / ".codex" / "sessions" / "2026" / "01" / "01" / ("rollout-" + thread + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(jl(
            {"timestamp": T0, "type": "session_meta", "payload": {"id": thread, "cwd": cwd, "cli_version": "0.9"}},
            {"timestamp": "2026-01-01T10:00:20.000Z", "type": "turn_context", "payload": {"model": "gpt-x", "effort": "low"}},
            *extra))
        if age:
            old = time.time() - age
            os.utime(path, (old, old))
        return path

    def copilot_log(self, name="cop1", cwd="/work"):
        path = self.root / "home" / ".copilot" / "session-state" / name / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(jl({"type": "session.start", "timestamp": T0, "data": {
            "sessionId": name, "copilotVersion": "1.2", "context": {"cwd": cwd}}}))
        return path

    def fake_hc(self, text, code=0):
        hc = self.root / "bin" / "hc"
        hc.write_text("#!/bin/sh\nprintf '%s' '" + text + "'\nexit " + str(code) + "\n")
        hc.chmod(0o755)


class AgentNoteLookupTests(AgentNoteBase):
    def test_small_helpers_read_git_errors_paths_and_budgets(self):
        an = self.an
        self.assertEqual(an["first_error"]("hint: x\nerror: bad\nfatal: worse"), "error: bad")
        self.assertEqual(an["first_error"]("a\n\nlast\n"), "last")
        self.assertEqual(an["first_error"](""), "no message")
        top = self.root / "repo" / "sub"
        top.mkdir(parents=True)
        for cwd, expected in ((str(top), True), (str(self.root / "repo"), True), (str(top / "deep"), True),
                              (str(self.root / "other"), False), ("", False), (None, False)):
            with self.subTest(cwd=cwd):
                self.assertEqual(an["related"](cwd, str(top)), expected)
        for value, expected in (("2", 2.0), ("0", 0.4), ("31", 0.4), ("x", 0.4), (None, 0.4)):
            with self.subTest(value=value):
                env = {} if value is None else {"AGENT_NOTE_HC_SECONDS": value}
                self.assertEqual(an["hc_seconds"](env), expected)
        self.assertEqual(an["git"]("--version").returncode, 0)
        with self.assertRaisesRegex(RuntimeError, "git rev-parse failed"):
            an["git"]("rev-parse", "--verify", "nope-ref")
        self.assertNotEqual(an["git"]("rev-parse", "--verify", "nope-ref", check=False).returncode, 0)

    def test_session_files_are_found_by_id_and_parsed_within_the_deadline(self):
        an = self.an
        self.assertIsNone(an["claude_transcript"](SID))
        path = self.claude_log()
        self.assertEqual(os.path.realpath(an["claude_transcript"](SID)), os.path.realpath(path))
        self.assertTrue(an["claude_transcript"](SID).endswith(SID + ".jsonl"))
        self.assertIsNone(an["codex_file"]("aaaa"))
        codex = self.codex_log("aaaa")
        self.assertEqual(an["codex_file"]("aaaa"), str(codex))
        session, complete = an["parse"]("claude-code", str(path), time.monotonic() + 5)
        self.assertEqual((complete, session.role, session.version, session.model), (True, "business-analyst", "2.0.7", "claude-opus-9"))
        self.assertEqual(an["parse"]("codex", str(codex), time.monotonic() - 5), (None, False))
        self.assertEqual(an["parse"]("codex", str(codex), time.monotonic() + 5)[0].session, "aaaa")
        entry = self.an["first_json"](str(codex), "session_meta")
        self.assertEqual(entry["payload"]["id"], "aaaa")
        self.assertIsNone(self.an["first_json"](str(codex), "missing"))

    def test_recent_session_picks_newest_related_log_and_herdr_limits_the_harness(self):
        an = self.an
        top = str(self.root / "work")
        (self.root / "work").mkdir()
        self.assertIsNone(an["recent_session"](top, None, time.time()))
        old = self.codex_log("old", cwd=top, age=3600)
        other = self.codex_log("other", cwd=str(self.root / "elsewhere"))
        mine = self.codex_log("mine", cwd=top)
        cop = self.copilot_log(cwd=top)
        os.utime(cop, (time.time() - 60, time.time() - 60))
        self.assertEqual(an["recent_session"](top, None, time.time()), ("codex", str(mine)))
        self.assertEqual(an["recent_session"](top, "copilot-cli", time.time()), ("copilot-cli", str(cop)))
        self.assertEqual(an["recent_session"](top, "codex", time.time())[0], "codex")
        self.assertIsNone(an["recent_session"](str(self.root / "nowhere"), None, time.time()))
        del old, other
        self.assertEqual(an["herdr"]({}, time.monotonic() + 5), (None, None))
        env = {"HC_TERMINAL_ID": "t1"}
        deadline = time.monotonic() + 5
        for text, code, expected in (
                ('{"status":{"app":"Codex"},"labels":{"director.automation":"nightly"}}', 0, ("codex", "nightly")),
                ('{"status":{"app":"copilot"},"labels":{"director.automation":""}}', 0, ("copilot-cli", None)),
                ('[1]', 0, (None, None)), ('{bad', 0, (None, None)), ('{"status":3}', 1, (None, None))):
            with self.subTest(text=text):
                self.fake_hc(text, code)
                self.assertEqual(an["herdr"](env, deadline), expected)
        (self.root / "bin" / "hc").unlink()
        self.assertEqual(an["herdr"](env, deadline), (None, None))


class AgentNoteDetectTests(AgentNoteBase):
    def test_detect_reads_each_harness_session_and_normalizes_the_role(self):
        an = self.an
        top, now = str(self.root), time.time()
        self.claude_log()
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": SID, "CLAUDE_EFFORT": "max",
               "CLAUDE_CODE_EXECPATH": "/x/bin/2.3.4"}
        got = an["detect"](env, top, now, time.monotonic() + 5)
        self.assertEqual((got["harness"], got["session"], got["version"], got["model"], got["effort"], got["role"]),
                         ("claude-code", SID, "2.3.4", "claude-opus-9", "max", "business-analyst"))
        self.assertEqual((got["roleFromEnvironment"], got["started"], got["activeSeconds"]), (False, "2026-01-01T10:00:00Z", 60))
        got = an["detect"]({**env, "CLAUDE_CODE_EXECPATH": "/x/claude", "CLAUDE_EFFORT": "", "PROCESS_ROLE": "Java-Developer"},
                           top, now, time.monotonic() + 5)
        self.assertEqual((got["version"], got["effort"], got["role"], got["roleFromEnvironment"]), ("2.0.7", "high", "developer", True))
        self.codex_log("aaaa")
        got = an["detect"]({"CODEX_THREAD_ID": "aaaa"}, top, now, time.monotonic() + 5)
        self.assertEqual((got["harness"], got["session"], got["model"], got["effort"], got["version"]), ("codex", "aaaa", "gpt-x", "low", "0.9"))
        ghost = an["detect"]({"CODEX_THREAD_ID": "ghost"}, top, now, time.monotonic() + 5)
        self.assertEqual((ghost["session"], ghost["model"], ghost["activeSeconds"]), ("ghost", "unknown", None))
        self.assertIsNone(an["detect"]({}, top, now, time.monotonic() + 5))
        self.assertIsNone(an["detect"]({"CLAUDECODE": "1"}, top, now, time.monotonic() + 5))
        self.copilot_log(cwd=top)
        got = an["detect"]({}, top, now, time.monotonic() + 5)
        self.assertEqual((got["harness"], got["session"]), ("copilot-cli", "cop1"))

    def test_detect_gives_up_activity_when_the_log_cannot_be_read_in_time(self):
        self.claude_log()
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": SID}
        big = self.root / "home" / ".claude" / "projects" / "proj" / (SID + ".jsonl")
        big.write_text(jl(*[{"type": "x", "timestamp": T0}] * 2001))
        got = self.an["detect"](env, str(self.root), time.time(), time.monotonic() - 5)
        self.assertEqual((got["session"], got["activeSeconds"], got["model"], got["version"]), (SID, None, "unknown", "unknown"))


class AgentNoteCommandTests(AgentNoteBase):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-qb", "main")
        (self.repo / "f.txt").write_text("1\n2\n")
        (self.repo / "bin.dat").write_bytes(b"\0\1\2")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "c")
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)

    def call(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), patch.dict(os.environ, env or {}):
            code = self.an["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_record_and_detect_write_or_print_the_per_commit_note(self):
        self.claude_log()
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": SID, "PROCESS_ROLE": "qa-analyst", "HC_TERMINAL_ID": ""}
        code, out, err = self.call("detect", "--json", env=env)
        self.assertEqual((code, err), (0, ""))
        value = json.loads(out)
        self.assertEqual((value["agent"]["role"], value["session"]["id"], value["lines"]), ("qa-analyst", SID, {"added": 2, "removed": 0}))
        self.assertEqual(git(self.repo, "notes", "--ref=agent", "list"), "")
        code, out, err = self.call("record", env=env)
        self.assertEqual((code, out, err), (0, "", ""))
        saved = json.loads(git(self.repo, "notes", "--ref=agent", "show", "HEAD"))
        self.assertEqual((saved["schemaVersion"], saved["agent"]["harness"], saved["agent"]["model"]), (1, "claude-code", "claude-opus-9"))
        hint = json.loads((self.root / "state" / "session-hints" / "claude-code" / (SID + ".json")).read_text())
        self.assertEqual(hint, {"role": "qa-analyst"})
        (self.repo / "f.txt").write_text("1\n2\n3\n4\n")
        git(self.repo, "commit", "-qam", "d")
        code, out, _ = self.call("record", "--json", env=env)
        self.assertEqual(json.loads(out)["lines"], {"added": 2, "removed": 0})
        code, out, err = self.call("detect", env={"HC_TERMINAL_ID": ""})
        self.assertEqual((code, out.strip()), (1, "agent-note: no agent session"))
        self.assertEqual(self.call("detect", "--json")[1].strip(), "null")
        self.assertEqual(self.call("record")[0], 0)

    def test_record_warns_instead_of_failing_and_gives_up_past_its_budget(self):
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": SID}
        self.claude_log()
        with patch.dict(self.an["record"].__globals__, {"BUDGET_SECONDS": 0.05}), \
                patch.object(self.logs, "claude_dirs", side_effect=lambda: time.sleep(1) or []):
            code, _, err = self.call("record", env=env)
        self.assertEqual((code, "gave up after 0.05 seconds" in err), (0, True))
        with patch.dict(self.an["record"].__globals__, {"BUDGET_SECONDS": 0.05}), \
                patch.object(self.logs, "claude_dirs", side_effect=lambda: time.sleep(1) or []):
            self.assertEqual(self.call("detect", env=env)[0], 1)
        os.chdir(self.root)
        code, _, err = self.call("record", env=env)
        self.assertEqual((code, "agent-note: no note written: git rev-parse failed" in err), (0, True))
        self.assertEqual(self.call("detect", env=env)[0], 1)
        os.chdir(self.repo)
        git(self.repo, "update-ref", "-d", "refs/heads/main")
        code, _, err = self.call("record", env=env)
        self.assertEqual(code, 0)
        self.assertIn("agent-note:", err)

    def test_declare_validates_the_thread_agent_list_and_hint_write(self):
        self.assertEqual(self.call("declare", "dev")[0:3:2], (2, "agent-note: no CODEX_THREAD_ID; declare runs inside a Codex session\n"))
        env = {"CODEX_THREAD_ID": "thread_1"}
        self.assertIn("not a Codex agent on codex.agents (none)", self.call("declare", "dev", env=env)[2])
        proj = self.root / "proj"
        (proj / ".process").mkdir(parents=True)
        (proj / ".process" / "project.json").write_text(json.dumps({"codex": {"agents": ["dev", "qa"]}}))
        env["PROCESS_PROJECT_ROOT"] = str(proj)
        self.assertIn("(dev, qa)", self.call("declare", "ghost", env=env)[2])
        self.assertEqual(self.call("declare", "qa", env=env)[0], 0)
        hint = self.root / "state" / "session-hints" / "codex" / "thread_1.json"
        self.assertEqual(json.loads(hint.read_text()), {"role": "qa"})
        code, _, err = self.call("declare", "dev", env={**env, "CODEX_THREAD_ID": "bad/id"})
        self.assertEqual((code, "no hint written: not a plain session id" in err), (2, True))
        hint.chmod(0o000)
        hint.parent.chmod(0o500)
        try:
            code, _, err = self.call("declare", "dev", env=env)
        finally:
            hint.parent.chmod(0o700)
            hint.chmod(0o600)
        self.assertEqual((code, "no hint written" in err), (1, True))
        # a later PROCESS_ROLE never replaces the declared role of a Codex session
        self.codex_log("thread_1", cwd=str(self.repo))
        code, _, _ = self.call("record", env={**env, "PROCESS_ROLE": "other"})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(hint.read_text())["role"], "qa")

    def test_push_notes_shares_and_merges_notes_and_main_rejects_bad_usage(self):
        remote = self.root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        git(self.repo, "push", "-q", str(remote), "main")
        self.assertEqual(self.call("push-notes", str(remote)), (0, "", ""))  # no local notes: nothing to push
        git(self.repo, "notes", "--ref=agent", "add", "-m", '{"n":1}', "HEAD")
        self.assertEqual(self.call("push-notes", str(remote)), (0, "", ""))
        self.assertIn("refs/notes/agent", git(remote, "for-each-ref"))
        other = self.root / "other"
        subprocess.run(["git", "clone", "-q", "-b", "main", str(remote), str(other)], check=True, capture_output=True)
        git(other, "fetch", "-q", str(remote), "refs/notes/agent:refs/notes/agent")
        git(other, "notes", "--ref=agent", "append", "-m", '{"n":2}', "HEAD")
        git(other, "push", "-q", str(remote), "refs/notes/agent:refs/notes/agent")
        git(self.repo, "notes", "--ref=agent", "append", "-m", '{"n":3}', "HEAD")
        self.assertEqual(self.call("push-notes", str(remote))[0], 0)
        merged = git(remote, "notes", "--ref=agent", "show", git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(sorted(merged.splitlines()), ['{"n":1}', '{"n":2}', '{"n":3}'])
        git(self.repo, "update-ref", "-d", "refs/notes/agent")
        self.assertEqual(self.call("push-notes", str(remote))[0], 0)
        self.assertTrue(git(self.repo, "rev-parse", "--verify", "refs/notes/agent"))
        code, _, err = self.call("push-notes", str(self.root / "missing.git"))
        self.assertEqual((code, err.startswith("agent-note: agent notes not shared with")), (0, True))
        for argv in ([], ["bogus"], ["record", "--x"], ["detect", "a", "b"], ["push-notes"], ["push-notes", ""], ["declare"]):
            with self.subTest(argv=argv):
                code, _, err = self.call(*argv)
                self.assertEqual((code, err.strip()), (2, self.an["USAGE"]))
