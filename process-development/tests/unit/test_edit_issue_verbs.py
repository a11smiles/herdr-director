import contextlib
import io
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


class EditIssueVerbTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.w = runpy.run_path(str(SCRIPTS / "edit_issue.py"))
        self.st = self.w["set_status"]
        self.Failure = self.st.Failure
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.calls = []
        self.api = []
        self.listing = []
        for change in (patch.object(self.st, "REPOSITORY", "org/project"),
                       patch.object(self.st, "gh", self.fake_gh),
                       patch.object(self.st, "api_listing", lambda path: (self.calls.append(("list", path)),
                                                                           self.listing)[1])):
            change.start()
            self.addCleanup(change.stop)

    def fake_gh(self, *args, parse=True, **kwargs):
        self.calls.append(args)
        if args[0] == "api":
            return self.api.pop(0) if len(self.api) > 1 else self.api[0]
        return None

    def main(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if stdin is None:
                code = self.w["main"](list(argv))
            else:
                with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin), encoding="utf-8")):
                    code = self.w["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_valid_accepts_only_each_verbs_documented_shape(self):
        valid = self.w["valid"]
        good = [["body", "1", "f"], ["scope", "1", "-"], ["comment", "1", "f"], ["label", "1", "add", "bug"],
                ["label", "1", "remove", "x"], ["sub-issue", "1", "2"], ["blocked-by", "1", "2"],
                ["unblock", "1", "2"], ["close", "1"], ["reopen", "9"], ["milestone", "1", "none"],
                ["iteration", "1", "Sprint"], ["status", "1", "Done"]]
        bad = [["nope"], ["body", "1"], ["body", "0", "f"], ["body", "01", "f"], ["close", "x"], ["label", "1", "set", "x"],
               ["label", "1", "add", " "], ["sub-issue", "1", "b"], ["milestone", "1", " "], ["status", "1", ""],
               ["close", "1", "2"], ["unblock", "1", "0"]]
        for args in good:
            with self.subTest(args=args):
                self.assertTrue(valid(args))
        for args in bad:
            with self.subTest(args=args):
                self.assertFalse(valid(args))

    def test_body_and_comment_write_through_a_file_or_stdin_and_verify_the_readback(self):
        path = self.tmp / "text.md"
        path.write_text("hello\r\nworld  \n")
        self.api = [{"body": "hello\nworld"}]
        self.assertEqual(self.main("body", "7", str(path)), (0, "#7 body: updated\n", ""))
        self.assertEqual(self.calls[0], ("issue", "edit", "7", "--repo", "org/project", "--body-file", str(path)))
        self.assertEqual(self.calls[1], ("api", "repos/org/project/issues/7"))
        self.calls.clear()
        self.assertEqual(self.main("body", "7", "-", stdin=b"from stdin")[0], 3)
        self.api = [{"body": "zzz"}]
        self.assertIn("body read back differs", self.main("body", "7", str(path))[2])
        self.assertIn("--body-file", self.calls[0])
        self.assertNotEqual(self.calls[0][-1], "-")
        self.api = [{"body": None}]
        path.write_text("")
        self.assertEqual(self.main("body", "7", str(path))[0], 0)
        self.listing = [{"body": "first"}, {"body": "the note\r\n"}]
        path.write_text("the note\n")
        self.assertEqual(self.main("comment", "7", str(path)), (0, "#7 comment: added\n", ""))
        self.assertEqual(self.calls[-1], ("list", "repos/org/project/issues/7/comments"))
        self.listing = [{"body": "other"}]
        code, out, err = self.main("comment", "7", str(path))
        self.assertEqual((code, out), (3, ""))
        self.assertIn("last comment read back differs", err)
        self.listing = []
        self.assertEqual(self.main("comment", "7", str(path))[0], 3)
        for text, expected in ((b"  \n", "edit-issue: the comment is blank\n"),):
            before = len(self.calls)
            self.assertEqual(self.main("comment", "7", "-", stdin=text), (1, "", expected))
            self.assertEqual(len(self.calls), before)
        code, out, err = self.main("body", "7", str(self.tmp / "missing"))
        self.assertEqual(code, 1)
        self.assertIn("can't read", err)
        bad = self.tmp / "bad"
        bad.write_bytes(b"\xff")
        self.assertEqual(self.main("comment", "7", str(bad))[0], 1)

    def test_label_state_and_milestone_edits_check_what_github_reports_back(self):
        self.api = [{"labels": [{"name": "bug"}]}]
        self.assertEqual(self.main("label", "3", "add", "bug"), (0, "#3 label bug: added\n", ""))
        self.assertIn("--add-label", self.calls[0])
        self.assertEqual(self.main("label", "3", "remove", "bug")[0], 3)
        self.assertEqual(self.main("label", "3", "remove", "other"), (0, "#3 label other: removed\n", ""))
        self.assertEqual(self.main("label", "3", "add", "other")[0], 3)
        self.api = [{"state": "closed"}]
        self.assertEqual(self.main("close", "3"), (0, "#3 state: closed\n", ""))
        self.assertEqual(self.main("reopen", "3")[0], 3)
        self.assertEqual(self.calls[-2][:3], ("issue", "reopen", "3"))
        self.listing = [{"title": "v1", "state": "open"}, {"title": "v0", "state": "closed"}]
        self.api = [{"milestone": {"title": "v1"}}]
        self.assertEqual(self.main("milestone", "3", "v1"), (0, "#3 milestone: v1\n", ""))
        self.assertIn(("issue", "edit", "3", "--repo", "org/project", "--milestone", "v1"), self.calls)
        code, out, err = self.main("milestone", "3", "v0")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "edit-issue: v0 is not an open milestone of org/project\n")
        self.api = [{"milestone": None}]
        self.assertEqual(self.main("milestone", "3", "none"), (0, "#3 milestone: none\n", ""))
        self.assertIn("--remove-milestone", self.calls[-2])
        self.api = [{"milestone": {"title": "v1"}}]
        self.assertEqual(self.main("milestone", "3", "none")[0], 3)

    def test_main_refuses_bad_usage_self_links_and_unexpected_gh_output(self):
        code, out, err = self.main()
        self.assertEqual((code, out, err), (1, "", self.w["USAGE"] + "\n"))
        self.assertEqual(self.main("close", "x")[0], 1)
        for verb in ("sub-issue", "blocked-by"):
            with self.subTest(verb=verb):
                self.assertEqual(self.main(verb, "4", "4"), (2, "", "edit-issue: can't link #4 to itself\n"))
        self.assertEqual(self.calls, [])
        self.api = [{}]
        code, out, err = self.main("close", "3")
        self.assertEqual((code, out), (3, ""))
        self.assertIn("edit-issue: unexpected gh output", err)
        with patch.dict(self.w["main"].__globals__["set_status"].__dict__, {"main": lambda rest: ("status", rest)}):
            self.assertEqual(self.w["main"](["status", "4", "Done"]), ("status", ["4", "Done"]))
        self.assertEqual(self.w["same_text"]("a\r\nb ", "a\nb"), True)
        self.assertEqual(self.w["issue_path"](5), "repos/org/project/issues/5")
