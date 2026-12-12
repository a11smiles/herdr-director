"""Tests for ../check-mirrors.sh. Each test builds a small synthetic repository in a temporary directory, with a
.process/project.json fixture that holds the mirror pairs, and runs the script on it, with a substitutions file
written by the test unless the test checks the shipped one. Each TestCase class covers one function of
check_mirrors.py, named in its docstring.

Usage: python3 -I run_check_mirrors.py [path/to/check-mirrors.sh]   (default: ../check-mirrors.sh)
"""
import collections
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
script = os.path.join(here, "..", "check-mirrors.sh")
shipped_substitutions = os.path.join(here, "..", "mirror-substitutions.json")

USAGE = "usage: check-mirrors.sh [--substitutions FILE] [REPOSITORY-ROOT]"
Result = collections.namedtuple("Result", "code out err")

SKILL_CLAUDE = """---
name: demo
description: Claude side.
---

# Demo

Run the checks in CLAUDE.md before handoff.

- Never skip a test.
- Name each test
- Keep tests small
"""
SKILL_GITHUB = """---
name: demo
description: "Copilot side, different front matter."
---

# Demo

Run the checks in `AGENTS.md`

before handoff.

- Never   skip a test.
- Name each test
- Keep tests small
"""
AGENT_CLAUDE = """---
name: helper
tools: Read, Bash
---

# Helper

Follow the `demo` skill. Read `.claude/agents/other.md` first.
"""
AGENT_GITHUB = """---
name: helper
tools: ["read", "execute"]
---

# Helper

Use `demo`. Read `.github/agents/other.agent.md` first.
"""
BASE = {
    ".claude/skills/demo/SKILL.md": SKILL_CLAUDE,
    ".github/skills/demo/SKILL.md": SKILL_GITHUB,
    ".claude/agents/helper.md": AGENT_CLAUDE,
    ".github/agents/helper.agent.md": AGENT_GITHUB,
    "CLAUDE.md": "# CLAUDE.md\n\nKeep it short.\n",
    "AGENTS.md": "# AGENTS.md\n\nKeep it\nshort.\n",
}
SUBSTITUTIONS = {"substitutions": [
    {"id": "approval", "kind": "wording", "files": [".claude/agents/helper.md"],
     "forms": ["Ask with AskUserQuestion.", "Ask the user."]},
    {"id": "agent-file", "kind": "path", "regex": True, "token": "<agent-file:\\1>",
     "forms": ["\\.claude/agents/([\\w<>-]+)\\.md", "\\.github/agents/([\\w<>-]+)\\.agent\\.md"]},
    {"id": "main-instructions", "kind": "path", "regex": True, "forms": ["`?CLAUDE\\.md`?", "`?AGENTS\\.md`?"]},
    {"id": "use-skill", "kind": "wording", "regex": True, "token": "<use-skill:\\1>",
     "forms": ["Follow the (`[\\w-]+`) skill\\b", "Use (`[\\w-]+`)"]},
]}


PAIRS = [{"source": ".claude/skills/{name}/SKILL.md", "mirror": ".github/skills/{name}/SKILL.md",
          "compare": "front-matter"},
         {"source": ".claude/agents/{name}.md", "mirror": ".github/agents/{name}.agent.md", "compare": "front-matter"},
         {"source": ".claude/rules/{name}.md", "mirror": ".github/instructions/{name}.instructions.md",
          "compare": "front-matter"},
         {"source": "CLAUDE.md", "mirror": "AGENTS.md", "compare": "title"}]
# The required keys only: every optional key is left out.
MINIMAL = {"name": "demo", "owners": {"owner": ["decisions"]}, "labels": {"type": ["bug"]},
           "matrix": [{"id": "check", "command": ["true"]}]}
PROJECT = dict(MINIMAL, mirrors={"pairs": PAIRS, "placeholders": {"repository-slug": "owner/demo"}})
PROJECT_FILE = ".process/project.json"
ABSENT = object()


def with_mirrors(**keys):
    """PROJECT with the keys of its "mirrors" object changed; a value of ABSENT removes the key."""
    mirrors = {key: value for key, value in dict(PROJECT["mirrors"], **keys).items() if value is not ABSENT}
    return dict(PROJECT, mirrors=mirrors)


def with_pair(**keys):
    """PROJECT whose first pair has the keys changed; a value of ABSENT removes the key."""
    pair = {key: value for key, value in dict(PAIRS[0], **keys).items() if value is not ABSENT}
    return with_mirrors(pairs=[pair] + PAIRS[1:])


