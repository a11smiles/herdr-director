import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
SLUG = "example/project"


class DeliveryCheckCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        project = self.tmp / "project/.process"
        project.mkdir(parents=True)
        (project / "project.json").write_text(json.dumps({"repository": {"slug": SLUG}}))
        with patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(self.tmp / "project")), \
                patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            sys.modules.pop("set_status", None)  # an earlier test's import would carry another project
            self.delivery = runpy.run_path(str(SCRIPTS / "delivery_check.py"))
        self.status = self.delivery["set_status"]
        self.addCleanup(self.status.ISSUES.clear)

    def git(self, *args, cwd=None):
        env = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.test",
                   GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.test")
        done = subprocess.run(["git", *args], cwd=cwd or self.repo, env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def commit(self, message, files):
        for name, content in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def make_repo(self):
        """main: c0 - m1; pr: c0 - r1 (red) - g1 (green) - x - merge of main."""
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        meta = "\n\nLane: Standard\nRefs #5"
        self.c0 = self.commit("base", {"base.txt": "base\n", ".process/project.json": json.dumps({"productOwnerLogin": "owner"})})
        self.git("checkout", "-q", "-b", "pr")
        self.r1 = self.commit("red" + meta, {"src/stub.py": "VALUE = 0\n", "tests/test_x.py": "t\n"})
        self.g1 = self.commit("green" + meta, {"src/stub.py": "VALUE = 1\n"})
        self.x = self.commit("bare\n\nFixes #9", {"z.txt": "z\n"})
        self.git("checkout", "-q", "main")
        self.m1 = self.commit("main work", {"m.txt": "main\n"})
        self.git("checkout", "-q", "pr")
        self.git("merge", "-q", "--no-ff", "-m", "Merge branch 'main' into pr", "main")
        self.head = self.git("rev-parse", "HEAD")
        self.merge = self.head
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)


