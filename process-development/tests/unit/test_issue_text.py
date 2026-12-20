"""A worker runs offline, so the process reads the issues a Task names and attaches them to the grant (runtime/issue_text)."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
from pathlib import Path
import tempfile
import unittest

from kit.runtime import issue_text
from kit.runtime.admission import LaunchHeld

SLUG = "example/project"


def fake(table):
    return lambda repo, number: table.get(number)


class IssueTextTests(unittest.TestCase):
    def attached(self, table, criteria, plan="", own=123):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        lines = issue_text.attach(folder, SLUG, own, criteria, plan, read=fake(table),sleep=lambda seconds: None)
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

    def test_a_read_that_fails_is_retried_and_a_late_answer_is_used(self):
        answers = [None, None, dict(title="T", state="open", type="Task", body="")]
        pauses = []
        issue = issue_text.read_retrying(SLUG, 456, read=lambda repo, number: answers.pop(0), sleep=pauses.append)
        self.assertEqual(issue["title"], "T")
        self.assertEqual(len(pauses), 2)

    def test_the_dispatch_is_held_while_the_task_or_a_criterion_issue_is_unreadable(self):
        table = {123: dict(title="Task", state="open", type="Task", body="Parent: #456")}
        with self.assertRaisesRegex(LaunchHeld, "issue #789 could not be read"):
            issue_text.require_readable(SLUG, 123, ["see #789"], read=fake(table), sleep=lambda seconds: None)
        with self.assertRaisesRegex(LaunchHeld, "issue #123 could not be read"):
            issue_text.require_readable(SLUG, 123, [], read=fake({}), sleep=lambda seconds: None)
        issue_text.require_readable(SLUG, 123, [], read=fake(table), sleep=lambda seconds: None)


class PlanningTurnTests(unittest.TestCase):
    PACKET = b'{"context":{"questions":[{"number":456,"body":"Option 2 of #789"}]},"requirement":{"number":123,"body":"see #321"}}'

    def test_a_planning_turn_gets_its_issue_the_questions_under_it_with_comments_and_the_issues_the_packet_names(self):
        table = {number: dict(title=f"T{number}", state="open", type="Question" if number == 456 else "Task", body=f"body {number}")
                 for number in (123, 456, 789, 321)}
        comments = {456: [dict(user="po", at="2026-12-01", body="Option 2")]}
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        lines = issue_text.attach_planning(folder, SLUG, 123, self.PACKET, read=fake(table), comments=lambda repo, number: comments[number],
                                           sleep=lambda seconds: None)
        self.assertEqual(lines[:3], ["123.md: read", "456.md: read with its comments", "789.md: read"])
        self.assertIn("Option 2", (folder / "issues/456.md").read_text().split("## Comments")[1])
        self.assertNotIn("## Comments", (folder / "issues/789.md").read_text())
        self.assertEqual(sorted(path.name for path in (folder / "issues").iterdir()), ["123.md", "321.md", "456.md", "789.md", "index.md"])

    def test_the_planning_turns_and_the_comment_read_failure_are_named(self):
        self.assertEqual(issue_text.PLANNING, {"requirement-review", "prior-work-review", "iteration-conflict-review"})
        self.assertIn("refinement", issue_text.STAGES)
        self.assertIn("could not read", issue_text.render_comments(None))
        self.assertIn("None.", issue_text.render_comments([]))
