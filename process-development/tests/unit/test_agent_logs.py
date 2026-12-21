import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.runtime import settings

DAY1, DAY2 = "2026-11-19", "2026-11-20"


def dump(value):
    return json.dumps(value, separators=(",", ":"))


def write_lines(path, lines):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((line if isinstance(line, str) else dump(line)) + "\n" for line in lines), encoding="utf-8")
    return path


def day_item(started=100.0, ended=200.0, gaps=0.0, durations=0.0, models=None, calls=None, premium=None, **tokens):
    return {"started": started, "ended": ended, "gaps": gaps, "durations": durations,
            "models": models if models is not None else {}, "premium": premium,
            "tokens": {"input": 0, "cachedInput": 0, "cacheWrite": 0, "output": 0, "reasoning": 0, **tokens}}


def session_item(harness="claude-code", session="s1", parent=None, role=None, days=None, **extra):
    return {"harness": harness, "session": session, "version": "unknown", "parent": parent, "role": role, "cwd": None,
            "repo": None, "branch": None, "days": days if days is not None else {}, **extra}


class AgentLogsCase(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.state = self.root / "state"
        env = patch.dict(os.environ, {"HOME": str(self.home), "PROCESS_STATE_DIR": str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME", "PROCESS_PROJECT_ROOT"):
            os.environ.pop(name, None)
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.logs = runpy.run_path(str(scripts / "agent_logs.py"))

    def hint(self, harness, session, content):
        path = self.state / "session-hints" / harness / (session + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")


class TimeAndNameTests(AgentLogsCase):
    def test_epoch_iso_and_day_round_trip_and_reject_bad_stamps(self):
        epoch = self.logs["epoch"]
        self.assertEqual(epoch("2026-11-20T00:00:00Z"), 1795132800)
        self.assertEqual(epoch("2026-11-20T00:00:01.5Z"), 1795132801.5)
        self.assertEqual(epoch("2026-11-20T00:00:01.xyZ"), 1795132801)
        for bad in ("", "garbage", None, "2026-13-xxT00:00:00Z"):
            with self.subTest(bad=bad):
                self.assertIsNone(epoch(bad))
        self.assertEqual(self.logs["iso"](1795132801), "2026-11-20T00:00:01Z")
        self.assertEqual(self.logs["day_of"](1795132801), "2026-11-20")

    def test_agent_name_keeps_the_recorded_name_and_normalize_role_folds_it(self):
        agent_name, normalize = self.logs["agent_name"], self.logs["normalize_role"]
        self.assertEqual(agent_name("  csharp-api-developer \n"), "csharp-api-developer")
        for bad in ("   ", None, 5):
            self.assertEqual(agent_name(bad), "unknown")
        table = {"Reviewer": "reviewer", "csharp-api-developer": "developer", "application_architect": "architect",
                 "plugin:Qa Analyst": "qa-analyst", "org/agents/designer/": "designer", "odd-thing": "odd-thing",
                 "-": "unknown", "   ": "unknown", None: "unknown", "plugin:": "unknown"}
        for name, role in table.items():
            with self.subTest(name=name):
                self.assertEqual(normalize(name), role)

    def test_token_buckets_are_disjoint_for_each_harness(self):
        self.assertEqual(self.logs["claude_tokens"]({"input_tokens": 3, "cache_read_input_tokens": 4,
                                                     "cache_creation_input_tokens": 5, "output_tokens": 10,
                                                     "output_tokens_details": {"thinking_tokens": 4}}),
                         {"input": 3, "cachedInput": 4, "cacheWrite": 5, "output": 6, "reasoning": 4})
        self.assertEqual(self.logs["claude_tokens"]("nope"), self.logs["zero_tokens"]())
        self.assertEqual(self.logs["codex_tokens"]({"input_tokens": 100, "cached_input_tokens": 60,
                                                    "cache_write_input_tokens": 10, "output_tokens": 30,
                                                    "reasoning_output_tokens": 50}),
                         {"input": 30, "cachedInput": 60, "cacheWrite": 10, "output": 0, "reasoning": 50})
        self.assertEqual(self.logs["codex_tokens"](None), self.logs["zero_tokens"]())
        self.assertEqual(self.logs["copilot_tokens"]({"inputTokens": 50, "cacheReadTokens": 20, "cacheWriteTokens": 5,
                                                      "outputTokens": 9, "reasoningTokens": 4}),
                         {"input": 25, "cachedInput": 20, "cacheWrite": 5, "output": 5, "reasoning": 4})


class SessionTests(AgentLogsCase):
    def test_session_accumulates_events_durations_calls_and_premium_per_day(self):
        session = self.logs["Session"]("codex", "abc")
        session.event(None)
        for seconds in (1795132800, 1795132860, 1795133100, 1795132805):
            session.event(seconds)
        day = session.days[DAY2]
        self.assertEqual((day["started"], day["ended"], day["gaps"]), (1795132800, 1795133100, 60.0))
        self.assertEqual((session.first, session.last), (1795132800, 1795133100))
        self.assertEqual(session.active(), 60.0)
        session.duration(1795132800, 30)
        session.duration(None, 30)
        session.duration(1795132800, -1)
        session.duration(1795132800, "x")
        self.assertEqual(session.active(), 30)
        session.call(None, "m", "high", {})
        session.call(1795132800, "m", "high", {"input": 5, "output": -3, "reasoning": None}, calls=2)
        session.call(1795132800, None, None, {"input": 1})
        self.assertEqual(day["models"], {"m\thigh": 2, "unknown\t": 1})
        self.assertEqual((day["tokens"]["input"], day["tokens"]["output"]), (6, 0))
        self.assertEqual((session.model, session.effort), ("m", "high"))
        session.premium(1795132800, 0.5)
        session.premium(1795132800, "x")
        session.premium(None, 1)
        session.premium(1795132800, 1)
        self.assertEqual(day["premium"], 1.5)
        exported = session.to_json()
        self.assertEqual((exported["harness"], exported["session"], exported["days"]), ("codex", "abc", session.days))

    def test_deadline_is_only_checked_every_two_thousand_lines(self):
        check, Deadline = self.logs["check"], self.logs["Deadline"]
        check(None, 0)
        check(time.monotonic() - 1, 1)
        with self.assertRaises(Deadline):
            check(time.monotonic() - 1, 4000)
        check(time.monotonic() + 100, 4000)

    def test_loads_accepts_only_json_objects(self):
        loads = self.logs["loads"]
        self.assertEqual(loads('{"a":1}'), {"a": 1})
        self.assertIsNone(loads("[1]"))
        self.assertIsNone(loads("{not json"))


class ParserTests(AgentLogsCase):
    def claude(self, name, lines, subagent=None, meta=None):
        folder = self.root / "claude" / "projects" / "p"
        if subagent:
            folder = folder / name / "subagents"
            path = write_lines(folder / ("agent-%s.jsonl" % subagent), lines)
            if meta is not None:
                path.with_suffix(".meta.json").write_text(meta, encoding="utf-8")
            return path
        return write_lines(folder / (name + ".jsonl"), lines)

    def assistant(self, stamp, message_id, model="claude-x", **extra):
        return {"type": "assistant", "timestamp": stamp, "message": {
            "id": message_id, "model": model, "usage": {"input_tokens": 2, "output_tokens": 7}}, **extra}

    def test_claude_transcript_dedupes_messages_and_reads_roles_efforts_and_durations(self):
        path = self.claude("main", [
            {"type": "agent-setting", "agentSetting": "reviewer", "timestamp": "2026-11-20T10:00:00Z"},
            {"type": "api-request", "params": {"output_config": {"effort": "high"}}, "timestamp": "2026-11-20T10:00:01Z"},
            self.assistant("2026-11-20T10:00:02Z", "m1", cwd="/work", gitBranch="feat", version="2.0"),
            self.assistant("2026-11-20T10:00:03Z", "m1"),
            self.assistant("2026-11-20T10:00:04Z", "m2", model="<synthetic>"),
            {"type": "assistant", "timestamp": "2026-11-20T10:00:05Z", "message": "oops", "cwd": "/ignored"},
            '{"type":"assistant", broken',
            {"type": "system", "subtype": "turn_duration", "durationMs": 4000, "timestamp": "2026-11-20T10:00:06Z"},
            {"type": "user", "timestamp": "2026-11-20T10:00:07.250Z"},
            {"type": "user", "timestamp": "never"}])
        session = self.logs["parse_claude"](str(path))
        self.assertEqual((session.session, session.role, session.cwd, session.branch, session.version),
                         ("main", "reviewer", "/work", "feat", "2.0"))
        day = session.days[DAY2]
        self.assertEqual(day["models"], {"claude-x\thigh": 1})
        self.assertEqual((day["durations"], day["started"] < day["ended"]), (4.0, True))
        self.assertEqual(day["tokens"]["output"], 7)
        with self.assertRaises(self.logs["Deadline"]):
            self.logs["parse_claude"](str(path), deadline=time.monotonic() - 1)

    def test_claude_subagent_takes_its_parent_and_role_from_the_folder_and_meta(self):
        entries = [self.assistant("2026-11-20T10:00:02Z", "m1", effort="low")]
        path = self.claude("parent-1", entries, subagent="a1", meta='{"agentType":"csharp-api-developer"}')
        session = self.logs["parse_claude"](str(path))
        self.assertEqual((session.session, session.parent, session.role), ("a1", "parent-1", "csharp-api-developer"))
        self.assertEqual(session.days[DAY2]["models"], {"claude-x\tlow": 1})
        for number, meta in enumerate(("{bad", '{"agentType":5}', '[1]', None)):
            bad = self.claude("parent-2", entries + [{"type": "agent-setting", "agentSetting": "x",
                                                       "timestamp": "2026-11-20T10:00:09Z"}], subagent="b%d" % number, meta=meta)
            self.assertIsNone(self.logs["parse_claude"](str(bad)).role, meta)

    def test_codex_prefers_usage_records_and_reads_meta_and_task_durations(self):
        path = write_lines(self.root / "codex/sessions/2026/11/20/rollout-2026-11-20T10-00-00-0123abcd-0123-4abc-8def-0123456789ab.jsonl", [
            {"type": "session_meta", "timestamp": "2026-11-20T10:00:00Z", "payload": {
                "id": "thread-1", "cli_version": "0.1", "cwd": "/w", "git": {"branch": "b", "repository_url": "o/r"},
                "source": {"subagent": {"thread_spawn": {"parent_thread_id": "p", "agent_role": "qa-analyst"}}}}},
            {"type": "turn_context", "timestamp": "2026-11-20T10:00:01Z", "payload": {"model": "gpt", "effort": "high"}},
            {"type": "token_usage_record", "timestamp": "2026-11-20T10:00:02Z", "payload": {
                "response_id": "r1", "usage": {"input_tokens": 10, "output_tokens": 4}}},
            {"type": "token_usage_record", "timestamp": "2026-11-20T10:00:03Z", "payload": {
                "response_id": "r1", "usage": {"input_tokens": 10}}},
            {"type": "token_usage_record", "timestamp": "2026-11-20T10:00:04Z", "payload": "bad"},
            '{"type":"token_usage_record", broken',
            {"type": "event_msg", "timestamp": "2026-11-20T10:00:05Z", "payload": {"type": "task_complete", "duration_ms": 9000}}])
        session = self.logs["parse_codex"](str(path))
        self.assertEqual((session.session, session.version, session.cwd, session.branch, session.repo),
                         ("thread-1", "0.1", "/w", "b", "o/r"))
        self.assertEqual((session.parent, session.role, session.model, session.effort),
                         ("p", "qa-analyst", "gpt", "high"))
        day = session.days[DAY2]
        self.assertEqual((day["models"], day["durations"], day["tokens"]["input"]), ({"gpt\thigh": 1}, 9.0, 10))
        with self.assertRaises(self.logs["Deadline"]):
            self.logs["parse_codex"](str(path), deadline=time.monotonic() - 1)

    def test_codex_counts_use_growth_and_fall_back_to_last_usage_when_the_total_resets(self):
        def count(stamp, total, last=None):
            info = {"total_token_usage": total}
            if last:
                info["last_token_usage"] = last
            return {"type": "event_msg", "timestamp": stamp, "payload": {"type": "token_count", "info": info}}
        path = write_lines(self.root / "codex/sessions/rollout-0123abcd-0123-4abc-8def-0123456789ab.jsonl", [
            {"type": "event_msg", "timestamp": "2026-11-20T10:00:00Z", "payload": {"type": "token_count", "info": None}},
            {"type": "event_msg", "timestamp": "2026-11-20T10:00:00Z", "payload": {"type": "token_count", "info": {"total_token_usage": 3}}},
            count("2026-11-20T10:00:01Z", {"input_tokens": 100, "output_tokens": 10}),
            count("2026-11-20T10:00:02Z", {"input_tokens": 100, "output_tokens": 10}),
            count("2026-11-20T10:00:03Z", {"input_tokens": 150, "output_tokens": 30}),
            count("2026-11-20T10:00:04Z", {"input_tokens": 20}, last={"input_tokens": 20})])
        session = self.logs["parse_codex"](str(path))
        self.assertEqual(session.session, "0123abcd-0123-4abc-8def-0123456789ab")
        day = session.days[DAY2]
        self.assertEqual(day["models"], {"unknown\t": 3})
        self.assertEqual((day["tokens"]["input"], day["tokens"]["output"]), (170, 30))
        plain = write_lines(self.root / "codex/sessions/plain.jsonl", [{"type": "turn_context", "timestamp": "2026-11-20T10:00:00Z", "payload": {}}])
        self.assertEqual(self.logs["parse_codex"](str(plain)).session, "plain.jsonl")

    def test_codex_meta_ignores_malformed_source_and_blank_roles(self):
        session = self.logs["Session"]("codex", None)
        self.logs["codex_meta"](session, {"id": "x", "source": {"subagent": {"thread_spawn": "bad"}},
                                          "parent_thread_id": "pp", "agent_role": "  ", "git": "bad"})
        self.assertEqual((session.session, session.parent, session.role, session.branch), ("x", "pp", None, None))
        self.logs["codex_meta"](session, {"source": "cli", "agent_role": "reviewer"})
        self.assertEqual((session.session, session.parent, session.role), ("x", "pp", "reviewer"))

    def test_copilot_events_give_context_usage_tool_time_and_selected_agent(self):
        path = write_lines(self.root / "copilot/session-state/cp1/events.jsonl", [
            "not json", "[1]",
            {"type": "session.start", "timestamp": "2026-11-20T09:00:00Z", "data": {
                "sessionId": "cp-real", "copilotVersion": "1.0", "context": {"cwd": "/c", "repository": "o/r", "branch": "b"}}},
            {"type": "session.model_change", "timestamp": "2026-11-20T09:00:01Z", "data": {"newModel": "m", "reasoningEffort": "low"}},
            {"type": "session.usage_record", "timestamp": "2026-11-20T09:00:05Z", "data": {"usage": {
                "model": "m", "reasoningEffort": "low", "inputTokens": 9, "duration": 2000, "cost": 1}}},
            {"type": "tool.execution_start", "timestamp": "2026-11-20T09:00:06Z", "data": {"toolCallId": "t"}},
            {"type": "tool.execution_start", "timestamp": "bad", "data": {"toolCallId": "u"}},
            {"type": "tool.execution_complete", "timestamp": "2026-11-20T09:00:16Z", "data": {"toolCallId": "t"}},
            {"type": "tool.execution_complete", "timestamp": "2026-11-20T09:00:17Z", "data": {"toolCallId": "u"}},
            {"type": "tool.execution_complete", "timestamp": "2026-11-20T09:00:18Z", "data": {"toolCallId": "zz"}},
            {"type": "subagent.selected", "timestamp": "2026-11-20T09:00:19Z", "data": {"agentName": "plugin:reviewer"}}])
        session = self.logs["parse_copilot"](str(path))
        self.assertEqual((session.session, session.version, session.cwd, session.repo, session.branch, session.role),
                         ("cp-real", "1.0", "/c", "o/r", "b", "plugin:reviewer"))
        day = session.days[DAY2]
        self.assertEqual((day["durations"], day["premium"], day["models"]), (12.0, 1, {"m\tlow": 1}))
        self.assertEqual((session.model, session.effort), ("m", "low"))
        with self.assertRaises(self.logs["Deadline"]):
            self.logs["parse_copilot"](str(path), deadline=time.monotonic() - 1)
        bare = write_lines(self.root / "copilot/session-state/cp2/events.jsonl", [{"type": "x", "timestamp": "2026-11-20T09:00:00Z", "data": 5}])
        self.assertEqual(self.logs["parse_copilot"](str(bare)).session, "cp2")


class SourceAndHintTests(AgentLogsCase):
    def test_sources_find_every_harness_log_once_across_claude_config_folders(self):
        for folder in (".claude", ".claude-work", ".claude-empty"):
            if folder != ".claude-empty":
                write_lines(self.home / folder / "projects/p/one.jsonl", [{}])
        write_lines(self.home / ".claude/projects/p/sess/subagents/agent-a.jsonl", [{}])
        extra = self.root / "extra"
        write_lines(extra / "projects/p/two.jsonl", [{}])
        write_lines(self.home / ".codex/sessions/2026/r.jsonl", [{}])
        (self.home / ".codex/sessions/2026/ignore.txt").write_text("x")
        write_lines(self.home / ".copilot/session-state/c1/events.jsonl", [{}])
        os.environ["CLAUDE_CONFIG_DIR"] = str(extra)
        found = self.logs["sources"]()
        self.assertEqual(sorted(h for h, _ in found), ["claude-code"] * 4 + ["codex", "copilot-cli"])
        self.assertEqual(found, sorted(found))
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.home / ".claude")
        self.assertEqual(len(self.logs["claude_dirs"]()), 2)
        os.environ["CODEX_HOME"], os.environ["COPILOT_HOME"] = str(self.root / "cx"), str(self.root / "cp")
        self.assertEqual((self.logs["codex_dir"](), self.logs["copilot_dir"]()),
                         (str(self.root / "cx/sessions"), str(self.root / "cp/session-state")))

    def test_a_claude_session_records_the_config_folder_its_transcript_came_from(self):
        main = write_lines(self.home / ".claude-work/projects/p/aaaa.jsonl", [{"type": "x"}])
        sub = write_lines(self.home / ".claude/projects/p/s1/subagents/agent-b.jsonl", [{"type": "x"}])
        outside = write_lines(self.root / "elsewhere/projects/p/cc.jsonl", [{"type": "x"}])
        self.assertEqual(self.logs["parse_claude"](str(main)).account, "~/.claude-work")
        self.assertEqual(self.logs["parse_claude"](str(sub)).account, "~/.claude")
        self.assertEqual(self.logs["parse_claude"](str(outside)).account, str((self.root / "elsewhere").resolve()))
        self.assertIsNone(self.logs["claude_account"](str(self.root / "no-projects-folder/x.jsonl")))
        self.assertIsNone(self.logs["parse_codex"](str(write_lines(self.root / "cx/sessions/r.jsonl", [{}]))).account)
        merged = self.logs["merge_sessions"]([session_item(account=None), session_item(account="~/.claude-work")])
        self.assertEqual(merged[("claude-code", "s1")]["account"], "~/.claude-work")

    def test_a_row_carries_the_account_of_its_session_and_null_without_one(self):
        day = {DAY1: day_item(1795046400, 1795046460, durations=30)}
        found = self.logs["rows"]({("claude-code", "a"): session_item(session="a", days=day, account="~/.claude"),
                                   ("codex", "b"): session_item("codex", "b", days=day)}, DAY1, DAY1)
        self.assertEqual([(r["harness"], r["account"]) for r in found], [("claude-code", "~/.claude"), ("codex", None)])

    def test_hint_path_accepts_only_plain_session_ids(self):
        hint_path = self.logs["hint_path"]
        self.assertEqual(hint_path("codex", "a-B_1"), str(self.state / "session-hints/codex/a-B_1.json"))
        for bad in ("../x", "a/b", "a.b", "", "a b", None, 5, "a\0b"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                hint_path("codex", bad)
        del os.environ["PROCESS_STATE_DIR"]
        self.assertEqual(self.logs["state_dir"](), str(self.home / ".process/state"))

    def test_hint_update_keeps_declared_fields_and_ignores_bad_files(self):
        hint, update, merge = self.logs["hint"], self.logs["update_hint"], self.logs["merge_hint"]
        self.assertEqual(hint("codex", "s"), {})
        self.assertEqual(hint("codex", "../bad"), {})
        update("codex", "s", {"role": None, "automation": ""})
        self.assertEqual(hint("codex", "s"), {})
        update("codex", "s", {"role": "reviewer"})
        update("codex", "s", {"automation": "hook"})
        update("codex", "s", {"role": "developer"}, keep=("role",))
        self.assertEqual(hint("codex", "s"), {"role": "reviewer", "automation": "hook"})
        update("codex", "s", {"role": "architect"})
        self.assertEqual(hint("codex", "s")["role"], "architect")
        with self.assertRaises(ValueError):
            update("codex", "bad/id", {"role": "x"})
        self.hint("codex", "list", "[1]")
        self.assertEqual(hint("codex", "list"), {})
        self.assertEqual(merge("junk", {"a": 1, "b": 0}), {"a": 1})
        self.assertEqual(merge({"a": 1}, {"a": 2}, keep=("a", "z")), {"a": 1})

    def test_codex_agents_reads_the_project_list_and_refuses_other_shapes(self):
        agents = self.logs["codex_agents"]
        path = self.root / "project.json"
        for content, expected in (('{"codex":{"agents":["a","b"]}}', ["a", "b"]),
                                  ('{"codex":{"agents":{"a":{},"b":{}}}}', ["a", "b"]),
                                  ('{"codex":{"agents":["a",""]}}', []), ('{"codex":{"agents":"a"}}', []),
                                  ('{"codex":5}', []), ("{bad", [])):
            path.write_text(content)
            self.assertEqual(agents(str(path)), expected, content)
        self.assertEqual(agents(str(self.root / "missing.json")), [])
        os.environ["PROCESS_PROJECT_ROOT"] = "relative"
        with self.assertRaises(ValueError):
            agents()
        root = self.root / "proj"
        (root / ".process").mkdir(parents=True)
        (root / ".process/project.json").write_text('{"codex":{"agents":["x"]}}')
        os.environ["PROCESS_PROJECT_ROOT"] = str(root)
        self.assertEqual(agents(), ["x"])
        del os.environ["PROCESS_PROJECT_ROOT"]
        self.assertIsInstance(agents(), list)


class RepoSlugTests(AgentLogsCase):
    def test_slug_comes_from_a_value_or_the_git_remote_of_the_nearest_folder(self):
        slug = self.logs["repo_slug"]
        self.assertEqual(slug("owner/name", None), "owner/name")
        self.assertEqual(slug("git@github.com:owner/name.git", None), "owner/name")
        self.assertEqual(slug("https://github.com/owner/name/", None), "owner/name")
        self.assertIsNone(slug("nonsense", "relative/path"))
        self.assertIsNone(slug(None, None))
        repo = self.root / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://example.com/acme/widgets.git"], check=True)
        self.assertEqual(slug(None, str(repo / "not/yet/there")), "acme/widgets")
        self.assertEqual(self.logs["REPOS"][str(repo)], "acme/widgets")
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(slug("", str(plain)))
        self.assertIsNone(slug("", str(self.home)))

    def test_slug_is_none_when_git_cannot_run_and_machine_is_lowercase_short_name(self):
        folder = self.root / "g"
        folder.mkdir()
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 5)):
            self.assertIsNone(self.logs["repo_slug"](None, str(folder)))
        with patch.object(self.logs["machine"].__globals__["platform"], "node", return_value="Host.Example.COM"):
            self.assertEqual(self.logs["machine"](), "host")
        with patch.object(self.logs["machine"].__globals__["platform"], "node", return_value=""):
            self.assertEqual(self.logs["machine"](), "unknown")


class MergeAndRowTests(AgentLogsCase):
    def test_merge_sessions_joins_sources_of_one_session_and_sums_days(self):
        first = session_item(parent="p", days={DAY2: day_item(100, 200, 5, 1, {"m\t": 1}, premium=1, input=2)})
        second = session_item(role="reviewer", cwd="/c", repo="o/r", branch="b", days={
            DAY2: day_item(50, 150, 7, 2, {"m\t": 2, "n\t": 1}, premium=2, input=3),
            DAY1: day_item(10, 20)}) | {"version": "2.0"}
        other = session_item(session="s2", days={DAY1: day_item()})
        merged = self.logs["merge_sessions"]([first, second, other])
        into = merged[("claude-code", "s1")]
        self.assertEqual((into["parent"], into["role"], into["cwd"], into["repo"], into["branch"], into["version"]),
                         ("p", "reviewer", "/c", "o/r", "b", "2.0"))
        day = into["days"][DAY2]
        self.assertEqual((day["started"], day["ended"], day["gaps"], day["durations"], day["premium"]), (50, 200, 12, 3, 3))
        self.assertEqual((day["models"], day["tokens"]["input"]), ({"m\t": 3, "n\t": 1}, 5))
        self.assertIn(DAY1, into["days"])
        self.assertEqual(first["days"][DAY2]["models"], {"m\t": 1}, "inputs are copied, not mutated")
        self.assertEqual(len(merged), 2)

    def test_effective_agent_orders_hint_record_and_parent_by_harness_rules(self):
        agent = self.logs["effective_agent"]
        merged = {
            ("claude-code", "plain"): session_item(session="plain", role="  "),
            ("claude-code", "child"): session_item(session="child", parent="plain"),
            ("claude-code", "hinted"): session_item(session="hinted", role="logged"),
            ("claude-code", "grand"): session_item(session="grand", parent="mid"),
            ("claude-code", "mid"): session_item(session="mid", parent="top"),
            ("claude-code", "top"): session_item(session="top", role="architect"),
            ("claude-code", "cyc-a"): session_item(session="cyc-a", parent="cyc-b"),
            ("claude-code", "cyc-b"): session_item(session="cyc-b", parent="cyc-a"),
            ("claude-code", "orphan"): session_item(session="orphan", parent="gone"),
            ("codex", "root"): session_item("codex", "root"),
            ("codex", "kid"): session_item("codex", "kid", parent="root"),
            ("codex", "kid-hint"): session_item("codex", "kid-hint", parent="root"),
            ("codex", "kid-role"): session_item("codex", "kid-role", parent="root", role="qa-analyst"),
            ("codex", "lost"): session_item("codex", "lost", parent="gone"),
            ("codex", "cx-a"): session_item("codex", "cx-a", parent="cx-b"),
            ("codex", "cx-b"): session_item("codex", "cx-b", parent="cx-a"),
        }
        self.hint("claude-code", "hinted", {"role": "reviewer"})
        self.hint("claude-code", "plain", {"role": 5})
        self.hint("codex", "kid-hint", {"role": "ignored"})
        self.hint("codex", "lost", {"role": "declared"})
        self.hint("codex", "cx-a", {"role": "own-a"})
        expected = {("claude-code", "plain"): None, ("claude-code", "child"): None, ("claude-code", "hinted"): "reviewer",
                    ("claude-code", "grand"): "architect", ("claude-code", "cyc-a"): None,
                    ("claude-code", "orphan"): None, ("codex", "kid"): None, ("codex", "kid-hint"): None,
                    ("codex", "kid-role"): "qa-analyst", ("codex", "lost"): "declared",
                    ("codex", "cx-b"): "own-a", ("codex", "root"): None}
        for key, value in expected.items():
            with self.subTest(key=key):
                self.assertEqual(agent(key, merged), value)
        self.assertIsNone(agent(("claude-code", "nope"), merged))
        self.assertIsNone(agent(("claude-code", "plain"), merged, seen=(("claude-code", "plain"),)))

    def test_rows_filter_the_window_and_describe_each_session_day(self):
        item = session_item(role="csharp-api-developer", parent="pp", cwd="/nonexistent/x", repo="git@h.com:o/r.git", days={
            DAY2: day_item(1795132800, 1795132900, gaps=40, durations=0, models={"a\thigh": 1, "b\t": 3, "c\tlow": 1}, premium=0.123456, input=4),
            DAY1: day_item(1795046400, 1795046460, durations=30)}) | {"version": ""}
        self.hint("claude-code", "s1", {"automation": "hook"})
        with patch.object(self.logs["machine"].__globals__["platform"], "node", return_value="Box.local"):
            found = self.logs["rows"]({("claude-code", "s1"): item}, DAY2, DAY2)
        self.assertEqual(len(found), 1)
        row = found[0]
        self.assertEqual((row["day"], row["machine"], row["harnessVersion"], row["agent"], row["role"]),
                         (DAY2, "box", "unknown", "csharp-api-developer", "developer"))
        self.assertEqual((row["automation"], row["repo"], row["parentSession"]), ("hook", "o/r", "pp"))
        self.assertEqual([(m["model"], m["effort"], m["calls"]) for m in row["models"]],
                         [("b", None, 3), ("a", "high", 1), ("c", "low", 1)])
        self.assertEqual((row["wallSeconds"], row["activeSeconds"], row["started"], row["cost"]),
                         (100, 40, "2026-11-20T00:00:00Z", {"premiumRequests": 0.1235, "credits": None}))
        both = self.logs["rows"]({("claude-code", "s1"): item, ("codex", "a"): session_item("codex", "a", days={DAY1: day_item(0, 0)})}, DAY1, DAY2)
        self.assertEqual([(r["day"], r["harness"]) for r in both], [(DAY1, "claude-code"), (DAY1, "codex"), (DAY2, "claude-code")])
        self.assertEqual(both[0]["activeSeconds"], 30)
        self.assertEqual((both[1]["agent"], both[1]["cost"]["premiumRequests"], both[1]["automation"]), ("unknown", None, None))


SLOT = "/nonexistent/state/hosted-slots/slot-1/session"
T0 = 1795046400  # DAY1 00:00:00 UTC


class HostedSessionTests(AgentLogsCase):
    def turns(self, *lines, day=DAY1):
        write_lines(self.state / "hosted-turns" / (day + ".jsonl"), lines)

    def start(self, turn, at, project, cwd=SLOT, **extra):
        return {"schema": 1, "event": "start", "turn": turn, "at": at, "project": project, "cwd": cwd, "harness": "claude",
                "issue": 456, "stage": "development", "role": "csharp-api-developer", **extra}

    def row(self, session="s1", started=T0 + 100, cwd=SLOT, **extra):
        item = session_item(session=session, cwd=cwd, days={DAY1: day_item(started, started + 50, durations=10)}, **extra)
        return self.logs["rows"]({("claude-code", session): item}, DAY1, DAY1)[0]

    def test_a_row_without_a_repository_takes_the_project_task_and_role_of_the_turn_that_ran_it(self):
        self.turns(self.start("a", T0 + 90, "o/one"), {"event": "end", "turn": "a", "at": T0 + 400, "schema": 1})
        row = self.row()
        self.assertEqual((row["repo"], row["task"], row["agent"], row["role"]), ("o/one", 456, "csharp-api-developer", "developer"))
        known = self.row(role="architect")
        self.assertEqual((known["repo"], known["agent"]), ("o/one", "architect"))
        placed = self.row(repo="o/own")
        self.assertEqual((placed["repo"], placed["task"]), ("o/own", None))

    def test_a_slot_reused_by_two_projects_gives_each_session_its_own_project(self):
        self.turns(self.start("a", T0 + 90, "o/one"), {"event": "end", "turn": "a", "at": T0 + 200, "schema": 1},
                   self.start("b", T0 + 1000, "o/two", issue=789), {"event": "end", "turn": "b", "at": T0 + 1300, "schema": 1})
        self.assertEqual([self.row(started=T0 + 100)["repo"], self.row(started=T0 + 1010)["repo"]], ["o/one", "o/two"])
        self.assertIsNone(self.row(started=T0 + 600)["repo"])
        self.turns(self.start("c", T0 + 3000, "o/one"), {"event": "session", "turn": "c", "at": T0 + 3001, "session": "later", "schema": 1})
        self.assertEqual(self.row(session="later", started=T0 + 500)["repo"], "o/one")
        self.assertEqual(self.row(session="later", started=T0 + 500, cwd="/nonexistent/elsewhere")["repo"], "o/one")

    def test_no_record_an_unreadable_one_or_a_doubt_leaves_the_repository_null(self):
        self.assertIsNone(self.row()["repo"])
        (self.state / "hosted-turns" / "2026-11-18.jsonl").mkdir(parents=True)
        self.turns("not json", [1], {"event": "start", "turn": 5, "at": "x"}, {"event": "start", "turn": "z", "at": T0, "project": "nope", "cwd": SLOT})
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            row = self.row()
        self.assertIsNone(row["repo"])
        self.assertIn("2026-11-18.jsonl not read", stderr.getvalue())
        self.turns(self.start("a", T0 + 50, "o/one"), self.start("b", T0 + 60, "o/two"))
        self.assertIsNone(self.row()["repo"])

    def test_a_turn_that_never_ended_covers_its_folder_until_the_next_turn_starts(self):
        self.turns(self.start("a", T0 + 90, "o/one"), self.start("b", T0 + 1000, "o/two"))
        first, second = self.logs["hosted_turns"]()
        self.assertEqual((first["bound"], second["bound"]), (T0 + 1000, T0 + 1000 + self.logs["TURN_OPEN"]))
        self.assertEqual(self.row(started=T0 + 900)["repo"], "o/one")

    def test_a_start_record_with_a_harness_that_is_not_a_name_is_skipped_not_fatal(self):
        self.turns(self.start("a", T0 + 90, "o/one", harness=[]), self.start("b", T0 + 91, "o/one", harness={}),
                   self.start("c", T0 + 92, "o/one", harness=None))
        self.assertEqual([turn["start"] for turn in self.logs["hosted_turns"]()], [T0 + 92])
        self.assertEqual(self.row()["repo"], "o/one")

    def test_the_next_start_bounds_each_turn_of_its_own_folder_and_ties_share_it(self):
        self.turns(self.start("a", T0 + 10, "o/one"), self.start("b", T0 + 10, "o/one"), self.start("c", T0 + 20, "o/one"),
                   self.start("d", T0 + 15, "o/two", cwd=SLOT + "-other"))
        found = [(turn["cwd"], turn["start"] - T0, turn["bound"] - T0) for turn in self.logs["hosted_turns"]()]
        open_for = self.logs["TURN_OPEN"]
        self.assertEqual(found, [(SLOT, 10, 20), (SLOT, 10, 20), (SLOT + "-other", 15, 15 + open_for), (SLOT, 20, 20 + open_for)])

    def test_consecutive_turns_of_one_project_never_lend_a_session_to_the_wrong_task(self):
        end = lambda turn, at: {"event": "end", "turn": turn, "at": at, "schema": 1}  # noqa: E731
        self.turns(self.start("a", T0 + 100, "o/one", issue=456, role="csharp-api-developer"), end("a", T0 + 200),
                   self.start("b", T0 + 201, "o/one", issue=789, role="architect"), end("b", T0 + 300))
        for started in (T0 + 190, T0 + 200.5):  # both turns cover the session once the slack counts
            row = self.row(started=started)
            self.assertEqual((row["repo"], row["task"], row["role"]), ("o/one", None, "unknown"))
        self.assertEqual((self.row(started=T0 + 120)["task"], self.row(started=T0 + 120)["role"]), (456, "developer"))

    def test_conversation_stores_attribute_sessions_from_before_turns_were_recorded(self):
        witness = self.root / "state" / "projects" / "abc" / "head"
        meta = witness.parent / "head.conversations" / "123-development-0123456789abcdef" / "meta.json"
        meta.parent.mkdir(parents=True)
        meta.write_text(json.dumps({"harness": "claude", "session": "old-1"}))
        bad = witness.parent / "head.conversations" / "124-qa-0123456789abcdef" / "meta.json"
        bad.parent.mkdir()
        bad.write_text("{")
        write_lines(self.root / "brokers" / "x.json", [{"project": "o/one", "witness": str(witness),
                                                       "targets": {"development": {"role": "csharp-api-developer"}}}])
        write_lines(self.root / "brokers" / "y.json", ["[]"])
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            row = self.row(session="old-1")
            other = self.row(session="old-2")
        self.assertEqual((row["repo"], row["task"], row["role"]), ("o/one", 123, "developer"))
        self.assertIsNone(other["repo"])
        self.assertIn("y.json not read", stderr.getvalue())
        self.assertIn("conversation 124-qa-0123456789abcdef not read", stderr.getvalue())

    def test_a_conversation_record_with_an_unhashable_harness_is_skipped_and_later_sessions_are_still_placed(self):
        witness = self.root / "state" / "projects" / "abc" / "head"
        for folder, harness, session in (("123-development-0123456789abcdef", ["claude"], "bad-1"),
                                         ("124-development-0123456789abcdef", "claude", "good-1")):
            meta = witness.parent / "head.conversations" / folder / "meta.json"
            meta.parent.mkdir(parents=True, exist_ok=True)
            meta.write_text(json.dumps({"harness": harness, "session": session}))
        write_lines(self.root / "brokers" / "x.json", [{"project": "o/one", "witness": str(witness), "targets": {}}])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual((self.row(session="good-1")["repo"], self.row(session="good-1")["task"]), ("o/one", 124))

    def test_conversation_stores_that_name_one_session_under_different_projects_leave_it_unplaced(self):
        for config, project in (("x", "o/one"), ("z", "o/two")):
            witness = self.root / "state" / "projects" / config / "head"
            meta = witness.parent / "head.conversations" / "123-development-0123456789abcdef" / "meta.json"
            meta.parent.mkdir(parents=True)
            meta.write_text(json.dumps({"harness": "claude", "session": "shared-1"}))
            write_lines(self.root / "brokers" / (config + ".json"), [{"project": project, "witness": str(witness), "targets": {}}])
        row = self.row(session="shared-1")
        self.assertEqual((row["repo"], row["task"]), (None, None))

    def test_conversation_stores_that_name_one_session_in_one_project_keep_the_project_and_drop_the_disagreement(self):
        witness = self.root / "state" / "projects" / "abc" / "head"
        for folder in ("123-development-0123456789abcdef", "124-qa-0123456789abcdef"):
            meta = witness.parent / "head.conversations" / folder / "meta.json"
            meta.parent.mkdir(parents=True, exist_ok=True)
            meta.write_text(json.dumps({"harness": "claude", "session": "shared-2"}))
        write_lines(self.root / "brokers" / "x.json", [{"project": "o/one", "witness": str(witness), "targets": {}}])
        row = self.row(session="shared-2")
        self.assertEqual((row["repo"], row["task"]), ("o/one", None))

    def test_turns_that_name_one_session_but_disagree_give_only_what_they_agree_on(self):
        named = lambda turn, at, project, **extra: [self.start(turn, at, project, **extra),  # noqa: E731
                                                    {"event": "session", "turn": turn, "at": at + 1, "session": "shared", "schema": 1}]
        self.turns(*named("a", T0 + 10, "o/one", issue=1), *named("b", T0 + 20, "o/one", issue=2))
        row = self.row(session="shared", cwd="/nonexistent/other")
        self.assertEqual((row["repo"], row["task"], row["role"]), ("o/one", None, "unknown"))
        self.turns(*named("a", T0 + 10, "o/one", issue=1), *named("b", T0 + 20, "o/one", issue=2), *named("c", T0 + 30, "o/two"))
        self.assertIsNone(self.row(session="shared", cwd="/nonexistent/other")["repo"])


class CollectAndMainTests(AgentLogsCase):
    def transcript(self, name, stamp="2026-11-20T10:00:00Z", model="claude-x"):
        return write_lines(self.home / ".claude/projects/p" / (name + ".jsonl"), [
            {"type": "assistant", "timestamp": stamp, "cwd": "/w", "message": {"id": name, "model": model, "usage": {"output_tokens": 3}}}])

    def test_arguments_validate_the_window_and_flags(self):
        arguments = self.logs["arguments"]
        since, until, out, dry, as_json = arguments(["--since", DAY1, "--until", DAY2, "--out-dir", "rel", "--dry-run", "--json"])
        self.assertEqual((since, until, out, dry, as_json), (DAY1, DAY2, os.path.abspath("rel"), True, True))
        defaults = arguments([])
        self.assertEqual((defaults[3], defaults[4], defaults[2]), (False, False, str(self.state / "ledger")))
        self.assertLessEqual(defaults[0], defaults[1])
        bad = [["--dry-run", "--dry-run"], ["--since"], ["--since", ""], ["--since", DAY1, "--since", DAY1], ["--x"],
               ["--since", "2026-02-30"], ["--since", "nope"], ["--since", DAY2, "--until", DAY1], ["--until", "2026-1-1"]]
        for argv in bad:
            with self.subTest(argv=argv), self.assertRaises(ValueError) as caught:
                arguments(argv)
            self.assertEqual(str(caught.exception), self.logs["USAGE"])

    def test_collect_parses_reuses_skips_and_counts_unreadable_sources(self):
        new = self.transcript("new")
        old = self.transcript("old", "2026-11-10T10:00:00Z")
        os.utime(old, (1794744000, 1794744000))
        empty = write_lines(self.home / ".claude/projects/p/empty.jsonl", [{"type": "user"}])
        out = self.root / "out"
        collect = self.logs["collect"]
        merged, counts, kept = collect(DAY1, str(out))
        self.assertEqual(counts, {"parsed": 2, "reused": 0, "skipped": 1, "unreadable": 0})
        self.assertEqual(list(merged), [("claude-code", "new")])
        self.assertEqual(kept[os.path.realpath(empty)]["sessions"], [])
        out.mkdir()
        (out / ".index.json").write_text(json.dumps({"version": self.logs["INDEX_VERSION"], "sources": kept}))
        again = collect(DAY1, str(out))
        self.assertEqual(again[1], {"parsed": 0, "reused": 2, "skipped": 1, "unreadable": 0})
        self.assertEqual(again[0], merged)
        self.assertEqual(collect(DAY1, str(out), use_index=False)[1]["parsed"], 2)
        (out / ".index.json").write_text(json.dumps({"version": 0, "sources": kept}))
        self.assertEqual(self.logs["load_index"](str(out / ".index.json")), {})
        (out / ".index.json").write_text("[1]")
        self.assertEqual(self.logs["load_index"](str(out / ".index.json")), {})
        (out / ".index.json").write_text("{bad")
        self.assertEqual(self.logs["load_index"](str(out / ".index.json")), {})
        real_stat = os.stat
        def vanishing(path, *args, **kwargs):
            if str(path) == os.path.realpath(new):
                raise OSError("gone")
            return real_stat(path, *args, **kwargs)
        with patch.object(os, "stat", vanishing):
            self.assertEqual(collect(DAY1, str(out), use_index=False)[1]["unreadable"], 1)
        with patch.dict(self.logs["PARSERS"], {"claude-code": lambda path: (_ for _ in ()).throw(OSError("denied"))}):
            self.assertEqual(collect(DAY1, str(out), use_index=False)[1]["unreadable"], 2)

    def test_write_rewrites_window_day_files_and_empties_a_day_with_no_rows(self):
        out = self.root / "ledger"
        out.mkdir()
        (out / "2026-11-20.jsonl").write_text("stale\n")
        (out / "2026-10-01.jsonl").write_text("outside\n")
        (out / "notes.jsonl").write_text("other\n")
        rowa = {"day": DAY1, "n": 1}
        days = self.logs["write"](str(out), [rowa], DAY1, DAY2, {"k": 1})
        self.assertEqual(days, [DAY1, DAY2])
        self.assertEqual(json.loads((out / "2026-11-19.jsonl").read_text()), rowa)
        self.assertEqual((out / "2026-11-20.jsonl").read_text(), "")
        self.assertEqual((out / "2026-10-01.jsonl").read_text(), "outside\n")
        self.assertEqual(json.loads((out / ".index.json").read_text()), {"version": self.logs["INDEX_VERSION"], "sources": {"k": 1}})

    def test_summary_totals_each_harness_with_its_top_five_models(self):
        def row(harness, session, model, calls, tokens):
            return {"harness": harness, "session": session, "activeSeconds": 5, "wallSeconds": 9,
                    "tokens": {"input": tokens, "cachedInput": 0, "cacheWrite": 0, "output": 1, "reasoning": 0},
                    "models": [{"model": m, "calls": calls} for m in model]}
        found = [row("codex", "a", ["m%d" % i for i in range(7)], 1, 2), row("codex", "a", ["m0"], 4, 3), row("claude-code", "b", ["z"], 1, 1)]
        result = self.logs["summary"](found, {"parsed": 1}, 1.2345, "/out", ["d"])
        self.assertEqual((result["rows"], result["runtimeSeconds"], result["written"], result["outDir"]), (3, 1.23, ["d"], "/out"))
        codex = result["harnesses"]["codex"]
        self.assertEqual((codex["sessions"], codex["rows"], codex["activeSeconds"], codex["tokens"]["input"]), (1, 2, 10, 5))
        self.assertEqual(len(codex["topModels"]), 5)
        self.assertEqual(codex["topModels"][0], {"model": "m0", "calls": 5})

    def test_main_writes_day_files_reports_json_and_refuses_bad_arguments(self):
        self.transcript("sess-1")
        out = self.root / "ledger"
        argv = ["--since", DAY1, "--until", DAY2, "--out-dir", str(out)]
        buffer, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(self.logs["main"](argv), 0)
        line = buffer.getvalue()
        self.assertIn("agent-ledger: 1 rows (sessions: claude-code 1), 2026-11-19 through 2026-11-20, 1 day files in", line)
        self.assertEqual(json.loads((out / "2026-11-20.jsonl").read_text())["session"], "sess-1")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(self.logs["main"](argv + ["--dry-run", "--json"]), 0)
        report = json.loads(buffer.getvalue())
        self.assertEqual((report["written"], report["rows"], report["sources"]["parsed"]), ([], 1, 1))
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(self.logs["main"](["--since", DAY1, "--until", DAY1, "--out-dir", str(self.root / "o2"), "--dry-run"]), 0)
        self.assertIn("0 rows (sessions: none)", buffer.getvalue())
        self.assertIn("dry run, nothing written", buffer.getvalue())
        with contextlib.redirect_stderr(errors):
            self.assertEqual(self.logs["main"](["--bogus"]), 2)
        self.assertEqual(errors.getvalue().strip(), self.logs["USAGE"])


if __name__ == "__main__":
    unittest.main()
