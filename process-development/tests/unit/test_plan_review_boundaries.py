import json
import os
import subprocess
import unittest
from unittest.mock import patch

from test_plan_review_commands import BRANCH, PLAN, PlanReviewHarness


def done(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class PlanReviewBoundaryTests(PlanReviewHarness):
    def patched(self, **values):
        return patch.dict(self.p["main"].__globals__, values)

    def test_tools_that_cannot_run_or_fail_are_exit_three_and_git_refusals_name_the_problem(self):
        run_tool, root, slug = self.p["run_tool"], self.p["repository_root"], self.p["repository_slug"]
        with patch("subprocess.run", side_effect=OSError("gone")):
            for call in (lambda: run_tool(["gh", "x"]), root, lambda: self.p["git_output"](".", "status")):
                with self.assertRaises(self.p["Refused"]) as caught:
                    call()
                self.assertEqual(caught.exception.code, 3)
        with patch("subprocess.run", return_value=done("", "boom\n", 1)):
            with self.assertRaisesRegex(self.p["Refused"], "gh api user failed: boom"):
                run_tool(["gh", "api", "user", "--jq"])
            with self.assertRaisesRegex(self.p["Refused"], "not in a git worktree"):
                root()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, b"", b"boom\n")):
            with self.assertRaisesRegex(self.p["Refused"], "git status failed: boom"):
                self.p["git_output"](".", "status")
        self.assertEqual(root(), str(self.root))
        self.assertEqual(slug(str(self.root)), "example/project")
        with self.assertRaisesRegex(self.p["Refused"], "has no repository.slug"):
            slug(str(self.root / "missing"))

    def test_the_default_ref_is_the_origin_head_or_main_and_nothing_else(self):
        ref = self.p["default_ref"]
        self.assertEqual(ref(str(self.root)), "refs/remotes/origin/main")
        self.git("update-ref", "refs/remotes/origin/trunk", "HEAD")
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        self.assertEqual(ref(str(self.root)), "refs/remotes/origin/trunk")
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/main")
        with self.assertRaisesRegex(self.p["Refused"], "cannot identify the default origin tracking ref"):
            ref(str(self.root))

    def test_the_issue_record_from_gh_must_hold_a_text_title_and_body(self):
        fetch = self.p["fetch_issue"]
        calls = []
        def tool(argv, cwd=None, input=None):
            calls.append(argv)
            return answer
        with self.patched(run_tool=tool):
            answer = json.dumps({"title": "T", "body": "B"})
            self.assertEqual(fetch(str(self.root), 3), ("T", "B"))
            self.assertEqual(calls[0][:5], ["gh", "issue", "view", "3", "--repo"])
            for answer in ("not json", json.dumps({"title": "T"}), json.dumps({"title": "T", "body": None}), "[]"):
                with self.subTest(answer=answer), self.assertRaises(self.p["Refused"]) as caught:
                    fetch(str(self.root), 3)
                self.assertEqual(caught.exception.code, 3)

    def test_the_needs_review_status_follows_the_project_override_else_the_default(self):
        status = self.p["needs_review_status"]
        self.assertEqual(status(str(self.root)), "Needs Review")
        for project, expected in (({"review": {"queue": {"needsReviewStatus": "Stuck"}}}, "Stuck"),
                                  ({"review": {"queue": {"needsReviewStatus": ""}}}, "Needs Review"),
                                  ({"review": []}, "Needs Review"), ({}, "Needs Review")):
            with self.subTest(project=project):
                (self.root / ".process/project.json").write_text(json.dumps(project))
                with patch("os.path.isfile", lambda path: False if str(path).endswith("config.json") else os.path.exists(path)):
                    self.assertEqual(status(str(self.root)), expected)
        self.assertEqual(status(str(self.root / "none")), "Needs Review")
        with patch.dict(os.environ, PLAN_REVIEW_SET_STATUS="/x/set"):
            self.assertEqual(self.p["status_command"](), "/x/set")
        with patch.dict(os.environ, PLAN_REVIEW_SET_STATUS=""):
            self.assertTrue(self.p["status_command"]().endswith("set-status.sh"))

    def test_escalation_comments_count_only_the_registered_authors_exact_marker_lines(self):
        marked = self.p["marked_comments"]
        marker = "<!-- plan-review-escalation: #3 -->"
        comments = [{"id": 1, "body": marker + "\ntext", "user": {"login": "Bot"}},
                    {"id": 2, "body": "reply\n" + marker, "user": {"login": "bot"}},
                    {"id": 3, "body": marker + "\r\nx", "user": {"login": "BOT"}},
                    {"id": 4, "body": marker, "user": {"login": "intruder"}},
                    {"id": 5, "body": marker, "user": None}, {"id": "6", "body": marker, "user": {"login": "bot"}}]
        text = "\n".join(json.dumps(c) for c in comments) + "\n\n"
        with self.patched(run_tool=lambda argv, **k: text):
            self.assertEqual([c["id"] for c in marked("example/project", 3, {"bot"})], [1, 3])
        for text in ("{", '{"id": 1}', "[1]"):
            with self.patched(run_tool=lambda argv, **k: text), self.assertRaisesRegex(self.p["Refused"], "unexpected answer"):
                marked("example/project", 3, {"bot"})
        order = self.p["escalation_order"]
        retired = {"body": "x rejection without an approval (limit 5).\n\nLatest unresolved feedback, on version 4:\n"}
        current = {"body": marker + "\nplan-review stopped\n\nLatest unresolved feedback, on version 4:\n\n> x\n"}
        self.assertEqual((order(retired), order(current), order({"body": "none"})), ((4, False), (4, True), (0, True)))
        text = self.p["escalation_text"](3, 2, {"version": 2}, {"text": "line one\n\nline two\n"})
        self.assertTrue(text.startswith(marker + "\n"))
        self.assertIn("2 rejected plans since the last approval (limit 2)", text)
        self.assertTrue(text.endswith("on version 2:\n\n> line one\n>\n> line two\n"))

    def test_comments_are_deleted_and_a_comment_already_gone_counts_as_deleted(self):
        delete = self.p["delete_comment"]
        with patch("subprocess.run", return_value=done()) as run:
            delete("example/project", 9)
        self.assertEqual(run.call_args.args[0][-1], "repos/example/project/issues/comments/9")
        with patch("subprocess.run", return_value=done("", "gh: Not Found (HTTP 404)", 1)):
            delete("example/project", 9)
        with patch("subprocess.run", return_value=done("", "server error", 1)), \
                self.assertRaisesRegex(self.p["Refused"], "DELETE failed: server error"):
            delete("example/project", 9)
        with patch("subprocess.run", side_effect=OSError("x")), self.assertRaises(self.p["Refused"]):
            delete("example/project", 9)
        with self.patched(run_tool=lambda argv, **k: " \n"), self.assertRaisesRegex(self.p["Refused"], "no authenticated login"):
            self.p["authenticated_login"]()

    def test_an_escalation_removes_older_duplicates_and_refuses_unregistered_accounts(self):
        marker = "<!-- plan-review-escalation: #3 -->"
        self.verdicts[:] = ["VERDICT: REJECTED\nfirst\n", "VERDICT: REJECTED\nsecond\n"]
        self.main("submit", "3", self.plan())
        self.comments[:] = [{"id": 7, "body": marker + "\nold\n\nLatest unresolved feedback, on version 1:\n", "user": {"login": "Bot"}},
                            {"id": 8, "body": marker + "\nold\n\nLatest unresolved feedback, on version 1:\n", "user": {"login": "Bot"}}]
        deleted = []
        with self.patched(delete_comment=lambda slug, ident: deleted.append(ident)):
            code, _, err = self.main("revise", "3", self.plan(PLAN.replace("copying", "caching")))
        self.assertEqual(code, 5)
        self.assertEqual(sorted(deleted + [c["id"] for c in self.comments if c["body"].startswith(marker + "\nplan-review")]),
                         [7, 8, 100 + 2])
        self.assertEqual(len(deleted), 2)
        original = self.tool
        with self.patched(run_tool=lambda argv, **k: "stranger\n" if argv[:3] == ["gh", "api", "user"] else original(argv, **k)):
            code, _, err = self.main("revise", "3", self.plan(PLAN.replace("copying", "again")))
        self.assertEqual(code, 2)
        self.assertIn("authenticated account is not a registered escalation author", err)
        self.assertEqual(len(self.record()["versions"]), 2)
