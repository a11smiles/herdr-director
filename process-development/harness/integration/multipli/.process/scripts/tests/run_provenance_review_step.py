"""Tests for the provenance review step (#2351): the provenance skill and its mirror, the Codex stub, the reviewer
role's Provenance entry and the train procedure. The tests read the checkout's text and its git history only; they
run no script and call no tracker. Criterion 4's checks, that the role's other Each review steps, its Verdict section
and three definitions equal the merge base, held for #2351's own pull request only and are retired: #2456 rewrites
the role and changes those definitions, and keeps the Provenance entry this file checks.

Usage: python3 -I -B run_provenance_review_step.py

Sources: #2351; the product owner, received by 16:45:53 EST on 2026-11-20:
"checking provenance, validation of implementation, QA, etc. require agents
(not scripts)". Each criterion's test names the criterion it checks.
"""
import ast
import json
import os
import re
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PROCESS = os.path.dirname(os.path.dirname(HERE))
CHECKOUT = os.path.dirname(PROCESS)

SKILL = ".claude/skills/provenance-check/SKILL.md"
MIRROR = ".github/skills/provenance-check/SKILL.md"
STUB = ".process/adapters/codex/provenance-check.md"
ROLE = ".process/roles/reviewer.md"
TRAIN = ".process/workflows/train-provenance.md"
CHECK_LINE = ".process/scripts/provenance-check --pr <n>"
LOCATE_LINE = ".process/scripts/provenance-locate --pr <n>"
SOURCE_TIME = "16:45:53 EST on 2026-11-20"
QUOTE = "checking provenance, validation of implementation, QA, etc. require agents (not scripts)"
RUNNER = ".process/scripts/tests/run_provenance_review_step.py"
OUTCOME_WORDS = ["supports", "doesn't support", "relayed"]


def read(path):
    with open(os.path.join(CHECKOUT, path), encoding="utf-8") as handle:
        return handle.read()


def git(*args):
    done = subprocess.run(["git", "-C", CHECKOUT] + list(args), capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), done.stderr.strip()))
    return done.stdout


def merge_base():
    return git("merge-base", "origin/main", "HEAD").strip()


def section(text, heading):
    """The text under a `## heading` up to the next `## ` heading, or None."""
    match = re.search(r"^## %s\n(.*?)(?=^## |\Z)" % re.escape(heading), text, re.S | re.M)
    return match.group(1) if match else None


def squeeze(text):
    """The text with every run of whitespace, line breaks included, as one space."""
    return " ".join(text.split())


def front_matter(text):
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    return match.group(1) if match else None


class SkillAndStub(unittest.TestCase):
    """Criterion 1: one skill that calls the scripts, holding no rule; a thin Codex stub."""

    def test_skill_names_both_commands_and_the_switch(self):
        text = read(SKILL)
        for needed in (CHECK_LINE, LOCATE_LINE, "PROVENANCE_LLM_URL", "NOT-RUN", "roles/reviewer.md"):
            self.assertIn(needed, text)

    def test_skill_holds_no_outcome_rule(self):
        text = read(SKILL).casefold()
        for word in OUTCOME_WORDS:
            self.assertNotIn(word.casefold(), text)

    def test_mirror_has_the_same_front_matter(self):
        self.assertIsNotNone(front_matter(read(SKILL)))
        self.assertEqual(front_matter(read(SKILL)), front_matter(read(MIRROR)))

    def test_codex_stub_names_both_commands_and_points_to_the_role(self):
        text = read(STUB)
        for needed in (CHECK_LINE, LOCATE_LINE, "PROVENANCE_LLM_URL", "../../roles/reviewer.md"):
            self.assertIn(needed, text)


