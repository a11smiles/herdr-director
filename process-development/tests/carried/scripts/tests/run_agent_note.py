"""Tests for ../agent-note record and detect. Each test makes a throwaway git repository with the scripts copied into
its .process/scripts, synthetic logs under a scratch HOME (attribution_fixtures), and only the harness variables the
test names; a fake `hc` answers the herdr lookups. Each TestCase class covers one detection rule of agent_note.py's
docstring.

Usage: python3 -I -B run_agent_note.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import attribution_fixtures as fx  # noqa: E402

FAKE_HC = """#!/usr/bin/env bash
# Test double for herdr's hc: prints FAKE_HC_RECORD for `hc get <id> --json`.
[[ $1 == get && $3 == --json ]] || exit 1
sleep "${FAKE_HC_DELAY:-0}"
printf '%s\\n' "$FAKE_HC_RECORD"
"""


class Note(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="agent-note-")
        self.root = self.scratch.name
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        self.env = fx.environment(self.home)
        self.repo = fx.repository(self.root, self.env)
        self.scripts = fx.install_scripts(self.repo)
        with open(os.path.join(self.repo, "code.txt"), "w", encoding="utf-8") as f:
            f.write("one\ntwo\nthree\n")
        fx.git(self.repo, self.env, "add", "code.txt")
        fx.git(self.repo, self.env, "commit", "-q", "-m", "three lines")
        self.hc_dir = os.path.join(self.root, "hc-bin")
        os.makedirs(self.hc_dir)
        with open(os.path.join(self.hc_dir, "hc"), "w", encoding="utf-8") as f:
            f.write(FAKE_HC)
        os.chmod(os.path.join(self.hc_dir, "hc"), 0o755)

    def tearDown(self):
        self.scratch.cleanup()

    def note(self, extra, command="record"):
        env = fx.environment(self.home, extra, path_first=[self.hc_dir])
        result = subprocess.run(["bash", os.path.join(self.scripts, "agent-note"), command], cwd=self.repo, env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertNotIn(fx.SECRET, result.stdout + result.stderr)
        return result, fx.read_note(self.repo, self.env)

    def claude_env(self, **more):
        fx.claude_transcript(self.home, "sess-1", fx.claude_session(
            ["2026-11-20T10:00:00Z", "2026-11-20T10:00:10Z", "2026-11-20T10:01:00Z"]))
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "sess-1", "CLAUDE_EFFORT": "max",
               "CLAUDE_CODE_EXECPATH": "/opt/claude/versions/2.1.330"}
        env.update(more)
        return env


class ClaudeSession(Note):
    """Claude Code: the session variables, the version from the executable path and the model from the transcript."""

    def test_records_note(self):
        result, notes = self.note(self.claude_env())
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual(len(notes), 1)
        value = notes[0]
        self.assertEqual(value["agent"], {"role": "architect", "harness": "claude-code", "harnessVersion": "2.1.330",
                                          "model": "claude-opus-5-5", "effort": "max"})
        self.assertEqual(value["session"], {"id": "sess-1", "started": "2026-11-20T10:00:00Z",
                                            "activeSecondsAtCommit": 90})
        self.assertEqual(value["lines"], {"added": 3, "removed": 0})
        self.assertEqual(value["schemaVersion"], 1)
        raw = fx.git(self.repo, self.env, "notes", "--ref=agent", "show", "HEAD").stdout
        self.assertEqual(len(raw.strip().splitlines()), 1, "one JSON line, so cat_sort_uniq merges stay JSON lines")

    def test_process_role_wins_and_is_hinted(self):
        _, notes = self.note(self.claude_env(PROCESS_ROLE="qa-analyst"))
        self.assertEqual(notes[0]["agent"]["role"], "qa-analyst")
        with open(os.path.join(self.home, ".process", "state", "session-hints", "claude-code", "sess-1.json"),
                  encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"role": "qa-analyst"})

    def test_a_later_process_role_replaces_the_earlier_one_and_keeps_the_automation(self):
        """#2408 round 2: only a Codex session's declared agent is kept; for every other harness a later PROCESS_ROLE
        replaces the earlier role, as before."""
        self.note(self.claude_env(PROCESS_ROLE="developer"))
        record = json.dumps({"status": {"app": "claude"}, "labels": {"director.automation": "nightly"}})
        self.note(self.claude_env(PROCESS_ROLE="qa-analyst", HC_TERMINAL_ID="t9", FAKE_HC_RECORD=record,
                                  AGENT_NOTE_HC_SECONDS="20"))
        with open(os.path.join(self.home, ".process", "state", "session-hints", "claude-code", "sess-1.json"),
                  encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"role": "qa-analyst", "automation": "nightly"})

    def test_missing_transcript_still_notes_session(self):
        _, notes = self.note({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "gone"})
        self.assertEqual(notes[0]["agent"]["model"], "unknown")
        self.assertEqual(notes[0]["session"], {"id": "gone", "started": None, "activeSecondsAtCommit": None})


class NoSession(Note):
    """A commit outside any agent session gets no note, silently."""

    def test_no_note(self):
        result, notes = self.note({})
        self.assertEqual((result.returncode, result.stdout, result.stderr, notes), (0, "", "", None))
        detect, _ = self.note({}, command="detect")
        self.assertEqual(detect.returncode, 1)


class CodexSession(Note):
    """Codex: CODEX_THREAD_ID names the rollout file."""

    def test_thread_id(self):
        fx.codex_rollout(self.home, "01a1-thread", [
            fx.codex_meta("2026-11-20T10:00:00Z", "01a1-thread", cwd="/elsewhere"),
            fx.codex_context("2026-11-20T10:00:01Z", model="gpt-6-astra", effort="xhigh"),
            fx.codex_record("2026-11-20T10:00:05Z", "r1"), fx.codex_complete("2026-11-20T10:00:30Z", 25000)])
        _, notes = self.note({"CODEX_THREAD_ID": "01a1-thread"})
        self.assertEqual(notes[0]["agent"], {"role": "unknown", "harness": "codex", "harnessVersion": "0.170.0",
                                             "model": "gpt-6-astra", "effort": "xhigh"})
        self.assertEqual(notes[0]["session"]["activeSecondsAtCommit"], 25)


class RecentSession(Note):
    """Without session variables: the newest recent Codex or Copilot CLI session whose cwd relates to the repo."""

    def test_recent_copilot_in_repo(self):
        fx.copilot_events(self.home, "cp-new", [fx.copilot_start("2026-11-20T10:00:00Z", "cp-new", cwd=self.repo),
                                                fx.copilot_selected("2026-11-20T10:00:01Z", "business-analyst"),
                                                fx.copilot_usage("2026-11-20T10:00:05Z")])
        fx.codex_rollout(self.home, "far", [fx.codex_meta("2026-11-20T10:00:00Z", "far", cwd="/unrelated")])
        _, notes = self.note({})
        self.assertEqual((notes[0]["agent"]["harness"], notes[0]["session"]["id"], notes[0]["agent"]["role"]),
                         ("copilot-cli", "cp-new", "business-analyst"))

    def test_old_or_unrelated_sessions_give_no_note(self):
        old = time.time() - 16 * 60
        fx.copilot_events(self.home, "cp-old", [fx.copilot_start("2026-11-20T10:00:00Z", "cp-old", cwd=self.repo)],
                          mtime=old)
        fx.codex_rollout(self.home, "far", [fx.codex_meta("2026-11-20T10:00:00Z", "far", cwd="/unrelated")])
        self.assertIsNone(self.note({})[1])

    def test_herdr_app_limits_harness_and_names_automation(self):
        fx.copilot_events(self.home, "cp", [fx.copilot_start("2026-11-20T10:00:00Z", "cp", cwd=self.repo)])
        fx.codex_rollout(self.home, "cx", [fx.codex_meta("2026-11-20T10:00:00Z", "cx", cwd=os.path.dirname(self.repo))],
                         mtime=time.time() - 60)
        record = json.dumps({"status": {"app": "codex"}, "labels": {"director.automation": "nightly"}})
        # AGENT_NOTE_HC_SECONDS: a machine under the full check run's load can take longer than the 0.4 second default
        _, notes = self.note({"HC_TERMINAL_ID": "t9", "FAKE_HC_RECORD": record, "AGENT_NOTE_HC_SECONDS": "20"})
        self.assertEqual((notes[0]["agent"]["harness"], notes[0]["session"]["id"]), ("codex", "cx"))
        with open(os.path.join(self.home, ".process", "state", "session-hints", "codex", "cx.json"),
                  encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"automation": "nightly"})

    def two_sessions(self):
        fx.copilot_events(self.home, "cp", [fx.copilot_start("2026-11-20T10:00:00Z", "cp", cwd=self.repo)])
        fx.codex_rollout(self.home, "cx", [fx.codex_meta("2026-11-20T10:00:00Z", "cx", cwd=os.path.dirname(self.repo))],
                         mtime=time.time() - 60)
        return json.dumps({"status": {"app": "codex"}, "labels": {}})

    def test_a_slow_hc_is_given_up_on_by_default_and_the_note_is_still_written(self):
        record = self.two_sessions()
        _, notes = self.note({"HC_TERMINAL_ID": "t9", "FAKE_HC_RECORD": record, "FAKE_HC_DELAY": "1"})
        self.assertEqual(notes[0]["agent"]["harness"], "copilot-cli")


class DeclareAgent(Note):
    """#2408: `agent-note declare <agent>` writes the session hint of the Codex session it runs in, for an agent on
    the project's codex.agents list only; a later record keeps it; nothing else infers an agent."""

    def setUp(self):
        super().setUp()
        fx.install_scripts(self.repo, project=fx.CODEX_AGENTS_PROJECT)

    def declare(self, agent, extra=None):
        env = fx.environment(self.home, {"CODEX_THREAD_ID": "t1"} if extra is None else extra)
        return subprocess.run(["bash", os.path.join(self.scripts, "agent-note"), "declare", agent], cwd=self.repo,
                              env=env, capture_output=True, text=True, timeout=30)

    def hint(self, session="t1"):
        path = os.path.join(self.home, ".process", "state", "session-hints", "codex", session + ".json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def test_declare_writes_the_hint_for_this_thread(self):
        result = self.declare("codex-reviewer")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual(self.hint(), {"role": "codex-reviewer"})

    def test_declare_refuses_an_agent_not_on_the_list_and_writes_nothing(self):
        result = self.declare("reviewer-x")
        self.assertEqual(result.returncode, 2)
        self.assertIn("agent-note: reviewer-x is not a Codex agent on codex.agents", result.stderr)
        self.assertIsNone(self.hint())

    def test_declare_without_a_thread_id_exits_2_and_writes_nothing(self):
        result = self.declare("codex-reviewer", extra={})
        self.assertEqual(result.returncode, 2)
        self.assertIn("agent-note: no CODEX_THREAD_ID", result.stderr)
        self.assertIsNone(self.hint())

    def test_declare_refuses_a_thread_id_that_is_not_a_plain_session_id_and_writes_nothing(self):
        state = os.path.join(self.home, ".process", "state")
        for thread in ("../../evil", "a/b", "..", ".hidden", "a b", "a\nb"):
            with self.subTest(thread=thread):
                result = self.declare("codex-reviewer", extra={"CODEX_THREAD_ID": thread})
                self.assertEqual(result.returncode, 2)
                self.assertIn("agent-note: ", result.stderr)
                self.assertFalse(os.path.exists(state) and any(files for _, _, files in os.walk(state)),
                                 list(os.walk(state)))

    def test_a_later_record_with_another_process_role_keeps_the_declared_agent(self):
        self.declare("codex-reviewer")
        for role in ("qa-analyst", "codex-train-operator", "not-listed"):
            with self.subTest(process_role=role):
                self.note({"CODEX_THREAD_ID": "t1", "PROCESS_ROLE": role})
                self.assertEqual(self.hint(), {"role": "codex-reviewer"})

    def test_record_with_a_thread_id_that_cannot_name_a_hint_still_writes_its_note_and_no_hint(self):
        result, notes = self.note({"CODEX_THREAD_ID": "a b", "PROCESS_ROLE": "reviewer"})
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(notes[0]["session"]["id"], "a b")
        state = os.path.join(self.home, ".process", "state")
        self.assertFalse(os.path.exists(state) and any(files for _, _, files in os.walk(state)))

    def test_declare_takes_exactly_one_agent(self):
        result = subprocess.run(["bash", os.path.join(self.scripts, "agent-note"), "declare", "codex-reviewer", "x"],
                                cwd=self.repo, env=fx.environment(self.home, {"CODEX_THREAD_ID": "t1"}),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)
        self.assertIsNone(self.hint())

    def test_a_later_record_with_an_automation_label_keeps_the_declared_role(self):
        self.declare("codex-reviewer")
        record = json.dumps({"status": {"app": "codex"}, "labels": {"director.automation": "nightly"}})
        self.note({"CODEX_THREAD_ID": "t1", "HC_TERMINAL_ID": "t9", "FAKE_HC_RECORD": record,
                   "AGENT_NOTE_HC_SECONDS": "20"})
        self.assertEqual(self.hint(), {"role": "codex-reviewer", "automation": "nightly"})

    def test_no_command_infers_an_agent_from_the_branch(self):
        fx.git(self.repo, self.env, "checkout", "-q", "-b", "codex-reviewer")
        _, notes = self.note({"CODEX_THREAD_ID": "t1"})
        self.assertEqual(notes[0]["agent"]["role"], "unknown")
        self.assertIsNone(self.hint())


if __name__ == "__main__":
    unittest.main()
