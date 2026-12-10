from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
import json
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kit.runtime import exemptions

TOOL = Path(exemptions.__file__).resolve().parents[1] / "scripts" / "record_exemption.py"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    WRITER = runpy.run_path(str(TOOL))

set_status, delivery_check, wiki = WRITER["set_status"], WRITER["delivery_check"], WRITER["exemption_wiki_check"]
REPO = "example/project"
PAGE_PATH = wiki.PAGE
UNTIL = WRITER["UNTIL"]
LINE = "commit abcd1234 has no Refs #7 line"
OLD_LINE = "commit 11112222 has no Lane: Standard line"
SOURCE = "https://github.com/%s/issues/12#issuecomment-42" % REPO
POSTED = "https://github.com/%s/pull/9#issuecomment-900" % REPO
OLD_URL = "https://github.com/%s/pull/8#issuecomment-800" % REPO
ANSWERED = "2026-12-09T15:30:00Z"
RECEIVED = "received by 10:30:00 EST"
QUOTE = "approved"


def page(quote, received, lines=(OLD_LINE,), until=UNTIL, spans="PR #8, task #6"):
    return "\n".join([
        "# Delivery exemptions", "", "- Last changed: 2026-01-01 00:00 EST", "", "## DE-1", "",
        '**Quote:** "%s", %s' % (quote, received), "", "**Source:** https://example.test/q", "",
        "**Spans:** " + spans, "", "**Exempt lines:**", "```", *lines, "```", "", "**Until:** " + until, "",
        "**PR comments:**", "- " + OLD_URL, "", "## Change history", "", "| a | b | c | d | e |", "| - | - | - | - | - |",
        "| old | old | old | old | accepted |", ""])


OTHER_QUOTE_PAGE = page("older", "received by 09:00:00 EST")
SAME_QUOTE_PAGE = page(QUOTE, RECEIVED)


def run_git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Scenario:
    """A bare origin, a clone on the PR's branch at its head, and a fake gh answering for them."""

    def __init__(self, tmp, main_page=OTHER_QUOTE_PAGE, branch_page=None, owner="owner", others=(), dirty=False,
                 comments=(), output=((0, [LINE]), (0, ["exempt (approved %s): %s" % (POSTED, LINE)])), lines=(LINE,),
                 answer_body="approved", answer_author="owner", record_lane="Lane: Standard", pr_extra=None):
        root = Path(tmp)
        self.origin, self.work = root / "origin.git", root / "work"
        run_git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        run_git(root, "init", "-q", "-b", "main", str(self.work))
        for key, value in (("user.name", "t"), ("user.email", "t@example.test"), ("commit.gpgsign", "false")):
            run_git(self.work, "config", key, value)
        run_git(self.work, "remote", "add", "origin", str(self.origin))
        self.write(".process/project.json", json.dumps({} if owner is None else {"productOwnerLogin": owner}))
        self.write(PAGE_PATH, main_page)
        run_git(self.work, "add", "-A")
        run_git(self.work, "commit", "-qm", "main")
        run_git(self.work, "push", "-q", "origin", "main")
        self.main_sha = run_git(self.work, "rev-parse", "HEAD")
        for number, name, text in others:
            run_git(self.work, "checkout", "-q", "-b", name, "main")
            self.write(PAGE_PATH, text)
            run_git(self.work, "commit", "-qam", name)
            run_git(self.work, "push", "-q", "origin", name)
        run_git(self.work, "checkout", "-q", "-b", "feat/pr9", "main")
        if branch_page is not None:
            self.write(PAGE_PATH, branch_page)
            run_git(self.work, "commit", "-qam", "branch page")
        run_git(self.work, "push", "-q", "origin", "feat/pr9")
        self.head = run_git(self.work, "rev-parse", "HEAD")
        if dirty:
            self.write("scratch.txt", "x")
        self.others, self.comments, self.lines, self.posted = [(9, "feat/pr9")] + [(n, b) for n, b, _ in others], \
            list(comments), list(lines), []
        self.output = list(output)
        self.pr = {"number": 9, "body": "Closes #7", "headRefName": "feat/pr9", "headRefOid": self.head,
                   "closingIssuesReferences": [{"number": 7, "repository": {
                       "owner": {"login": REPO.split("/")[0]}, "name": REPO.split("/")[1]}}], **(pr_extra or {})}
        self.record_lane, self.answer_body, self.answer_author, self.calls = record_lane, answer_body, answer_author, []
        self.question = SimpleNamespace(
            kind="Question", repository=REPO, title="Q-7-exemption: approve delivery-check lines on PR #9 (1234abcd)",
            body="Asked\n```\n%s\n```" % "\n".join([LINE, OLD_LINE]), last_edited=None,
            comments=[dict(url=SOURCE, author={"login": answer_author}, createdAt=ANSWERED, updatedAt=ANSWERED,
                           body=answer_body)])

    def write(self, name, text):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def gh(self, *args, **kwargs):
        if args[:2] == ("pr", "view"):
            return self.pr
        if args[:2] == ("pr", "list"):
            return [{"number": n, "headRefName": b} for n, b in self.others]
        if args[:2] == ("api", delivery_check.MAIN_HEAD):
            return {"commit": {"sha": self.main_sha}}
        if "-X" in args:
            self.posted.append(Path(args[-1][6:]).read_text())
            return {"html_url": POSTED}
        if args[0] == "api" and args[-1] == "--slurp":
            return [self.comments]
        raise AssertionError("unexpected gh call %r" % (args,))

    def delivery_check(self, head=None):
        self.calls.append("delivery-check")
        code, lines = self.output.pop(0)
        return code, lines, WRITER["last_line"]("\n".join(lines))

    def record(self, *extra, quote=QUOTE, received=RECEIVED, source=SOURCE):
        argv = ["record", "9", "--quote", quote, "--received", received, "--source", source]
        for line in self.lines:
            argv += ["--line", line]
        out = StringIO()
        with (chdir(self.work), redirect_stdout(out), patch.object(set_status, "gh", self.gh), patch.object(set_status, "REPOSITORY", REPO),
              patch.object(set_status, "issue", lambda number: {"body": "Context\n" + self.record_lane}),
              patch.object(WRITER["Run"], "delivery_check", lambda run, head=None: self.delivery_check(head)),
              patch.object(delivery_check, "read_question", lambda number: self.question)):
            code = WRITER["main"](argv + list(extra))
        return code, out.getvalue().strip()

    def page(self, ref=None):
        return run_git(self.work, "show", "%s:%s" % (ref or "HEAD", PAGE_PATH)) if ref else \
            (self.work / PAGE_PATH).read_text()


