from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import exemptions

TOOL = Path(exemptions.__file__).resolve().parents[1] / "scripts" / "record_exemption.py"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    WRITER = runpy.run_path(str(TOOL))

REAL_RUN = subprocess.run
set_status, delivery_check, wiki = WRITER["set_status"], WRITER["delivery_check"], WRITER["exemption_wiki_check"]
REPO = "example/project"
LINE = "commit abcd1234 has no Refs #7 line"
LINE_2 = "commit 5678abcd has no Lane: Standard line"
SOURCE = "https://github.com/%s/issues/12#issuecomment-42" % REPO
COMMENT = "https://github.com/%s/pull/5#issuecomment-900" % REPO
QUOTE, RECEIVED = "approved", "received by 10:30:00 EST"


def head_of(pr):
    return ("%x" % pr).rjust(40, "a")


def exemption_comment(lines=(LINE,), url=COMMENT, login="owner", link=None):
    body = WRITER["comment_body"](QUOTE, RECEIVED, SOURCE, link or wiki.public_link(1), list(lines))
    return {"html_url": url, "body": body, "user": {"login": login}, "id": 900, "updated_at": "t1"}


class Train:
    """The fake world of a train run: PR records, comments, the checker's output and gh's writes."""

    def __init__(self):
        self.output, self.comments, self.moved = {}, {}, {}
        self.wiki = (0, ["PR #5: every exemption wiki link resolves"], "ok")
        self.writes, self.task_issue, self.owner = [], {"number": 7, "type": {"name": "Task"}, "labels": [],
                                                       "milestone": {"title": "Iter"},
                                                       "parent_issue_url": "https://api.github.com/repos/%s/issues/3" % REPO}, "owner"
        self.pr_body = "Closes #7"
        self.references = [{"number": 7, "repository": {"owner": {"login": "example"}, "name": "project"}}]
        self.failing = set()
        self.sub_issues = []
        self.cli_check = (0, "", "")
        self.new_issue = (0, "Created #55: x\n", "")

    def pr(self, number):
        return {"number": number, "body": self.pr_body, "headRefName": "b%d" % number, "headRefOid": head_of(number),
                "closingIssuesReferences": self.references}

    def gh(self, *args, **kwargs):
        step = args[:2]
        if step == ("pr", "view"):
            number = int(args[2])
            if number in self.failing:
                raise set_status.Failure("gh pr view failed\nfor %d" % number)
            return self.pr(number)
        if step == ("api", delivery_check.MAIN_HEAD):
            return {"commit": {"sha": "m" * 40}}
        if args[0] == "api" and args[-1] == "--slurp":
            return [self.comments.get(int(args[1].split("/")[-2]), [])]
        if args[0] == "api" and "-X" in args:
            self.writes.append(("comment", Path(args[-1][6:]).read_text()))
            return {"html_url": "https://github.com/x/y/issues/7#issuecomment-1"}
        if args[:3] == ("api", "graphql", "-f"):
            query = args[3]
            if "VerifyTrainItem" in query:
                return {"data": {"repository": {"issue": {"projectItems": {"nodes": [
                    {"id": "ITEM", "project": {"number": 4, "owner": {"login": "example"}}}]}}}, "board": {
                        "projectV2": {"id": "PROJ", "field": {"id": "F", "name": "Status",
                                                              "options": [{"id": "o1", "name": "Not Ready"}]}}}}}
            if "option=o1" in args:
                self.writes.append(("status", "Not Ready"))
                return {"data": {}}
            return {"data": {"node": {"fieldValueByName": {"name": "Not Ready"}}}}
        if args[0] == "api" and "sub_issues" in args[1]:
            return self.sub_issues
        if args[0] == "api" and args[1] == "repos/%s/issues/7" % REPO:
            return self.task_issue
        raise AssertionError("unexpected gh call %r" % (args,))

    def check(self, number, expected_head=None, emit=None, capture_comments=None):
        capture_comments(self.comments.get(number, []))
        code, lines = self.output[number]
        for line in lines:
            emit(line)
        return code

    def subprocess_run(self, command, *args, **kwargs):
        # A script of the kit is started by naming its interpreter: look past it for the program.
        launched = [Path(str(part)).name for part in command[:3]]
        name = next((word for word in launched if word in ("exemption-wiki-check.sh", "new-issue.sh")), launched[0])
        if name == "new-issue.sh":
            command = command[launched.index(name):]
        if any(Path(part).name == "delivery_check.py" for part in command):
            name = "delivery_check.py"
        if name == "exemption-wiki-check.sh":
            code, lines, last = self.wiki
            return subprocess.CompletedProcess(command, code, "\n".join(lines) + "\n", "" if code == 0 else last)
        if name == "delivery_check.py":
            return subprocess.CompletedProcess(command, self.cli_check[0], self.cli_check[1], self.cli_check[2])
        if name == "new-issue.sh":
            self.writes.append(("new-issue", command[1:]))
            return subprocess.CompletedProcess(command, self.new_issue[0], self.new_issue[1], self.new_issue[2])
        return REAL_RUN(command, *args, **kwargs)

    def run(self, call, *args, **kwargs):
        out = StringIO()
        with (redirect_stdout(out), patch.object(set_status, "gh", self.gh), patch.object(set_status, "REPOSITORY", REPO),
              patch.object(set_status, "OWNER", "example"), patch.object(set_status, "PROJECT", "4"),
              patch.object(set_status, "STATUS_FIELD", "Status"),
              patch.object(delivery_check, "check", self.check),
              patch.object(delivery_check, "main_owner_login", lambda head: self.owner),
              patch.object(delivery_check, "read_issue", lambda number: self.task_issue),
              patch.object(WRITER["subprocess"], "run", self.subprocess_run)):
            result = WRITER[call](*args, **kwargs)
        return result, out.getvalue()