def run(files, substitutions=SUBSTITUTIONS, args=None, root_name="repo", script_path=None, project=PROJECT,
        before=None, root_suffix=""):
    """The script on a repository of `files`; `project` is the project.json value (a dict, raw text, or None for
    none); `substitutions` None gives no --substitutions option; `before(root)` changes the tree before the run."""
    with tempfile.TemporaryDirectory(prefix="check-mirrors-tests-") as tmp:
        root = os.path.join(tmp, root_name)
        if project is not None:
            files = dict(files, **{PROJECT_FILE: project if isinstance(project, str) else json.dumps(project)})
        for path, text in files.items():
            full = os.path.join(root, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8", newline="") as f:
                f.write(text)
        os.makedirs(root, exist_ok=True)
        if before:
            before(root)
        if args is None and substitutions is None:
            args = [root]
        if args is None:
            if isinstance(substitutions, dict):
                subs_path = os.path.join(tmp, "substitutions.json")
                with open(subs_path, "w", encoding="utf-8") as f:
                    json.dump(substitutions, f)
            else:
                subs_path = substitutions
            args = ["--substitutions", subs_path, root + root_suffix]
        done = subprocess.run([script_path(tmp) if script_path else script] + args, text=True, capture_output=True,
                              cwd=tmp, timeout=60)
    return Result(done.returncode, done.stdout, done.stderr)


def with_files(**changes):
    files = dict(BASE)
    for key, value in changes.items():
        path = {"skill_claude": ".claude/skills/demo/SKILL.md", "skill_github": ".github/skills/demo/SKILL.md",
                "agent_claude": ".claude/agents/helper.md", "agent_github": ".github/agents/helper.agent.md",
                "claude_md": "CLAUDE.md", "agents_md": "AGENTS.md"}[key]
        if value is None:
            del files[path]
        else:
            files[path] = value
    return files


class CheckMirrorsCase(unittest.TestCase):
    def assertEquivalent(self, result, pairs):
        self.assertEqual(0, result.code, result.out + result.err)
        self.assertIn("check-mirrors: %d pairs, all equivalent" % pairs, result.out)

    def assertDiffers(self, result, pair, lines):
        self.assertEqual(1, result.code, result.out + result.err)
        self.assertIn("DIFF %s" % pair, result.out)
        for line in lines:
            self.assertIn(line, result.out.splitlines())


class ArgumentTests(CheckMirrorsCase):
    """main: arguments and the substitutions file."""

    def test_bad_arguments_print_the_usage_and_exit_2(self):
        rows = {"unknown option": ["--fix"], "two roots": [".", "."], "option without value": ["--substitutions"],
                "root that isn't a directory": ["/nonexistent/check-mirrors-root"]}
        for name, args in rows.items():
            with self.subTest(row=name):
                result = run(BASE, args=args)
                self.assertEqual(2, result.code, result.out + result.err)
                self.assertIn(USAGE, result.err)

    def test_an_unreadable_substitutions_file_exits_2(self):
        rows = {"missing file": "/nonexistent/substitutions.json", "not JSON": {"raw": "not json"},
                "entry without forms": {"substitutions": [{"id": "x"}]},
                "empty form": {"substitutions": [{"id": "x", "forms": ["Ask", ""]}]},
                "no forms": {"substitutions": [{"id": "x", "forms": []}]},
                "bad regex": {"substitutions": [{"id": "x", "regex": True, "forms": ["("]}]},
                "token group the form doesn't have": {"substitutions": [
                    {"id": "x", "regex": True, "token": "<x:\\1>", "forms": ["Keep", "Use"]}]},
                "token group only one form has": {"substitutions": [
                    {"id": "x", "regex": True, "token": "<x:\\1>", "forms": ["(K)eep", "Use"]}]},
                "token group written as \\g<1>": {"substitutions": [
                    {"id": "x", "regex": True, "token": "<x:\\g<1>>", "forms": ["Keep", "Use"]}]},
                "token named group the form doesn't have": {"substitutions": [
                    {"id": "x", "regex": True, "token": "<x:\\g<n>>", "forms": ["Keep", "Use"]}]},
                "token with a bad escape": {"substitutions": [
                    {"id": "x", "regex": True, "token": "<x:\\q>", "forms": ["Keep", "Use"]}]}}
        for name, substitutions in rows.items():
            with self.subTest(row=name):
                if isinstance(substitutions, dict) and "raw" in substitutions:
                    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
                        f.write(substitutions["raw"])
                    try:
                        result = run(BASE, substitutions=f.name)
                    finally:
                        os.unlink(f.name)
                else:
                    result = run(BASE, substitutions=substitutions)
                self.assertEqual(2, result.code, result.out + result.err)
                self.assertNotIn("Traceback", result.err)

    def test_paths_with_spaces_stay_one_argument(self):
        def copied_script(tmp):
            folder = os.path.join(tmp, "tool dir")
            os.mkdir(folder)
            for name in ("check-mirrors.sh", "check_mirrors.py", "train_project.py"):
                shutil.copy2(os.path.join(os.path.dirname(script), name), folder)
            return os.path.join(folder, "check-mirrors.sh")
        rows = {"repository root with a space": {"root_name": "my repo"},
                "script folder with a space": {"script_path": copied_script}}
        for name, options in rows.items():
            with self.subTest(row=name):
                self.assertEquivalent(run(BASE, **options), 3)


class PairTests(CheckMirrorsCase):
    """mirror_pairs: every file has its mirror."""

    def test_equivalent_mirrors_pass(self):
        self.assertEquivalent(run(BASE), 3)

    def test_a_missing_mirror_fails_and_names_it(self):
        rows = {"skill only in .claude": (with_files(skill_github=None), ".github/skills/demo/SKILL.md"),
                "skill only in .github": (with_files(skill_claude=None), ".claude/skills/demo/SKILL.md"),
                "agent only in .claude": (with_files(agent_github=None), ".github/agents/helper.agent.md"),
                "agent only in .github": (with_files(agent_claude=None), ".claude/agents/helper.md"),
                "no AGENTS.md": (with_files(agents_md=None), "AGENTS.md")}
        for name, (files, missing) in rows.items():
            with self.subTest(row=name):
                result = run(files)
                self.assertEqual(1, result.code, result.out + result.err)
                self.assertIn("MISSING %s" % missing, result.out)


RULE = '---\npaths:\n  - "web/**/*.ts"\n---\n\n- Follow the steps in `CLAUDE.md`.\n'
INSTRUCTION = '---\napplyTo: "web/**/*.ts"\n---\n\n- Follow the steps in `AGENTS.md`.\n'
RULE_PATH, INSTRUCTION_PATH = ".claude/rules/demo.md", ".github/instructions/demo.instructions.md"


class FilePairTests(CheckMirrorsCase):
    """file_pairs: rules are paired with instructions, like agents."""

    def test_a_rule_and_its_instruction_are_compared_after_the_front_matter(self):
        self.assertEquivalent(run(dict(BASE, **{RULE_PATH: RULE, INSTRUCTION_PATH: INSTRUCTION})), 4)

    def test_a_rule_or_instruction_without_its_mirror_fails(self):
        for name, files, missing in (("instruction missing", dict(BASE, **{RULE_PATH: RULE}), INSTRUCTION_PATH),
                                     ("rule missing", dict(BASE, **{INSTRUCTION_PATH: INSTRUCTION}), RULE_PATH)):
            with self.subTest(row=name):
                result = run(files)
                self.assertEqual(1, result.code, result.out + result.err)
                self.assertIn("MISSING %s" % missing, result.out)

    def test_a_changed_rule_body_fails(self):
        changed = dict(BASE, **{RULE_PATH: RULE, INSTRUCTION_PATH: INSTRUCTION.replace("Follow", "Skip")})
        self.assertDiffers(run(changed), RULE_PATH, ["-- Follow the steps in <main-instructions>.",
                                                     "+- Skip the steps in <main-instructions>."])


class BodyTests(CheckMirrorsCase):
    """body: front matter and the title line are not compared."""

    def test_front_matter_and_title_differences_are_ignored(self):
        files = with_files(agent_github=AGENT_GITHUB.replace("tools:", "model: other\ntools:"),
                           claude_md="# Claude instructions\n\nKeep it short.\n")
        self.assertEquivalent(run(files), 3)

    def test_text_after_the_front_matter_is_compared(self):
        unterminated = "---\nname: demo\n\n# Demo\n\nRule %s.\n"
        rows = {"after the front matter": (SKILL_CLAUDE, SKILL_GITHUB.replace("# Demo", "# Demo\n\nExtra rule."),
                                           "+Extra rule."),
                "unterminated front matter": (unterminated % "A", unterminated % "B", "+Rule B.")}
        for name, (claude, github, line) in rows.items():
            with self.subTest(row=name):
                files = with_files(skill_claude=claude, skill_github=github)
                self.assertDiffers(run(files), ".claude/skills/demo/SKILL.md", [line])


class NormalizeTests(CheckMirrorsCase):
    """normalize: whitespace, then the substitutions in order."""

    def test_an_added_rule_fails_with_a_unified_diff(self):
        files = with_files(agent_github=AGENT_GITHUB + "\n- Never push to main.\n")
        result = run(files)
        self.assertDiffers(result, ".claude/agents/helper.md", ["+- Never push to main."])
        self.assertIn("--- .claude/agents/helper.md", result.out)
        self.assertIn("+++ .github/agents/helper.agent.md", result.out)

    def test_a_changed_rule_fails_with_both_versions(self):
        rows = {"sentence": ("Never   skip a test.", "Skip a test when it is slow.",
                             ["-- Never skip a test.", "+- Skip a test when it is slow."]),
                "list item without a period": ("Keep tests small", "Keep tests large",
                                               ["-- Keep tests small", "+- Keep tests large"]),
                "same words in another order": ("Keep tests small", "Keep small tests",
                                                ["-- Keep tests small", "+- Keep small tests"])}
        for name, (old, new, lines) in rows.items():
            with self.subTest(row=name):
                files = with_files(skill_github=SKILL_GITHUB.replace(old, new))
                self.assertDiffers(run(files), ".claude/skills/demo/SKILL.md", lines)

    def test_a_scoped_substitution_applies_only_to_its_files(self):
        agent = (with_files(agent_claude=AGENT_CLAUDE + "\nAsk with AskUserQuestion.\n",
                            agent_github=AGENT_GITHUB + "\nAsk the\n   user.\n"))
        self.assertEquivalent(run(agent), 3)
        skill = with_files(skill_claude=SKILL_CLAUDE + "\nAsk with AskUserQuestion.\n",
                           skill_github=SKILL_GITHUB + "\nAsk the user.\n")
        self.assertDiffers(run(skill), ".claude/skills/demo/SKILL.md",
                           ["-Ask with AskUserQuestion.", "+Ask the user."])


class ShippedSubstitutionTests(CheckMirrorsCase):
    """mirror-substitutions.json: the shipped allowlist accepts the platform paths and names."""

    def test_the_shipped_substitutions_accept_platform_paths_and_names(self):
        folders = with_files(claude_md="# CLAUDE.md\n\nSee [skills](.claude/skills/), [agents](.claude/agents/) and `.claude/`.\n",
                             agents_md="# AGENTS.md\n\nSee [skills](.github/skills/), [agents](.github/agents/) and `.github/`.\n")
        for name, files in (("agent files", BASE), ("skills, agents and bare folders", folders)):
            with self.subTest(row=name):
                self.assertEquivalent(run(files, substitutions=shipped_substitutions), 3)

    def test_the_shipped_substitutions_still_catch_a_changed_rule(self):
        rows = {"added sentence": (with_files(claude_md="# CLAUDE.md\n\nKeep it short. Never skip red-first.\n"),
                                   "CLAUDE.md", [" Keep it short.", "-Never skip red-first."]),
                "link to another agent": (with_files(agent_github=AGENT_GITHUB.replace("other.agent.md", "third.agent.md")),
                                          ".claude/agents/helper.md",
                                          ["-Read `<agent-file:other>` first.", "+Read `<agent-file:third>` first."])}
        # Guardrail paths outside skills/ and agents/ must not be mapped between .claude/ and .github/.
        main = lambda claude, github: with_files(claude_md="# CLAUDE.md\n\n%s\n" % claude,
                                                 agents_md="# AGENTS.md\n\n%s\n" % github)
        for name, files, pair, old, new in (
                ("P1 workflows folder moved", main("Never change `.github/workflows/`.", "Never change `.claude/workflows/`."),
                 "CLAUDE.md", "Never change `.github/workflows/`.", "Never change `.claude/workflows/`."),
                ("P2 wrong script folder", main("Use `.claude/scripts/set-status.sh`.", "Use `.github/scripts/set-status.sh`."),
                 "CLAUDE.md", "Use `.claude/scripts/set-status.sh`.", "Use `.github/scripts/set-status.sh`."),
                ("P6 never-edit list path moved",
                 with_files(skill_claude=SKILL_CLAUDE + "\n- Never edit `.github/ISSUE_TEMPLATE/` or hooks.\n",
                            skill_github=SKILL_GITHUB + "\n- Never edit `.claude/ISSUE_TEMPLATE/` or hooks.\n"),
                 ".claude/skills/demo/SKILL.md", "- Never edit `.github/ISSUE_TEMPLATE/` or hooks.",
                 "- Never edit `.claude/ISSUE_TEMPLATE/` or hooks."),
                ("home folder after ~", main("User skills are in `~/.claude/skills/`.", "User skills are in `~/.github/skills/`."),
                 "CLAUDE.md", "User skills are in `~/.claude/skills/`.", "User skills are in `~/.github/skills/`."),
                ("specialist selection reverted",
                 main("specialists, chosen by responsibility.", "specialists, selected automatically by responsibility."),
                 "CLAUDE.md", "specialists, chosen by responsibility.",
                 "specialists, selected automatically by responsibility."),
                ("word limit reverted",
                 main("Keep it under 500 words: role details go in", "Keep this file under 500 words; put role details in"),
                 "CLAUDE.md", "Keep it under 500 words: role details go in",
                 "Keep this file under 500 words; put role details in")):
            rows[name] = (files, pair, ["-" + old, "+" + new])
        for name, (files, pair, lines) in rows.items():
            with self.subTest(row=name):
                self.assertDiffers(run(files, substitutions=shipped_substitutions), pair, lines)

    def test_the_shipped_review_log_sources_need_one_transcript_folder_on_both_sides(self):
        claude = ("Defaults:\n- Main session transcript: `~/.claude/projects/%s/<session-id>.jsonl`.\n"
                  "- Subagent transcripts: `~/.claude/projects/%s/<session-id>/subagents/` and the session scratchpad"
                  " `tasks/*.output` files (JSONL).\n")
        github = ("Sources:\n- Copilot session logs or chat exports for the window, at the locations the architect"
                  " names. If the host keeps no readable logs, say so and review only what is available; report the"
                  " gap as a blocker.\n- Claude Code transcripts, if Claude Code also ran in the window:"
                  " `~/.claude/projects/%s/<session-id>.jsonl` and its `<session-id>/subagents/` folder.\n")
        pair = ".claude/skills/team-performance-review/SKILL.md"

        def files(main, subagents, mirror):
            return dict(BASE, **{pair: "# Review\n\n" + claude % (main, subagents),
                                 ".github/skills/team-performance-review/SKILL.md": "# Review\n\n" + github % mirror})
        self.assertEquivalent(run(files("-a-b", "-a-b", "-a-b"), substitutions=shipped_substitutions), 4)
        for name, (main, subagents, mirror) in {"the mirror names another folder": ("-a-b", "-a-b", "-c-d"),
                                                "the source names two folders": ("-a-b", "-c-d", "-a-b")}.items():
            with self.subTest(row=name):
                result = run(files(main, subagents, mirror), substitutions=shipped_substitutions)
                self.assertEqual(1, result.code, result.out + result.err)
                self.assertIn("DIFF %s" % pair, result.out)


class CloneTests(CheckMirrorsCase):
    """main: the repository's own mirrors are equivalent in a clone at any path, not only this machine's checkout."""

    def test_the_repository_passes_from_a_clone_at_another_path(self):
        source = os.path.realpath(os.path.join(os.path.dirname(script), "..", ".."))
        listed = subprocess.run(["git", "-C", source, "ls-files", "-z"], capture_output=True, check=True, timeout=60)
        with tempfile.TemporaryDirectory(prefix="check-mirrors-clone-") as tmp:
            clone = os.path.join(tmp, "elsewhere", "clone")
            for path in filter(None, listed.stdout.decode("utf-8").split("\0")):
                if os.path.lexists(os.path.join(source, path)):
                    os.makedirs(os.path.dirname(os.path.join(clone, path)), exist_ok=True)
                    shutil.copy2(os.path.join(source, path), os.path.join(clone, path), follow_symlinks=False)
            done = subprocess.run([os.path.join(clone, ".process", "scripts", "check-mirrors.sh")], text=True,
                                  capture_output=True, cwd=tmp, timeout=60)
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"check-mirrors: \d+ pairs, all equivalent")