class DeliveryTextTests(DeliveryCheckCase):
    def test_body_commit_and_type_rules_name_each_problem(self):
        d, head = self.delivery, "a" * 40
        self.assertEqual(d["plain"]("a\x00b c\x9fd"), "a b c d")
        self.assertEqual(d["head_problems"]("Head: `%s`\n- Head: %s" % (head[:8], "b" * 8), head),
                         ["the body's Head: %s isn't the PR head %s" % ("b" * 8, head)])
        self.assertEqual(d["head_problems"]("nothing", head), ["the body has no Head: <sha> line"])
        body = "see /Users/me/x and file:///tmp/y\nCloses #5\nLane: Light\n"
        self.assertEqual(d["text_problems"](5, "Standard", 3, body), [
            "the body holds a local path: /Users/me/x", "the body holds a local path: /tmp/y",
            "the body has no Lane: Standard line", "the body has no Refs #3 line"])
        self.assertEqual(d["text_problems"](5, "Standard", None, "Closes #5\nLane: Standard\n"), [])
        self.assertIn("the body has 0 closing keywords for #5", d["text_problems"](5, "Standard", None, "Lane: Standard")[0])
        commit = {"oid": "f" * 40, "message": "x\n\nCloses #5\nLane: Light"}
        self.assertEqual(d["commit_problems"](5, "Standard", commit), [
            "commit ffffffff has no Lane: Standard line", "commit ffffffff has no Refs #5 line",
            "commit ffffffff holds a closing keyword; use Refs #5"])
        self.assertEqual(d["commit_problems"](5, "Standard", commit, fields=False),
                         ["commit ffffffff holds a closing keyword; use Refs #5"])
        self.assertEqual(d["refs_numbers"]("Refs #3\n```\nRefs #4\n```\n    Refs #5\n- Refs #6\nRefs #3"), [3, 6, 3])
        pr = {"number": 8, "body": "Closes #5\nCloses other/repo#6\n", "closingIssuesReferences": []}
        self.assertEqual([m.group(0) for m in d["closing_keywords"](pr["body"])], ["Closes #5", "Closes other/repo#6"])
        self.assertEqual(d["closing_targets"](pr), [5])
        ref = {"number": 5, "repository": {"owner": {"login": "Example"}, "name": "Project"}}
        self.assertEqual(d["closing_targets"](dict(pr, body="Closes #5", closingIssuesReferences=[ref])), [5])
        self.assertEqual(d["closed_task"](dict(pr, body="", closingIssuesReferences=[ref])), 5)
        foreign = dict(ref, repository={"owner": {"login": "other"}, "name": "x"})
        self.assertIsNone(d["closed_task"](dict(pr, closingIssuesReferences=[foreign])))
        self.assertEqual(d["closed_task"](dict(pr, body="Closes #5")), 5)
        self.assertIsNone(d["closed_task"](dict(pr, body="Closes #5\nCloses #6")))
        self.assertIsNone(d["closed_task"](dict(pr, body="Closes other/repo#5")))
        self.assertEqual(d["parent_number"]({"parent_issue_url": None}), None)
        self.assertEqual(d["parent_number"]({"parent_issue_url": "https://api.github.com/repos/%s/issues/3" % SLUG}), 3)
        with self.assertRaises(self.status.Failure):
            d["parent_number"]({"number": 5, "parent_issue_url": "https://api.github.com/repos/o/r/issues/3"})
        for record, message in (({}, "has no type"), ({"type": 3}, "isn't an issue type"),
                                ({"type": {"name": 3}}, "isn't an issue type")):
            with self.assertRaises(self.status.Failure) as raised:
                d["type_of"](5, record)
            self.assertIn(message, str(raised.exception))
        self.assertIsNone(d["type_of"](5, {"type": None}))
        self.assertIsNone(d["task_type_refusal"](5, {"type": {"name": "Task"}}))
        self.assertIn("#5 has no issue type; PRs are opened only against Tasks", d["task_type_refusal"](5, {"type": None}))
        self.assertIn("#5 is a Bug; PRs are opened only against Tasks: open the PR against a Task under the Bug",
                      d["task_type_refusal"](5, {"type": {"name": "Bug"}}))
        self.assertIn("is a Odd Type; PRs are opened only against Tasks: open the PR against a Task under the Odd Type",
                      d["task_type_refusal"](5, {"type": {"name": "Odd\nType"}}))

    def test_a_red_run_is_refused_for_build_import_and_ambiguous_traceback_evidence(self):
        not_red = self.delivery["not_red"]
        tb = "Traceback (most recent call last):\n  File \"t.py\", line 3, in test\n"
        cases = [
            ("FAIL: test_a\nAssertionError: 1 != 2\n", []),
            ("ImportError: no module\nNameError: x\nAttributeError: y\nImportError: again", ["ImportError", "NameError", "AttributeError"]),
            (tb + "ModuleNotFoundError: no module named x\n", ["ModuleNotFoundError"]),
            ("Build FAILED.\n", ["Build FAILED"]),
            ("src/a.cs(12,5): error CS1002: ; expected\n  lib.ts : error TS2304: nope\n", None),
            ("AssertionError: the text said\nAttributeError: quoted\n", []),
            ("AssertionError: boom\n" + tb + "AttributeError: real\n", ["AttributeError"]),
            ("AssertionError: boom\n" + tb + "AssertionError: second\n=====\nERROR: other\n" + tb + "NameError: n\n", ["NameError"]),
            ("AssertionError: x\n" + tb + "AssertionError: y\n" + tb + "AttributeError: z\n", []),
            ("AssertionError: x\n" + tb + "AssertionError: y\nDuring handling of the above exception, another exception occurred:\n"
             + tb + "NameError: z\n", ["ambiguous red failure evidence"]),
            (tb + "  something indented\nplain text\nImportError: late\n", ["ImportError"]),
        ]
        for output, expected in cases:
            if expected is None:
                self.assertEqual(not_red(output), ["error CS1002", "error TS2304"])
                continue
            with self.subTest(output=output):
                self.assertEqual(not_red(output), expected)

    def test_exemption_comments_are_parsed_and_applied_only_for_the_owner_and_exact_entries(self):
        d = self.delivery
        entry = "commit 1234abcd has no Refs #5 line"
        body = ("### Product-owner delivery exemption\r\n\r\n```\r\n%s\r\n\r\n```\r\n**Wiki entry:** https://x.test/w\r\n"
                "\"approved\", received by 10:30:00 EST\r\nhttps://github.com/example/project/issues/1#c\r\n" % entry)
        self.assertEqual(d["parse_exemption"](body), ([entry], []))
        self.assertEqual(d["parse_exemption"]("### Product-owner delivery exemption\n```\nunclosed\n"),
                         ([], ["exempt lines", "quote", "link"]))
        self.assertIsNone(d["parse_exemption"]("hello"))
        self.assertIsNone(d["split_exemption"]("hello"))
        self.assertEqual(d["wiki_links"](body), ["https://x.test/w"])
        self.assertEqual(d["wiki_links"](body.replace("EST\r", "EST\r").replace("**Wiki entry:** ", "**Wiki entry:**  "),
                                         exact=True), [])
        self.assertEqual(d["wiki_links"]("hello"), [])
        self.assertEqual(d["question_entries"]("x\n```\na\n\nb\n```\n"), ["a", "b"])
        self.assertEqual(d["question_entries"](None), [])
        self.assertEqual(d["parse_answer"]("approved\n"), ("approved", None))
        self.assertEqual(d["parse_answer"]("approved:\none\ntwo"), ("approved:", ["one", "two"]))
        self.assertIsNone(d["parse_answer"]("approved: yes"))
        self.assertIsNone(d["parse_answer"](None))
        key = d["problem_key"](["b", "a"])
        self.assertEqual(key, d["problem_key"](["a", "b"]))
        marker = d["drop_marker"]("c" * 40, "train-1", ["a", "b"])
        self.assertEqual(marker, "<!-- verify-train head=%s train=train-1 problems=%s -->" % ("c" * 40, key))
        self.assertEqual(d["read_drop_markers"]("x\n" + marker + "\n" + marker + " trailing\n"), [("c" * 40, "train-1", key)])
        self.assertEqual(d["read_drop_markers"](None), [])
        head = "d" * 40
        for line, expected in (("PR #4: no delivery problems found (head %s)" % head, head),
                               ("the body's Head: abc isn't the PR head %s" % head, head),
                               ("the body names abc, which isn't an ancestor of the head %s" % head, head),
                               ("the PR head %s is reachable from main's head, so PR #4 has no commits of its own to check" % head, head),
                               ("something else", None)):
            self.assertEqual(d["report_head"](line), expected)
        url = "https://x.test/c1"
        self.assertEqual(d["parse_report_line"]("exempt (approved %s): %s" % (url, entry)), ("exempt", url, entry))
        self.assertEqual(d["parse_report_line"]("unused exemption (%s): %s" % (url, entry)), ("unused", url, entry))
        self.assertEqual(d["parse_report_line"]("ignored exemption %s by bob: not owner" % url), ("ignored", url, "bob: not owner"))
        self.assertIsNone(d["parse_report_line"]("random"))
        ambiguous = d["AmbiguousRefusal"](url, entry)
        self.assertEqual(d["parse_report_line"](ambiguous), ("refused", url, entry))
        self.assertEqual(d["refusal_details"](ambiguous), (url, entry, "refused entry: ambiguous commit"))
        self.assertEqual(d["refusal_details"]("refused exemption entry (%s): %s" % (url, entry)),
                         (url, entry, "refused entry"))
        self.assertEqual(d["refusal_details"]("ignored exemption %s by bob: not posted by owner" % url),
                         (url, None, "not posted by owner"))
        self.assertIsNone(d["refusal_details"]("exempt (approved %s): %s" % (url, entry)))
        self.assertIsNone(d["refusal_details"]("random"))
        whole = d["RefusedComment"](url, "owner", "quote", [entry])
        self.assertEqual(str(whole), "refused exemption %s by owner: no quote" % url)
        self.assertEqual(d["whole_comment_notes"]([whole, "x"], ["other"], set()), [whole])
        self.assertEqual(d["whole_comment_notes"]([whole], [entry], set()), [])
        self.assertEqual(d["whole_comment_notes"]([whole], [], {url}), [])

        def comment(text, login="owner", url=url):
            return {"body": text, "html_url": url, "user": {"login": login} if login else None}

        good = ("### Product-owner delivery exemption\n```\n%s\n1234abcd has no\nnot an entry\ncommit 1234abcd has no Lane: Standard line\n```\n"
                "\"ok\" received by 09:00:00 EST\nhttps://x.test/source\n" % entry)
        oid = "1234abcd" + "0" * 32
        problems = [(entry, oid), ("body problem", None), ("commit 1234abcd has no Lane: Standard line", oid), (entry, oid)]
        lines, failing = d["exemption_report"](problems, [oid], [comment("chat"), comment(good), comment(good, "eve", "https://x.test/c2")], "owner")
        self.assertTrue(failing)
        self.assertEqual(lines, [
            "ignored exemption https://x.test/c2 by eve: not posted by owner",
            "refused exemption entry (%s): 1234abcd has no" % url, "refused exemption entry (%s): not an entry" % url,
            "exempt (approved %s): %s" % (url, entry), "body problem",
            "exempt (approved %s): commit 1234abcd has no Lane: Standard line" % url, entry])
        lines, failing = d["exemption_report"]([(entry, oid)], [oid, "1234abcd" + "1" * 32], [comment(good)], "owner")
        self.assertTrue(failing)
        self.assertTrue(any(isinstance(line, d["AmbiguousRefusal"]) for line in lines))
        lines, failing = d["exemption_report"]([], [oid], [comment(good), comment(good, None, "https://x.test/c3")], None)
        self.assertEqual((failing, len(lines)), (False, 2))
        self.assertIn("names no productOwnerLogin", lines[0])
        lines, _ = d["exemption_report"]([("p", None)], [oid], [comment("### Product-owner delivery exemption\n")], "owner")
        self.assertEqual(lines, ["refused exemption %s by owner: no exempt lines" % url,
                                 "refused exemption %s by owner: no quote" % url,
                                 "refused exemption %s by owner: no link" % url, "p"])
        lines, _ = d["exemption_report"]([], [oid], [comment(good)], "owner")
        self.assertEqual([line for line in lines if line.startswith("unused")],
                         ["unused exemption (%s): %s" % (url, entry),
                          "unused exemption (%s): commit 1234abcd has no Lane: Standard line" % url])


