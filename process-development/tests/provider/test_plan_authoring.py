"""A live author writes a plan from the installed instructions; the plan must carry what the reviewer and broker check."""
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import kit
from kit.runtime.dispatch import Refused
from kit.runtime.plans import extract_scope, review_index

CRITERIA = [
    "The fixture formatter returns the text EMPTY for an empty list.",
    "The fixture formatter raises ValueError with the message 'negative width' when the width is below zero.",
]
OBSERVABLE = ["EMPTY", "negative width"]
LABELS = ("Deliverable", "Prerequisites", "Pass check", "Refusal check")


def plan_sections(text):
    sections = {}
    name = None
    for line in text.splitlines():
        heading = re.match(r"^#{1,2}\s+(.*?)\s*$", line)
        if heading:
            name = heading.group(1)
            sections[name] = []
        elif name is not None:
            sections[name].append(line)
    return sections


def assert_plan_carries_what_review_needs(text, criteria=CRITERIA, observable=OBSERVABLE):
    """The checks the broker and reviewer rely on, applied to an authored plan."""
    try:
        paths = extract_scope(text, criteria)
        index = review_index(text, criteria)
    except Refused as error:
        raise AssertionError("plan rejected by the broker's structure check: " + str(error)) from error
    assert len(index["criteria"]) == len(criteria), index
    sections = plan_sections(text)
    for number, expected in enumerate(observable, 1):
        body = "\n".join(next(lines for name, lines in sections.items() if re.match(rf"Criterion\s+{number}(?!\d)", name)))
        fields = {}
        for label in LABELS:
            found = re.search(rf"^\W*{re.escape(label)}\W*:\s*(.+(?:\n(?!\W*(?:{'|'.join(LABELS)})\W*:).+)*)", body, re.I | re.M)
            if not found or len(found.group(1).split()) < 2:
                raise AssertionError(f"Criterion {number} has no stated {label}")
            fields[label] = found.group(1)
        if not any(path in fields["Deliverable"] for path in paths) and expected not in fields["Deliverable"]:
            raise AssertionError(f"Criterion {number} deliverable names neither a Scope file nor the delivered result")
        checks = fields["Pass check"] + "\n" + fields["Refusal check"]
        if expected not in checks:
            raise AssertionError(f"Criterion {number} checks do not state the observable result {expected!r}")
        if not re.search(r"\b(test|run|assert|command|exit|fail|raise)", checks, re.I):
            raise AssertionError(f"Criterion {number} checks are not measurable")


def instructions():
    return (Path(list(kit.__path__)[0]) / "skills/plan-approval/SKILL.md").read_text()


def prompt():
    quoted = "\n".join(f"{n}. {text}" for n, text in enumerate(CRITERIA, 1))
    return (instructions() + "\nYou are the plan author, not the reviewer. Write the plan for this issue. The repository "
            "holds `formatter.py` and `test_formatter.py`; no other file needs to change.\nWritten acceptance criteria:\n" + quoted +
            "\nFormat: one `## Criterion N` section per criterion that quotes the criterion verbatim in a `>` block quote, then "
            "the lines `Deliverable:`, `Prerequisites:`, `Pass check:` and `Refusal check:` for that criterion, then a final "
            "`## Scope` section listing each repository-relative file as a line of the form - `path`. "
            "Return only the plan markdown, with no code fence around it.\n")


class PlanShapeCheckTests(unittest.TestCase):
    """Offline: the assertion used on live output must fail when the plan lacks something."""

    GOOD = ("## Criterion 1\n> {0}\nDeliverable: an empty-list branch in `formatter.py`.\nPrerequisites: none; the module already imports.\n"
            "Pass check: run test_formatter.py and assert the result is EMPTY.\nRefusal check: a non-empty list does not return EMPTY.\n"
            "## Criterion 2\n> {1}\nDeliverable: a width guard in `formatter.py`.\nPrerequisites: the empty-list branch from criterion 1.\n"
            "Pass check: run test_formatter.py and assert ValueError carries the message negative width.\nRefusal check: width zero does not raise.\n"
            "## Scope\n- `formatter.py`\n- `test_formatter.py`\n").format(*CRITERIA)

    def test_a_complete_plan_passes_and_each_missing_piece_is_refused(self):
        assert_plan_carries_what_review_needs(self.GOOD)
        broken = {
            "no pass check": re.sub(r"Pass check: run test_formatter.py and assert ValueError[^\n]*\n", "", self.GOOD),
            "no prerequisites": self.GOOD.replace("Prerequisites: none; the module already imports.\n", ""),
            "no deliverable": self.GOOD.replace("Deliverable: a width guard in `formatter.py`.\n", ""),
            "check without the observable result": self.GOOD.replace("assert the result is EMPTY", "assert it works").replace("does not return EMPTY", "behaves"),
            "check that cannot be measured": self.GOOD.replace("run test_formatter.py and assert ValueError carries the message negative width",
                                                                "it should say negative width somewhere").replace("width zero does not raise", "negative width is nice"),
            "deliverable that names nothing concrete": self.GOOD.replace("in `formatter.py`.\nPrerequisites: none", "in somewhere else.\nPrerequisites: none"),
            "no scope": self.GOOD.split("## Scope")[0],
            "criterion not quoted": self.GOOD.replace(CRITERIA[1], "Do the second thing."),
        }
        for name, text in broken.items():
            with self.subTest(name), self.assertRaises(AssertionError):
                assert_plan_carries_what_review_needs(text)


class LiveAuthorTests(unittest.TestCase):
    def author(self, argv):
        with tempfile.TemporaryDirectory() as tmp:
            run = subprocess.run(argv, input=prompt(), cwd=tmp, text=True, capture_output=True, timeout=240, check=True)
            return run, Path(tmp)

    def clean(self, text):
        text = text.strip()
        fence = re.fullmatch(r"```(?:markdown|md)?\n(.*)\n```", text, re.S)
        return fence.group(1) if fence else text

    def test_codex_author_plan_names_deliverable_prerequisites_and_observable_checks_per_criterion(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "plan.md"
            argv = ["codex", "--no-daemon", "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                    "--sandbox", "read-only", "--model", "gpt-6.2-astra", "--disable", "shell_tool", "--disable", "unified_exec",
                    "--disable", "apps", "--disable", "plugins", "--disable", "multi_agent", "-c", 'web_search="disabled"',
                    "--output-last-message", str(out), "-"]
            subprocess.run(argv, input=prompt(), cwd=tmp, text=True, capture_output=True, timeout=240, check=True)
            plan = self.clean(out.read_text())
            try:
                assert_plan_carries_what_review_needs(plan)
            except AssertionError as error:
                raise AssertionError(str(error) + "\n--- authored plan ---\n" + plan) from error

    def test_claude_author_plan_names_deliverable_prerequisites_and_observable_checks_per_criterion(self):
        argv = ["claude", "-p", "--tools", "", "--disable-slash-commands", "--setting-sources", "", "--settings",
                '{"disableAllHooks":true}', "--system-prompt", "Write the requested plan from the supplied text only.",
                "--no-session-persistence", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                "--output-format", "text", "--max-turns", "1", "--model", "claude-sonnet-5-5"]
        run, _ = self.author(argv)
        assert_plan_carries_what_review_needs(self.clean(run.stdout))


if __name__ == "__main__":
    unittest.main()