class ProjectCase(CheckMirrorsCase):
    def assertOneLineError(self, result, *fragments):
        self.assertEqual(2, result.code, result.out + result.err)
        self.assertNotIn("Traceback", result.err)
        self.assertEqual(1, len(result.err.strip().splitlines()), result.err)
        self.assertTrue(result.err.startswith("check-mirrors: "), result.err)
        for fragment in fragments:
            self.assertIn(fragment, result.err)

    def assertSkipped(self, result, *fragments):
        self.assertEqual(0, result.code, result.out + result.err)
        self.assertNotIn("pairs, all equivalent", result.out)
        for fragment in fragments:
            self.assertIn(fragment, result.out)

    def assertRows(self, rows, **options):
        for name, (project, code, fragment) in rows.items():
            with self.subTest(row=name):
                result = run(BASE, project=project, **options)
                if code == 0:
                    self.assertEqual(0, result.code, result.out + result.err)
                    self.assertIn(fragment, result.out)
                else:
                    self.assertOneLineError(result, fragment)


class ProjectFileTests(ProjectCase):
    """main: the mirror pairs come from .process/project.json in the repository root."""

    def test_a_minimal_project_skips_every_optional_part_and_names_it(self):
        differing = with_files(skill_github=SKILL_GITHUB.replace("Never   skip", "Always skip"), agents_md=None)
        result = run(differing, project=MINIMAL)
        self.assertSkipped(result, 'skipped mirrors: %s has no "mirrors" key' % PROJECT_FILE)
        self.assertNotIn("DIFF", result.out)
        self.assertNotIn("MISSING", result.out)

    def test_without_pairs_the_substitutions_are_not_read(self):
        for name, project in {"no mirrors key": MINIMAL, "no pairs": with_mirrors(pairs=ABSENT),
                              "empty pairs": with_mirrors(pairs=[])}.items():
            with self.subTest(row=name):
                self.assertSkipped(run(BASE, substitutions="/nonexistent/substitutions.json", project=project),
                                   "skipped mirrors")

    def test_pairs_without_substitutions_run_and_name_the_skipped_substitutions(self):
        result = run(BASE, substitutions=None, project=dict(MINIMAL, mirrors={"pairs": PAIRS}))
        self.assertEqual(1, result.code, result.out + result.err)
        self.assertIn('skipped substitutions: no --substitutions option and no "mirrors.substitutions" in %s'
                      % PROJECT_FILE, result.out)
        self.assertIn("DIFF .claude/agents/helper.md", result.out)

    def test_an_unusable_project_file_exits_2_with_one_line(self):
        def as_folder(root):
            os.remove(os.path.join(root, PROJECT_FILE))
            os.mkdir(os.path.join(root, PROJECT_FILE))

        def as_broken_link(root):
            os.remove(os.path.join(root, PROJECT_FILE))
            os.symlink(os.path.join(root, "gone.json"), os.path.join(root, PROJECT_FILE))

        def as_unreadable(root):
            os.chmod(os.path.join(root, PROJECT_FILE), 0)
        rows = {"missing": {"project": None}, "not JSON": {"project": "not json"}, "empty file": {"project": ""},
                "a list": {"project": "[]"}, "null": {"project": "null"}, "a string": {"project": '"x"'},
                "a folder": {"before": as_folder}, "a broken link": {"before": as_broken_link}}
        if os.geteuid() != 0:
            rows["mode 000"] = {"before": as_unreadable}
        for name, options in rows.items():
            with self.subTest(row=name):
                self.assertOneLineError(run(BASE, **options), PROJECT_FILE)

    def test_crlf_and_a_repeated_key_and_a_linked_root_are_accepted(self):
        crlf = json.dumps(PROJECT, indent=2).replace("\n", "\r\n")
        repeated = json.dumps(PROJECT)[:-1] + ', "mirrors": {"pairs": []}}'
        self.assertEquivalent(run(BASE, project=crlf), 3)
        self.assertSkipped(run(BASE, project=repeated), "skipped mirrors.pairs")

        def linked(root):
            os.rename(root, root + "-real")
            os.symlink(root + "-real", root)
        self.assertEquivalent(run(BASE, before=linked), 3)


