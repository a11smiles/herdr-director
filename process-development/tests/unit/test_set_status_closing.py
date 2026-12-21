import subprocess
import unittest
from unittest.mock import patch

from test_set_status_project import load, project


class SetStatusClosingTests(unittest.TestCase):
    def setUp(self):
        self.s = load(project())

    def patch_globals(self, **values):
        return patch.dict(self.s["gh"].__globals__, values)

    def test_unfenced_lines_drop_fenced_code_and_keep_numbering(self):
        lines = self.s["unfenced_lines"]
        body = "a\r\n```text\nCloses #1\n```\n~~~\nx\n~~\n~~~~\nb\n   ```` ticks\nc"
        self.assertEqual(lines(body), [(1, "a"), (9, "b")])
        self.assertEqual(lines("a\n```\nb"), [(1, "a")])
        self.assertEqual(lines("``` `x`\nb"), [(1, "``` `x`"), (2, "b")])
        self.assertEqual(lines("```\nclosing ```x\n```   \nafter"), [(4, "after")])
        with self.assertRaises(TypeError):
            lines(None)

    def test_only_the_pr_own_closing_lines_count_and_each_keyword_on_them(self):
        lines, counted = self.s["closing_lines"], self.s["counted_lines"]
        body = "Closes #3 and fixes #4\n  Resolves #5\n    Closes #6\n> Closes #7\n- Closes #8\n```\nCloses #9\n```\nclose: other/x#2"
        found = lines(body)
        self.assertEqual([number for number, _ in found], [1, 2, 9])
        self.assertEqual(counted(found), "line 1: Closes #3, fixes #4; line 2: Resolves #5; line 9: close: other/x#2")

    def test_issue_numbers_in_other_repositories_or_with_leading_zeros_are_not_this_task(self):
        script = self.s
        CLOSING, number, closes = script["CLOSING"], script["issue_number"], script["closes_task"]
        def first(text):
            return CLOSING.search(text)
        for text, expected in (("Closes #3", 3), ("closes Example/Project#3", 3), ("Fixes other/repo#3", None),
                               ("Closes #03", None), ("Closes #" + "9" * 4301, None),
                               ("Resolved https://github.com/example/project/issues/12", 12),
                               ("Resolved https://github.com/other/project/issues/12", None)):
            with self.subTest(text=text[:40]):
                self.assertEqual(number(first(text)), expected)
        self.assertTrue(closes(3, first("Closes #3")))
        self.assertFalse(closes(4, first("Closes #3")))
        self.assertEqual(script["closed_issues"]("Closes #3\nFixes other/x#1\nresolves #5"), [3, 5])

    def test_body_refusal_demands_exactly_one_closing_keyword_for_the_task(self):
        refusal = self.s["body_refusal"]
        self.assertIsNone(refusal(3, "Closes #3\nRefs #4"))
        other = refusal(3, "Closes #3\nFixes #4")
        self.assertIn("the body closes another issue (Fixes #4)", other)
        self.assertIn("counted line 2: Fixes #4", other)
        self.assertIn(self.s["ONE_TASK_RULE"], other)
        twice = refusal(3, "Closes #3\nFixes #3")
        self.assertIn("the body has 2 closing keywords for #3", twice)
        self.assertIn("counted line 1: Closes #3; line 2: Fixes #3", twice)
        none = refusal(3, "Refs #3")
        self.assertIn("the body has 0 closing keywords for #3", none)
        self.assertIn("no closing line: a line starting with Closes #3", none)

    def test_closing_refusal_forbids_foreign_or_repeated_closures(self):
        refusal = self.s["closing_refusal"]
        self.assertIsNone(refusal("Closes #3 and mentions Closes #4"))
        self.assertIn("closes another issue (Fixes other/x#1)", refusal("Closes #3 Fixes other/x#1"))
        self.assertIn("closes another issue (Closes #03)", refusal("Closes #03"))
        self.assertIn("the body has 2 closing keywords for #3", refusal("Closes #3, fixes #3"))

    def test_queued_prs_are_open_prs_based_on_another_open_head_that_close_only_the_issue(self):
        queued, open_prs = self.s["queued_prs"], self.s["open_prs"]
        nodes = [{"number": 1, "headRefName": "a", "baseRefName": "main", "body": "Closes #3"},
                 {"number": 2, "headRefName": "b", "baseRefName": "a", "body": "Closes #3"},
                 {"number": 3, "headRefName": "c", "baseRefName": "b", "body": "Closes #4"},
                 {"number": 4, "headRefName": "d", "baseRefName": "b", "body": "Closes #3 Closes #3"},
                 {"number": 5, "headRefName": "e", "baseRefName": "b", "body": "Closes #3 Fixes #8 elsewhere/x#1"}]
        answer = {"data": {"repository": {"pullRequests": {"totalCount": 5, "nodes": nodes}}}}
        with self.patch_globals(gh=lambda *a, **k: answer):
            self.assertEqual(open_prs(), nodes)
            self.assertEqual(queued(3), [2, 5])
            self.assertEqual(queued(4), [3])
        answer["data"]["repository"]["pullRequests"]["totalCount"] = 6
        with self.patch_globals(gh=lambda *a, **k: answer), self.assertRaisesRegex(self.s["Failure"], "5 of 6"):
            open_prs()


class RequirementDoneTests(unittest.TestCase):
    def setUp(self):
        self.s = load(project())

    def test_done_is_written_only_for_an_open_requirement_whose_boxes_the_acceptance_review_ticked(self):
        import runpy
        from pathlib import Path
        crit = runpy.run_path(str(Path(self.s["criteria"].__file__)))
        body = "### Acceptance criteria\n\n- [ ] 1. a\n"
        record = dict(number=7, state="open", body=body, type={"name": "Requirement"}, repository_url="x")
        calls = []
        patches = dict(issue=lambda n, timeout=None: record, issue_repository=lambda r: self.s["REPOSITORY"],
                       type_name=lambda r, n: "Requirement", status_ids=lambda s: ("p", "f", "o"),
                       project_item_id=lambda n: "i", read_back=lambda n, s: s,
                       gh=lambda *a, **k: calls.append(a) or {})
        with patch.dict(self.s["requirement_done"].__globals__, patches):
            with self.assertRaisesRegex(self.s["Failure"], "isn't ticked"):
                self.s["requirement_done"](7)
            record["body"] = crit["accept"](body, dict(criteria=[dict(number=1, verdict="satisfied", citation="f.py")]))[0]
            self.assertEqual(self.s["requirement_done"](7), 0)
            record["body"] = crit["tick"](body, 1, "qa-analyst", "e")
            with self.assertRaisesRegex(self.s["Failure"], "not by the acceptance review"):
                self.s["requirement_done"](7)
        self.assertEqual([c[:2] for c in calls], [("project", "item-edit"), ("issue", "close")])