class RecordExemptionTrainTests(unittest.TestCase):
    head = head_of(5)
    passed = delivery_check.PASSED % (5, head)
    problem_log = ("verify-train: exemption refused: PR #5 commit abcd1234 comment %s entry %s: " % (COMMENT, LINE))

    def train(self, output, comments=None, wiki=None):
        env = Train()
        env.output = {5: output}
        env.comments = {5: comments if comments is not None else []}
        env.wiki = wiki or env.wiki
        return env

    def test_each_pr_of_a_train_joins_drops_or_errors_on_what_delivery_check_prints(self):
        head, link = self.head, wiki.public_link(1)
        exempt = (2, ["exempt (approved %s): %s" % (COMMENT, LINE)])
        applied = ["verify-train: PR #5: EXEMPT %s (approved %s)" % (LINE, COMMENT)]
        moved = "the PR head %s is reachable from main's head, so PR #5 has no commits of its own to check" % ("f" * 40)
        table = [
            ("no problems", self.train((0, [self.passed])), 0,
             ["verify-train: PR #5: joins: no delivery problems (head %s)" % head, "verify-train: include: #5@" + head,
              "verify-train: 1 joined, 0 dropped, 0 errors"]),
            ("a problem", self.train((2, [LINE])), 2,
             ["verify-train: PR #5: drop: " + LINE, "verify-train: PR #5: needs a product-owner exemption: " + LINE,
              "verify-train: include: none", "verify-train: 0 joined, 1 dropped, 0 errors"]),
            ("a checker error", self.train((1, ["delivery-check: it broke"])), 3,
             ["verify-train: PR #5: error: delivery-check: it broke", "verify-train: include: none",
              "verify-train: 0 joined, 0 dropped, 1 errors"]),
            ("head moved", self.train((2, [moved])), 3,
             ["verify-train: PR #5: error: head moved from %s to %s" % (head, "f" * 40), "verify-train: include: none",
              "verify-train: 0 joined, 0 dropped, 1 errors"]),
            ("an exempt entry", self.train(exempt, [exemption_comment()]), 0,
             ["verify-train: PR #5: joins: 1 lines exempt at head " + head, *applied,
              "verify-train: exemption applied: PR #5 commit abcd1234 comment %s entry %s: %s (approved %s)"
              % (COMMENT, LINE, LINE, COMMENT), "verify-train: include: #5@" + head,
              "verify-train: 1 joined, 0 dropped, 0 errors"]),
            ("a wiki refusal", self.train(exempt, [exemption_comment()], (2, [
                "unresolved exemption wiki link: PR #5 %s: no entry" % link], "x")), 2,
             ["verify-train: PR #5: drop: " + LINE, "verify-train: PR #5: drop: unresolved exemption wiki link: PR #5 %s: no entry" % link,
              "verify-train: PR #5: needs a product-owner exemption: " + LINE,
              self.problem_log + "%s: no entry" % link,
              "verify-train: exemption refused: PR #5 commit aaaaaaaa comment %s comment: %s: no entry" % (COMMENT, link),
              "verify-train: include: none", "verify-train: 0 joined, 1 dropped, 0 errors"]),
            ("a comment that disappeared", self.train(exempt, [exemption_comment()]), 2, None),
            ("a wiki check error", self.train(exempt, [exemption_comment()], (3, [], "wiki broke")), 3,
             ["verify-train: PR #5: error: wiki broke", self.problem_log + "error: wiki broke",
              "verify-train: exemption refused: PR #5 commit aaaaaaaa comment %s comment: error: wiki broke" % COMMENT,
              "verify-train: include: none", "verify-train: 0 joined, 0 dropped, 1 errors"]),
        ]
        for name, env, code, lines in table:
            with self.subTest(name):
                if lines is None:
                    # the comment the checker read is gone when the exemption is verified
                    env.check = lambda number, expected_head=None, emit=None, capture_comments=None: (
                        capture_comments([exemption_comment()]), emit("exempt (approved %s): %s" % (COMMENT, LINE)),
                        env.comments.update({5: []}), 2)[-1]
                    lines = ["verify-train: PR #5: drop: " + LINE,
                             "verify-train: PR #5: note: refused: no exemption comment by owner",
                             "verify-train: PR #5: needs a product-owner exemption: " + LINE,
                             self.problem_log + "comment no longer present when verified",
                             "verify-train: exemption refused: PR #5 commit aaaaaaaa comment none comment: "
                             "no exemption comment by owner",
                             "verify-train: include: none", "verify-train: 0 joined, 1 dropped, 0 errors"]
                result, text = env.run("verify_train", [5, 5], None)
                self.assertEqual((result, text.splitlines()), (code, lines))


    def test_verify_reads_the_owners_comments_and_prints_one_fixed_format_result(self):
        link = wiki.public_link(1)
        passed = "exempt (approved %s): %s" % (COMMENT, LINE)
        unlinked = dict(exemption_comment(), body=exemption_comment()["body"].replace("**Wiki entry:** " + link, ""))
        refused = "record-exemption: PR #5: refused: comment %s: " % COMMENT
        table = [
            ("passes", (2, passed + "\n", ""), [exemption_comment(), dict(exemption_comment(), html_url="x", body="chat")], 0,
             "record-exemption: PR #5: 1 lines exempt at head %s: %s -> %s" % (self.head, COMMENT, link)),
            ("unused", (0, "unused exemption (%s): %s\n" % (COMMENT, LINE), ""), [exemption_comment()], 0,
             "record-exemption: PR #5: 0 lines exempt at head %s: %s -> %s" % (self.head, COMMENT, link)),
            ("not applied", (0, "", ""), [exemption_comment()], 2,
             refused + "delivery-check at head %s does not exempt %s" % (self.head, LINE)),
            ("no wiki link", (0, "", ""), [unlinked], 2, refused + "no wiki entry link"),
            ("no comment", (0, "", ""), [{"html_url": "u", "body": None, "user": None}], 2,
             "record-exemption: PR #5: refused: no exemption comment by owner"),
            ("checker error", (1, "", "delivery-check broke"), [exemption_comment()], 3,
             "record-exemption: PR #5: error: delivery-check: delivery-check broke"),
        ]
        for name, cli, comments, code, line in table:
            with self.subTest(name):
                env = self.train((0, []), comments)
                env.cli_check = cli
                self.assertEqual(env.run("main", ["verify", "5"]), (code, line + "\n"))

    def test_bad_arguments_print_the_usage_line_and_exit_one(self):
        usage = WRITER["USAGE"]
        for args in ([], ["verify"], ["verify", "x"], ["record", "5", "--quote", "q", "--quote", "r"],
                     ["verify-train"], ["verify-train", "x"], ["verify-train", "5", "--apply", "--train", "bad..name"],
                     ["ask", "0"], ["other", "5"]):
            with self.subTest(args=args):
                self.assertEqual(Train().run("main", args), (1, usage + "\n"))
        self.assertEqual(WRITER["train_arguments"](["5", "6", "--apply", "--train", "train/x"]), ([5, 6], "train/x"))
        self.assertEqual(WRITER["train_arguments"](["7"]), ([7], None))

    def test_a_dropped_pr_gets_its_comment_status_and_question_and_a_repeat_adds_none(self):
        key = delivery_check.problem_key([LINE])
        title = "Q-7-exemption: approve delivery-check lines on PR #5 (%s)" % key
        env = self.train((2, [LINE]))
        result, text = env.run("verify_train", [5], "train/x")
        self.assertEqual(result, 2)
        self.assertEqual(text.splitlines()[:5], [
            "verify-train: PR #5: drop: " + LINE, "verify-train: PR #5: needs a product-owner exemption: " + LINE,
            "verify-train: PR #5: issue #7 set Not Ready", "verify-train: PR #5: question #55 filed",
            "verify-train: include: none"])
        kinds = [kind for kind, _ in env.writes]
        self.assertEqual(kinds, ["comment", "status", "new-issue"])
        self.assertIn(delivery_check.drop_marker(self.head, "train/x", [LINE]), env.writes[0][1])
        self.assertEqual(env.writes[2][1][:7], [title, env.writes[2][1][1], "Asked", "--kind", "Question", "--parent", "3"])
        self.assertEqual(env.writes[2][1][7:], ["--milestone", "Iter"])

        repeat = self.train((2, [LINE]))
        repeat.comments[7] = [{"html_url": "c", "body": delivery_check.drop_marker(self.head, "train/x", [LINE]), "user": None}]
        repeat.sub_issues = [{"title": title, "state": "open", "number": 56}]
        text = repeat.run("verify_train", [5], "train/x")[1]
        self.assertIn("verify-train: PR #5: question #56 already open", text)
        self.assertEqual([kind for kind, _ in repeat.writes], ["status"])

        for name, change, message in (
                ("no milestone", lambda e: e.task_issue.update(milestone=None), "question not filed: task #7 has no milestone"),
                ("iteration refusal", lambda e: setattr(e, "new_issue", (2, "", "new-issue: Question of #3: the parent's iteration is closed; only the product owner adds anything else\n")),
                 "question not filed: new-issue: Question of #3: the parent's iteration is closed; only the product owner adds anything else; the product owner adds it"),
                ("new-issue failure", lambda e: setattr(e, "new_issue", (1, "", "boom\n")),
                 "error: cannot set Not Ready: new-issue.sh exited 1: boom"),
                ("not a task", lambda e: e.task_issue.update(type={"name": "Bug"}), "error: closing issue #7 is not a Task")):
            with self.subTest(name):
                env = self.train((2, [LINE]))
                change(env)
                self.assertIn("verify-train: PR #5: " + message, env.run("verify_train", [5], "train/x")[1].splitlines())

    def test_a_train_apply_names_why_the_closing_task_cannot_be_used(self):
        other = {"number": 7, "repository": {"owner": {"login": "elsewhere"}, "name": "project"}}
        table = [
            ("ambiguous links", dict(references=[other, dict(other, number=8)], pr_body=""),
             "closing issues are ambiguous: #7, #8"),
            ("another repository", dict(references=[other], pr_body=""),
             "closing issue elsewhere/project#7 is in another repository"),
            ("keyword not linked", dict(references=[], pr_body="Closes #7"), "closing Task #7 is not linked as a closing issue"),
            ("two keywords", dict(references=[], pr_body="Closes #7\nCloses #8"),
             "closing keywords are ambiguous and none is linked: #7, #8"),
            ("nothing", dict(references=[], pr_body="no keywords"), "cannot set Not Ready: no closing Task"),
        ]
        for name, options, reason in table:
            with self.subTest(name):
                env = self.train((2, [LINE]))
                env.references, env.pr_body = options["references"], options["pr_body"]
                result, text = env.run("verify_train", [5], "train/x")
                self.assertEqual(result, 3)
                self.assertIn("verify-train: PR #5: error: " + reason, text.splitlines())
        env = self.train((2, [LINE]))
        env.failing.add(5)
        result, text = env.run("verify_train", [5], "train/x")
        self.assertEqual((result, text.splitlines()[0]), (3, "verify-train: PR #5: error: reading the PR: for 5"))

    def test_the_report_file_holds_the_result_and_an_unwritable_one_is_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.md"
            env = self.train((0, [self.passed]))
            result, text = env.run("main", ["verify-train", "5", "--report", str(path)])
            self.assertEqual(result, 0)
            self.assertEqual(path.read_text(), "### Delivery exemptions (review)\n\n" + text)
            bad = Path(folder) / "missing" / "report.md"
            result, text = self.train((0, [self.passed])).run("verify_train", [5], None, report=str(bad))
            self.assertEqual(result, 3)
            self.assertIn("verify-train: error: report not written: %s: " % bad, text)

    def test_ask_files_the_question_for_uncovered_entries_and_refuses_otherwise(self):
        table = [
            ("filed", (2, [LINE]), 0, "record-exemption: PR #5: question #55 filed"),
            ("nothing uncovered", (0, [self.passed]), 2,
             "record-exemption: PR #5: refused: no uncovered exemptable delivery problems"),
            ("checker error", (1, ["broke"]), 3, "record-exemption: PR #5: error: broke"),
        ]
        for name, output, code, line in table:
            with self.subTest(name):
                self.assertEqual(self.train(output).run("main", ["ask", "5"]), (code, line + "\n"))
        env = self.train((2, [LINE]))
        env.pr_body, env.references = "none", []
        self.assertEqual(env.run("main", ["ask", "5"]), (2, "record-exemption: PR #5: refused: no closing task\n"))
        env = self.train((2, [LINE]))
        env.task_issue.update(type={"name": "Bug"})
        self.assertEqual(env.run("main", ["ask", "5"]), (3, "record-exemption: PR #5: error: closing issue #7 is not a Task\n"))
        env = self.train((2, [LINE]))
        env.task_issue.update(milestone=None)
        self.assertEqual(env.run("main", ["ask", "5"]), (2, "verify-train: PR #5: question not filed: task #7 has no milestone\n"))


if __name__ == "__main__":
    unittest.main()