class MirrorsKeySweepTests(ProjectCase):
    """load_mirrors: the "mirrors" object and its "pairs" list, each present, absent, empty and of the wrong type."""

    def test_the_mirrors_key(self):
        rows = {"absent": (MINIMAL, 0, 'skipped mirrors: %s has no "mirrors" key' % PROJECT_FILE),
                "empty": (dict(MINIMAL, mirrors={}), 0, 'skipped mirrors.pairs: "mirrors" has no "pairs"')}
        for name, value in {"a list": [], "a string": "x", "a number": 5, "null": None, "a boolean": True}.items():
            rows[name] = (dict(MINIMAL, mirrors=value), 2, '"mirrors" must be an object')
        self.assertRows(rows)

    def test_the_pairs_key(self):
        rows = {"absent": (with_mirrors(pairs=ABSENT), 0, 'skipped mirrors.pairs: "mirrors" has no "pairs"'),
                "empty": (with_mirrors(pairs=[]), 0, 'skipped mirrors.pairs: "mirrors.pairs" is empty')}
        for name, value in {"an object": {}, "a string": "x", "a number": 5, "null": None}.items():
            rows[name] = (with_mirrors(pairs=value), 2, '"mirrors.pairs" must be a list')
        for name, value in {"a string": "x", "null": None, "a list": []}.items():
            rows["pair is " + name] = (with_mirrors(pairs=[value] + PAIRS[1:]), 2,
                                       '"mirrors.pairs[0]" must be an object')
        self.assertRows(rows)