class DeliveryGitTests(DeliveryCheckCase):
    def setUp(self):
        super().setUp()
        self.make_repo()

    def test_commits_are_found_ordered_and_matched_to_main_by_patch(self):
        d = self.delivery
        self.assertTrue(d["is_commit"](self.head))
        self.assertFalse(d["is_commit"]("0" * 40))
        self.assertTrue(d["is_ancestor"](self.r1, self.head))
        self.assertFalse(d["is_ancestor"](self.m1 + "", self.r1))
        with self.assertRaises(self.status.Failure) as failure:
            d["is_ancestor"]("0" * 40, self.head)
        self.assertIn("git merge-base failed (exit 128)", str(failure.exception))
        self.assertTrue(d["main_merge"](self.merge, self.merge))
        self.assertFalse(d["main_merge"](self.r1, self.head))
        self.assertEqual(
            d["sha_problems"]("%s %s %s 1234567 abcdef0 %s" % (self.r1, self.m1, self.merge, self.r1), self.r1, self.merge),
            ["the body names %s, which isn't an ancestor of the head %s" % (self.m1, self.r1),
             "the body names abcdef0, which isn't a commit in this repository"])
        self.assertEqual(d["sha_problems"]("%s 1234567 deadbee" % self.r1[:12], self.head, self.m1),
                         ["the body names deadbee, which isn't a commit in this repository"])
        self.assertEqual(d["sha_problems"](self.g1[:10], self.r1, self.m1),
                         ["the body names %s, which isn't an ancestor of the head %s" % (self.g1[:10], self.r1)])

    def test_the_tree_of_the_head_or_of_a_commit_before_it_may_be_cited_and_another_tree_may_not(self):
        d = self.delivery
        tree = lambda commit: self.git("rev-parse", commit + "^{tree}").strip()
        own, earlier, foreign = tree(self.head), tree(self.r1), tree(self.g1)
        self.assertNotIn(foreign, (own, earlier))
        self.assertEqual(d["sha_problems"]("Both trees are %s; before it %s." % (own, earlier[:12]), self.head, self.m1), [])
        self.assertEqual(d["sha_problems"]("tree %s" % foreign, self.r1, self.m1),
                         ["the body names %s, which isn't a commit in this repository" % foreign])
        # An id of a Governor ruling recorded for the Task is no commit and is no fault; another token still is.
        with patch.dict(os.environ, {"PROCESS_RECORDED_IDS": "1494f61f05eb,8364a526e701"}):
            self.assertEqual(d["sha_problems"]("ruling 1494f61f and 8364a526", self.head, self.m1), [])
            self.assertEqual(d["sha_problems"]("ruling 1494f6", self.head, self.m1), [])  # six digits is no SHA at all
            self.assertEqual(d["sha_problems"]("ruling 1494f61", self.head, self.m1), [])
            self.assertEqual(len(d["sha_problems"]("ruling deadbee1", self.head, self.m1)), 1)
        own = d["own_commits"](self.head, self.m1)
        self.assertEqual([c["oid"] for c in own], [self.r1, self.g1, self.x, self.merge])
        self.assertTrue(own[0]["message"].startswith("red\n\nLane: Standard"))
        with self.assertRaises(self.status.Failure):
            d["own_commits"](self.head, "0" * 40)
        self.assertTrue(d["main_update"](self.merge, self.m1))
        self.assertFalse(d["main_update"](self.x, self.m1))
        self.assertEqual(d["changed_files"](self.r1), ["src/stub.py", "tests/test_x.py"])
        with self.assertRaises(self.status.Failure):
            d["changed_files"]("0" * 40)
        ids = d["patch_ids"]("-n", "1", self.g1)
        self.assertEqual(list(ids), [self.g1])
        self.assertIsNone(d["diff_patch_id"](self.g1, self.g1))
        self.assertEqual(d["diff_patch_id"](self.r1, self.g1), ids[self.g1])
        # a branch that redoes main's work carries main's patch; its other commits stay its own
        self.git("checkout", "-q", "-b", "dup", self.c0)
        dup = self.commit("dup", {"m.txt": "main\n"})
        elsewhere = d["elsewhere"](dup, self.m1)
        self.assertEqual(elsewhere[1], {elsewhere[0][self.m1]})
        self.assertEqual(elsewhere[2], {self.m1: self.c0})
        self.assertTrue(d["carried"](dup, elsewhere))
        self.assertFalse(d["carried"](self.r1, elsewhere))
        self.assertTrue(d["carried"](self.merge, d["elsewhere"](self.head, self.m1)) is False)
        self.git("checkout", "-q", "pr")

    def test_red_commit_order_stub_rule_and_command_results_are_checked_in_a_scratch_worktree(self):
        d = self.delivery
        own = d["own_commits"](self.head, self.m1)
        self.assertEqual(d["order_problems"](self.r1[:10], own), ([], self.g1))
        self.assertEqual(d["order_problems"]("0123456", own),
                         (["the red commit 0123456 isn't one of the PR's commits"], None))
        self.assertEqual(d["order_problems"](self.merge[:8], own),
                         (["the red commit %s has no green commit after it" % self.merge[:8]], None))
        self.assertEqual(d["order_problems"](self.g1[:8], own)[0][0].split(" changes ")[0], "the red commit " + self.g1[:8])
        self.assertIn("src/stub.py, a production file the green commit %s doesn't change (not a stub)" % self.x,
                      d["order_problems"](self.g1[:8], own)[0][0])
        reversed_pair = [own[1], dict(own[0], oid=self.r1)]
        self.assertIn("isn't an ancestor of the first green commit", d["order_problems"](self.g1[:8], reversed_pair)[0][0])
        before = set(self.git("worktree", "list", "--porcelain").splitlines())
        passing = [sys.executable, "-c", "import sys; sys.path.insert(0, 'src'); import stub; assert stub.VALUE == 1, 'v'"]
        self.assertEqual(d["run_problems"](self.r1, self.head, passing), [])
        self.assertEqual(set(self.git("worktree", "list", "--porcelain").splitlines()), before)
        broken = [sys.executable, "-c", "import sys; sys.path.insert(0, 'src'); import stub; stub.missing"]
        problems = d["run_problems"](self.r1, self.head, broken)
        self.assertEqual(problems, [
            "the test command's output at the red commit %s holds AttributeError; the red must fail on its assertions" % self.r1,
            "the test command failed at the head %s (exit 1)" % self.head])
        self.assertEqual(d["run_problems"](self.r1, self.head, [sys.executable, "-c", "pass"]),
                         ["the test command passed at the red commit %s; it must fail there" % self.r1])
        with self.assertRaises(self.status.Failure) as failure:
            d["run_problems"](self.r1, self.head, ["/nonexistent/test-command"])
        self.assertIn("can't run the test command", str(failure.exception))
        with self.assertRaises(self.status.Failure):
            d["run_problems"]("0" * 40, self.head, passing)
        self.assertEqual(set(self.git("worktree", "list", "--porcelain").splitlines()), before)


