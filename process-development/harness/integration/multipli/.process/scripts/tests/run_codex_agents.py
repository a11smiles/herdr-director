"""Tests for #2408's one list of Codex agents (project.json `codex.agents`), the one statement of how a Codex session
declares its agent (.process/adapters/codex/declare-agent.md) and the launchers that follow it. They read the kit's own
files; nothing runs Codex or touches a log.

Usage: python3 -I -B run_codex_agents.py
"""
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
KIT = os.path.realpath(os.path.join(here, "..", ".."))
REPO = os.path.dirname(KIT)
DECLARE = re.compile(r"\.process/scripts/agent-note declare ([a-z0-9-]+)")
RULE_FILE = os.path.join(KIT, "adapters", "codex", "declare-agent.md")
RULE_PHRASE = "Check the project, stage, role and checkout against the current assignment."
# Identify a Codex executable in shell commands or subprocess argument lists.
LAUNCH = re.compile(r"\[\s*(?:codex_binary\(\)|[\"']codex[\"'])\s*,|^\s*codex\s+(?:exec|resume|review)\b", re.M)


# An instruction that starts a Codex session: a toolCommand or --tool-command naming codex, or `codex exec`.
STARTS_CODEX = re.compile(r"toolCommand\s+`?codex\b|--tool-command\s+[\"'`]?codex\b|\bcodex exec\b")


def instruction_files():
    """The kit's instruction files, as paths relative to the repository: .process and .claude markdown and
    .coaching/*.md (not evidence, plans or tests, and not the one statement of the rule)."""
    found = []
    for base in (KIT, os.path.join(REPO, ".claude"), os.path.join(REPO, ".coaching")):
        for folder, names, files in os.walk(base):
            names[:] = [n for n in names if n not in ("evidence", "plans", "tests")]
            found += [os.path.join(folder, n) for n in files if n.endswith(".md")
                      and os.path.join(folder, n) != RULE_FILE]
    return sorted(os.path.relpath(path, REPO) for path in found)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def agents():
    return json.loads(read(os.path.join(KIT, "project.json")))["codex"]["agents"]


def launchers():
    """The relative paths of the kit's scripts (not tests, docs or data) that start a Codex session."""
    found = []
    for base in (KIT, os.path.join(REPO, ".claude", "scripts")):
        for folder, names, files in os.walk(base):
            names[:] = [n for n in names if n not in ("tests", "evidence", "plans", "__pycache__")]
            for name in files:
                if name.endswith((".md", ".json", ".txt", ".pyc")):
                    continue
                path = os.path.join(folder, name)
                try:
                    text = read(path)
                except (OSError, UnicodeDecodeError):
                    continue
                if LAUNCH.search(text):
                    found.append(os.path.relpath(path, REPO))
    return sorted(found)


def agent_logs_module():
    spec = importlib.util.spec_from_file_location("agent_logs_under_test", os.path.join(KIT, "scripts", "agent_logs.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CodexAgentList(unittest.TestCase):
    def test_codex_agents_reads_the_names_and_is_empty_for_a_missing_file_list_or_key(self):
        module = agent_logs_module()
        with tempfile.TemporaryDirectory() as folder:
            def project(name, text):
                path = os.path.join(folder, name)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                return path
            self.assertEqual(module.codex_agents(project("one.json", '{"codex": {"agents": {"a-b": "x", "c": "y"}}}')),
                             ["a-b", "c"])
            self.assertEqual(module.codex_agents(project("list.json", '{"codex": {"agents": ["a"]}}')), ["a"])
            for text in ('{"codex": {}}', '{"codex": {"agents": [1]}}', '{"codex": {"agents": {}}}', "not json", "{}"):
                with self.subTest(text=text):
                    self.assertEqual(module.codex_agents(project("bad.json", text)), [])
            self.assertEqual(module.codex_agents(os.path.join(folder, "missing.json")), [])

    def test_the_list_holds_the_reviewer_and_every_agent_folds_to_a_kit_role(self):
        module = agent_logs_module()
        listed = agents()
        self.assertTrue(listed and isinstance(listed, dict))
        reviewer = json.loads(read(os.path.join(KIT, "project.json")))["codex"]["reviewer"]
        self.assertIn(reviewer, listed)
        self.assertEqual(sorted(listed), ["codex-plan-reviewer", "codex-qa-analyst", "codex-reviewer",
                                          "codex-train-operator"])
        self.assertEqual(sorted(module.normalize_role(name) for name in listed),
                         ["qa-analyst", "reviewer", "reviewer", "train-operator"])


class LaunchersFollowTheRule(unittest.TestCase):
    def test_every_scheduled_adapter_checks_its_assigned_role_before_review(self):
        for name in ("codex-review.md", "hourly-train-build.md", "twice-daily-merge-train.md"):
            with self.subTest(name=name):
                text = read(os.path.join(KIT,"adapters","codex",name))
                self.assertEqual(DECLARE.findall(text),[])
                self.assertIn("Acknowledge the assigned receipt through [declare-agent.md](declare-agent.md)",text)
                self.assertIn("/run/process-kit/adapters/codex/"+name,text)

    def test_every_script_that_starts_codex_is_a_known_launcher_that_declares(self):
        self.assertEqual(launchers(), [], "Project scripts must send reviews to the registered broker")
        review = read(os.path.join(KIT, "scripts", "plan_review.py"))
        self.assertIn('protected_process(["native-review","--project",', review)

    def test_every_instruction_that_starts_codex_declares_a_listed_agent_and_links_the_rule(self):
        starting = [name for name in instruction_files() if STARTS_CODEX.search(read(os.path.join(REPO, name)))]
        self.assertEqual(starting, [os.path.join(".claude","skills","pr-metadata","SKILL.md")])
        for name in starting:
            with self.subTest(file=name):
                text = read(os.path.join(REPO, name))
                self.assertLess(text.index("signed assignment"),text.index("standalone operation"))
                self.assertLess(text.index("standalone operation"),STARTS_CODEX.search(text).start())
                self.assertTrue(any(found in agents() for found in DECLARE.findall(text)), name)
                self.assertIn("declare-agent.md", text)

    def test_the_rule_is_stated_in_one_file(self):
        self.assertIn(RULE_PHRASE, read(RULE_FILE))
        elsewhere = []
        for base in (KIT, os.path.join(REPO, ".claude", "scripts")):
            for folder, names, files in os.walk(base):
                names[:] = [n for n in names if n not in ("evidence", "plans")]
                elsewhere += [os.path.join(folder, n) for n in files if n.endswith(".md")
                              and os.path.join(folder, n) != RULE_FILE and RULE_PHRASE in read(os.path.join(folder, n))]
        self.assertEqual(elsewhere, [])

    def test_the_adapters_the_workflow_and_the_role_link_to_the_rule(self):
        for relative in ("adapters/codex/codex-review.md", "adapters/codex/hourly-train-build.md",
                         "adapters/codex/twice-daily-merge-train.md",
                         "roles/reviewer.md"):
            with self.subTest(file=relative):
                self.assertIn("declare-agent.md", read(os.path.join(KIT, *relative.split("/"))))
        self.assertIn("signed",read(os.path.join(KIT,"workflows","plan-approval.md")))
        self.assertIn("/run/process-kit/adapters/herdr/README.md",read(os.path.join(KIT,"adapters","herdr","README.md")))


if __name__ == "__main__":
    unittest.main()