class PairFieldTests(ProjectCase):
    """load_pairs: each pair's source, mirror and compare."""

    def test_the_source_and_mirror_templates(self):
        rows = {}
        for field in ("source", "mirror"):
            bad = {"absent": ABSENT, "empty": "", "a number": 5, "null": None, "a list": [".claude/{name}.md"],
                   "absolute": "/etc/{name}.md", "parent folder": "../x/{name}.md",
                   "parent folder in the middle": "a/../{name}.md", "two names": "a/{name}{name}.md",
                   "no suffix": "a/{name}", "name inside a folder name": "a{name}.md",
                   "name and no name": "AGENTS.md"}
            for name, value in bad.items():
                rows["%s %s" % (field, name)] = (with_pair(**{field: value}), 2, '"mirrors.pairs[0].%s"' % field)
        rows["both fixed files"] = (with_mirrors(pairs=PAIRS[3:]), 0, "1 pairs, all equivalent")
        self.assertRows(rows)

    def test_the_compare_kind(self):
        bad = {"absent": ABSENT, "empty": "", "unknown": "body", "a number": 5, "null": None,
               "different case": "Title"}
        rows = {name: (with_pair(compare=value), 2, '"mirrors.pairs[0].compare"') for name, value in bad.items()}
        rows["kind front-matter"] = (with_pair(compare="front-matter"), 0, "pairs, all equivalent")
        self.assertRows(rows)

    def test_a_name_template_pairs_the_files_it_names(self):
        project = with_mirrors(pairs=[{"source": "docs/{name}.md", "mirror": "copy/{name}.txt", "compare": "title"},
                                      {"source": "kit/{name}/RULES.md", "mirror": "kit-copy/{name}/RULES.md",
                                       "compare": "title"}])
        files = {"docs/a.md": "# A\n\nSame.\n", "copy/a.txt": "# Other title\n\nSame.\n", "docs/b.md": "# B\n\nOnly here.\n",
                 "docs/c.txt": "# C\n\nNot a .md file.\n", "docs/d.md.bak": "# D\n\nA backup of d.md.\n", "kit/x/RULES.md": "# X\n\nRule.\n",
                 "kit-copy/x/RULES.md": "# X\n\nRule.\n", "kit/y/README.md": "# Y\n\nNo rules file.\n"}
        result = run(files, project=project)
        self.assertEqual(1, result.code, result.out + result.err)
        self.assertIn("MISSING copy/b.txt (mirror of docs/b.md)", result.out)
        self.assertIn("check-mirrors: 3 pairs, 1 not equivalent", result.out)
        self.assertNotIn("DIFF", result.out)


    def test_every_pair_is_checked_and_reported_in_source_order_whatever_the_project_lists_first(self):
        files = with_files(skill_github=SKILL_GITHUB.replace("Never   skip", "Always skip"), agents_md="# AGENTS.md\n\nKeep it long.\n")
        result = run(files, project=with_mirrors(pairs=[PAIRS[3], PAIRS[0]]))
        self.assertEqual(1, result.code, result.out + result.err)
        self.assertIn("check-mirrors: 2 pairs, 2 not equivalent", result.out)
        self.assertLess(result.out.index("DIFF .claude/skills/demo/SKILL.md"), result.out.index("DIFF CLAUDE.md"))


