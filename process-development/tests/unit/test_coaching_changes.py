"""Measure a private coaching patch: scope, history, permissions, mirrors and lane."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.coaching_changes import coaching_lane, inspect_changes
from kit.runtime.dispatch import Refused

POLICY = dict(folder=".coaching/", changelog=".coaching/CHANGELOG.md", maxInstructionEdits=5, maxActiveItems=15)
GUARDED = "# Coach\n## Guardrails\nKeep it.\n## Other\nx\n"


class CoachingRepository(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "work"
        self.root.mkdir()
        self.git("init", "-qb", "main")
        self.config = dict(repository=dict(slug="fixture/project", defaultBranch="main"), coaching=dict(POLICY),
                           enabledPolicies=["instructionMirrors"],
                           prMetadata=dict(riskRules=[dict(paths=[".coaching/**"], minLevel="R1", domains=["ci-cd"])]))
        files = {".coaching/CHANGELOG.md": "Existing log\n", ".coaching/helper.md": "1. one\n", ".coaching/archive/helper.md": "old\n",
                 ".claude/agents/helper.md": "---\ntools: x\n---\n# Helper\n", ".github/agents/helper.agent.md": "---\ntools: x\n---\n# Helper\n",
                 ".claude/agents/plain.md": "# Plain\n", ".github/agents/plain.agent.md": "# Plain\n",
                 ".claude/agents/performance-coach.md": GUARDED, ".github/agents/performance-coach.agent.md": GUARDED,
                 ".claude/skills/s1/SKILL.md": "# Skill\n", ".github/skills/s1/SKILL.md": "# Skill\n",
                 ".coaching/exec.md": "run\n", "README.md": "readme\n"}
        for name, text in files.items():
            self.write(name, text)
        (self.root / ".coaching/exec.md").chmod(0o755)
        self.commit("Base")

    def git(self, *args):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull)
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=F", "-c", "user.email=f@localhost",
                                        "-C", self.root, *args], text=True, env=env).strip()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message):
        (self.root / ".process").mkdir(exist_ok=True)
        (self.root / ".process/project.json").write_text(json.dumps(self.config))
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        self.head = self.git("rev-parse", "HEAD")

    def patch(self, edit):
        edit()
        self.git("add", "-N", ".")
        text = subprocess.check_output(["git", "-C", self.root, "diff"], text=True)
        self.git("checkout", "-q", "--", ".")
        self.git("clean", "-fdq")
        return text

    def measure(self, edit, **kwargs):
        return inspect_changes(self.root, self.head, self.patch(edit), **kwargs)

    def log(self):
        self.write(".coaching/CHANGELOG.md", "Existing log\nAdded entry.\n")


class InspectChangesTests(CoachingRepository):
    def test_inputs_policy_and_scope_defects_are_refused_before_any_content_is_trusted(self):
        for head, patch in (("short", "diff"), (self.head, None)):
            with self.subTest(head=head[:5], patch=patch), self.assertRaisesRegex(Refused, "assigned head and a unified diff"):
                inspect_changes(self.root, head, patch)
        with self.assertRaisesRegex(Refused, "does not apply to its assigned project head"):
            inspect_changes(self.root, self.head, "diff --git a/none b/none\n--- a/none\n+++ b/none\n@@ -1 +1 @@\n-a\n+b\n")
        with self.assertRaisesRegex(Refused, "differ from the assigned review policy"):
            self.measure(self.log, policy=dict(POLICY, maxActiveItems=3))
        table = [
            ("edit limits are missing or invalid", dict(POLICY, maxActiveItems=0)),
            ("no usable coaching delivery scope", dict(POLICY, folder="/abs", changelog="/abs/CHANGELOG.md")),
        ]
        original = dict(self.config["coaching"])
        for message, policy in table:
            with self.subTest(message, policy=policy):
                self.config["coaching"] = policy
                self.commit("policy " + message)
                with self.assertRaisesRegex(Refused, message):
                    self.measure(lambda: self.write("README.md", "changed\n"))
        self.config["coaching"] = original
        self.commit("restore")
        scope = [
            ("record the coaching review in its project changelog", lambda: self.write(".coaching/helper.md", "1. new\n")),
            ("regular Markdown documents", lambda: (self.log(), self.write(".coaching/exec.md", "changed\n"))),
            ("targets a non-document object", lambda: (self.log(), (self.root / ".coaching/exec.md").chmod(0o644))),
            ("preserve earlier coaching history", lambda: self.write(".coaching/CHANGELOG.md", "")),
            ("active item limit", lambda: (self.log(), self.write(".coaching/helper.md", "".join(f"{n}. item\n" for n in range(1, 17))))),
            ("exceeds the coaching role's writing scope", lambda: (self.log(), self.write("README.md", "changed\n"))),
        ]
        for message, edit in scope:
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                self.measure(edit)

    def test_instruction_edits_keep_permissions_guardrails_mirrors_and_edit_limits(self):
        def both(name, text, source=".claude/agents/%s.md", mirror=".github/agents/%s.agent.md"):
            self.write(source % name, text)
            self.write(mirror % name, text)
        refusals = [
            ("may not alter instruction permissions", lambda: (self.log(), both("helper", "---\ntools: y\n---\n# Helper\n"))),
            ("may not introduce instruction permissions", lambda: (self.log(), both("plain", "---\ntools: y\n---\n# Plain\n"))),
            ("guardrails require owner review", lambda: (self.log(), both("performance-coach", GUARDED.replace("Keep it.", "Drop it.")))),
            ("require both harness mirrors", lambda: (self.log(), self.write(".claude/agents/plain.md", "# Plain\nmore\n"))),
            ("mirrors contain different rules", lambda: (self.log(), self.write(".claude/agents/plain.md", "# Plain\nA\n"),
                                                         self.write(".github/agents/plain.agent.md", "# Plain\nB\n"))),
        ]
        for message, edit in refusals:
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                self.measure(edit)
        def accepted():
            self.log()
            both("plain", "# Plain\nSame rule.\n")
            self.write(".claude/skills/s1/SKILL.md", "# Skill\nUse it.\n")
            self.write(".github/skills/s1/SKILL.md", "# Skill\nUse it.\n")
        result = self.measure(accepted)
        self.assertEqual((result["instructionEdits"], result["coachingOnly"], result["lane"]), (2, False, "High"))
        self.assertEqual(result["files"], sorted(result["files"]))
        self.config["coaching"] = dict(POLICY, maxInstructionEdits=1)
        self.commit("limit")
        with self.assertRaisesRegex(Refused, "exceed the project's instruction edit limit"):
            self.measure(accepted)
        only = self.measure(self.log)
        self.assertEqual((only["coachingOnly"], only["lane"], only["instructionEdits"]), (True, "Standard", 0))

    def test_repository_substitutions_normalise_mirror_wording_before_comparison(self):
        self.write("rules/subs.json", json.dumps(dict(substitutions=[dict(id="ask", forms=["ASK", "QUESTION"])])))
        self.config["mirrors"] = dict(substitutions="rules/subs.json", placeholders={"repository-slug": "fixture/project"},
                                      pairs=[dict(source=".claude/agents/{name}.md", mirror=".github/agents/{name}.agent.md",
                                                  compare="front-matter")])
        self.commit("substitutions")
        def edit():
            self.log()
            self.write(".claude/agents/plain.md", "# Plain\nASK first.\n")
            self.write(".github/agents/plain.agent.md", "# Plain\nQUESTION first.\n")
        result = self.measure(edit)
        self.assertEqual(result["instructionEdits"], 1)


class CoachingLaneTests(unittest.TestCase):
    def test_only_fully_covered_low_risk_paths_receive_the_standard_lane(self):
        rules = dict(prMetadata=dict(riskRules=[dict(paths=[".coaching/**"], minLevel="R1", domains=["ci-cd"])]))
        self.assertEqual(coaching_lane(rules, [".coaching/a.md"]), "Standard")
        self.assertEqual(coaching_lane(rules, [".coaching/a.md", "README.md"]), "High")
        self.assertEqual(coaching_lane(rules, [".claude/skills/s/SKILL.md"]), "High")
        self.assertEqual(coaching_lane({}, [".coaching/a.md"]), "High")
