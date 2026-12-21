import os
import subprocess
import unittest
from unittest.mock import patch

from test_set_status_project import load, project

HEAD, OTHER, THIRD = "a" * 40, "b" * 40, "c" * 40


from launched import past_interpreter  # noqa: E402


def process(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class SetStatusDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.s = load(project())
        self.Failure = self.s["Failure"]

    def patch_globals(self, **values):
        return patch.dict(self.s["gh"].__globals__, values)

    def test_heads_are_full_commit_shas_read_from_gh_and_from_the_local_work_tree(self):
        pushed, local, checked = self.s["pushed_head"], self.s["local_head"], self.s["checked_pr"]
        with self.patch_globals(gh=lambda *a, **k: {"headRefOid": HEAD}):
            self.assertEqual(pushed(5), HEAD)
        for value in ("abc", 5, HEAD.upper()):
            with self.subTest(value=value), self.patch_globals(gh=lambda *a, **k: {"headRefOid": value}), \
                    self.assertRaises(TypeError):
                pushed(5)
        with patch("subprocess.run", return_value=process(HEAD + "\n")):
            self.assertEqual(local(), HEAD)
        with patch("subprocess.run", return_value=process("", "", 1)), self.assertRaisesRegex(self.Failure, "no HEAD commit"):
            local()
        with patch("subprocess.run", side_effect=OSError("gone")), self.assertRaisesRegex(self.Failure, "can't run git"):
            local()
        self.assertEqual(checked(4), 4)
        for value in (0, True, "4", None):
            with self.subTest(value=value), self.assertRaises(self.Failure):
                checked(value)

    def test_a_pr_without_a_lane_line_gets_the_task_lane_unless_its_body_changed_meanwhile(self):
        refusal = self.s["lane_refusal"]
        edits = []
        def gh(*args, **kwargs):
            if args[:2] == ("pr", "view"):
                return {"body": bodies.pop(0)}
            edits.append(open(args[args.index("--body-file") + 1]).read())
            return b""
        with self.patch_globals(gh=gh, issue=lambda n: {"body": "- Lane: Standard\n"}):
            bodies = ["Has it\n- Lane: Fast"]
            self.assertIsNone(refusal(3, 8))
            self.assertEqual(edits, [])
            bodies = ["No lane\n", "No lane\n"]
            self.assertIsNone(refusal(3, 8))
            self.assertEqual(edits, ["No lane\n\nLane: Standard\n"])
            bodies = ["No lane", "Edited"]
            with self.assertRaisesRegex(self.Failure, "changed while set-status ran"):
                refusal(3, 8)
        with self.patch_globals(gh=lambda *a, **k: {"body": None}, issue=lambda n: {"body": None}):
            self.assertIn("Refused: #3 can't be Complete: PR #8's body has no Lane: line", refusal(3, 8))

    def delivery(self, check, heads, local=HEAD):
        heads = list(heads)
        runner = lambda argv, **kw: check
        with self.patch_globals(pushed_head=lambda pr: heads.pop(0), local_head=lambda: local), \
                patch("subprocess.run", runner):
            return self.s["delivery_gaps"](5)

    def test_delivery_gaps_name_each_problem_and_demand_the_exact_pass_line(self):
        passed = lambda head: "PR #5: no delivery problems found (head %s)\n" % head
        self.assertEqual(self.delivery(process(passed(HEAD)), [HEAD, HEAD]), [])
        self.assertEqual(self.delivery(process("exempt (approved https://x/y): commit abcdef12 has no Refs #3 line\n"
                                              + passed(HEAD)), [HEAD, HEAD]), [])
        self.assertEqual(self.delivery(process("bad one\nexempt (approved https://x/y): commit abcdef12 has no Refs #3 line\n", "", 2), [HEAD, HEAD]),
                         ["- PR #5: bad one"])
        gaps = self.delivery(process(passed(HEAD)), [HEAD, THIRD], local=OTHER)
        self.assertEqual(gaps[0], "- PR #5: the local head %s isn't the pushed head %s" % (OTHER, HEAD))
        self.assertIn("the pushed head moved to %s while delivery-check ran" % THIRD, gaps[1])
        moved = self.delivery(process(passed(THIRD)), [HEAD, THIRD], local=HEAD)
        self.assertEqual(moved, ["- PR #5: the pushed head moved to %s while delivery-check ran; the local head is %s"
                                 % (THIRD, HEAD)])

    def test_delivery_check_that_could_not_check_the_pr_is_a_failure_not_a_gap(self):
        passed = "PR #5: no delivery problems found (head %s)\n" % HEAD
        for check, expected in ((process("", "boom", 4), "failed \\(exit 4\\): boom"),
                                (process("", "", 2), "no error text"), (process("only\n", "stderr text", 2), "stderr text"),
                                (process("", "", 0), "no output"), (process("junk\n" + passed, "", 0), "didn't check the PR \\(exit 0\\)"),
                                (process(passed, "warn", 0), "warn"), (process(passed.rstrip("\n"), "", 0), "exit 0")):
            with self.subTest(stdout=check.stdout, stderr=check.stderr):
                with self.assertRaisesRegex(self.Failure, expected):
                    self.delivery(check, [HEAD, HEAD])
        with self.patch_globals(pushed_head=lambda pr: HEAD, local_head=lambda: HEAD), \
                patch("subprocess.run", side_effect=OSError("denied")), self.assertRaisesRegex(self.Failure, "can't run delivery-check"):
            self.s["delivery_gaps"](5)

    def review_page(self, head=HEAD, threads=(), more=False, cursor=None, reviewed=HEAD):
        reviews = [] if reviewed is None else [{"commit": {"oid": reviewed} if reviewed else None}]
        return {"headRefOid": head, "reviewThreads": {"pageInfo": {"hasNextPage": more, "endCursor": cursor}, "nodes": list(threads)},
                "reviews": {"nodes": reviews}}

    def test_review_gaps_list_unresolved_threads_over_every_page_and_a_missing_review_of_the_head(self):
        gaps = self.s["review_gaps"]
        thread = lambda resolved, path="f.py", line=None, original=None: {"isResolved": resolved, "path": path, "line": line,
                                                                       "originalLine": original}
        seen = []
        def gh(*args, **kwargs):
            seen.append(args)
            if any(a.startswith("after=") for a in args):
                return {"data": {"repository": {"pr7": {"reviewThreads": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                                                          "nodes": [thread(False, "g.py", None, 4)]}}}}}
            return {"data": {"repository": {
                "pr7": self.review_page(threads=[thread(True), thread(False, "f.py", 3), thread(False, "file.bin")], more=True, cursor="c1"),
                "pr8": self.review_page(reviewed=OTHER), "pr9": self.review_page(reviewed=None)}}}
        with self.patch_globals(gh=gh):
            self.assertEqual(gaps([]), [])
            self.assertEqual(gaps([7, 8, 9]), [
                "- PR #7: unresolved review thread at f.py:3", "- PR #7: unresolved review thread at file.bin",
                "- PR #7: unresolved review thread at g.py:4",
                "- PR #8: no copilot review on head " + HEAD, "- PR #9: no copilot review on head " + HEAD])
        self.assertEqual(len(seen), 2)
        self.assertIn("reviewer=copilot", seen[0])
        reviewerless = load(project(review=None))
        with self.assertRaisesRegex(reviewerless["Failure"], "codeReviewer"):
            reviewerless["review_gaps"]([1])

    def test_review_gaps_refuse_a_repeated_cursor_and_replies_of_the_wrong_shape(self):
        gaps, threads = self.s["review_gaps"], self.s["review_threads"]
        def with_first(page):
            return lambda *a, **k: {"data": {"repository": {"pr7": page, "pr7again": page}}}
        looping = self.review_page(more=True, cursor="c1")
        with self.patch_globals(gh=lambda *a, **k: {"data": {"repository": {"pr7": looping}}}), \
                self.assertRaisesRegex(self.Failure, "cursor c1 twice"):
            gaps([7])
        page = self.review_page(threads=[{"isResolved": "no", "path": "x", "line": 1, "originalLine": 1}])
        with self.patch_globals(gh=lambda *a, **k: {"data": {"repository": {"pr7": page}}}), self.assertRaises(TypeError):
            gaps([7])
        for value in ({"nodes": "x", "pageInfo": {"hasNextPage": False}}, {"nodes": [], "pageInfo": {"hasNextPage": 1}},
                      {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": ""}}):
            with self.subTest(value=value), self.assertRaises(TypeError):
                threads(value, 7)
        self.assertEqual(threads({"nodes": [1], "pageInfo": {"hasNextPage": True, "endCursor": "z"}}, 7), ([1], "z"))
        self.assertEqual(self.s["review_query"]([1, 2], "f", "$x: String!"),
                         "query ReviewGate($owner: String!, $name: String!, $x: String!) { repository(owner: $owner, name: $name) "
                         "{ pr1: pullRequest(number: 1) { f } pr2: pullRequest(number: 2) { f } } }")

    def test_pr_metadata_is_written_then_validated_with_its_failure_lines(self):
        written, failures = self.s["metadata_written"], self.s["metadata_failures"]
        with patch("subprocess.run", return_value=process("", "", 0)) as run:
            self.assertTrue(written(5))
        self.assertEqual(past_interpreter(run.call_args.args[0])[1:], ["5", "--write"])
        for result, expected in ((process(code=1), False), (OSError("x"), False)):
            with self.subTest(result=result), patch("subprocess.run", **{"side_effect" if isinstance(result, Exception) else "return_value": result}):
                self.assertIs(written(5), expected)
        for result, expected in ((process("fine\n", code=0), ([], 0)), (process("- lane too low\nnote\n- risk\n", code=1), (["- lane too low", "- risk"], 1)),
                                 (process("note\n", code=1), (None, 1)), (process("- x\n", code=3), (None, 3)),
                                 (OSError("x"), (None, None))):
            with self.subTest(result=result), patch("subprocess.run", **{"side_effect" if isinstance(result, Exception) else "return_value": result}):
                self.assertEqual(failures(5), expected)

    def test_exemption_reports_are_recognised_in_full_only(self):
        report = self.s["exemption_report"]
        entry = "commit 0123abcd has no Refs #4 line"
        for line in ("exempt (approved https://github.com/a/b/issues/1#c): " + entry,
                     "unused exemption (https://x.y/z): commit 0123abcd has no Lane: Fast line",
                     "ignored exemption https://x.y/z by bob: not posted by alice",
                     "refused exemption https://x.y/z by bob: no quote", "refused exemption entry (https://x.y/z): reason"):
            with self.subTest(line=line):
                self.assertTrue(report(line))
        for line in ("exempt (approved https://x.y/z): " + entry + " extra", "problem", ""):
            with self.subTest(line=line):
                self.assertFalse(report(line))