class PlaceholderTests(ProjectCase):
    """load_substitutions: ${name} in a form is the value of mirrors.placeholders."""

    def entry(self, **keys):
        return {"substitutions": [dict({"id": "slug", "files": [".claude/agents/helper.md"],
                                        "forms": ["Use `${repository-slug}` now.", "Take `${repository-slug}` now."]},
                                       **keys)] + SUBSTITUTIONS["substitutions"]}

    def agents(self, claude, github):
        return with_files(agent_claude=AGENT_CLAUDE + "\n%s\n" % claude, agent_github=AGENT_GITHUB + "\n%s\n" % github)

    def test_a_placeholder_stands_for_its_value_in_a_plain_form(self):
        self.assertEquivalent(run(self.agents("Use `owner/demo` now.", "Take `owner/demo` now."),
                                  substitutions=self.entry()), 3)
        different = run(self.agents("Use `owner/other` now.", "Take `owner/other` now."), substitutions=self.entry())
        self.assertDiffers(different, ".claude/agents/helper.md", ["-Use `owner/other` now.",
                                                                    "+Take `owner/other` now."])

    def test_a_placeholder_value_is_literal_in_a_regex_form(self):
        project = with_mirrors(placeholders={"dotted": "a.b"})
        entry = {"substitutions": [{"id": "dotted", "regex": True, "files": [".claude/agents/helper.md"],
                                    "forms": ["See ${dotted}\\.", "Look ${dotted}\\."]}]
                 + SUBSTITUTIONS["substitutions"]}
        self.assertEquivalent(run(self.agents("See a.b.", "Look a.b."), substitutions=entry, project=project), 3)
        other = run(self.agents("See aXb.", "Look aXb."), substitutions=entry, project=project)
        self.assertDiffers(other, ".claude/agents/helper.md", ["-See aXb.", "+Look aXb."])

    def test_an_unknown_placeholder_exits_2_and_names_it(self):
        for name, project in {"not defined": with_mirrors(placeholders={"other": "x"}),
                              "no placeholders": with_mirrors(placeholders=ABSENT)}.items():
            with self.subTest(row=name):
                self.assertOneLineError(run(BASE, substitutions=self.entry(), project=project), "repository-slug",
                                        '"mirrors.placeholders"')

    def test_the_placeholders_key(self):
        rows = {"absent": (with_mirrors(placeholders=ABSENT), 0, "pairs, all equivalent"),
                "empty": (with_mirrors(placeholders={}), 0, "pairs, all equivalent")}
        for name, value in {"a list": [], "a string": "x", "a number": 5, "null": None}.items():
            rows[name] = (with_mirrors(placeholders=value), 2, '"mirrors.placeholders" must be an object')
        for name, value in {"empty": "", "a number": 5, "null": None, "a list": ["x"], "an object": {}}.items():
            rows["value is " + name] = (with_mirrors(placeholders={"x": value}), 2, '"mirrors.placeholders.x"')
        for name, key in {"empty": "", "a space": "a b", "a digit first": "1a", "a dollar sign": "$x"}.items():
            rows["key is " + name] = (with_mirrors(placeholders={key: "v"}), 2, "mirrors.placeholders")
        self.assertRows(rows)


class MovedFileTests(ProjectCase):
    """load_substitutions: a substitutions file that holds only "moved" stands for the file it names."""

    def files(self, path, pointer):
        return dict(SubstitutionsKeyTests.FILES, **{path: json.dumps(pointer),
                                                    "second.json": json.dumps({"moved": "wording.json"})})

    def test_a_moved_file_stands_for_its_target_whatever_the_current_folder(self):
        rows = {"beside the target": ("pointer.json", {"moved": "wording.json"}),
                "in another folder": ("sub/pointer.json", {"moved": "../wording.json"})}
        for name, (path, pointer) in rows.items():
            with self.subTest(row=name):
                result = run(self.files(path, pointer), substitutions=None, project=with_mirrors(substitutions=path))
                self.assertEquivalent(result, 3)

    def test_a_bad_moved_file_exits_2_with_one_line(self):
        rows = {"target missing": ({"moved": "gone.json"}, ("gone.json",)),
                "a pointer to a pointer": ({"moved": "second.json"}, ("second.json",))}
        for name, value in {"empty": "", "a number": 5, "null": None, "a list": []}.items():
            rows[name] = ({"moved": value}, ('"moved" in ', "pointer.json"))
        for name, (pointer, fragments) in rows.items():
            with self.subTest(row=name):
                result = run(self.files("pointer.json", pointer), substitutions=None,
                             project=with_mirrors(substitutions="pointer.json"))
                self.assertOneLineError(result, *fragments)


class SubstitutionsKeyTests(ProjectCase):
    """load_mirrors: mirrors.substitutions is the substitutions file, relative to the repository root."""

    FILES = dict(BASE, **{"wording.json": json.dumps(SUBSTITUTIONS),
                          ".claude/agents/helper.md": AGENT_CLAUDE + "\nAsk with AskUserQuestion.\n",
                          ".github/agents/helper.agent.md": AGENT_GITHUB + "\nAsk the user.\n"})

    def test_the_file_named_by_the_key_is_used(self):
        self.assertEquivalent(run(self.FILES, substitutions=None, project=with_mirrors(substitutions="wording.json")), 3)
        plain = run(self.FILES, substitutions=None, project=with_mirrors(substitutions=ABSENT))
        self.assertDiffers(plain, ".claude/agents/helper.md", ["-Ask with AskUserQuestion.", "+Ask the user."])
        # The --substitutions option wins over the key.
        self.assertEquivalent(run(self.FILES, project=with_mirrors(substitutions="gone.json")), 3)

    def test_the_key(self):
        rows = {"missing file": (with_mirrors(substitutions="gone.json"), 2, "gone.json")}
        for name, value in {"empty": "", "a number": 5, "null": None, "a list": [], "absolute": "/etc/x.json",
                            "parent folder": "../x.json"}.items():
            rows[name] = (with_mirrors(substitutions=value), 2, '"mirrors.substitutions"')
        for name, (project, code, fragment) in rows.items():
            with self.subTest(row=name):
                result = run(self.FILES, substitutions=None, project=project)
                self.assertOneLineError(result, fragment)


OUTSIDE_TEXT = "# Outside\n\nOUTSIDE-MARKER text outside the repository.\n"


def write_outside(root, name="outside.json", text=None):
    """A file next to the repository root, outside it; its path."""
    path = os.path.join(os.path.dirname(root), name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(SUBSTITUTIONS) if text is None else text)
    return path