class GhFakeCase(DeliveryCheckCase):
    def setUp(self):
        super().setUp()
        self.issues = {5: {"number": 5, "body": "Lane: Standard\n", "type": {"name": "Task"},
                           "parent_issue_url": "https://api.github.com/repos/%s/issues/3" % SLUG},
                       3: {"number": 3, "body": "", "type": {"name": "Requirement"}, "parent_issue_url": None}}
        self.comments = [[]]
        self.calls = []

    def fake(self, *args, **options):
        self.calls.append(args)
        if args[:2] == ("api", "graphql"):
            return self.graphql(args)
        path = args[1] if args[0] == "api" else None
        if path and path.startswith("repos/%s/issues/" % SLUG) and path.endswith("/comments"):
            return self.comments
        if path and path.startswith("repos/%s/issues/" % SLUG):
            number = int(path.rsplit("/", 1)[1])
            if number not in self.issues:
                raise self.status.Failure("gh api: not found")
            return self.issues[number]
        raise AssertionError(args)

    def graphql(self, args):
        return self.pages.pop(0)


class DeliveryGhTests(GhFakeCase):
    def test_comments_issues_and_ancestors_are_read_through_gh_with_shape_checks(self):
        d = self.delivery
        good = {"html_url": "https://x.test/c", "body": None, "user": None}
        self.comments = [[good], [dict(good, body="b", user={"login": "o"})]]
        with patch.object(self.status, "gh", self.fake):
            self.assertEqual(len(d["read_comments"](9)), 2)
            for bad in ("x", [1], [[1]], [[{"html_url": 1, "body": "", "user": None}]],
                        [[{"html_url": "u", "body": 3, "user": None}]], [[{"html_url": "u", "body": "", "user": 3}]],
                        [[{"html_url": "u", "user": None}]]):
                self.comments = bad
                with self.assertRaises(self.status.Failure):
                    d["read_comments"](9)
            self.assertEqual(d["read_issue"](5), self.issues[5])
            self.assertEqual(d["read_issue"](5), self.issues[5])
            self.assertEqual(self.calls.count(("api", "repos/%s/issues/5" % SLUG)), 1)
            self.issues[3]["parent_issue_url"] = "https://api.github.com/repos/%s/issues/5" % SLUG
            self.assertEqual(d["ancestors"](5), [3, 5])  # a parent cycle ends where it repeats
            self.issues[3]["parent_issue_url"] = None
            self.issues[7] = {"number": 7, "body": "", "type": {"name": "Bug"}, "parent_issue_url": None}
            pr = {"number": 8, "body": "Closes #7\nRefs #3\nRefs #5\nRefs #7\n", "closingIssuesReferences": []}
            self.assertEqual(d["non_task_references"](pr), [(7, "Bug")])
            self.assertEqual(d["own_task_problems"](pr), [
                "PR #8: #7 is a Bug; PRs are opened only against Tasks: open the PR against a Task under the Bug (%s)"
                % d["TASK_ONLY_RULE"]])
            self.issues[7].update(type={"name": "Task"}, parent_issue_url="https://api.github.com/repos/%s/issues/3" % SLUG)
            self.assertEqual(d["own_task_problems"](dict(pr, body="Closes #7\nRefs #3\n")), [])
            self.issues[3]["type"] = {"name": "Requirement"}
            pr = {"number": 8, "body": "Closes #7\nRefs #3\nRefs #99\n", "closingIssuesReferences": []}
            self.issues[99] = {"number": 99, "body": "", "type": None, "parent_issue_url": None}
            self.assertEqual(d["non_task_references"](pr), [(99, None)])
    def test_a_question_is_read_page_by_page_and_refused_when_it_changes_during_the_read(self):
        d = self.delivery

        def page(comments, more=False, cursor=None, edited="e1", updated="u1", title="Q"):
            return {"data": {"repository": {"issue": {
                "body": "body", "lastEditedAt": edited, "updatedAt": updated, "title": title,
                "issueType": {"name": "Question"}, "repository": {"nameWithOwner": SLUG},
                "comments": {"nodes": comments, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}}}}

        with patch.object(self.status, "gh", self.fake):
            self.pages = [page([{"n": 1}], True, "c1"), page([{"n": 2}])]
            snapshot = d["read_question"](4)
            self.assertEqual((snapshot.repository, snapshot.title, snapshot.kind, snapshot.body, snapshot.comments),
                             (SLUG, "Q", "Question", "body", ({"n": 1}, {"n": 2})))
            self.assertEqual(self.calls[-1][-2:], ("-f", "endCursor=c1"))
            self.pages = [{"data": {"repository": {"issue": None}}}]
            self.assertIsNone(d["read_question"](4))
            self.pages = [{"errors": [{"message": "no"}]}]
            with self.assertRaises(self.status.Failure):
                d["read_question"](4)
            self.pages = [page([], True, "c1"), page([], edited="e2")]
            with self.assertRaises(d["QuestionChanged"]):
                d["read_question"](4)
            self.pages = [page([], True, "c1"), {"data": {"repository": {"issue": None}}}]
            with self.assertRaises(d["QuestionChanged"]):
                d["read_question"](4)
            self.pages = [page([], True, "c1"), page([], True, "c1")]
            with self.assertRaises(self.status.Failure):
                d["read_question"](4)
            self.pages = [page([], True, "")]
            with self.assertRaises(self.status.Failure):
                d["read_question"](4)

            def missing(*args, **options):
                raise self.status.NotFound("gone")
            with patch.object(self.status, "gh", missing):
                self.assertIsNone(d["read_question"](4))
            calls = []

            def vanishing(*args, **options):
                calls.append(args)
                if len(calls) == 1:
                    return page([], True, "c1")
                raise self.status.NotFound("gone")
            with patch.object(self.status, "gh", vanishing), self.assertRaises(d["QuestionChanged"]):
                d["read_question"](4)

    def test_main_owner_comes_from_main_head_and_the_digest_names_the_whole_comment(self):
        d = self.delivery
        self.make_repo()
        self.git("checkout", "-q", "main")
        self.assertEqual(d["main_owner_login"]("HEAD"), "owner")
        self.commit("no owner", {".process/project.json": "{}"})
        self.assertIsNone(d["main_owner_login"]("HEAD"))
        self.commit("bad", {".process/project.json": "[1"})
        with self.assertRaises(self.status.Failure):
            d["main_owner_login"]("HEAD")
        with self.assertRaises(self.status.Failure):
            d["main_owner_login"]("0" * 40)
        digest, stamp = d["comment_digest"]({"body": "x", "updated_at": "t"})
        self.assertEqual(len(digest), 64)
        self.assertEqual(d["comment_digest"]({"body": None}), (d["comment_digest"]({"body": ""})[0], ""))
        self.assertEqual(stamp, "t")
        self.assertEqual((d["opens_fence"]("```py"), d["closes_fence"]("``` "), d["closes_fence"]("``` x")),
                         (True, True, False))
        self.assertEqual((d["approval_quotes"]('"a" received by 01:02:03 EST'), d["is_source_link"]("https://a"),
                          d["has_source_link"]("see https://a b"), d["is_source_link"]("x https://a")),
                         (['"a" received by 01:02:03 EST'], True, True, False))


class DeliveryEntryTests(GhFakeCase):
    """check() and main() against a real repository, with only gh answered by a fake."""

    def setUp(self):
        super().setUp()
        self.make_repo()
        self.pr = {"number": 7, "headRefName": "issue-5-thing", "headRefOid": self.head,
                   "body": "Closes #5\nLane: Standard\nRefs #3\nHead: %s\n" % self.head,
                   "closingIssuesReferences": [{"number": 5, "repository": {"owner": {"login": "example"},
                                                                              "name": "project"}}]}
        self.out = []

    def fake(self, *args, **options):
        if args[:2] == ("pr", "view"):
            return self.pr
        if args == ("api", self.delivery["MAIN_HEAD"]):
            return {"commit": {"sha": self.m1}}
        return super().fake(*args, **options)

    def run_check(self, *extra, **options):
        with patch.object(self.status, "gh", self.fake):
            return self.delivery["check"](7, *extra, emit=self.out.append, **options)

    def use_head(self, oid):
        self.pr = dict(self.pr, headRefOid=oid, body=self.pr["body"].replace(self.head, oid))
        self.head = oid

    def test_a_pr_is_checked_end_to_end_and_the_owner_can_exempt_missing_lines_only(self):
        self.assertEqual(self.run_check(), 2)
        short = self.x[:8]
        self.assertEqual(self.out, ["commit %s has no Lane: Standard line" % short,
                                    "commit %s has no Refs #5 line" % short,
                                    "commit %s holds a closing keyword; use Refs #5" % short])
        exempt = ("### Product-owner delivery exemption\n```\ncommit %s has no Lane: Standard line\n"
                  "commit %s has no Refs #5 line\n```\n\"ok\" received by 09:00:00 EST\nhttps://x.test/s\n"
                  % (short, short))
        self.comments = [[{"html_url": "https://x.test/c1", "body": exempt, "user": {"login": "owner"}}]]
        self.out.clear()
        captured = []
        self.assertEqual(self.run_check(capture_comments=captured.extend), 2)  # the closing keyword is not exemptable
        self.assertEqual([c["html_url"] for c in captured], ["https://x.test/c1"])
        self.assertEqual(self.out, ["exempt (approved https://x.test/c1): commit %s has no Lane: Standard line" % short,
                                    "exempt (approved https://x.test/c1): commit %s has no Refs #5 line" % short,
                                    "commit %s holds a closing keyword; use Refs #5" % short])
        self.assertEqual(self.run_check(expected_head="0" * 40), 3)
        self.assertEqual(self.out[-1], "head moved from %s to %s" % ("0" * 40, self.head))

    def test_every_early_refusal_names_its_reason(self):
        original = dict(self.pr)
        self.pr = dict(original, headRefName="feature")
        self.assertEqual(self.run_check(), 2)
        self.assertEqual(self.out[-1], "PR #7's head branch feature names no task (issue-<task>-<name>)")
        self.pr = dict(original, closingIssuesReferences=[], body="no keyword")
        self.assertEqual(self.run_check(), 2)
        self.assertTrue(self.out[-1].startswith("PR #7 closes no single example/project task"))
        self.pr = original
        self.issues[5]["body"] = "no lane"
        self.assertEqual(self.run_check(), 2)
        self.assertEqual(self.out[-1], "#5 has no Lane: line to check against")
        self.issues[5].update(body="Lane: Standard", type={"name": "Bug"})
        self.status.ISSUES.clear()
        self.assertEqual(self.run_check(), 2)
        self.assertIn("PR #7: #5 is a Bug; PRs are opened only against Tasks", "\n".join(self.out))
        self.issues[5]["type"] = {"name": "Task"}
        self.status.ISSUES.clear()
        self.use_head("1" * 40)
        with self.assertRaises(self.status.Failure) as failure:
            self.run_check()
        self.assertEqual(str(failure.exception), "the PR head %s isn't in this repository; fetch it" % ("1" * 40))
        self.use_head(self.g1)
        self.m1, real = "2" * 40, self.m1
        with self.assertRaises(self.status.Failure) as failure:
            self.run_check()
        self.assertIn("main's head %s isn't in this repository" % ("2" * 40), str(failure.exception))
        self.m1 = real

    def test_a_clean_pr_passes_and_a_behavior_change_must_show_its_red_commit(self):
        self.use_head(self.g1)
        self.assertEqual(self.run_check(), 0)
        self.assertEqual(self.out, ["PR #7: no delivery problems found (head %s)" % self.g1])
        passing = [sys.executable, "-c", "import sys; sys.path.insert(0, 'src'); import stub; assert stub.VALUE == 1"]
        self.out.clear()
        self.assertEqual(self.run_check(self.r1[:10], passing), 0)
        self.assertEqual(self.out, ["PR #7: no delivery problems found (head %s)" % self.g1])
        self.out.clear()
        self.assertEqual(self.run_check("0123456", passing), 2)
        self.assertEqual(self.out, ["the red commit 0123456 isn't one of the PR's commits"])
        self.out.clear()
        self.assertEqual(self.run_check(self.r1[:10], [sys.executable, "-c", "pass"]), 2)
        self.assertEqual(self.out, ["the test command passed at the red commit %s; it must fail there" % self.r1[:10]])

    def test_main_validates_its_arguments_and_reports_failures_and_interrupts(self):
        d = self.delivery
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for args in ([], ["0"], ["x"], ["7", "--red", self.r1], ["7", "--red", "zz", "--", "t"],
                         ["7", "--red", self.r1[:8], "x", "t"]):
                self.assertEqual(d["main"](args), 1)
        self.assertEqual(err.getvalue(), (d["USAGE"] + "\n") * 6)
        self.use_head(self.g1)
        handler = signal.getsignal(signal.SIGINT)
        self.addCleanup(signal.signal, signal.SIGINT, handler)
        out = io.StringIO()
        with patch.object(self.status, "gh", self.fake), contextlib.redirect_stdout(out):
            self.assertEqual(d["main"](["7"]), 0)
        self.assertEqual(out.getvalue(), "PR #7: no delivery problems found (head %s)\n" % self.g1)
        self.assertEqual(signal.getsignal(signal.SIGINT), signal.default_int_handler)
        err = io.StringIO()
        with patch.object(self.status, "gh", lambda *a, **k: (_ for _ in ()).throw(self.status.Failure("boom"))), \
                contextlib.redirect_stderr(err):
            self.assertEqual(d["main"](["7"]), 3)
        self.assertEqual(err.getvalue(), "delivery-check: boom\n")
        err = io.StringIO()
        with patch.object(self.status, "reported", side_effect=KeyboardInterrupt), contextlib.redirect_stderr(err):
            self.assertEqual(d["main"](["7"]), 130)
        self.assertEqual(err.getvalue(), "delivery-check: interrupted; the scratch worktree was removed\n")
