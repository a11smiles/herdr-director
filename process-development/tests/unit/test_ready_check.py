import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

FAKE_GH = """#!{python}
import json, os, sys
db = json.load(open(os.environ["FAKE_GH_DB"]))
args = sys.argv[1:]
if args[0] == "api" and args[1] == "graphql":
    number = next(a.split("=", 1)[1] for a in args if a.startswith("number="))
    after = next((a.split("=", 1)[1] for a in args if a.startswith("after=")), "")
    out = db["graphql"][number]
    out = out["pages"][after] if "pages" in out else out
    print(json.dumps(out)); sys.exit(0)
path, _, query = args[1].partition("?")
if path in db.get("fail", {{}}):
    sys.stderr.write(db["fail"][path]); sys.exit(1)
value = db["rest"].get(path)
if value is None:
    sys.stderr.write("HTTP 404"); sys.exit(1)
if isinstance(value, list):
    page = int(dict(p.split("=") for p in query.split("&"))["page"])
    value = value[(page - 1) * 100: page * 100]
print(json.dumps(value))
"""
API = "https://api.github.com/repos/o/r/issues/"


def issue(number, **kw):
    return {"number": number, "state": "open", "url": API + str(number), "labels": [], **kw}


def lane(text="Lane: Standard"):
    return {"body": "intro\n" + text + "\n"}


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class ReadyCheckBase(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.rc = runpy.run_path(str(scripts / "ready-check.py"))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / "bin").mkdir()
        gh = self.root / "bin" / "gh"
        gh.write_text(FAKE_GH.format(python=sys.executable))
        gh.chmod(0o755)
        self.db_file = self.root / "db.json"
        self.db = {"rest": {}, "graphql": {}, "fail": {}}
        self.save()
        proj = self.root / "proj"
        (proj / ".process").mkdir(parents=True)
        self.project = {"repository": {"slug": "o/r"}, "labels": {"question": "question", "blocked": "blocked"}}
        (proj / ".process" / "project.json").write_text(json.dumps(self.project))
        for p in (patch.dict(os.environ, {"PATH": "%s:%s" % (self.root / "bin", os.environ["PATH"]),
                                          "FAKE_GH_DB": str(self.db_file), "PROCESS_PROJECT_ROOT": str(proj)}),
                  patch.object(sys, "path", sys.path.copy())):
            p.start()
            self.addCleanup(p.stop)

    def save(self):
        self.db_file.write_text(json.dumps(self.db))

    def rest(self, path, value):
        self.db["rest"]["repos/o/r/issues/" + path] = value
        self.save()

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.rc["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def closing(self, number, nodes, **page):
        self.db["graphql"][str(number)] = {"data": {"repository": {"issue": {"closedByPullRequestsReferences": {
            "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None, **page}}}}}}
        self.save()


class ReadyCheckPureTests(ReadyCheckBase):
    def test_arguments_and_project_reading(self):
        arg, Bad = self.rc["arguments"], self.rc["BadInput"]
        self.assertEqual(arg(["12"]), (12, None, None))
        self.assertEqual(arg(["12", "--base", "main", "--branch", "t-12"]), (12, "t-12", "main"))
        for bad in ([], ["0"], ["x"], ["1", "--branch"], ["1", "--other", "x"], ["1", "--branch", "a", "--branch", "b"], ["1", "--base", ""]):
            with self.subTest(bad=bad), self.assertRaisesRegex(Bad, "usage: ready-check"):
                arg(bad)
        slug, labels = self.rc["project"]()
        self.assertEqual(slug, "o/r")
        self.assertEqual(labels.get("blocked"), "blocked")
        proj = Path(os.environ["PROCESS_PROJECT_ROOT"]) / ".process" / "project.json"
        for broken in ("{bad", json.dumps({"repository": {"slug": "noslash"}}), json.dumps({"repository": {}}),
                       json.dumps({"repository": {"slug": "o/r"}, "labels": []})):
            proj.write_text(broken)
            with self.subTest(broken=broken), self.assertRaisesRegex(Bad, "can't read project.json"):
                self.rc["project"]()

    def test_issue_helpers_classify_questions_urls_and_answers(self):
        rc = self.rc
        self.assertEqual(rc["location"](API + "7"), ("repos/o/r/issues/7", "o", "r", 7))
        for bad in (None, "https://example.com/x", API + "0"):
            with self.assertRaisesRegex(rc["BadInput"], "unexpected issue URL"):
                rc["location"](bad)
        labels = {"question": "q"}
        self.assertTrue(rc["is_question"]({"type": {"name": "Question"}}, labels))
        self.assertTrue(rc["is_question"]({"labels": [{"name": "q"}]}, labels))
        self.assertFalse(rc["is_question"]({"labels": [{"name": "q"}]}, {}))
        self.assertFalse(rc["is_question"]({"type": None, "labels": None}, labels))
        for body, expected in (("Closed 2026-02-28.", True), ("  Closed 2026-02-28.\n", True), ("Closed 2026-02-30.", False),
                               ("closed 2026-02-28.", False), (None, False), ("Closed 2026-02-28. thanks", False),
                               # the closing comment the process itself posts carries its hidden marker first
                               ("<!-- process-question-review:" + "f" * 64 + " -->\nClosed 2026-12-18.", True),
                               ("<!-- process-question-review:" + "f" * 64 + " -->\nOption 2.\nClosed 2026-12-18.", False),
                               ("<!-- note -->\nClosed 2026-12-18.", False)):
            self.assertEqual(rc["answered_comment"](body), expected, body)
        self.rest("5/comments", [{"body": "hi"}, {"body": "Closed 2026-01-02."}])
        self.rest("6/comments", [{"body": "Closed 2026-01-02."}, {"body": "reopened"}])
        self.rest("7/comments", [])
        self.assertTrue(rc["is_open"](issue(6)) and rc["is_open"](issue(7)))
        self.assertFalse(rc["is_open"](issue(5)) or rc["is_open"](issue(8, state="closed")))

    def test_listing_pages_and_gh_failures(self):
        rc = self.rc
        self.rest("1/items", [{"n": n} for n in range(205)])
        self.assertEqual(len(rc["listing"]("repos/o/r/issues/1/items")), 205)
        self.rest("1/exact", [{"n": n} for n in range(100)])
        self.assertEqual(len(rc["listing"]("repos/o/r/issues/1/exact")), 100)
        with self.assertRaisesRegex(rc["BadInput"], "gh api repos/o/r/issues/1/gone\\?per_page=100&page=1 failed: HTTP 404"):
            rc["listing"]("repos/o/r/issues/1/gone")

    def test_relationship_rules_cover_every_edge_kind(self):
        rule = self.rc["relationship_rule"]
        task = {"type": {"name": "Task"}, "parent_issue_url": API + "9"}
        labels = {"question": "q"}
        self.assertEqual(rule(task, {"type": {"name": "Question"}}, labels), "question")
        self.assertEqual(rule({}, {}, labels), "untyped-source")
        self.assertEqual(rule(task, {}, labels), "unverified-type")
        self.assertEqual(rule(task, {"type": {"name": "Bug"}}, labels), "different-type")
        self.assertEqual(rule({"type": {"name": "Task"}}, {"type": {"name": "Task"}}, labels), "unverified-parent")
        self.assertEqual(rule(task, {"type": {"name": "Task"}}, labels), "unverified-parent")
        self.assertEqual(rule(task, {"type": {"name": "Task"}, "parent_issue_url": API + "8"}, labels), "different-parent")
        self.assertEqual(rule(task, {"type": {"name": "Task"}, "parent_issue_url": API.replace("github", "GitHub") + "9"}, labels), "same-parent-peer")
        self.assertEqual(rule(task, {"type": {"name": "Task"}, "parent_issue_url": API + "9"}, labels), "same-parent-peer")


class DifferentParentTests(ReadyCheckBase):
    def test_an_open_blocker_under_another_parent_holds_the_task_until_it_is_delivered(self):
        task = {"type": {"name": "Task"}, "parent_issue_url": API + "9"}
        edge = lambda state: {"number": 8, "state": state, "type": {"name": "Task"}, "parent_issue_url": API + "7", "url": API + "8"}
        reason = self.rc["blocking_reason"]
        with patch.dict(reason.__globals__, delivered=lambda found, start: found["state"] == "closed"):
            self.assertEqual(reason(task, [edge("open")], {"question": "q"}, None),
                             "blockers not merged or in the change the branch starts from: #8")
            self.assertEqual(reason(task, [edge("closed")], {"question": "q"}, None), "")


class ReadyCheckGitTests(ReadyCheckBase):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-qb", "main")
        (self.repo / "a").write_text("1")
        git(self.repo, "add", "a")
        git(self.repo, "commit", "-qm", "one")
        self.first = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-qb", "side")
        (self.repo / "b").write_text("1")
        git(self.repo, "add", "b")
        git(self.repo, "commit", "-qm", "two")
        self.second = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "main")
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)

    def node(self, **kw):
        return {"number": 40, "state": "OPEN", "merged": False, "headRefOid": self.second, **kw}

    def test_in_branch_and_delivered_follow_merged_and_open_changes(self):
        rc = self.rc
        self.assertTrue(rc["in_branch"](self.first, "main"))
        self.assertFalse(rc["in_branch"](self.second, "main"))
        blocker = issue(20)
        for nodes, start, expected in (
                ([self.node(merged=True, state="MERGED")], None, True),
                ([self.node()], None, False),
                ([self.node()], "side", True),
                ([self.node()], "main", False),
                ([self.node(state="CLOSED")], "side", False),
                ([], "side", False)):
            with self.subTest(nodes=nodes, start=start):
                self.closing(20, nodes)
                self.assertEqual(rc["delivered"](blocker, start), expected)
        self.db["graphql"]["20"] = {"pages": {"": {"data": {"repository": {"issue": {"closedByPullRequestsReferences": {
            "nodes": [self.node()], "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}}}}},
            "c1": {"data": {"repository": {"issue": {"closedByPullRequestsReferences": {
                "nodes": [self.node(merged=True)], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}}}}}
        self.save()
        self.assertTrue(rc["delivered"](blocker, None))

    def test_delivered_refuses_partial_or_malformed_closing_evidence(self):
        rc, blocker = self.rc, issue(21)
        bad = [
            ({"errors": [{"m": 1}]}, "partial closing PR evidence"),
            ({"data": {}}, "invalid closing PR inventory"),
            ({"data": {"repository": {"issue": {"closedByPullRequestsReferences": {
                "nodes": [{}], "pageInfo": {"hasNextPage": False}}}}}}, "invalid closing PR inventory"),
            ({"data": {"repository": {"issue": {"closedByPullRequestsReferences": {
                "nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": ""}}}}}}, "incomplete closing PR pagination"),
            ({"data": {"repository": {"issue": {"closedByPullRequestsReferences": {
                "nodes": [], "pageInfo": {"hasNextPage": "maybe", "endCursor": "c"}}}}}}, "incomplete closing PR pagination"),
            ({"pages": {"": {"data": {"repository": {"issue": {"closedByPullRequestsReferences": {
                "nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": "loop"}}}}}},
              "loop": {"data": {"repository": {"issue": {"closedByPullRequestsReferences": {
                  "nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": "loop"}}}}}}}}, "incomplete closing PR pagination"),
        ]
        for payload, message in bad:
            with self.subTest(message=message):
                self.db["graphql"]["21"] = payload
                self.save()
                with self.assertRaisesRegex(rc["BadInput"], message):
                    rc["delivered"](blocker, None)

    def test_a_parent_question_blocks_only_the_tasks_it_names(self):
        def asked(number, blocks):
            body = "<!-- process-question:" + "a" * 64 + " -->\n\n### Question\n\nWhich?\n\n### What it blocks\n\n" + blocks + "\n\n### Context\n\n- Parent: #2\n"
            return issue(number, type={"name": "Question"}, body=body)
        for number in (123, 456, 789):
            self.rest(str(number), {"number": number, "type": {"name": "Task"}, "parent_issue_url": API + "2", **lane(), "labels": []})
            self.rest("%d/sub_issues" % number, [])
            self.rest("%d/dependencies/blocked_by" % number, [])
        self.rest("2/sub_issues", [asked(700, "#123"), asked(701, "nothing"), asked(702, "#456, #789")])
        for number in (700, 701, 702):
            self.rest("%d/comments" % number, [])
        for task, waiting in ((123, "#700, #701"), (456, "#701, #702"), (789, "#701, #702")):
            _, out, _ = self.run_main(str(task))
            self.assertIn("Condition 2 failed: open Questions: %s." % waiting, out)
        # a Question that names no Task still blocks them all; once answered it blocks none
        self.rest("2/sub_issues", [asked(701, "nothing")])
        self.assertIn("Condition 2 failed: open Questions: #701.", self.run_main("456")[1])
        self.rest("701/comments", [{"body": "Closed 2026-01-02."}])
        self.assertIn("Condition 2 holds.", self.run_main("456")[1])
        # a Question the Task raised under its own sub-issues blocks it whatever it names
        self.rest("456/sub_issues", [asked(703, "#123")])
        self.rest("703/comments", [])
        self.assertIn("Condition 2 failed: open Questions: #703.", self.run_main("456")[1])

    def test_main_reports_each_condition_and_exit_codes(self):
        self.rest("5", {"number": 5, "type": {"name": "Task"}, "parent_issue_url": API + "2", **lane(), "labels": []})
        self.rest("5/sub_issues", [issue(6, type={"name": "Question"})])
        self.rest("2/sub_issues", [issue(7, type={"name": "Question"})])
        self.rest("6/comments", [{"body": "Closed 2026-01-02."}])
        self.rest("7/comments", [{"body": "Closed 2026-01-03."}])
        self.rest("5/dependencies/blocked_by", [])
        code, out, err = self.run_main("5", "--branch", "task-5-x")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Condition 1 holds.", out)
        self.assertIn("Condition 7 holds.", out)
        self.assertIn("Condition 9 reported, not checked", out)
        self.assertTrue(out.rstrip().endswith("Ready: every checked condition holds."))
        # failures: non-question sub-issue, open question, blocked label, no lane, bad branch, undelivered blocker
        self.rest("5", {"number": 5, "type": {"name": "Task"}, "parent_issue_url": API + "2", "body": "Lane: Bogus\nLane: High",
                        "labels": [{"name": "blocked"}]})
        self.rest("5/sub_issues", [issue(6, type={"name": "Question"}), issue(8, type={"name": "Task"})])
        self.rest("2/sub_issues", [issue(7, type={"name": "Question"})])
        self.rest("7/comments", [])
        self.rest("5/dependencies/blocked_by", [issue(20, type={"name": "Task"}, parent_issue_url=API + "2"),
                                                issue(21, type={"name": "Question"}), issue(22, type={"name": "Bug"})])
        self.closing(20, [])
        self.rest("21/comments", [])
        code, out, _ = self.run_main("5", "--branch", "other-2")
        self.assertEqual(code, 1)
        for text in ("Condition 1 failed: #5 has sub-issues that aren't Questions: #8.",
                     "Condition 2 failed: open Questions: #7.",
                     "Condition 3 failed: #5 carries the blocked label blocked.",
                     "Condition 5 failed: blockers not merged or in the change the branch starts from: #20; open blocking Questions: #21.",
                     "Condition 6 failed: #5's body needs exactly one Lane: line naming Trivial, Standard, High, found 2.",
                     "Condition 7 failed: branch other-2 carries the parent #2.",
                     "Not ready: conditions 1, 2, 3, 5, 6, 7 failed."):
            self.assertIn(text, out)
        code, out, _ = self.run_main("5", "--branch", "other-9")
        self.assertIn("Condition 7 failed: branch other-9 doesn't carry #5.", out)
        self.closing(20, [{"number": 40, "state": "OPEN", "merged": False, "headRefOid": self.second}])
        code, out, _ = self.run_main("5", "--base", "side")
        self.assertNotIn("Condition 5 failed: blockers", out)

    def test_main_exit_two_for_bad_input_and_unreadable_tracker(self):
        self.rest("1/sub_issues", [])
        self.rest("30", {"number": 30, "pull_request": {}})
        self.rest("31", {"number": 31, "type": {"name": "Task"}, "labels": []})
        self.rest("31/sub_issues", [])
        self.rest("31/dependencies/blocked_by", [issue(50, type={"name": "Task"}, parent_issue_url=API + "1")])
        self.rest("32", {"number": 32, "type": {"name": "Task"}, "parent_issue_url": API + "1", "labels": []})
        self.rest("32/sub_issues", [])
        self.rest("32/dependencies/blocked_by", [issue(51, type={"name": "Task"})])
        self.rest("33", {"number": 33, "type": {"name": "Task"}, "parent_issue_url": API + "1", "labels": []})
        self.rest("33/sub_issues", [])
        self.rest("33/dependencies/blocked_by", [issue(52)])
        cases = [(["x"], "usage: ready-check"), (["99"], "can't read #99: gh api"), (["30"], "#30 is a pull request"),
                 (["31"], "can't verify the parent for native dependency #50"),
                 (["32"], "can't verify the parent for native dependency #51"),
                 (["33"], "can't verify the type of native dependency #52")]
        for argv, message in cases:
            with self.subTest(argv=argv):
                code, out, err = self.run_main(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(message, err)
        (Path(os.environ["PROCESS_PROJECT_ROOT"]) / ".process" / "project.json").write_text("{bad")
        self.assertEqual(self.run_main("31")[0], 2)