class ConfinementTests(ProjectCase):
    """checked_path: project files stay inside the repository root and are never links."""

    def pointer(self, value_of, extra=None):
        """`before` hook: a pointer.json that moves to value_of(outside file), and the outside file."""
        def before(root):
            outside = write_outside(root)
            with open(os.path.join(root, "pointer.json"), "w", encoding="utf-8") as f:
                json.dump({"moved": value_of(outside)}, f)
            if extra:
                extra(root, outside)
        return before

    def refused(self, before, fragment, files=None, substitutions_key="pointer.json"):
        result = run(files or SubstitutionsKeyTests.FILES, substitutions=None, before=before,
                     project=with_mirrors(substitutions=substitutions_key))
        self.assertOneLineError(result, fragment)
        return result

    def test_a_moved_file_outside_the_repository_is_refused(self):
        def sibling(root, outside):
            os.mkdir(os.path.join(os.path.dirname(root), "repo-other"))
            write_outside(root, "repo-other/outside.json")
        rows = {"absolute path": (lambda outside: outside, None),
                "parent folder": (lambda outside: "../outside.json", None),
                "parent of the parent": (lambda outside: "../../" + os.path.basename(os.path.dirname(outside))
                                         + "/outside.json", None),
                "sibling folder that starts with the root's name": (lambda outside: "../repo-other/outside.json",
                                                                     sibling)}
        for name, (value_of, extra) in rows.items():
            with self.subTest(row=name):
                self.refused(self.pointer(value_of, extra), "outside.json")

    def test_a_link_is_refused_for_the_substitutions_file_the_moved_file_and_the_folders_between(self):
        def link(name, target_of):
            def make(root, outside):
                os.symlink(target_of(root, outside), os.path.join(root, name))
            return make
        inside = lambda root, outside: os.path.join(root, "wording.json")
        rows = {"substitutions file links outside": (lambda root: os.symlink(write_outside(root),
                                                                              os.path.join(root, "pointer.json")),
                                                     "pointer.json"),
                "moved file links outside": (self.pointer(lambda o: "link.json",
                                                          link("link.json", lambda r, o: o)), "link.json"),
                "moved file links inside": (self.pointer(lambda o: "link.json",
                                                         link("link.json", inside)), "link.json"),
                "folder between is a link": (self.pointer(lambda o: "linkdir/outside.json",
                                                          link("linkdir", lambda r, o: os.path.dirname(o))),
                                             "linkdir")}
        for name, (before, fragment) in rows.items():
            with self.subTest(row=name):
                self.refused(before, fragment)

    def test_a_pair_file_that_is_a_link_is_refused_and_never_read(self):
        for name in ("AGENTS.md", "CLAUDE.md"):
            with self.subTest(row=name):
                def before(root, name=name):
                    outside = write_outside(root, "outside.md", OUTSIDE_TEXT)
                    os.remove(os.path.join(root, name))
                    os.symlink(outside, os.path.join(root, name))
                result = run(BASE, before=before)
                self.assertOneLineError(result, name)
                self.assertNotIn("OUTSIDE-MARKER", result.out + result.err)


class SubstitutionValueTests(ProjectCase):
    """load_substitutions: the files and forms of an entry are lists of strings."""

    def test_wrong_typed_files_and_forms_exit_2_and_name_the_key(self):
        rows = {"files is a number": ("files", 5), "files is a string": ("files", "A.md"),
                "files holds a number": ("files", [5]), "files is an object": ("files", {"a": "b"}),
                "forms is a string": ("forms", "hello"), "forms is a number": ("forms", 5),
                "forms is an object": ("forms", {"a": "b"}), "forms holds a number": ("forms", ["a", 5])}
        for name, (key, value) in rows.items():
            with self.subTest(row=name):
                entry = dict({"id": "x", "files": [".claude/agents/helper.md"], "forms": ["Ask", "Use"]},
                             **{key: value})
                self.assertOneLineError(run(BASE, substitutions={"substitutions": [entry]}), '"%s"' % key)


class PairFileTests(ProjectCase):
    """compare: a pair file that can't be read is reported, not a traceback."""

    def test_an_unreadable_pair_file_exits_2_with_one_line(self):
        def bytes_in(name):
            def before(root):
                with open(os.path.join(root, name), "wb") as f:
                    f.write(b"\xff\xfe# x\n")
            return before

        def no_access(name):
            return lambda root: os.chmod(os.path.join(root, name), 0)
        rows = {"not UTF-8 mirror": bytes_in("AGENTS.md"), "not UTF-8 source": bytes_in("CLAUDE.md")}
        if os.geteuid() != 0:
            rows.update({"mode 000 mirror": no_access("AGENTS.md"), "mode 000 source": no_access("CLAUDE.md")})
        for name, before in rows.items():
            with self.subTest(row=name):
                self.assertOneLineError(run(BASE, before=before), ".md")

    @unittest.skipIf(os.geteuid() == 0, "root can list any folder")
    def test_an_unlistable_folder_exits_2_with_one_line(self):
        result = run(BASE, before=lambda root: os.chmod(os.path.join(root, ".claude", "agents"), 0))
        self.assertOneLineError(result, "agents")

    def test_a_title_pair_of_one_line_files_has_no_body_to_compare(self):
        self.assertEquivalent(run(with_files(claude_md="# a", agents_md="# b")), 3)

    def test_a_folder_named_like_the_template_tail_is_not_a_skill_file(self):
        files = dict(BASE, **{".claude/skills/dir/SKILL.md/note.txt": "A folder, not a file.\n"})
        self.assertEquivalent(run(files), 3)