class RecordExemptionRecordTests(unittest.TestCase):
    def scenario(self, **options):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Scenario(folder.name, **options)

    def test_an_approval_is_recorded_as_a_new_entry_or_extends_and_reuses_an_existing_one(self):
        env = self.scenario()
        code, line = env.record()
        link = wiki.public_link(2)
        self.assertEqual((code, line), (0, "record-exemption: PR #9: 1 lines exempt at head %s: %s -> %s" % (
            run_git(env.work, "rev-parse", "HEAD"), POSTED, link)))
        self.assertNotEqual(run_git(env.work, "rev-parse", "HEAD"), env.head)
        self.assertEqual(run_git(env.origin, "rev-parse", "feat/pr9"), run_git(env.work, "rev-parse", "HEAD"))
        self.assertEqual(env.posted, [WRITER["comment_body"](QUOTE, RECEIVED, SOURCE, link, [LINE])])
        entry = WRITER["page_entries"](env.page())[2]
        self.assertEqual(WRITER["exempt_of"](entry), [LINE])
        self.assertEqual(WRITER["urls_of"](entry), [POSTED])
        self.assertEqual(WRITER["spans_of"](entry), ["PR #9, task #7"])
        self.assertIn("| Recorded DE-2 for PR #9 (task #7). |", env.page())
        message = run_git(env.work, "log", "-1", "--format=%B")
        self.assertIn("[docs] Record delivery exemption DE-2 for PR #9", message)
        self.assertIn("Refs #7\nLane: Standard", message)

        env = self.scenario(main_page=SAME_QUOTE_PAGE)
        body = WRITER["comment_body"](QUOTE, RECEIVED, SOURCE, wiki.public_link(1), [LINE])
        env.comments = [{"html_url": POSTED, "body": body, "user": {"login": "owner"}},
                        {"html_url": OLD_URL, "body": None, "user": None}]
        code, line = env.record()
        self.assertEqual(code, 0, line)
        self.assertEqual(env.posted, [])
        entry = WRITER["page_entries"](env.page())[1]
        self.assertEqual(WRITER["exempt_of"](entry), [OLD_LINE, LINE])
        self.assertEqual(WRITER["spans_of"](entry), ["PR #8, task #6", "PR #9, task #7"])
        self.assertEqual(WRITER["urls_of"](entry), [OLD_URL, POSTED])
        again = self.scenario(main_page=SAME_QUOTE_PAGE, branch_page=env.page(), output=[
            (2, [LINE]), (0, ["exempt (approved %s): %s" % (POSTED, LINE)])])
        again.comments = env.comments
        before = run_git(again.work, "rev-parse", "HEAD")
        self.assertEqual(again.record()[0], 0)
        self.assertEqual(run_git(again.work, "rev-parse", "HEAD"), before, "an unchanged page is not committed again")

    def test_a_record_is_refused_with_its_reason_before_anything_is_posted(self):
        other_page = page(QUOTE, RECEIVED, until="never")
        pages = {
            "main's project.json names no productOwnerLogin": dict(owner=None),
            "the branch's wiki page lacks DE-1 from main; merge main first": dict(branch_page="# Delivery exemptions\n"),
            "copies of DE-1 disagree on until: feat/other": dict(main_page=SAME_QUOTE_PAGE, others=[(10, "feat/other", other_page)]),
            "DE-1's Until doesn't cover PR #9: never": dict(main_page=other_page),
        }
        for reason, options in pages.items():
            with self.subTest(reason=reason):
                env = self.scenario(**options)
                code, line = env.record()
                self.assertEqual(code, 2, line)
                self.assertEqual(line.split(": refused: ")[0], "record-exemption: PR #9")
                self.assertIn(reason, line)
                self.assertEqual(env.posted, [])
                self.assertEqual(run_git(env.origin, "rev-parse", "feat/pr9"), env.head)
        env = self.scenario()
        answer = env.question.comments[0]
        scratch = env.work / "scratch.txt"
        asked = SimpleNamespace(title=env.question.title, body=env.question.body)
        cases = [
            ("run in a clean checkout of PR #9's branch feat/pr9", lambda: scratch.write_text("x"), {}),
            ("not exemptable: bad line", lambda: setattr(env, "lines", ["bad line"]), {}),
            ("delivery-check does not print this line at head", lambda: env.output.__setitem__(slice(None), [(0, ["something else"])]), {}),
            ("not by owner", lambda: answer.update(author={"login": "reviewer"}), {}),
            ("the answer was edited after it was posted", lambda: answer.update(updatedAt="2026-12-09T15:31:00Z"), {}),
            ("received time received by 10:31:00 EST is not the answer's time %s" % RECEIVED, None,
             dict(received="received by 10:31:00 EST")),
            (WRITER["QUOTE_CHARS"], None, dict(quote='say "x"')),
            ("the source is not the product owner's answer on the exemption question for PR #9: not a question comment",
             None, dict(source="https://github.com/other/repo/issues/1#issuecomment-2")),
            ("run in a clean checkout of PR #9's branch feat/pr9", lambda: env.pr.update(headRefOid="0" * 40), {}),
            ("wrong question", lambda: setattr(env.question, "title", "Q-8-exemption: other"), {}),
            ("not an approval: reply with exactly approved", lambda: answer.update(body="hello"), {}),
            ("quote not in the answer", None, dict(quote="approved:")),
            ("the Question was edited after the answer", lambda: setattr(env.question, "last_edited", "2026-12-09T16:00:00Z"), {}),
            ("answer approves an unasked line: other line", lambda: answer.update(body="approved:\nother line"), dict(quote="approved:")),
            ("line not approved: " + LINE, lambda: answer.update(body="approved:\n" + OLD_LINE), dict(quote="approved:")),
            ("line not asked", lambda: setattr(env.question, "body", "```\n%s\n```" % OLD_LINE), {}),
            ("no answer", lambda: setattr(env.question, "comments", []), {}),
        ]
        for reason, change, options in cases:
            with self.subTest(reason=reason):
                scratch.unlink(missing_ok=True)
                env.lines, env.output, env.posted = [LINE], [(0, [LINE])], []
                answer.update(author={"login": "owner"}, updatedAt=ANSWERED, body="approved")
                env.question.title, env.question.last_edited, env.question.body, env.question.comments = (
                    asked.title, None, asked.body, [answer])
                env.pr["headRefOid"] = env.head
                if change:
                    change()
                code, line = env.record(**options)
                self.assertEqual(code, 2, line)
                self.assertIn(reason, line)
                self.assertEqual(env.posted, [])
                self.assertEqual(run_git(env.origin, "rev-parse", "feat/pr9"), env.head)

    def test_a_failure_is_an_error_before_the_comment_and_a_failure_after_it(self):
        env = self.scenario()
        env.pr = {"number": 9}
        self.assertEqual(env.record()[1], "record-exemption: PR #9: error: reading the PR: unexpected output: KeyError('headRefName')")
        env = self.scenario(output=[(1, ["delivery-check broke"])])
        self.assertEqual(env.record(), (3, "record-exemption: PR #9: error: delivery-check: delivery-check broke"))
        env = self.scenario(record_lane="no lane here")
        self.assertIn("error: reading the task: unexpected output", env.record()[1])
        env = self.scenario(output=[(0, [LINE]), (1, ["read back broke"])])
        code, line = env.record()
        self.assertEqual(code, 4)
        self.assertIn("failed: delivery-check read-back exited 1: read back broke; posted %s; wiki entry %s committed "
                      % (POSTED, wiki.public_link(2)), line)
        env = self.scenario(output=[(0, [LINE]), (0, ["no exemption shown"])])
        code, line = env.record()
        self.assertEqual(code, 4)
        self.assertIn("does not exempt %s; posted %s" % (LINE, POSTED), line)
        env = self.scenario()
        run_git(env.work, "remote", "set-url", "origin", str(env.origin) + "-gone")
        code, line = env.record()
        self.assertEqual(code, 4)
        self.assertRegex(line, r"failed: push: .*; posted %s; wiki entry %s committed [0-9a-f]{40}$"
                         % (POSTED, wiki.public_link(2)))


if __name__ == "__main__":
    unittest.main()
