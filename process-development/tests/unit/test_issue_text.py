"""A worker runs offline, so the process reads the issues a Task names and attaches them to the grant (runtime/issue_text)."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from pathlib import Path
import tempfile
import unittest

from kit.runtime import issue_text

SLUG = "example/project"


def fake(table):
    return lambda repo, number: table.get(number)


class IssueTextTests(unittest.TestCase):
    def attached(self, table, criteria, plan="", own=123):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        lines = issue_text.attach(folder, SLUG, own, criteria, plan, read=fake(table))
        return folder / "issues", lines

    def test_named_issues_are_attached_as_read_only_text(self):
        table = {123: dict(title="Task", state="open", type="Task", body="Parent: #456"),
                 456: dict(title="Requirement", state="open", type="Requirement", body="whole text"),
                 789: dict(title="Named", state="closed", type="Task", body="named in a criterion")}
        folder, lines = self.attached(table, ["Given #789, when read, then it matches"])
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["123.md", "456.md", "789.md", "index.md"])
        self.assertIn("whole text", (folder / "456.md").read_text())
        self.assertIn("State: closed", (folder / "789.md").read_text())
        self.assertEqual((folder / "456.md").stat().st_mode & 0o222, 0)
        self.assertEqual(lines, ["123.md: read", "456.md: read", "789.md: read"])

    def test_an_unreadable_issue_gets_a_file_saying_so(self):
        folder, lines = self.attached({123: dict(title="Task", state="open", type="", body="")}, ["see #789"])
        self.assertIn("could not read", (folder / "789.md").read_text())
        self.assertIn("789.md: could not be read", lines)

    def test_issues_over_the_limit_and_long_bodies_are_cut_and_said_so(self):
        many = " ".join(f"#{n}" for n in range(1000, 1020))
        table = {number: dict(title="T", state="open", type="Task", body="x" * (issue_text.BODY_LIMIT + 5))
                 for number in range(1000, 1020)}
        table[123] = dict(title="Task", state="open", type="Task", body="")
        folder, lines = self.attached(table, [many])
        self.assertEqual(len(list(folder.glob("[0-9]*.md"))), issue_text.LIMIT)
        self.assertIn("more characters", (folder / "1000.md").read_text())
        self.assertIn("Left out", lines[-1])
        self.assertIn("#1019", lines[-1])

    def test_numbers_ignore_other_repositories_and_repeats(self):
        self.assertEqual(issue_text.numbers("a#456 other/repo#789 #123 (#123) &#39;"), [123])