class ReviewerEntry(unittest.TestCase):
    """Criterion 2: Each review gains one Provenance entry holding six numbered items."""

    def steps(self, text):
        """The numbered steps of the Each review section, each as one whitespace-squeezed string."""
        review = section(text, "Each review")
        self.assertIsNotNone(review, "no Each review section")
        return [squeeze(step) for step in re.split(r"^(?=\d+\. )", review, flags=re.M)[1:]]

    def provenance(self):
        steps = re.split(r"^(?=\d+\. )", section(read(ROLE), "Each review"), flags=re.M)[1:]
        provenance = [step for step in steps if re.match(r"\d+\. \*\*Provenance\.\*\*", step)]
        self.assertEqual(len(provenance), 1, "need exactly one step that starts **Provenance.**")
        return provenance[0]

    def items(self):
        numbered = re.findall(r"^ {2,5}(\d+)\. (.*?)(?=^ {2,5}\d+\. |\Z)", self.provenance(), re.S | re.M)
        return [(int(number), squeeze(text)) for number, text in numbered]

    def test_provenance_follows_dependencies_and_precedes_one_queue(self):
        titles = [re.match(r"\d+\. \*\*([^*]+)\*\*", step).group(1) for step in self.steps(read(ROLE))]
        self.assertEqual(titles.index("Provenance."), titles.index("Dependencies.") + 1)
        self.assertEqual(titles.index("Provenance.") + 1, titles.index("One queue, based on the default branch."))

    def test_entry_has_six_numbered_items(self):
        self.assertEqual([number for number, _ in self.items()], [1, 2, 3, 4, 5, 6])

    def test_items_one_to_three_hold_their_phrases(self):
        items = dict(self.items())
        for phrase in ("Run the provenance skill", "at the head under review", "before writing the verdict"):
            self.assertIn(phrase, items[1])
        for phrase in ("Each FAILED claim", "Not Ready", "quoting the script's line"):
            self.assertIn(phrase, items[2])
        for phrase in ("Each UNVERIFIABLE claim", "by hand", "only that claim's sources", "found, with where",
                       "not found", "outside the tracker"):
            self.assertIn(phrase, items[3])

    def test_items_four_to_six_hold_their_phrases(self):
        items = dict(self.items())
        self.assertIn("VERIFIED claims", items[4])
        self.assertTrue("says so" in items[4] or "that is said" in items[4])
        for phrase in ("candidates", "supports", "doesn't support", "unclear", "NOT-RUN", "never a finding"):
            self.assertIn(phrase, items[5])
        for phrase in ("<v> verified, <f> failed, <u> unverifiable", "exit code"):
            self.assertIn(phrase, items[6])


class TrainProcedure(unittest.TestCase):
    """Criterion 3: the train loops' procedure is one file, written so a prompt line can point to it."""

    def test_section_and_its_three_contents(self):
        text = read(TRAIN)
        for needed in ("### Provenance check", "final summary line", "UNVERIFIABLE", "hand-check outcome",
                       "UTC start and end"):
            self.assertIn(needed, text)

    def test_rerun_and_merge_wait(self):
        text = squeeze(read(TRAIN))
        for needed in ("Correct a FAILED claim in the description", "checks the updated description",
                       "only if that stage has budget remaining", "most five deliveries", "route the recorded limit to reconciliation",
                       "merge waits until no claim fails"):
            self.assertIn(needed, text)


class SourcesAndPortability(unittest.TestCase):
    """Criteria 5 and 7: each changed process file cites this issue, and none names a project-specific term."""

    FILES = [SKILL, MIRROR, STUB, ROLE, TRAIN]

    def sources(self, path):
        if path == RUNNER:
            docstring = ast.get_docstring(ast.parse(read(path)))
            return docstring[docstring.find("Sources:"):] if "Sources:" in docstring else None
        return section(read(path), "Sources")

    def test_each_file_has_a_sources_entry_for_this_issue(self):
        for path in self.FILES + [RUNNER]:
            sources = self.sources(path)
            self.assertIsNotNone(sources, path + " has no Sources entry")
            self.assertIn("#2351", sources, path)
            self.assertIn(SOURCE_TIME, squeeze(sources), path)
            self.assertIn(QUOTE, squeeze(sources), path)

    def test_no_portability_term_in_changed_process_files(self):
        with open(os.path.join(PROCESS, "project.json"), encoding="utf-8") as handle:
            config = json.load(handle)["portability"]
        changed = git("diff", "--name-only", merge_base(), "HEAD").split()
        names = {path for path in changed + self.FILES if path.startswith(".process/")}
        names = {path for path in names if os.path.isfile(os.path.join(CHECKOUT, path))
                 and not path.startswith(".process/project/") and path != ".process/project.json"
                 and not any(path == item or (item.endswith("/") and path.startswith(item))
                             for item in config.get("exclude", []))}
        self.assertTrue(names)
        found = []
        for path in sorted(names):
            for number, line in enumerate(read(path).splitlines(), 1):
                for term in config["terms"]:
                    if term.casefold() in line.casefold():
                        found.append("%s:%d %s" % (path, number, term))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