class TranscriptFolderTests(ProjectCase):
    """transcript_folder: the folder Claude names for the repository's main checkout, with / and . as -."""

    WORDING = {"substitutions": [{"id": "transcripts", "files": [".claude/agents/helper.md"],
                                  "forms": ["Look in `${transcript-folder}`.", "See `${transcript-folder}`."]}]
               + SUBSTITUTIONS["substitutions"]}

    def run_row(self, main_of=lambda real: real, before=None, root_name="repo", root_suffix="", folder=None):
        """The agent files name `folder` (default: the one derived from main_of(real root)) in the two wordings."""
        def prepare(root):
            if before:
                before(root)
            main = main_of(os.path.realpath(root))
            name = folder or main.replace("/", "-").replace(".", "-")
            for path, verb, base in ((".claude/agents/helper.md", "Look in", AGENT_CLAUDE),
                                     (".github/agents/helper.agent.md", "See", AGENT_GITHUB)):
                with open(os.path.join(root, path), "w", encoding="utf-8") as f:
                    f.write(base + "\n%s `%s`.\n" % (verb, name))
        return run(BASE, substitutions=self.WORDING, before=prepare, root_name=root_name, root_suffix=root_suffix)

    def test_the_folder_is_the_real_repository_path_with_slashes_and_dots_as_dashes(self):
        def linked(root):
            os.rename(root, root + "-real")
            os.symlink(root + "-real", root)
        rows = {"plain": {}, "space in a folder name": {"root_name": "my repo"},
                "dots in a folder name": {"root_name": "my.repo.v2"}, "trailing slash": {"root_suffix": "/"},
                "symlinked root": {"before": linked}}
        for name, options in rows.items():
            with self.subTest(row=name):
                self.assertEquivalent(self.run_row(**options), 3)

    def test_a_different_folder_is_a_difference(self):
        self.assertDiffers(self.run_row(folder="-Users-other-projects-demo"), ".claude/agents/helper.md",
                           ["-Look in `-Users-other-projects-demo`.", "+See `-Users-other-projects-demo`."])

    def test_a_linked_worktree_names_the_main_checkout(self):
        def git_file(text):
            def before(root):
                with open(os.path.join(root, ".git"), "w", encoding="utf-8") as f:
                    f.write(text)
            return before

        def git_bytes(root):
            with open(os.path.join(root, ".git"), "wb") as f:
                f.write(b"\xffgitdir")

        def git_no_access(root):
            git_file("gitdir: /x/.git/worktrees/wt\n")(root)
            os.chmod(os.path.join(root, ".git"), 0)
        plain = {"not a gitdir line": git_file("hello\n"), "nothing after gitdir:": git_file("gitdir: \n"),
                 "empty file": git_file(""), "submodule gitdir": git_file("gitdir: /x/.git/modules/y\n"),
                 "worktrees folder outside a .git folder": git_file("gitdir: /x/other/worktrees/wt\n"),
                 "a .git folder": lambda root: os.mkdir(os.path.join(root, ".git")), "not UTF-8": git_bytes,
                 "dangling link": lambda root: os.symlink(os.path.join(root, "gone"), os.path.join(root, ".git"))}
        if os.geteuid() != 0:
            plain["unreadable"] = git_no_access
        for name, before in plain.items():
            with self.subTest(row=name):
                self.assertEquivalent(self.run_row(before=before), 3)

    def test_only_a_worktree_that_points_back_names_the_main_checkout(self):
        main = lambda real: os.path.join(os.path.dirname(real), "main.repo")
        legitimate = {
            "absolute gitdir": {},
            "relative gitdir": {"gitdir_line": "gitdir: ../main.repo/.git/worktrees/wt"},
            "back-pointer through a link to the root": {"pointer": lambda root: root + "-alias/.git",
                                                         "alias": True},
            "CRLF and trailing spaces": {"line_end": "  \r\n", "pointer_end": "  \r\n"},
            "back-pointer relative to the worktree folder": {"pointer": lambda root: "../../../../repo/.git"}}
        for name, options in legitimate.items():
            with self.subTest(row=name):
                self.assertEquivalent(self.run_row(main_of=main, before=self.linked(**options)), 3)

    def test_a_crafted_git_file_does_not_choose_the_placeholder(self):
        rows = {"no back-pointer file": {"pointer": None},
                "back-pointer to another repository": {"pointer": lambda root: os.path.dirname(root) + "/other/.git"},
                "a gitdir that doesn't exist": {"gitdir_line": "gitdir: /etc/evil/.git/worktrees/n", "make": False},
                "a relative gitdir that climbs out": {"gitdir_line": "gitdir: ../../../../etc/evil/.git/worktrees/n",
                                                      "make": False},
                "a NUL byte in the path": {"gitdir_line": "gitdir: /x\0/.git/worktrees/n", "make": False},
                "a symlinked .git": {"link_git": True},
                "the path after the first 4096 characters": {"gitdir_prefix": " " * 5000}}
        for name, options in rows.items():
            with self.subTest(row=name):
                self.assertEquivalent(self.run_row(before=self.linked(**options)), 3)

    def linked(self, gitdir_line=None, pointer=lambda root: root + "/.git", alias=False, line_end="\n",
               pointer_end="\n", make=True, link_git=False, gitdir_prefix=""):
        """`before` hook: a linked worktree layout for the root, <main.repo>/.git/worktrees/wt, as git writes it,
        with a back-pointer (None for none), and a .git file in the root that names it."""
        def before(root):
            real = os.path.realpath(root)
            gitdir = os.path.join(os.path.dirname(real), "main.repo", ".git", "worktrees", "wt")
            if make:
                os.makedirs(gitdir)
                if pointer:
                    if alias:
                        os.symlink(real, root + "-alias")
                    with open(os.path.join(gitdir, "gitdir"), "w", encoding="utf-8", newline="") as f:
                        f.write(pointer(real if not alias else root) + pointer_end)
            line = gitdir_line or "gitdir: " + gitdir_prefix + gitdir
            git_path = os.path.join(root, ".git")
            if link_git:
                git_path = os.path.join(os.path.dirname(real), "real-git-file")
                os.symlink(git_path, os.path.join(root, ".git"))
                with open(os.path.join(gitdir, "gitdir"), "w", encoding="utf-8") as f:
                    f.write(git_path + "\n")
            with open(git_path, "w", encoding="utf-8", newline="") as f:
                f.write(line + line_end)
        return before

    def test_the_root_folder_is_one_dash(self):
        spec = importlib.util.spec_from_file_location("check_mirrors_under_test",
                                                      os.path.join(os.path.dirname(script), "check_mirrors.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual("-", module.transcript_folder("/"))

    def test_a_project_value_for_the_derived_placeholder_is_refused(self):
        result = run(BASE, project=with_mirrors(placeholders={"transcript-folder": "-x"}))
        self.assertOneLineError(result, '"mirrors.placeholders.transcript-folder"')


class MovedPrecedenceTests(ProjectCase):
    """read_entries: a file that holds "moved" and "substitutions" is a pointer."""

    def test_moved_wins_over_the_substitutions_of_the_same_file(self):
        files = dict(SubstitutionsKeyTests.FILES, **{"pointer.json": json.dumps(
            {"moved": "wording.json", "substitutions": []})})
        self.assertEquivalent(run(files, substitutions=None, project=with_mirrors(substitutions="pointer.json")), 3)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
