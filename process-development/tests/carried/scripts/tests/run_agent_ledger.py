"""Tests for ../agent-ledger. Each test writes synthetic Claude Code, Codex and Copilot CLI logs under a scratch
HOME (attribution_fixtures), runs a copy of agent-ledger with that HOME and no harness variables, and reads the day
files it writes to a scratch out-dir. Each TestCase class covers one source or one behavior of agent_logs.py's
docstring.

Usage: python3 -I -B run_agent_ledger.py
"""
import glob
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import attribution_fixtures as fx  # noqa: E402

DAY1, DAY2 = "2026-11-19", "2026-11-20"


class Ledger(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="agent-ledger-")
        self.root = self.scratch.name
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        self.scripts = fx.install_scripts(os.path.join(self.root, "kit"))
        self.out = os.path.join(self.root, "ledger")
        self.extra = {}

    def tearDown(self):
        self.scratch.cleanup()

    def run_ledger(self, *args, since=DAY1, until=DAY2):
        env = fx.environment(self.home, self.extra)
        command = ["bash", os.path.join(self.scripts, "agent-ledger"), "--since", since, "--until", until,
                   "--out-dir", self.out, *args]
        return subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)

    def rows(self):
        found = []
        for path in sorted(glob.glob(os.path.join(self.out, "*.jsonl"))):
            with open(path, encoding="utf-8") as f:
                found += [json.loads(line) for line in f if line.strip()]
        return found

    def row(self, harness, session, day=DAY2):
        matches = [r for r in self.rows() if (r["harness"], r["session"], r["day"]) == (harness, session, day)]
        self.assertEqual(len(matches), 1, self.rows())
        return matches[0]

    def assertRan(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for path in glob.glob(os.path.join(self.out, "*")):
            with open(path, encoding="utf-8") as f:
                self.assertNotIn(fx.SECRET, f.read())
        self.assertNotIn(fx.SECRET, result.stdout + result.stderr)


class ClaudeSource(Ledger):
    """Claude Code transcripts: message-id dedupe, disjoint tokens, turn durations, roles and subagents."""

    def test_idle_gap_boundary(self):
        for session, end in (("at-limit", "10:02:00Z"), ("past-limit", "10:02:01Z")):
            fx.claude_transcript(self.home, session, [
                fx.claude_assistant(DAY2 + "T10:00:00Z", "first"),
                fx.claude_assistant(DAY2 + "T" + end, "last")])
        self.assertRan(self.run_ledger())
        self.assertEqual(self.row("claude-code", "at-limit")["activeSeconds"], 120)
        self.assertEqual(self.row("claude-code", "past-limit")["activeSeconds"], 0)

    def test_main_transcript(self):
        fx.claude_transcript(self.home, "main-1", fx.claude_session(
            ["2026-11-20T10:00:00.000Z", "2026-11-20T10:00:30.500Z", "2026-11-20T10:05:00Z"]))
        self.assertRan(self.run_ledger())
        row = self.row("claude-code", "main-1")
        self.assertEqual(row["role"], "architect")
        self.assertEqual(row["harnessVersion"], "2.1.329")
        self.assertEqual(row["models"], [{"model": "claude-opus-5-5", "effort": "high", "calls": 1},
                                         {"model": "claude-opus-5-5", "effort": "medium", "calls": 1}])
        self.assertEqual(row["tokens"], {"input": 20, "cachedInput": 200, "cacheWrite": 10, "output": 60,
                                         "reasoning": 40})
        self.assertEqual((row["started"], row["ended"], row["wallSeconds"]),
                         ("2026-11-20T10:00:00Z", "2026-11-20T10:05:00Z", 300))
        self.assertEqual(row["activeSeconds"], 90)
        self.assertEqual((row["cwd"], row["branch"], row["parentSession"]), ("/work/project", "feature", None))
        self.assertEqual(row["schemaVersion"], 1)

    def test_subagent_and_other_config_folders(self):
        entries = [fx.claude_assistant("2026-11-20T11:00:00Z", "a"), fx.claude_assistant("2026-11-20T11:01:00Z", "b")]
        fx.claude_transcript(self.home, "parent-1", entries, folder=".claude-work", subagent="abc123",
                             meta={"agentType": "csharp-api-developer", "description": fx.SECRET})
        self.assertRan(self.run_ledger())
        row = self.row("claude-code", "abc123")
        self.assertEqual((row["role"], row["parentSession"]), ("developer", "parent-1"))
        self.assertEqual(row["activeSeconds"], 60, "no turn duration: gaps of at most 120 s")


class CodexSource(Ledger):
    """Codex rollouts: session_meta, turn_context, usage records over token counts, task durations, agent path."""

    def test_usage_records(self):
        fx.codex_rollout(self.home, "c0de", [
            fx.codex_meta("2026-11-20T10:00:00Z", "c0de", agent_path="/root/application_architect/qa_analyst",
                          parent="p4r3", agent_role="qa-analyst"),
            fx.codex_context("2026-11-20T10:00:01Z"), fx.codex_message("2026-11-20T10:00:02Z"),
            fx.codex_record("2026-11-20T10:00:10Z", "r1"), fx.codex_record("2026-11-20T10:00:10Z", "r1"),
            fx.codex_count("2026-11-20T10:00:11Z", fx.codex_usage(5000, 4000, 0, 900, 400)),
            fx.codex_record("2026-11-20T10:01:00Z", "r2", input_tokens=2000, cached=500, written=100),
            fx.codex_complete("2026-11-20T10:02:00Z", 45000)])
        self.assertRan(self.run_ledger())
        row = self.row("codex", "c0de")
        self.assertEqual((row["role"], row["parentSession"], row["harnessVersion"]), ("qa-analyst", "p4r3", "0.170.0"))
        self.assertEqual(row["repo"], "example-org/example-repo")
        self.assertEqual(row["models"], [{"model": "gpt-6-astra", "effort": "high", "calls": 2}])
        self.assertEqual(row["tokens"], {"input": 1800, "cachedInput": 1100, "cacheWrite": 100, "output": 400,
                                         "reasoning": 200})
        self.assertEqual((row["harness"], row["wallSeconds"], row["activeSeconds"]), ("codex", 120, 45))

    def test_token_count_growth_without_records(self):
        fx.codex_rollout(self.home, "c1", [
            fx.codex_meta("2026-11-20T10:00:00Z", "c1"), fx.codex_context("2026-11-20T10:00:01Z"),
            fx.codex_count("2026-11-20T10:00:10Z", fx.codex_usage(1000, 600, 0, 300, 100)),
            fx.codex_count("2026-11-20T10:00:20Z", fx.codex_usage(1000, 600, 0, 300, 100)),
            fx.codex_count("2026-11-20T10:00:30Z", fx.codex_usage(2500, 1600, 0, 500, 150))])
        self.assertRan(self.run_ledger())
        row = self.row("codex", "c1")
        self.assertEqual(row["models"][0]["calls"], 2, "an unchanged total isn't a call")
        self.assertEqual(row["tokens"], {"input": 900, "cachedInput": 1600, "cacheWrite": 0, "output": 350,
                                         "reasoning": 150})
        self.assertEqual((row["agent"], row["role"]), ("unknown", "unknown"), "no agent recorded anywhere (#2405)")


class CopilotSource(Ledger):
    """Copilot CLI events: context, usage records with durations and cost, tool time and the selected agent."""

    def test_events(self):
        fx.copilot_events(self.home, "cp1", [
            fx.copilot_start("2026-11-20T09:00:00Z", "cp1"), fx.copilot_selected("2026-11-20T09:00:01Z", "plugin:reviewer"),
            fx.copilot_usage("2026-11-20T09:00:05Z"), *fx.copilot_tool("2026-11-20T09:00:06Z", "2026-11-20T09:00:16Z", "t1"),
            fx.copilot_usage("2026-11-20T09:00:20Z", cost=0.5)])
        self.assertRan(self.run_ledger())
        row = self.row("copilot-cli", "cp1")
        self.assertEqual((row["role"], row["repo"], row["harnessVersion"]), ("reviewer", "example-org/example-repo", "1.0.95"))
        self.assertEqual(row["tokens"], {"input": 400, "cachedInput": 1400, "cacheWrite": 200, "output": 300,
                                         "reasoning": 100})
        self.assertEqual((row["harness"], row["models"], row["wallSeconds"], row["activeSeconds"]),
                         ("copilot-cli", [{"model": "gpt-6.1-sol", "effort": "medium", "calls": 2}], 20, 18))
        self.assertEqual(row["cost"], {"premiumRequests": 1.5, "credits": None})


class Days(Ledger):
    """A session spanning two days writes one row per day with that day's share; reruns rewrite, never append."""

    def test_two_days_and_rerun(self):
        fx.claude_transcript(self.home, "span", [
            fx.claude_assistant("2026-11-19T23:59:00Z", "m1"), fx.claude_assistant("2026-11-20T00:00:30Z", "m2")])
        self.assertRan(self.run_ledger())
        first, second = self.row("claude-code", "span", DAY1), self.row("claude-code", "span", DAY2)
        self.assertEqual((first["models"][0]["calls"], second["models"][0]["calls"]), (1, 1))
        self.assertEqual((first["activeSeconds"], second["activeSeconds"]), (0, 90))
        tokens = {"input": 10, "cachedInput": 100, "cacheWrite": 5, "output": 30, "reasoning": 20}
        self.assertEqual([(r["models"], r["wallSeconds"], r["activeSeconds"], r["tokens"]) for r in (first, second)],
                         [([{"model": "claude-opus-5-5", "effort": "high", "calls": 1}], 0, 0, tokens),
                          ([{"model": "claude-opus-5-5", "effort": "high", "calls": 1}], 0, 90, tokens)])
        self.assertRan(self.run_ledger())
        self.assertEqual(len(self.rows()), 2)

    def test_window_and_dry_run(self):
        fx.claude_transcript(self.home, "old", [fx.claude_assistant("2026-11-10T10:00:00Z", "m")],
                             mtime=time.mktime((2026, 11, 10, 12, 0, 0, 0, 0, 0)))
        fx.claude_transcript(self.home, "new", [fx.claude_assistant("2026-11-20T10:00:00Z", "m")])
        result = self.run_ledger("--dry-run", "--json")
        self.assertRan(result)
        summary = json.loads(result.stdout)
        self.assertEqual((summary["rows"], summary["sources"]["skipped"], summary["written"]), (1, 1, []))
        self.assertFalse(os.path.exists(self.out))


class Incremental(Ledger):
    """The index reuses an unchanged source and reads a changed one again."""

    def test_reuse_and_change(self):
        path = fx.claude_transcript(self.home, "inc", [fx.claude_assistant("2026-11-20T10:00:00Z", "m1")])
        self.assertRan(self.run_ledger())
        second = self.run_ledger("--json")
        self.assertEqual(json.loads(second.stdout)["sources"], {"parsed": 0, "reused": 1, "skipped": 0, "unreadable": 0})
        fx.write_lines(path, [fx.claude_assistant("2026-11-20T10:00:00Z", "m1"),
                              fx.claude_assistant("2026-11-20T10:00:40Z", "m2")])
        third = self.run_ledger("--json")
        self.assertEqual(json.loads(third.stdout)["sources"]["parsed"], 1)
        self.assertEqual(self.row("claude-code", "inc")["models"][0]["calls"], 2)


class Equivalence(Ledger):
    """An incremental run gives the rows a fresh run gives."""

    def logs(self):
        return [
            fx.claude_transcript(self.home, "eq-claude", [fx.claude_assistant("2026-11-20T10:00:00Z", "m1")]),
            fx.codex_rollout(self.home, "eq-codex", [
                fx.codex_meta("2026-11-20T10:00:00Z", "eq-codex", agent_role="qa-analyst"),
                fx.codex_context("2026-11-20T10:00:01Z"), fx.codex_record("2026-11-20T10:00:10Z", "r1")]),
            fx.copilot_events(self.home, "eq-copilot", [
                fx.copilot_start("2026-11-20T09:00:00Z", "eq-copilot"), fx.copilot_usage("2026-11-20T09:00:05Z")])]

    def append(self, path, *entries):
        with open(path, "a", encoding="utf-8") as f:
            for entry in entries:
                f.write(json.dumps(entry, separators=(",", ":")) + "\n")

    def test_appended_logs_give_the_rows_of_a_fresh_run(self):
        claude, codex, copilot = self.logs()
        fx.claude_transcript(self.home, "eq-still", [fx.claude_assistant("2026-11-20T08:00:00Z", "s1")])
        self.assertRan(self.run_ledger())
        self.append(claude, fx.claude_assistant("2026-11-20T10:00:40Z", "m2"))
        self.append(codex, fx.codex_record("2026-11-20T10:00:50Z", "r2"), fx.codex_complete("2026-11-20T10:01:00Z", 30000))
        self.append(copilot, fx.copilot_usage("2026-11-20T09:00:30Z", cost=0.5))
        incremental = self.run_ledger("--json")
        self.assertRan(incremental)
        self.assertEqual(json.loads(incremental.stdout)["sources"]["parsed"], 3)
        after = self.rows()
        self.assertEqual(len(after), 4)
        self.out = os.path.join(self.root, "fresh-ledger")
        self.assertRan(self.run_ledger())
        self.assertEqual(self.rows(), after)
        self.assertEqual([self.row("claude-code", "eq-claude")["models"][0]["calls"],
                          self.row("codex", "eq-codex")["models"][0]["calls"],
                          self.row("copilot-cli", "eq-copilot")["models"][0]["calls"]], [2, 2, 2])


class ReadOnlyAndDefaultPath(Ledger):
    """A run never changes a source log, and without --out-dir writes under the state folder of HOME."""

    def snapshot(self, paths):
        found = {}
        for path in paths:
            with open(path, "rb") as f:
                found[path] = (hashlib.sha256(f.read()).hexdigest(), os.stat(path).st_mtime_ns)
        return found

    def sources(self):
        return [
            fx.claude_transcript(self.home, "ro-claude", fx.claude_session(
                ["2026-11-20T10:00:00Z", "2026-11-20T10:00:10Z", "2026-11-20T10:01:00Z"])),
            fx.codex_rollout(self.home, "ro-codex", [fx.codex_meta("2026-11-20T10:00:00Z", "ro-codex"),
                                                      fx.codex_record("2026-11-20T10:00:10Z", "r1")]),
            fx.copilot_events(self.home, "ro-copilot", [fx.copilot_start("2026-11-20T09:00:00Z", "ro-copilot"),
                                                         fx.copilot_usage("2026-11-20T09:00:05Z")])]

    def test_sources_are_unchanged_by_a_run(self):
        paths = self.sources()
        before = self.snapshot(paths)
        self.assertRan(self.run_ledger())
        self.assertRan(self.run_ledger())
        self.assertEqual(self.snapshot(paths), before)

    def test_default_out_dir_is_under_home(self):
        self.sources()
        env = fx.environment(self.home, self.extra)
        result = subprocess.run(["bash", os.path.join(self.scripts, "agent-ledger"), "--since", DAY1, "--until", DAY2],
                                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = os.path.join(self.home, ".process", "state", "ledger", DAY2 + ".jsonl")
        with open(path, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(sorted(r["session"] for r in rows), ["ro-claude", "ro-codex", "ro-copilot"])


class Hints(Ledger):
    """The commit hook's session hints set the role and automation."""

    def test_hint_overrides_role(self):
        fx.claude_transcript(self.home, "h1", fx.claude_session(
            ["2026-11-20T10:00:00Z", "2026-11-20T10:00:10Z", "2026-11-20T10:00:20Z"]))
        hints = os.path.join(self.home, ".process", "state", "session-hints", "claude-code")
        os.makedirs(hints)
        with open(os.path.join(hints, "h1.json"), "w", encoding="utf-8") as f:
            json.dump({"role": "train-operator", "automation": "nightly-train"}, f)
        self.assertRan(self.run_ledger())
        row = self.row("claude-code", "h1")
        self.assertEqual((row["role"], row["automation"]), ("train-operator", "nightly-train"))

    def test_hint_wins_over_a_conflicting_recorded_agent_for_agent_and_role(self):
        fx.claude_transcript(self.home, "h2", fx.claude_session(
            ["2026-11-20T10:00:00Z", "2026-11-20T10:00:10Z", "2026-11-20T10:00:20Z"], role="qa-analyst"))
        hints = os.path.join(self.home, ".process", "state", "session-hints", "claude-code")
        os.makedirs(hints)
        with open(os.path.join(hints, "h2.json"), "w", encoding="utf-8") as f:
            json.dump({"role": "train-operator"}, f)
        self.assertRan(self.run_ledger())
        row = self.row("claude-code", "h2")
        self.assertEqual((row["agent"], row["role"]), ("train-operator", "train-operator"))

    def test_a_claude_subagent_keeps_number_2405s_rule_hint_then_recorded_agent_then_parent(self):
        """#2408 round 2: only a spawned Codex session takes its parent's agent before its own hint; this passes before
        the change (it pins the `key[0] == "codex"` predicate)."""
        fx.claude_transcript(self.home, "parent-1", fx.claude_session(
            ["2026-11-20T10:00:00Z", "2026-11-20T10:00:10Z", "2026-11-20T10:00:20Z"], role="qa-analyst"))
        entries = [fx.claude_assistant("2026-11-20T11:00:00Z", "a"), fx.claude_assistant("2026-11-20T11:01:00Z", "b")]
        for sub in ("sub-hinted", "sub-recorded"):
            fx.claude_transcript(self.home, "parent-1", entries, subagent=sub,
                                 meta={"agentType": "csharp-api-developer"})
        hints = os.path.join(self.home, ".process", "state", "session-hints", "claude-code")
        os.makedirs(hints)
        with open(os.path.join(hints, "sub-hinted.json"), "w", encoding="utf-8") as f:
            json.dump({"role": "train-operator"}, f)
        self.assertRan(self.run_ledger())
        self.assertEqual([self.row("claude-code", s)["agent"] for s in ("sub-hinted", "sub-recorded")],
                         ["train-operator", "csharp-api-developer"])


class AgentNames(Ledger):
    """#2405: a row's `agent` is the agent the harness recorded, exactly as named; `role` is folded from it."""

    def test_each_harness_records_its_agent_exactly_and_role_is_folded_from_it(self):
        fx.claude_transcript(self.home, "main-ts", fx.claude_session(
            ["2026-11-20T10:00:00Z", "2026-11-20T10:00:10Z", "2026-11-20T10:00:20Z"], role="typescript-developer"))
        fx.claude_transcript(self.home, "parent-2", [fx.claude_assistant("2026-11-20T11:00:00Z", "a")],
                             subagent="sub-cs", meta={"agentType": "csharp-api-developer"})
        fx.codex_rollout(self.home, "cx-qa", [
            fx.codex_meta("2026-11-20T10:00:00Z", "cx-qa", agent_path="/root/qa_9", parent="cx-top",
                          agent_role="qa-analyst"),
            fx.codex_context("2026-11-20T10:00:01Z"), fx.codex_record("2026-11-20T10:00:10Z", "r1")])
        fx.copilot_events(self.home, "cp-arch", [
            fx.copilot_start("2026-11-20T09:00:00Z", "cp-arch"),
            fx.copilot_selected("2026-11-20T09:00:01Z", "application-architect"),
            fx.copilot_usage("2026-11-20T09:00:05Z")])
        self.assertRan(self.run_ledger())
        found = [(self.row(h, s)["agent"], self.row(h, s)["role"]) for h, s in (
            ("claude-code", "main-ts"), ("claude-code", "sub-cs"), ("codex", "cx-qa"), ("copilot-cli", "cp-arch"))]
        self.assertEqual(found, [("typescript-developer", "developer"), ("csharp-api-developer", "developer"),
                                 ("qa-analyst", "qa-analyst"), ("application-architect", "architect")])

    def test_a_recorded_name_is_kept_exactly_but_for_surrounding_whitespace(self):
        for index, (name, role) in enumerate((("Typescript_Developer", "developer"),
                                              ("plugin-name:code-reviewer", "reviewer"),
                                              (" qa-analyst ", "qa-analyst"))):
            fx.claude_transcript(self.home, "exact-%d" % index, fx.claude_session(
                ["2026-11-20T10:00:00Z", "2026-11-20T10:00:10Z", "2026-11-20T10:00:20Z"], role=name))
        self.assertRan(self.run_ledger())
        self.assertEqual([(self.row("claude-code", "exact-%d" % i)["agent"], self.row("claude-code", "exact-%d" % i)["role"])
                          for i in range(3)],
                         [("Typescript_Developer", "developer"), ("plugin-name:code-reviewer", "reviewer"),
                          ("qa-analyst", "qa-analyst")])


class CodexSpawnedAgents(Ledger):
    """#2405: a Codex subagent with no agent_role takes its parent's effective agent, never the path or nickname
    its parent made up for it."""

    def spawn(self, session, parent, ts="2026-11-20T12:00:00Z"):
        fx.codex_rollout(self.home, session, [
            fx.codex_meta(ts, session, agent_path="/root/review_2053", parent=parent, nickname="Pauli"),
            fx.codex_context(ts), fx.codex_record(ts, "r-" + session)])

    def top(self, session, agent_role=None):
        fx.codex_rollout(self.home, session, [
            fx.codex_meta("2026-11-20T11:00:00Z", session, agent_role=agent_role),
            fx.codex_context("2026-11-20T11:00:00Z"), fx.codex_record("2026-11-20T11:00:00Z", "r-" + session)])

    def agents(self, *sessions):
        return [(self.row("codex", s)["agent"], self.row("codex", s)["role"]) for s in sessions]

    def assertNoMadeUpName(self):
        for row in self.rows():
            for field in ("agent", "role"):
                self.assertFalse(any(made in row[field] for made in ("review-2053", "review_2053", "Pauli")), row)

    def test_the_parents_agent_is_taken_through_any_depth_and_a_hint(self):
        self.top("p-none")
        self.top("p-rev", agent_role="reviewer")
        self.top("p-hint")
        hints = os.path.join(self.home, ".process", "state", "session-hints", "codex")
        os.makedirs(hints)
        with open(os.path.join(hints, "p-hint.json"), "w", encoding="utf-8") as f:
            json.dump({"role": "train-operator"}, f)
        self.spawn("s-none", "p-none")
        self.spawn("s-rev", "p-rev")
        self.spawn("s-hint", "p-hint")
        self.spawn("s-deep", "s-rev")
        self.assertRan(self.run_ledger())
        self.assertEqual(self.agents("s-none", "s-rev", "s-hint", "s-deep"),
                         [("unknown", "unknown"), ("reviewer", "reviewer"), ("train-operator", "train-operator"),
                          ("reviewer", "reviewer")])
        self.assertNoMadeUpName()

    def test_a_missing_parent_a_cycle_or_a_parent_in_another_harness_gives_unknown(self):
        self.spawn("s-orphan", "no-such-session")
        self.spawn("s-a", "s-b")
        self.spawn("s-b", "s-a")
        fx.claude_transcript(self.home, "shared-id", fx.claude_session(
            ["2026-11-20T10:00:00Z", "2026-11-20T10:00:10Z", "2026-11-20T10:00:20Z"], role="qa-analyst"))
        self.spawn("s-cross", "shared-id")
        self.assertRan(self.run_ledger())
        self.assertEqual(self.agents("s-orphan", "s-a", "s-b", "s-cross"), [("unknown", "unknown")] * 4,
                         "a parent is looked up in the same harness only")
        self.assertNoMadeUpName()

    def test_a_spawned_codex_agents_own_role_beats_its_own_hint_and_a_top_level_hint_still_wins(self):
        """#2408 (Codex's reason 2): a child that inherited PROCESS_ROLE and so has a hint keeps the role it was
        spawned with; a session with no parent keeps #2405's rule, its hint beats its recorded agent."""
        hints = os.path.join(self.home, ".process", "state", "session-hints", "codex")
        os.makedirs(hints)
        for session in ("s-hinted", "p-hinted"):
            with open(os.path.join(hints, session + ".json"), "w", encoding="utf-8") as f:
                json.dump({"role": "codex-reviewer"}, f)
        fx.codex_rollout(self.home, "s-hinted", [
            fx.codex_meta("2026-11-20T12:00:00Z", "s-hinted", agent_path="/root/x", parent="p-hinted",
                          agent_role="explorer"), fx.codex_context("2026-11-20T12:00:00Z"),
            fx.codex_record("2026-11-20T12:00:00Z", "r-s-hinted")])
        self.top("p-hinted", agent_role="reviewer")
        self.assertRan(self.run_ledger())
        self.assertEqual(self.agents("s-hinted", "p-hinted"), [("explorer", "explorer"),
                                                               ("codex-reviewer", "reviewer")])

    def test_a_spawned_codex_child_with_no_role_takes_its_parents_agent_over_its_own_hint(self):
        """Codex's plan reason 2 (v2): for a spawned session the rule is agent_role, then the parent's agent; its own
        hint counts only when the parent can't be resolved."""
        hints = os.path.join(self.home, ".process", "state", "session-hints", "codex")
        os.makedirs(hints)
        for session, role in (("p-reviewer", "codex-reviewer"), ("s-hinted", "codex-qa-analyst"),
                              ("s-orphan", "codex-qa-analyst")):
            with open(os.path.join(hints, session + ".json"), "w", encoding="utf-8") as f:
                json.dump({"role": role}, f)
        self.top("p-reviewer")
        self.spawn("s-hinted", "p-reviewer")
        self.spawn("s-orphan", "no-such-session")
        self.assertRan(self.run_ledger())
        self.assertEqual(self.agents("s-hinted", "s-orphan"), [("codex-reviewer", "reviewer"),
                                                               ("codex-qa-analyst", "qa-analyst")])

    def test_a_spawned_codex_child_of_an_undeclared_parent_is_unknown_not_its_own_hint(self):
        """Copilot thread on 233def5e3: a parent that exists but has no agent is `unknown`, which its role-less child
        inherits; the child's own hint is for a missing or cyclic parent only (the orphan case above)."""
        hints = os.path.join(self.home, ".process", "state", "session-hints", "codex")
        os.makedirs(hints)
        with open(os.path.join(hints, "s-hinted.json"), "w", encoding="utf-8") as f:
            json.dump({"role": "codex-qa-analyst"}, f)
        self.top("p-undeclared")
        self.spawn("s-hinted", "p-undeclared")
        self.assertRan(self.run_ledger())
        self.assertEqual(self.agents("p-undeclared", "s-hinted"), [("unknown", "unknown"), ("unknown", "unknown")])

    def test_a_spawned_agent_role_beats_the_parents_declared_agent(self):
        """Characterization (#2408 criterion 2): #2405's rule already holds, so this passes before the change."""
        self.top("p-declared")
        hints = os.path.join(self.home, ".process", "state", "session-hints", "codex")
        os.makedirs(hints)
        with open(os.path.join(hints, "p-declared.json"), "w", encoding="utf-8") as f:
            json.dump({"role": "codex-reviewer"}, f)
        fx.codex_rollout(self.home, "s-role", [
            fx.codex_meta("2026-11-20T12:00:00Z", "s-role", agent_path="/root/review_2053", parent="p-declared",
                          agent_role="explorer", nickname="Pauli"),
            fx.codex_context("2026-11-20T12:00:00Z"), fx.codex_record("2026-11-20T12:00:00Z", "r-s-role")])
        self.spawn("s-none", "p-declared")
        self.assertRan(self.run_ledger())
        self.assertEqual(self.agents("s-role", "s-none"), [("explorer", "explorer"),
                                                           ("codex-reviewer", "reviewer")])
        self.assertNoMadeUpName()


class DeclaredCodexSessions(Ledger):
    """#2408: a Codex session that ran `agent-note declare` is its declared agent in the ledger; one that declared
    nothing stays unknown, whatever its folder, branch, thread name or prompt says."""

    def setUp(self):
        super().setUp()
        fx.install_scripts(os.path.join(self.root, "kit"), project=fx.CODEX_AGENTS_PROJECT)

    def declare(self, session, agent):
        env = fx.environment(self.home, {"CODEX_THREAD_ID": session})
        done = subprocess.run(["bash", os.path.join(self.scripts, "agent-note"), "declare", agent], env=env,
                              cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def rollout(self, session, meta_changes=None):
        meta = fx.codex_meta("2026-11-20T11:00:00Z", session)
        meta["payload"].update(meta_changes or {})
        fx.codex_rollout(self.home, session, [
            meta, fx.codex_message("2026-11-20T11:00:00Z"),
            {"timestamp": "2026-11-20T11:00:00Z", "type": "response_item",
             "payload": {"type": "message", "role": "user", "content": "You are the reviewer."}},
            fx.codex_context("2026-11-20T11:00:00Z"),
            fx.codex_record("2026-11-20T11:00:00Z", "r-" + session)])

    def test_a_declared_session_is_its_agent_and_an_undeclared_one_stays_unknown(self):
        self.rollout("cx-declared")
        self.rollout("cx-plain")
        self.declare("cx-declared", "codex-reviewer")
        self.assertRan(self.run_ledger())
        row = self.row("codex", "cx-declared")
        self.assertEqual((row["agent"], row["role"]), ("codex-reviewer", "reviewer"))
        row = self.row("codex", "cx-plain")
        self.assertEqual((row["agent"], row["role"]), ("unknown", "unknown"))

    def test_a_session_id_that_cannot_name_a_hint_file_still_gets_its_unknown_row(self):
        self.rollout("cx-odd", {"id": "a b/../c"})
        self.assertRan(self.run_ledger())
        row = self.row("codex", "a b/../c")
        self.assertEqual((row["agent"], row["role"]), ("unknown", "unknown"))

    def test_an_undeclared_codex_session_stays_unknown_whatever_its_folder_branch_and_thread_name(self):
        self.rollout("cx-named", {"cwd": "/work/codex-reviewer/project",
                                  "git": {"branch": "codex-reviewer", "repository_url": "git@github.com:o/r.git"}})
        index = os.path.join(self.home, ".codex", "session_index.jsonl")
        os.makedirs(os.path.dirname(index), exist_ok=True)
        with open(index, "w", encoding="utf-8") as f:
            f.write(json.dumps({"id": "cx-named", "thread_name": "Review completed project items"}) + "\n")
        self.assertRan(self.run_ledger())
        row = self.row("codex", "cx-named")
        self.assertEqual((row["harness"], row["agent"], row["role"]), ("codex", "unknown", "unknown"))


class Rewrite(Ledger):
    """#2405 criterion 5: rerunning over a window replaces rows written by the old code; a second run changes
    nothing."""

    def test_old_rows_with_a_made_up_name_are_replaced_and_a_rerun_is_stable(self):
        fx.codex_rollout(self.home, "old-sub", [
            fx.codex_meta("2026-11-20T12:00:00Z", "old-sub", agent_path="/root/review_2053", parent="gone",
                          nickname="Pauli"),
            fx.codex_context("2026-11-20T12:00:00Z"), fx.codex_record("2026-11-20T12:00:00Z", "r1")])
        os.makedirs(self.out)
        day_file = os.path.join(self.out, DAY2 + ".jsonl")
        with open(day_file, "w", encoding="utf-8") as f:
            f.write(json.dumps({"schemaVersion": 1, "day": DAY2, "harness": "codex", "session": "old-sub",
                                "role": "review-2053"}) + "\n")
        self.assertRan(self.run_ledger())
        row = self.row("codex", "old-sub")
        self.assertEqual((row["agent"], row["role"]), ("unknown", "unknown"))
        with open(day_file, "rb") as f:
            first = f.read()
        self.assertRan(self.run_ledger())
        with open(day_file, "rb") as f:
            self.assertEqual(f.read(), first)

    def test_an_index_written_by_the_old_parser_is_not_reused(self):
        fx.codex_rollout(self.home, "cached-sub", [
            fx.codex_meta("2026-11-20T12:00:00Z", "cached-sub", agent_path="/root/review_2053", parent="gone",
                          nickname="Pauli"),
            fx.codex_context("2026-11-20T12:00:00Z"), fx.codex_record("2026-11-20T12:00:00Z", "r1")])
        self.assertRan(self.run_ledger())
        index_path = os.path.join(self.out, ".index.json")
        with open(index_path, encoding="utf-8") as f:
            index = json.load(f)
        # What the parser before #2405 cached for this source: the made-up agent_path as the session's role.
        for source in index["sources"].values():
            for session in source["sessions"]:
                session["role"] = "/root/review_2053"
        index["version"] = 1
        with open(index_path, "w", encoding="utf-8") as f:
            json.dump(index, f)
        result = self.run_ledger("--json")
        self.assertRan(result)
        self.assertEqual(json.loads(result.stdout)["sources"]["reused"], 0, "an old parser's index is discarded")
        row = self.row("codex", "cached-sub")
        self.assertEqual((row["agent"], row["role"]), ("unknown", "unknown"))


class Arguments(Ledger):
    """Bad arguments exit 2 and write nothing."""

    def test_bad_arguments(self):
        for args in (["--since", "2026-13-01"], ["--since", DAY2, "--until", DAY1], ["--bogus"], ["--json", "--json"]):
            with self.subTest(args):
                env = fx.environment(self.home)
                result = subprocess.run(["bash", os.path.join(self.scripts, "agent-ledger"), *args, "--out-dir",
                                         self.out], env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(os.path.exists(self.out))


class RoleNames(unittest.TestCase):
    """normalize_role maps agent names onto the kit's roles."""

    def test_names(self):
        sys.path.insert(0, fx.SCRIPTS)
        import agent_logs
        for name, role in (("application-architect", "architect"), ("csharp-api-developer", "developer"),
                           ("/root/application_architect/qa_analyst", "qa-analyst"), ("plugin:reviewer", "reviewer"),
                           ("Explore", "explore"), ("", "unknown"), (None, "unknown")):
            with self.subTest(name):
                self.assertEqual(agent_logs.normalize_role(name), role)


if __name__ == "__main__":
    unittest.main()
