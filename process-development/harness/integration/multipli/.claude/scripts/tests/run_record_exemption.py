"""Tests for ../record-exemption.sh (#2334): recording a product-owner delivery exemption (the PR comment and the wiki
entry, linked both ways) and verifying one. Each test runs the script with the fake `gh` (fake-gh/) first on PATH, through
run_set_status.run, in a clone of a bare `origin` whose commits come from the synthetic repository of
run_delivery_check.py: main holds the real wiki page and .process/project.json naming the owner, and each PR is a branch
of own commits that lack their Refs line, with a clean head. The script commits and pushes the page to that bare
origin, never a real remote. Each TestCase class names the acceptance criteria it covers.

Usage: python3 -I -B run_record_exemption.py [unittest arguments]
"""
import ast
import collections
import datetime
import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.abspath(os.path.join(here, "..")))
sys.dont_write_bytecode = True
import run_delivery_check as dc  # noqa: E402  (the synthetic repository, git_in and make_commit)
import run_delivery_exemptions as de  # noqa: E402  (the owner's project data)
import delivery_check  # noqa: E402
import exemption_wiki_check  # noqa: E402
import record_exemption  # noqa: E402

fake = dc.fake
ROOT = os.path.abspath(os.path.join(here, "..", "..", ".."))
RECORD = os.path.abspath(os.path.join(here, "..", "record-exemption.sh"))
WIKI_CHECK = os.path.abspath(os.path.join(here, "..", "exemption-wiki-check.sh"))
PAGE = "wiki/context/Delivery-Exemptions.md"
SOURCE_REPO = dc.REPOSITORY.name
OWNER = de.OWNER
USAGE = ('record-exemption: usage: record-exemption.sh record <pr> --quote <text> --received "received by HH:MM:SS EST" '
         "--source <https url> --line <line> [--line <line>]... | record-exemption.sh verify <pr> | "
         "record-exemption.sh verify-train <pr> [<pr>]... [--apply --train <train branch>]")
# The product owner's answer on the exemption Question approves every asked line, and the quote is its whole text
# (#2324 criterion 9).
ANSWER = "approved"
QUOTE = ANSWER
RECEIVED = "received by 10:11:12 EST"
ANSWER_AT = "2026-11-20T15:11:12Z"
APPROVAL_REFUSAL = "not an approval: reply with exactly approved or approved: followed by the approved lines"
SOURCE = "https://github.com/DiscipledChurch/multipli/issues/2334#issuecomment-1"
QUOTE_VALUE = '"%s", %s' % (QUOTE, RECEIVED)
UNTIL = "while the commit is one of the PR's own commits; once it leaves them, delivery-check prints the entry as unused"
JUSTIFICATION = "Product-owner exemption of delivery-check lines (#2334)."
NOT_EXEMPTABLE = ('refused: not exemptable: %s: only "commit <8 hex digits> has no Refs #<task> line" or "commit <8 hex '
                  'digits> has no Lane: <Lane> line" may be exempt; a body check, a test, build, matrix, CodeQL, conflict '
                  'or review result, or an unnamed commit never is (.process/project/delivery-exemptions.md, An entry)')
with open(os.path.join(ROOT, PAGE), encoding="utf-8") as _page:
    REAL_PAGE = _page.read()
EXISTING_IDS = {int(value) for value in re.findall(r"^## DE-(\d+)$", REAL_PAGE, re.MULTILINE)}
NEXT = max(EXISTING_IDS) + 1
REAL_UNTIL = ("while the commit is one of PR #2126's own commits; once it leaves them, delivery-check prints the entry as "
              "unused")
# The real page with each entry's Until set to the one the script writes, so an entry can be extended for another PR.
SCRIPT_PAGE = REAL_PAGE.replace(REAL_UNTIL, UNTIL)
# DE-1 with each of its two approvals an answer `approved` (the only quote an exemption Question's answer holds, #2324),
# at its two times, so a new record can match one of several approvals.
DE1_QUOTES = ('"Q-2081-refs: approved", received by 16:10:18 EST; "Q-2081-complete: A but also ensure that the comments '
              'inform the hourly and daily train merges how to test for this and that this has been approved.", received '
              'by 16:14:23 EST')
APPROVED_QUOTES = '"approved", received by 16:10:18 EST; "approved", received by 16:14:23 EST'
APPROVED_PAGE = REAL_PAGE.replace(DE1_QUOTES, APPROVED_QUOTES)
APPROVED_SCRIPT_PAGE = SCRIPT_PAGE.replace(DE1_QUOTES, APPROVED_QUOTES)
COUNTER = itertools.count(1)
Pr = collections.namedtuple("Pr", "number task branch head lines work")


def page_at(sha):
    return subprocess.run(["git", "-C", SOURCE_REPO, "show", "%s:%s" % (sha, PAGE)], capture_output=True, text=True,
                          check=True).stdout


def link(number):
    return exemption_wiki_check.public_link(number)


def url(number, identifier=9001):
    return "https://github.com/DiscipledChurch/multipli/pull/%d#issuecomment-%d" % (number, identifier)


def expected_body(quote, received, source, wiki, lines):
    return ('## Product-owner delivery exemption\n\n**Approval (product owner):**\n- "%s", %s\n\n**Source:** %s\n\n'
            "**Wiki entry:** %s\n\n**Exempt lines:**\n```\n%s\n```\n" % (quote, received, source, wiki, "\n".join(lines)))


def entry_text(number, quote_value, source, spans, lines, urls):
    return ("## DE-%d\n\n**Quote:** %s\n\n**Source:** %s\n\n**Spans:** %s\n\n**Exempt lines:**\n```\n%s\n```\n\n"
            "**Until:** %s\n\n**PR comments:**\n%s\n" % (number, quote_value, source, spans, "\n".join(lines), UNTIL,
                                                         "\n".join("- " + u for u in urls)))


def args_for(pr, lines=None, quote=QUOTE, received=RECEIVED, source=SOURCE):
    return (["record", str(pr.number), "--quote", quote, "--received", received, "--source", source]
            + [part for line in (pr.lines if lines is None else lines) for part in ("--line", line)])


def owner_comment(address, body, login=OWNER, identifier=11):
    return {"id": identifier, "html_url": address, "user": None if login is None else {"login": login}, "body": body}


def task_record(task, parent=1):
    """The task's REST record: a Task under `parent`, with its Lane line, a stream label and a milestone."""
    record = dc.issue_record(task, parent)
    record.update(body=dc.ISSUE_BODY, labels=[{"name": "stream:tools"}, {"name": "tooling"}],
                  milestone={"title": "MVP"}, title="Task %d" % task)
    return record


def parent_record(number=1):
    """The tasks' parent, a Requirement."""
    return dict(dc.issue_record(number, kind="Requirement"), title="Requirement %d" % number)


def question_body(lines):
    """An exemption Question's body: the asked lines in one fenced block."""
    return "### Question\n\nApprove these?\n\n```\n%s\n```\n" % "\n".join(lines)


def question_fixture(pr, lines, title=None, answer=ANSWER, login=OWNER, kind="Question", body=None,
                     pull_request=False, created_at=ANSWER_AT, edited_at=None, updated_at=None):
    """(the REST record of the exemption Question #2334 for `pr` asking `lines` (or holding `body`; with
    `pull_request`, the record of a pull request), the answer comment SOURCE on it)."""
    record = dict(dc.start.rest_issue(2334), type={"name": kind}, body=body or question_body(lines),
                  title=title or question_title(pr, lines), lastEditedAt=edited_at)
    if pull_request:
        record["pull_request"] = {"url": "https://api.github.com/repos/DiscipledChurch/multipli/pulls/2334"}
    return record, dict(owner_comment(SOURCE, answer, login=login, identifier=1),
                        created_at=created_at, updated_at=created_at if updated_at is None else updated_at)


def problem_key(lines):
    return hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()[:8]


def question_title(pr, lines):
    return "Q-%d-exemption: approve delivery-check lines on PR #%d (%s)" % (pr.task, pr.number, problem_key(lines))


class World:
    """A bare origin with main (the real page, the owner's project data), PR branches on it, and a checkout per PR."""

    def __init__(self, case, project=None, page=None):
        self.dir = tempfile.mkdtemp(prefix="record-exemption-test-")
        case.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.tag = "w%d" % next(COUNTER)
        self.origin = os.path.join(self.dir, "origin.git")
        dc.git_in(self.dir, "init", "-q", "--bare", "-b", "main", self.origin)
        self.project = project or de.owner_project()
        self.main = dc.make_commit(dc.COMMITS["m2"], {dc.PROJECT_PATH: self.project, PAGE: page or REAL_PAGE}, "main")
        self.publish(self.main, "main")
        self.fetch()

    def publish(self, sha, ref):
        dc.git_in(SOURCE_REPO, "push", "-q", "--force", self.origin, "%s:refs/heads/%s" % (sha, ref))

    def fetch(self):
        dc.git_in(SOURCE_REPO, "fetch", "-q", self.origin, "+refs/heads/*:refs/rec/%s/*" % self.tag)

    def pr(self, number, task, bad=2, base=None, missing_lane=False):
        """PR `number` for `task`: `bad` own commits with no Refs line, then a clean head, on a new branch."""
        parent = base or self.main
        text, lines = page_at(parent), []
        for index in range(bad):
            parent = dc.make_commit(parent, {dc.PROJECT_PATH: self.project, PAGE: text,
                                             "own-%s-%d-%d.txt" % (self.tag, number, index): "x\n"},
                                    dc.message("[tools] Own commit %d" % index,
                                               "Lane: High" if missing_lane else "Lane: Standard"))
            lines.append("commit %s has no Refs #%d line" % (parent[:8], task))
        if missing_lane:
            parent = dc.make_commit(parent, {dc.PROJECT_PATH: self.project, PAGE: text,
                                             "lane-%s-%d.txt" % (self.tag, number): "x\n"},
                                    dc.message("[tools] Own Lane commit", "Refs #%d" % task))
            lines.append("commit %s has no Lane: High line" % parent[:8])
        head = dc.make_commit(parent, {dc.PROJECT_PATH: self.project, PAGE: text,
                                       "head-%s-%d.txt" % (self.tag, number): "x\n"},
                              dc.message("[tools] Head", "Lane: %s\nRefs #%d" % ("High" if missing_lane else "Standard", task)))
        branch = "issue-%d-%s-pr%d" % (task, self.tag, number)
        self.publish(head, branch)
        return Pr(number, task, branch, head, lines, None)

    def checkout(self, pr):
        work = os.path.join(self.dir, "work%d" % pr.number)
        dc.git_in(self.dir, "clone", "-q", self.origin, work)
        dc.git_in(work, "checkout", "-q", "-b", pr.branch, "origin/" + pr.branch)
        return pr._replace(work=work)

    def merge(self, pr):
        """What merging the PR does here: main moves to the PR's pushed head."""
        self.main = dc.git_in(self.origin, "rev-parse", "refs/heads/" + pr.branch)
        dc.git_in(self.origin, "update-ref", "refs/heads/main", self.main)
        self.fetch()

    def state(self, pr, comments=(), others=(), asked=None, question=None, **flags):
        """The fake gh state of one run for `pr`: its task (a Task under the Requirement #1), main, its comments, and
        the exemption Question #2334 for this PR whose comment SOURCE is the owner's answer (question_fixture)."""
        body = "- Head: %s\n\nCloses #%d\nRefs #1\nLane: Standard\n" % (pr.head[:8], pr.task)
        issues = {str(pr.task): task_record(pr.task), "1": parent_record()}
        question = dict(question or {})
        lines = question.pop("lines", pr.lines if asked is None else asked)
        issues["2334"], answer = question_fixture(pr, lines, **question)
        value = fake.scenario(
            [fake.item(pr.task, "In Progress")], rest_issues=issues, main_sha=self.main,
            delivered_pr={"number": pr.number, "body": body, "headRefName": pr.branch, "headRefOid": pr.head,
                          "commits": [], "closingIssuesReferences": [dc.closing_reference(pr.task)]},
            delivered_head_ref={"git_dir": self.origin, "ref": "refs/heads/" + pr.branch},
            comments={str(pr.number): list(comments)}, slurp_raw={"2334": [[answer]]},
            pr_list=[{"number": o.number, "headRefName": o.branch} for o in (pr, *others)])
        value.update(flags)
        return value

    def run(self, pr, args, command=RECORD, comments=(), others=(), question=None, **flags):
        asked = [args[index + 1] for index in range(len(args) - 1) if args[index] == "--line"] or None
        question = dict(question or {})
        if "--received" in args and "created_at" not in question:
            received = args[args.index("--received") + 1]
            if re.fullmatch(r"received by (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d EST", received):
                local = datetime.datetime.fromisoformat("2026-11-20T" + received[12:20] + "-05:00")
                question["created_at"] = local.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
        return self.execute(args, self.state(pr, comments, others, asked, question, **flags), pr.work, command)

    def execute(self, args, state, work, command=RECORD, capture_delivery=False):
        def shim(tmp):
            path = os.path.join(tmp, "shim.sh")
            launch = '"%s"' % command
            if capture_delivery:
                trace = Path(tmp, "trace.py")
                trace.write_text(
                    "import json, os, sys\n"
                    "sys.path.insert(0, %r)\n" % os.path.dirname(RECORD)
                    + "import record_exemption\n"
                    "original = record_exemption.Run.delivery_check\n"
                    "def captured(self, *args, **kwargs):\n"
                    "    result = original(self, *args, **kwargs)\n"
                    "    with open(os.environ['FAKE_GH_LOG'], 'a') as log:\n"
                    "        print(json.dumps(['delivery-check output', self.pr, result[1]]), file=log)\n"
                    "    return result\n"
                    "record_exemption.Run.delivery_check = captured\n"
                    "sys.exit(record_exemption.main(sys.argv[1:]))\n")
                launch = '"%s" -I -B "%s"' % (sys.executable, trace)
            with open(path, "w") as f:
                f.write('#!/bin/bash\ncd "%s" || exit 99\nexec %s "$@"\n' % (work, launch))
            os.chmod(path, 0o755)
            return path

        def environment(env):
            names = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
                     "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_NOSYSTEM": "1"}
            return {**env, "TMPDIR": env["HOME"], **names}

        return fake.run(list(args), state, command=shim, environment=environment)

    def wiki_check(self, pr, comments):
        """exemption-wiki-check.sh for the PR against the current main, in the PR's checkout."""
        state = {"main_sha": self.main, "comments": {str(pr.number): comments}}
        return self.execute([str(pr.number)], state, pr.work, WIKI_CHECK)


def posts(result):
    return [call for call in result.calls if "POST" in call]


def head_of(pr):
    return dc.git_in(pr.work, "rev-parse", "HEAD")


def read_page(pr):
    with open(os.path.join(pr.work, PAGE), encoding="utf-8", newline="") as f:
        return f.read()


class RecordCase(unittest.TestCase):
    def setUp(self):
        self.world = World(self)

    def prepared(self, number=7, task=3, bad=2, world=None, **kwargs):
        world = world or self.world
        return world.checkout(world.pr(number, task, bad, **kwargs))

    def assertResult(self, result, code, line):
        """The run printed exactly `line` (and a newline) and nothing on stderr, and exited `code`."""
        self.assertEqual((code, line + "\n", ""), (result.code, result.out, result.err))

    def assertUntouched(self, pr, result, before_page, before_head):
        """Nothing was posted, written or committed."""
        self.assertEqual([], posts(result))
        self.assertEqual(before_page, read_page(pr))
        self.assertEqual(before_head, head_of(pr))

    def success(self, pr, result, lines=None, address=None, wiki=None):
        count = len(pr.lines if lines is None else lines)
        return "record-exemption: PR #%d: %d lines exempt at head %s: %s -> %s" % (
            pr.number, count, head_of(pr), address or url(pr.number), wiki or link(NEXT))

    def expected_page(self, old, pr, entry, number=NEXT, replaced=None):
        """`old` with the page's two stamps set from the written page, the entry added (or `replaced` swapped for it)."""
        written = read_page(pr)
        stamp = re.search(r"^- Last changed: (\d{4}-\d\d-\d\d \d\d:\d\d EST)$", written, re.M).group(1)
        old_stamp = re.search(r"^- Last changed: .*$", old, re.M).group(0)
        text = old.replace(old_stamp, "- Last changed: " + stamp)
        row = "| %s | Recorded DE-%d for PR #%d (task #%d). | %s | %s | accepted |" % (
            stamp, number, pr.number, pr.task, JUSTIFICATION, QUOTE_VALUE.replace("|", "\\|"))
        last = [line for line in text.split("\n") if line.startswith("| 20")][-1]
        text = text.replace(last + "\n", last + "\n" + row + "\n")
        if replaced is not None:
            return text.replace(replaced, entry)
        return text.rstrip("\n") + "\n\n" + entry


class ArgumentTests(RecordCase):
    """Criteria 1, 3 and 10: the bad arguments, and the input refused before any call: no quote, no received-by time,
    no line (the product owner's quote and time are never invented)."""

    def test_bad_arguments_print_the_usage(self):
        pr = self.prepared()
        full = args_for(pr)
        rows = [[], ["bogus"], ["record"], ["record", "x"], ["record", "0"], ["record", "07"], ["verify"],
                ["verify", "x"], ["verify", "7", "8"], ["record", "7", "--bogus", "x"], ["record", "7", "--quote"],
                full + ["--quote", "again"], full[:-1], ["record", "7", "stray"]]
        for args in rows:
            with self.subTest(args=args):
                result = self.world.run(pr, args)
                self.assertResult(result, 1, USAGE)
                self.assertEqual([], result.calls)

    def test_input_without_a_quote_a_time_a_line_or_a_source_is_refused_before_any_call(self):
        pr = self.prepared()
        before_page, before_head = read_page(pr), head_of(pr)
        base = ["record", "7"]
        quote, received = ["--quote", QUOTE], ["--received", RECEIVED]
        source, line = ["--source", SOURCE], ["--line", pr.lines[0]]
        must = "; it must be received by HH:MM:SS EST"
        rows = [("no quote", base + received + source + line),
                ("no quote", base + ["--quote", ""] + received + source + line),
                ("no quote", base + ["--quote", "  "] + received + source + line),
                ("no received-by time", base + quote + source + line),
                ("malformed time: 16:10 EST" + must, base + quote + ["--received", "16:10 EST"] + source + line),
                ("malformed time: received by 24:00:00 EST" + must,
                 base + quote + ["--received", "received by 24:00:00 EST"] + source + line),
                ("malformed time: received by 16:10:18 EDT" + must,
                 base + quote + ["--received", "received by 16:10:18 EDT"] + source + line),
                ("malformed time: received by 16:10:18 EST\\nextra" + must,
                 base + quote + ["--received", "received by 16:10:18 EST\nextra"] + source + line),
                ("no line", base + quote + received + source),
                ("no source link", base + quote + received + line),
                ("no source link", base + quote + received + ["--source", "http://example.com/x"] + line)]
        for reason, args in rows:
            with self.subTest(reason=reason, args=args):
                result = self.world.run(pr, args)
                self.assertResult(result, 2, "record-exemption: PR #7: refused: " + reason)
                self.assertEqual([], result.calls)
                self.assertUntouched(pr, result, before_page, before_head)

    def test_a_quote_the_comment_format_cannot_hold_is_refused(self):
        pr = self.prepared()
        before_page, before_head = read_page(pr), head_of(pr)
        reason = ("the quote holds a double quotation mark (or a line break), which the #2323 comment format can't hold "
                  "exactly (.process/project/delivery-exemptions.md, The comment, part 2); the quote is never changed")
        for quote in ('say "yes"', "two\nlines", "carriage\rreturn"):
            with self.subTest(quote=quote):
                result = self.world.run(pr, args_for(pr, quote=quote))
                self.assertResult(result, 2, "record-exemption: PR #7: refused: " + reason)
                self.assertEqual([], result.calls)
                self.assertUntouched(pr, result, before_page, before_head)

    def test_diagnostics_stay_one_escaped_line(self):
        pr = self.prepared()
        result = self.world.run(pr, args_for(pr, lines=["commit 1a2b3c4d has no Refs #7 line\nother"]))
        self.assertResult(result, 2, "record-exemption: PR #7: " + NOT_EXEMPTABLE % "commit 1a2b3c4d has no Refs #7 line\\nother")
        result = self.world.run(pr, args_for(pr, received="received by 16:10:18 EST\nextra\t\x01\\"))
        self.assertResult(result, 2, "record-exemption: PR #7: refused: malformed time: received by 16:10:18 EST"
                          "\\nextra\\t\\x01\\\\; it must be received by HH:MM:SS EST")


class RecordTests(RecordCase):
    """Criteria 1, 4, 5, 6 and 7: a valid run posts the comment, writes and pushes the entry, links both ways and reads
    delivery-check back."""

    def record(self, pr=None, **kwargs):
        pr = pr or self.prepared()
        result = self.world.run(pr, args_for(pr), **kwargs)
        self.assertResult(result, 0, self.success(pr, result))
        return pr, result

    def test_a_valid_run_prints_the_success_line(self):
        self.record()

    def test_the_comment_is_posted_in_the_exemption_format(self):
        pr, result = self.record()
        self.assertEqual(1, len(posts(result)))
        body = result.final["comments"]["7"][-1]["body"]
        self.assertEqual(expected_body(QUOTE, RECEIVED, SOURCE, link(NEXT), pr.lines), body)
        self.assertEqual((pr.lines, []), delivery_check.parse_exemption(body))

    def test_a_quote_with_special_characters_round_trips_byte_for_byte(self):
        pr = self.prepared()
        quote = "it's `x` **bold** #3 | café — done"
        # Exercise the format at the rendering boundary. The answer gate only accepts "approved" or "approved:".
        body = record_exemption.comment_body(quote, RECEIVED, SOURCE, link(NEXT), pr.lines)
        quote_value = record_exemption.approval(quote, RECEIVED)
        entry = record_exemption.fresh_entry(quote_value, SOURCE, pr.number, pr.task, pr.lines, url(pr.number))
        page = record_exemption.written(REAL_PAGE, NEXT, None, entry)
        page = record_exemption.stamped(page, NEXT, pr.number, pr.task, quote_value, "2026-11-20 10:11 EST")
        self.assertIn('- "%s", %s\n' % (quote, RECEIVED), body)
        self.assertIn('**Quote:** "%s", %s\n' % (quote, RECEIVED), page)
        self.assertIn("| accepted |", page)
        self.assertIn('"%s", %s' % (quote.replace("|", "\\|"), RECEIVED), page)
        self.assertEqual((pr.lines, []), delivery_check.parse_exemption(body))
        self.world.main = dc.make_commit(self.world.main, {dc.PROJECT_PATH: self.world.project, PAGE: page}, "main")
        self.world.publish(self.world.main, "main")
        dc.git_in(pr.work, "fetch", "-q", "origin", "main")
        self.assertResult(self.world.wiki_check(pr, [owner_comment(url(pr.number), body)]), 0,
                          "PR #7: every exemption wiki link resolves")

    def test_a_whitespace_variant_of_the_wiki_line_is_not_reused(self):
        pr = self.prepared()
        exact = expected_body(QUOTE, RECEIVED, SOURCE, link(NEXT), pr.lines)
        variant = exact.replace(link(NEXT) + "\n", link(NEXT) + " \n")
        result = self.world.run(pr, args_for(pr), comments=[owner_comment(url(7, 5001), variant)])
        self.assertEqual(0, result.code, result.out)
        self.assertEqual(1, len(posts(result)))
        self.assertEqual(exact, result.final["comments"]["7"][-1]["body"])

    def test_the_wiki_entry_is_written_with_every_field(self):
        pr, result = self.record()
        written = read_page(pr)
        entry = entry_text(NEXT, QUOTE_VALUE, SOURCE, "PR #7, task #3", pr.lines, [url(7)])
        self.assertEqual(self.expected_page(REAL_PAGE, pr, entry), written)
        entries = exemption_wiki_check.split_entries(written)[0]
        self.assertEqual([], exemption_wiki_check.entry_problems(entries[NEXT]))
        self.assertEqual({url(7)}, exemption_wiki_check.back_links(entries[NEXT]))

    def test_the_entry_is_committed_and_pushed_on_the_prs_branch(self):
        pr, result = self.record()
        new = head_of(pr)
        self.assertEqual(new, dc.git_in(self.world.origin, "rev-parse", "refs/heads/" + pr.branch))
        self.assertEqual(pr.head, dc.git_in(pr.work, "rev-parse", "HEAD~1"))
        self.assertEqual("[docs] Record delivery exemption DE-%d for PR #7\n\nRefs #3\nLane: Standard" % NEXT,
                         dc.git_in(pr.work, "log", "-1", "--format=%B"))
        self.assertEqual(PAGE, dc.git_in(pr.work, "show", "--name-only", "--format=", "HEAD"))

    def test_the_comment_and_the_entry_link_to_each_other(self):
        pr, result = self.record()
        comment = result.final["comments"]["7"][-1]
        self.assertIn("**Wiki entry:** " + link(NEXT) + "\n", comment["body"])
        self.world.merge(pr)
        check = self.world.wiki_check(pr, [comment])
        self.assertResult(check, 0, "PR #7: every exemption wiki link resolves")

    def test_a_line_delivery_check_does_not_print_is_refused(self):
        pr = self.prepared()
        before_page, before_head = read_page(pr), head_of(pr)
        absent = "commit 1a2b3c4d has no Refs #3 line"
        result = self.world.run(pr, args_for(pr, lines=[pr.lines[0], absent]))
        self.assertResult(result, 2, "record-exemption: PR #7: refused: delivery-check does not print this line at head "
                          "%s: %s" % (pr.head, absent))
        self.assertUntouched(pr, result, before_page, before_head)

    def test_lines_that_are_not_exemptable_are_refused_naming_the_rule(self):
        pr = self.prepared()
        before_page, before_head = read_page(pr), head_of(pr)
        rows = ["the body has no Head: <sha> line", "commit 1a2b3c4d holds a closing keyword; use Refs #7",
                "test RecordTests.test_x failed", "dotnet build failed: Build FAILED", "matrix row unit-tools failed",
                "CodeQL alert py/path-injection open", "merge conflict in wiki/context/Delivery-Exemptions.md",
                "review by copilot: changes requested", "commit * has no Refs #7 line", "commit has no Lane: High line",
                "commit 1a2b3c4 has no Refs #7 line"]
        for line in rows:
            with self.subTest(line=line):
                result = self.world.run(pr, args_for(pr, lines=[line]))
                self.assertResult(result, 2, "record-exemption: PR #7: " + NOT_EXEMPTABLE % line)
                self.assertUntouched(pr, result, before_page, before_head)

    def test_a_run_outside_a_clean_checkout_of_the_head_is_refused(self):
        for name in ("unclean", "behind", "other branch"):
            with self.subTest(name=name):
                world = World(self)
                pr = self.prepared(world=world)
                if name == "unclean":
                    with open(os.path.join(pr.work, "stray.txt"), "w") as f:
                        f.write("x\n")
                elif name == "behind":
                    dc.git_in(pr.work, "reset", "-q", "--hard", "HEAD~1")
                else:
                    dc.git_in(pr.work, "checkout", "-q", "-b", "other")
                before_head = head_of(pr)
                result = world.run(pr, args_for(pr))
                self.assertResult(result, 2, "record-exemption: PR #7: refused: run in a clean checkout of PR #7's "
                                  "branch %s at its head %s" % (pr.branch, pr.head))
                self.assertEqual([], posts(result))
                self.assertEqual(before_head, head_of(pr))

    def test_a_main_that_names_no_owner_is_refused(self):
        world = World(self, project='{"name": "x"}\n')
        pr = self.prepared(world=world)
        result = world.run(pr, args_for(pr))
        self.assertResult(result, 2, "record-exemption: PR #7: refused: main's project.json names no productOwnerLogin")
        self.assertEqual([], posts(result))

    def test_a_failed_read_before_posting_is_error_three(self):
        pr = self.prepared()
        result = self.world.run(pr, args_for(pr), raw_error={"view": "HTTP 502: Bad Gateway"})
        self.assertResult(result, 3, "record-exemption: PR #7: error: reading the PR: gh pr view failed (exit 1): "
                          "HTTP 502: Bad Gateway")
        self.assertEqual([], posts(result))

    def test_a_failed_post_is_error_three_and_writes_nothing(self):
        pr = self.prepared()
        before_page, before_head = read_page(pr), head_of(pr)
        result = self.world.run(pr, args_for(pr), fail_comment_post=True)
        self.assertResult(result, 3, "record-exemption: PR #7: error: posting the comment: gh api "
                          "repos/DiscipledChurch/multipli/issues/7/comments failed (exit 1): fake gh: HTTP 502: Bad Gateway")
        self.assertEqual(before_page, read_page(pr))
        self.assertEqual(before_head, head_of(pr))


class ReadBackTests(RecordCase):
    """Criterion 7: the exit-4 line names what failed, what was posted and the entry, after the posting."""

    def test_a_comment_delivery_check_no_longer_sees_is_exit_four(self):
        pr = self.prepared()
        result = self.world.run(pr, args_for(pr), hide_posted=True)
        self.assertResult(result, 4, "record-exemption: PR #7: failed: delivery-check at head %s does not exempt %s; "
                          "posted %s; wiki entry %s committed %s" % (head_of(pr), pr.lines[0], url(7), link(NEXT),
                                                                      head_of(pr)))

    def test_a_read_back_that_delivery_check_cannot_make_is_exit_four(self):
        pr = self.prepared()
        result = self.world.run(pr, args_for(pr), fail_pr_view_after_post=True)
        self.assertResult(result, 4, "record-exemption: PR #7: failed: delivery-check read-back exited 3: "
                          "delivery-check: gh pr view failed (exit 1): fake gh: HTTP 502: Bad Gateway; posted %s; "
                          "wiki entry %s committed %s" % (url(7), link(NEXT), head_of(pr)))

    def test_a_refused_push_is_exit_four(self):
        pr = self.prepared()
        hook = os.path.join(self.world.origin, "hooks", "pre-receive")
        with open(hook, "w") as f:
            f.write("#!/bin/sh\necho refused >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        result = self.world.run(pr, args_for(pr))
        self.assertResult(result, 4, "record-exemption: PR #7: failed: push: error: failed to push some refs to '%s'; "
                          "posted %s; wiki entry %s committed %s" % (self.world.origin, url(7), link(NEXT), head_of(pr)))
        self.assertEqual(pr.head, dc.git_in(self.world.origin, "rev-parse", "refs/heads/" + pr.branch))


class GuardTests(RecordCase):
    """Criterion 7 and the exit-3 and exit-4 lines: the guards on a failed read or write."""

    def test_an_open_pr_list_at_its_limit_is_error_three(self):
        pr = self.prepared()
        listed = [{"number": 100 + n, "headRefName": "issue-9-x%d" % n} for n in range(200)]
        result = self.world.run(pr, args_for(pr), pr_list=listed)
        self.assertResult(result, 3, "record-exemption: PR #7: error: listing the open PRs: the list reached its limit "
                          "of 200")
        self.assertEqual([], posts(result))

    def test_a_main_head_missing_from_the_repository_is_error_three(self):
        pr = self.prepared()
        missing = "1" * 40
        result = self.world.run(pr, args_for(pr), main_reads=[self.world.main, missing])
        self.assertResult(result, 3, "record-exemption: PR #7: error: reading main's head: main's head %s isn't in this "
                          "repository; fetch it" % missing)
        self.assertEqual([], posts(result))

    def test_output_of_an_unexpected_shape_is_error_three(self):
        pr = self.prepared()
        state = self.world.state(pr)
        del state["delivered_pr"]["headRefName"]
        result = self.world.execute(args_for(pr), state, pr.work)
        self.assertResult(result, 3, "record-exemption: PR #7: error: reading the PR: unexpected output: "
                          "KeyError('headRefName')")
        self.assertEqual([], posts(result))

    def test_a_failed_page_write_after_the_post_is_exit_four(self):
        pr = self.prepared()
        os.chmod(os.path.join(pr.work, PAGE), 0o444)
        result = self.world.run(pr, args_for(pr))
        self.assertResult(result, 4, "record-exemption: PR #7: failed: page write: unexpected output: "
                          "PermissionError(13, 'Permission denied'); posted %s; wiki entry %s committed none"
                          % (url(7), link(NEXT)))
        self.assertEqual(pr.head, head_of(pr))

    def test_a_failed_commit_after_the_post_is_exit_four(self):
        pr = self.prepared()
        hook = os.path.join(pr.work, ".git", "hooks", "pre-commit")
        with open(hook, "w") as f:
            f.write("#!/bin/sh\necho no commits today >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        result = self.world.run(pr, args_for(pr))
        self.assertResult(result, 4, "record-exemption: PR #7: failed: commit: no commits today; posted %s; wiki entry "
                          "%s committed none" % (url(7), link(NEXT)))
        self.assertEqual(pr.head, head_of(pr))


class IdempotenceTests(RecordCase):
    """Criterion 8: the same input twice posts one comment, makes one entry and prints the same line."""

    def test_the_same_input_twice_posts_one_comment_and_one_entry(self):
        pr = self.prepared()
        first = self.world.run(pr, args_for(pr))
        written, head = read_page(pr), head_of(pr)
        second = self.world.run(pr, args_for(pr), comments=first.final["comments"]["7"])
        self.assertEqual(first.out, second.out)
        self.assertResult(second, 0, self.success(pr, second))
        self.assertEqual([], posts(second))
        self.assertEqual(written, read_page(pr))
        self.assertEqual(head, head_of(pr))
        self.assertEqual(1, len(re.findall(r"^\*\*Quote:\*\* %s$" % re.escape(QUOTE_VALUE), read_page(pr), re.M)))

    def test_other_lines_with_the_same_quote_post_a_new_comment_and_extend_the_entry(self):
        pr = self.prepared(bad=3)
        first = self.world.run(pr, args_for(pr, lines=pr.lines[:2]))
        second = self.world.run(pr, args_for(pr, lines=pr.lines), comments=first.final["comments"]["7"])
        self.assertResult(second, 0, self.success(pr, second, address=url(7, 9002)))
        self.assertEqual(1, len(posts(second)))
        entry = entry_text(NEXT, QUOTE_VALUE, SOURCE, "PR #7, task #3", pr.lines, [url(7), url(7, 9002)])
        self.assertIn("\n" + entry, read_page(pr))
        self.assertEqual(1, read_page(pr).count("## DE-%d\n" % NEXT))


class SecondPrTests(RecordCase):
    """Criterion 9: a second PR with the same quote and time reuses the one entry."""

    def test_after_the_first_pr_merged(self):
        world = World(self)
        first = self.prepared(7, 3, world=world)
        run = world.run(first, args_for(first))
        world.merge(first)
        second = self.prepared(8, 4, bad=1, world=world)
        result = world.run(second, args_for(second))
        self.assertResult(result, 0, self.success(second, result))
        written = read_page(second)
        self.assertEqual(1, written.count("## DE-%d\n" % NEXT))
        self.assertNotIn("## DE-%d\n" % (NEXT + 1), written)
        entry = entry_text(NEXT, QUOTE_VALUE, SOURCE, "PR #7, task #3, PR #8, task #4", first.lines + second.lines,
                           [url(7), url(8)])
        self.assertIn("\n" + entry, written)
        self.assertIn("**Wiki entry:** " + link(NEXT) + "\n", result.final["comments"]["8"][-1]["body"])
        world.merge(second)
        self.assertResult(world.wiki_check(first._replace(work=second.work), run.final["comments"]["7"]), 0,
                          "PR #7: every exemption wiki link resolves")
        self.assertResult(world.wiki_check(second, result.final["comments"]["8"]), 0,
                          "PR #8: every exemption wiki link resolves")

    def test_while_the_first_pr_is_unmerged(self):
        world = World(self)
        first = self.prepared(7, 3, world=world)
        world.run(first, args_for(first))
        second = self.prepared(8, 4, bad=1, world=world)
        result = world.run(second, args_for(second), others=(first,))
        self.assertResult(result, 0, self.success(second, result))
        written = read_page(second)
        entry = entry_text(NEXT, QUOTE_VALUE, SOURCE, "PR #7, task #3, PR #8, task #4", first.lines + second.lines,
                           [url(7), url(8)])
        self.assertIn("\n" + entry, written)
        self.assertNotIn("## DE-%d\n" % (NEXT + 1), written)
        self.assertIn("**Wiki entry:** " + link(NEXT) + "\n", result.final["comments"]["8"][-1]["body"])

    def test_a_different_quote_while_the_first_pr_is_unmerged_takes_the_next_number(self):
        world = World(self)
        first = self.prepared(7, 3, world=world)
        world.run(first, args_for(first))
        second = self.prepared(8, 4, bad=1, world=world)
        result = world.run(second, args_for(second, received="received by 11:12:13 EST"), others=(first,))
        self.assertResult(result, 0, self.success(second, result, wiki=link(NEXT + 1)))
        self.assertEqual(EXISTING_IDS | {NEXT + 1}, set(exemption_wiki_check.split_entries(read_page(second))[0]))

    def test_a_branch_that_lacks_an_entry_merged_to_main_is_refused(self):
        world = World(self)
        stale_base = world.main
        first = self.prepared(7, 3, world=world)
        world.run(first, args_for(first))
        world.merge(first)
        second = self.prepared(8, 4, bad=1, world=world, base=stale_base)
        before_page, before_head = read_page(second), head_of(second)
        result = world.run(second, args_for(second))
        self.assertResult(result, 2, "record-exemption: PR #8: refused: the branch's wiki page lacks DE-%d from main; "
                          "merge main first" % NEXT)
        self.assertUntouched(second, result, before_page, before_head)


class VerifyTests(RecordCase):
    """Criterion 11: verify parses the PR's exemption comments, checks the author and prints the same result without
    posting or writing."""

    def setUp(self):
        RecordCase.setUp(self)
        self.pr = self.prepared()
        self.address = url(7, 5001)

    def body(self, lines=None, wiki=None):
        return expected_body(QUOTE, RECEIVED, SOURCE, wiki or link(NEXT), self.pr.lines if lines is None else lines)

    def verify(self, comments):
        before_page, before_head = read_page(self.pr), head_of(self.pr)
        result = self.world.run(self.pr, ["verify", "7"], comments=comments)
        self.assertUntouched(self.pr, result, before_page, before_head)
        return result

    def test_one_owner_comment_passes(self):
        result = self.verify([owner_comment(self.address, self.body())])
        self.assertResult(result, 0, "record-exemption: PR #7: 2 lines exempt at head %s: %s -> %s" % (
            self.pr.head, self.address, link(NEXT)))

    def test_standalone_verify_does_not_require_the_first_head_on_its_second_read(self):
        moved = dc.make_commit(self.pr.head, {PAGE: page_at(self.pr.head)},
                               dc.message("[tools] New head", "Lane: Standard\nRefs #3"))
        self.world.publish(moved, "moved")
        dc.git_in(self.pr.work, "fetch", "-q", "origin", "moved")
        state = self.world.state(self.pr, [owner_comment(self.address, self.body())])
        view = state.pop("delivered_pr")
        view["body"] = view["body"].replace(self.pr.head[:8], moved[:8])
        state.update(delivered_prs={"7": view}, train_head_reads=[self.pr.head, moved])
        before = read_page(self.pr), head_of(self.pr)
        result = self.world.execute(["verify", "7"], state, self.pr.work)
        self.assertEqual(0, result.code, result.out)
        self.assertUntouched(self.pr, result, *before)

    def test_two_owner_comments_give_one_combined_line(self):
        other = url(7, 5002)
        result = self.verify([owner_comment(self.address, self.body(self.pr.lines[:1])),
                              owner_comment(other, self.body(self.pr.lines[1:], link(NEXT + 1)), identifier=12)])
        self.assertResult(result, 0, "record-exemption: PR #7: 2 lines exempt at head %s: %s -> %s; %s -> %s" % (
            self.pr.head, self.address, link(NEXT), other, link(NEXT + 1)))

    def test_a_comment_that_fails_a_check_is_refused_naming_it(self):
        good = self.body()
        rows = {
            "no exemption comment": ([], "refused: no exemption comment by %s" % OWNER),
            "only another account's": ([owner_comment(self.address, good, login="someone")],
                                       "refused: no exemption comment by %s" % OWNER),
            "only a null user's": ([owner_comment(self.address, good, login=None)],
                                   "refused: no exemption comment by %s" % OWNER),
            "no exempt lines": ([owner_comment(self.address, good.split("**Exempt lines:**")[0])],
                                "refused: comment %s: no exempt lines" % self.address),
            "no quote": ([owner_comment(self.address, good.replace('- "%s", %s\n' % (QUOTE, RECEIVED), ""))],
                         "refused: comment %s: no quote" % self.address),
            "no link": ([owner_comment(self.address, good.replace("**Source:** %s\n" % SOURCE, ""))],
                        "refused: comment %s: no link" % self.address),
            "not exemptable": ([owner_comment(self.address, self.body(["the body has no Head: <sha> line"]))],
                               "refused: comment %s: not exemptable: the body has no Head: <sha> line" % self.address),
            "no wiki entry": ([owner_comment(self.address, good.replace("**Wiki entry:** %s\n\n" % link(NEXT), ""))],
                              "refused: comment %s: no wiki entry link" % self.address),
            "malformed wiki entry": ([owner_comment(self.address, self.body(wiki="https://example.com/x"))],
                                     "refused: comment %s: malformed wiki entry link: https://example.com/x"
                                     % self.address)}
        for name, (comments, line) in rows.items():
            with self.subTest(name=name):
                self.assertResult(self.verify(comments), 2, "record-exemption: PR #7: " + line)

    def test_a_remote_value_is_shown_escaped_on_one_line(self):
        result = self.verify([owner_comment(self.address, self.body(wiki="x\x01\\\ty"))])
        self.assertResult(result, 2, "record-exemption: PR #7: refused: comment %s: malformed wiki entry link: "
                          "x\\x01\\\\\\ty" % self.address)

    def test_a_copy_by_another_account_beside_the_owners_comment_is_skipped(self):
        """#2324 criterion 7 (b): the other account's copy is ignored, not a refusal."""
        copy = owner_comment(url(7, 5009), self.body(), login="someone", identifier=19)
        result = self.verify([copy, owner_comment(self.address, self.body())])
        self.assertResult(result, 0, "record-exemption: PR #7: 2 lines exempt at head %s: %s -> %s" % (
            self.pr.head, self.address, link(NEXT)))

    def test_a_line_delivery_check_prints_as_neither_exempt_nor_unused_is_refused(self):
        before_page, before_head = read_page(self.pr), head_of(self.pr)
        result = self.world.run(self.pr, ["verify", "7"], comments=[owner_comment(self.address, self.body())],
                                comments_once=True)
        self.assertResult(result, 2, "record-exemption: PR #7: refused: comment %s: delivery-check at head %s does not "
                          "exempt %s" % (self.address, self.pr.head, self.pr.lines[0]))
        self.assertUntouched(self.pr, result, before_page, before_head)

    def test_a_line_exempt_under_an_earlier_comment_passes_without_an_unused_line(self):
        other = url(7, 5002)
        later = owner_comment(other, self.body(self.pr.lines[:1]), identifier=12)
        first = owner_comment(self.address, self.body())
        before_page, before_head = read_page(self.pr), head_of(self.pr)
        result = self.world.run(self.pr, ["verify", "7"], comments=[first, later], comments_once=True,
                                comments_after=[first])
        self.assertResult(result, 0, "record-exemption: PR #7: 2 lines exempt at head %s: %s -> %s; %s -> %s" % (
            self.pr.head, self.address, link(NEXT), other, link(NEXT)))
        self.assertUntouched(self.pr, result, before_page, before_head)

    def test_a_comment_whose_commit_left_the_prs_own_commits_passes_uncounted(self):
        gone = "commit 1a2b3c4d has no Refs #3 line"
        result = self.verify([owner_comment(self.address, self.body([gone]))])
        self.assertResult(result, 0, "record-exemption: PR #7: 0 lines exempt at head %s: %s -> %s" % (
            self.pr.head, self.address, link(NEXT)))

    def test_a_superset_rerun_verifies_and_counts_each_line_once(self):
        pr = self.prepared(8, 3, bad=3)
        first = self.world.run(pr, args_for(pr, lines=pr.lines[:2]))
        second = self.world.run(pr, args_for(pr, lines=pr.lines), comments=first.final["comments"]["8"])
        self.assertResult(second, 0, self.success(pr, second, address=url(8, 9002)))
        result = self.world.run(pr, ["verify", "8"], comments=second.final["comments"]["8"])
        self.assertResult(result, 0, "record-exemption: PR #8: 3 lines exempt at head %s: %s -> %s; %s -> %s" % (
            head_of(pr), url(8), link(NEXT), url(8, 9002), link(NEXT)))


class SharedEntryTests(RecordCase):
    """Criteria 8 and 9: an entry is reused when its Quote field holds the pair among several approvals, and the copies of
    one entry on several open branches are merged."""

    def test_a_quote_among_several_approvals_extends_that_entry(self):
        pairs = [(QUOTE, "received by 16:10:18 EST"), (QUOTE, "received by 16:14:23 EST")]
        self.extends_de1(pairs, APPROVED_SCRIPT_PAGE)

    def test_a_quote_field_of_several_lines_is_matched_on_every_line(self):
        second = (QUOTE, "received by 16:14:23 EST")
        split = APPROVED_SCRIPT_PAGE.replace('**Quote:** "approved", received by 16:10:18 EST; "approved"',
                                             '**Quote:** "approved", received by 16:10:18 EST;\n"approved"', 1)
        self.assertNotEqual(APPROVED_SCRIPT_PAGE, split)
        self.extends_de1([second], split)

    def extends_de1(self, pairs, page):
        """Recording each quote and time of `pairs`, approvals of DE-1 in `page`, extends DE-1 and adds no entry."""
        original = exemption_wiki_check.fields(exemption_wiki_check.split_entries(page)[0][1])
        for quote, received in pairs:
            with self.subTest(quote=quote, received=received):
                world = World(self, page=page)
                pr = self.prepared(world=world)
                result = world.run(pr, args_for(pr, quote=quote, received=received))
                self.assertResult(result, 0, self.success(pr, result, wiki=link(1)))
                written = read_page(pr)
                self.assertNotIn("## DE-%d\n" % NEXT, written)
                entry = exemption_wiki_check.split_entries(written)[0][1]
                fields = exemption_wiki_check.fields(entry)
                self.assertEqual(original["Quote"], fields["Quote"])
                self.assertIn("\n".join(pr.lines) + "\n```", "\n".join(entry))
                self.assertIn("PR #7, task #3", "\n".join(fields["Spans"]))
                self.assertIn(url(7), "\n".join(fields["PR comments"]))
                self.assertIn("**Wiki entry:** " + link(1) + "\n", result.final["comments"]["7"][-1]["body"])

    def test_an_entry_whose_until_does_not_cover_the_pr_is_refused(self):
        world = World(self, page=APPROVED_PAGE)
        pr = self.prepared(world=world)
        before_page, before_head = read_page(pr), head_of(pr)
        result = world.run(pr, args_for(pr, received="received by 16:10:18 EST"))
        self.assertResult(result, 2, "record-exemption: PR #7: refused: DE-1's Until doesn't cover PR #7: %s; record the "
                          "exemption under a new approval" % REAL_UNTIL)
        self.assertUntouched(pr, result, before_page, before_head)

    def test_a_blank_line_before_the_exempt_block_keeps_every_line_in_the_block(self):
        page = APPROVED_SCRIPT_PAGE.replace("**Exempt lines:**\n```\ncommit f1693b86",
                                            "**Exempt lines:**\n\n```\ncommit f1693b86", 1)
        world = World(self, page=page)
        first = self.prepared(7, 3, bad=1, world=world)
        quote = dict(received="received by 16:10:18 EST")
        world.run(first, args_for(first, **quote))
        second = self.prepared(8, 4, bad=1, world=world)
        result = world.run(second, args_for(second, **quote), others=(first,))
        self.assertResult(result, 0, self.success(second, result, wiki=link(1)))
        block = re.search(r"## DE-1\n.*?\*\*Exempt lines:\*\*\n\n```\n(.*?)\n```\n", read_page(second), re.S)
        original = ["commit f1693b86 has no Refs #2081 line", "commit 96621289 has no Refs #2081 line",
                    "commit 468ad42d has no Refs #2081 line", "commit 3326ff13 has no Refs #2081 line",
                    "commit 1c986646 has no Refs #2081 line"]
        self.assertEqual(original + first.lines + second.lines, block.group(1).split("\n") if block else None)

    def three(self):
        """PR #7 records, PR #8 extends its entry from #7's open branch; PR #9 is made."""
        world = World(self)
        first = self.prepared(7, 3, bad=1, world=world)
        world.run(first, args_for(first))
        second = self.prepared(8, 4, bad=1, world=world)
        world.run(second, args_for(second), others=(first,))
        return world, first, second, self.prepared(9, 5, bad=1, world=world)

    def test_every_copy_of_a_shared_entry_is_merged(self):
        world, first, second, third = self.three()
        result = world.run(third, args_for(third), others=(first, second))
        self.assertResult(result, 0, self.success(third, result))
        entry = entry_text(NEXT, QUOTE_VALUE, SOURCE, "PR #7, task #3, PR #8, task #4, PR #9, task #5",
                           first.lines + second.lines + third.lines, [url(7), url(8), url(9)])
        self.assertIn("\n" + entry, read_page(third))

    def disagreement(self, field, old, new):
        """PR #8's copy of the entry has `old` replaced by `new`: PR #9's record is refused naming `field` and the branch."""
        world, first, second, third = self.three()
        head = dc.git_in(world.origin, "rev-parse", "refs/heads/" + second.branch)
        world.fetch()
        before, heading, entries = page_at(head).partition("## DE-%d\n" % NEXT)
        entry, following, rest = entries.partition("\n## ")
        self.assertIn(old, entry)
        edited = before + heading + entry.replace(old, new, 1) + following + rest
        world.publish(dc.make_commit(head, {dc.PROJECT_PATH: world.project, PAGE: edited},
                                     dc.message("[tools] Edit", "Lane: Standard\nRefs #4")), second.branch)
        before_page, before_head = read_page(third), head_of(third)
        result = world.run(third, args_for(third), others=(first, second))
        self.assertResult(result, 2, "record-exemption: PR #9: refused: copies of DE-%d disagree on %s: %s"
                          % (NEXT, field, second.branch))
        self.assertUntouched(third, result, before_page, before_head)

    def test_copies_that_disagree_are_refused_before_posting(self):
        self.disagreement("source", "**Source:** " + SOURCE, "**Source:** https://example.com/other")

    def test_copies_that_differ_only_in_the_quote_are_refused(self):
        self.disagreement("quote", "**Quote:** " + QUOTE_VALUE, '**Quote:** %s; "Q-more: ok", received by 01:02:03 EST'
                          % QUOTE_VALUE)

    def test_copies_that_differ_only_in_the_until_are_refused(self):
        self.disagreement("until", "**Until:** " + UNTIL, "**Until:** " + UNTIL + " and later")


TRAIN = "train/x"
# The PR #2126 comment's URL, which DE-1 and DE-2 of the real page list, and two more PR comment URLs a train page lists.
RECORDED_URL = "https://github.com/DiscipledChurch/multipli/pull/2126#issuecomment-7022409272"
FIRST_URL, SECOND_URL = url(11, 501), url(11, 502)
TRAIN_PAGE = REAL_PAGE.replace("**PR comments:**\n- %s\n\n## DE-2" % RECORDED_URL,
                               "**PR comments:**\n- %s\n- %s\n- %s\n\n## DE-2" % (RECORDED_URL, FIRST_URL, SECOND_URL), 1)


def recorded_comment(lines):
    """The recorded PR #2126 comment (fixtures/pr-2126-comment.md) at the train PR's own commits: its exempt block
    holds `lines`, and it gets the source link line the #2323 format needs (the recorded one has none)."""
    with open(os.path.join(here, "fixtures", "pr-2126-comment.md"), encoding="utf-8") as f:
        text = f.read()
    start = text.index("```\n") + 4
    end = text.index("\n```", start)
    entries = text[start:end].splitlines()
    assert len(entries) == len(lines) == 6
    assert [entry[15:] for entry in entries] == [line[15:] for line in lines]
    text = text[:start] + "\n".join(entry[:7] + line[7:15] + entry[15:] for entry, line in zip(entries, lines)) + text[end:]
    return text.replace("**Exempt lines, exactly", "**Source:** %s\n\n**Exempt lines, exactly" % SOURCE, 1)


def train_body(lines, wiki=None):
    """An owner exemption comment for `lines` whose wiki entry link is DE-1 (or `wiki`; "" for none)."""
    body = expected_body(QUOTE, RECEIVED, SOURCE, link(1) if wiki is None else wiki, lines)
    return body.replace("**Wiki entry:** \n\n", "") if wiki == "" else body


class TrainWorld(World):
    """A World whose PRs form a train: each task is Ready on the project, and verify-train runs in one clone."""

    def __init__(self, case, page=TRAIN_PAGE):
        World.__init__(self, case, page=page)
        self.bodies = {}

    def train_pr(self, number, task, bad=2, body=None):
        pr = self.pr(number, task, bad, missing_lane=number == 2126)
        if body is not None:
            self.bodies[number] = body
        return pr

    def clone(self, name):
        work = os.path.join(self.dir, name)
        dc.git_in(self.dir, "clone", "-q", self.origin, work)
        return work

    def train_state(self, prs, comments=None, **flags):
        records = {str(pr.task): task_record(pr.task) for pr in prs}
        records["1"] = parent_record()
        delivered = {}
        for pr in prs:
            head = dc.git_in(self.origin, "rev-parse", "refs/heads/" + pr.branch)
            lane = "High" if pr.number == 2126 else "Standard"
            body = self.bodies.get(pr.number, "- Head: %s\n\nCloses #%d\nRefs #1\nLane: %s\n" % (head[:8], pr.task, lane))
            if lane == "High":
                records[str(pr.task)]["body"] = dc.ISSUE_BODY.replace("Lane: Standard", "Lane: High")
            delivered[str(pr.number)] = {
                "number": pr.number, "body": body, "headRefName": pr.branch, "headRefOid": head, "commits": [],
                "closingIssuesReferences": [dc.closing_reference(pr.task)],
                "head_ref": {"git_dir": self.origin, "ref": "refs/heads/" + pr.branch}}
        # The fake's current iteration is MVP1. new-issue.sh only places Tasks there (#2337).
        items = [fake.item(pr.task, "Ready") for pr in prs] + [dict(fake.item(1, "Planned"), iteration="MVP2")]
        value = fake.scenario(items, rest_issues=records, main_sha=self.main, delivered_prs=delivered,
                              comments={str(n): list(c) for n, c in (comments or {}).items()},
                              new_issue={"number": 901, "url": "https://github.com/%s/issues/901" % dc.fake.SLUG})
        value.update(flags)
        return value


def status_of(result, task):
    return next(item.get("status") for item in result.final["items"] if item["id"] == fake.item_id(task))


def creates(result):
    return [call for call in result.calls if call[:2] == ["issue", "create"]]


def mutations(result):
    return [call for call in result.calls if call[:2] == ["api", "graphql"] and any(
        "updateProjectV2ItemFieldValue" in part for part in call)]


def train_log(kind, pr, commit, source, reason, entry=None):
    subject = "comment" if entry is None else "entry " + entry
    return "verify-train: exemption %s: PR #%d commit %s comment %s %s: %s" % (
        kind, pr, commit, source, subject, reason)


class TrainCase(RecordCase):
    def setUp(self):
        self.world = TrainWorld(self)

    def train(self, work, args, state, *, capture_delivery=False):
        before = dc.git_in(self.world.origin, "for-each-ref")
        page = Path(work, PAGE)
        page_bytes = page.read_bytes()
        status = dc.git_in(work, "status", "--porcelain", "--", PAGE)
        result = self.world.execute(["verify-train", *args], state, work, capture_delivery=capture_delivery)
        self.assertEqual("", result.err)
        self.assertEqual([], [call for call in posts(result) if not re.search(r"issues/(?:4|5|6|7|81)/comments", " "
                                                                                  .join(call))])
        self.assertEqual(before, dc.git_in(self.world.origin, "for-each-ref"))  # no wiki or branch write
        self.assertEqual(page_bytes, page.read_bytes())
        self.assertEqual(status, dc.git_in(work, "status", "--porcelain", "--", PAGE))
        return result

    def joins(self, pr, url, lines):
        return (["verify-train: PR #%d: joins: %d lines exempt at head %s" % (pr.number, len(lines), self.head(pr))]
                + ["verify-train: PR #%d: EXEMPT %s (approved %s)" % (pr.number, line, url) for line in lines])

    def applied(self, pr, url, lines):
        return [train_log("applied", pr.number, line[7:15], url, "%s (approved %s)" % (line, url), line)
                for line in lines]

    def include(self, pr):
        return "verify-train: include: #%d@%s" % (pr.number, self.head(pr))

    def head(self, pr):
        return dc.git_in(self.world.origin, "rev-parse", "refs/heads/" + pr.branch)

    def assertLines(self, result, code, lines):
        self.assertEqual((code, lines), (result.code, result.out.splitlines()))

    def assertNoWrites(self, result):
        self.assertEqual(([], [], []), (posts(result), mutations(result), creates(result)))


class TrainRecordedCaseTests(TrainCase):
    """#2324 criteria 2 to 5: the recorded PR #2126 case (A, only exempt problems) and a PR with a non-exempt problem
    (B) in one train run with --apply."""

    def setUp(self):
        TrainCase.setUp(self)
        self.a = self.world.train_pr(2126, 2081, bad=5)
        self.b = self.world.train_pr(8, 4, bad=0, body="Closes #4\nRefs #1\nLane: Standard\n")
        self.work = self.world.clone("train")
        self.comment = owner_comment(RECORDED_URL, recorded_comment(self.a.lines), identifier=7022409272)
        self.state = self.world.train_state([self.a, self.b], {2126: [self.comment]})
        self.args = ["2126", "8", "--apply", "--train", TRAIN]
        self.expected = (self.joins(self.a, RECORDED_URL, self.a.lines)
                         + ["verify-train: PR #8: drop: the body has no Head: <sha> line",
                            "verify-train: PR #8: issue #4 set Not Ready"]
                         + self.applied(self.a, RECORDED_URL, self.a.lines)
                         + [self.include(self.a), "verify-train: 1 joined, 1 dropped, 0 errors"])

    def test_the_exempt_pr_joins_with_each_exempt_line_and_the_other_drops(self):
        result = self.train(self.work, self.args, self.state, capture_delivery=True)
        self.assertLines(result, 2, self.expected)
        [delivery] = [call[2] for call in result.calls if call[:2] == ["delivery-check output", 2126]]
        self.assertEqual(["exempt (approved %s): %s" % (RECORDED_URL, line) for line in self.a.lines], delivery[:-1])

    def test_the_exempt_prs_task_keeps_ready_and_gets_no_comment_status_or_question(self):
        result = self.train(self.work, self.args, self.state)
        self.assertEqual("Ready", status_of(result, 2081))
        self.assertEqual([], [call for call in posts(result) if "issues/2081/comments" in " ".join(call)])
        self.assertEqual([[fake.item_id(4), "Not Ready"]], result.final.get("status_writes"))
        self.assertEqual([], creates(result))

    def test_the_other_task_is_set_not_ready_with_one_comment_naming_the_problem(self):
        result = self.train(self.work, self.args, self.state)
        self.assertEqual("Not Ready", status_of(result, 4))
        self.assertEqual(1, len(posts(result)))
        head = self.head(self.b)
        self.assertEqual("Delivery check drops PR #8 from %s at head %s:\n\n- the body has no Head: <sha> line\n\n"
                         "<!-- verify-train head=%s train=%s problems=%s -->\n" %
                         (TRAIN, head, head, TRAIN, problem_key(["the body has no Head: <sha> line"])),
                         result.final["comments"]["4"][-1]["body"])
        rerun = self.train(self.work, self.args, result.final)
        self.assertLines(rerun, 2, self.expected)
        self.assertEqual([], posts(rerun))

    def test_hourly_report_keeps_all_six_approval_references(self):
        report = Path(self.world.dir, "exemptions.md")
        result = self.train(self.work, ["2126", "--apply", "--train", TRAIN, "--report", str(report)], self.state)
        expected = self.joins(self.a, RECORDED_URL, self.a.lines) + self.applied(self.a, RECORDED_URL, self.a.lines)
        expected += [self.include(self.a), "verify-train: 1 joined, 0 dropped, 0 errors"]
        self.assertLines(result, 0, expected)
        self.assertEqual("### Delivery exemptions (%s)\n\n%s" % (TRAIN, result.out), report.read_text())
        self.assertEqual(([], [], []), (posts(result), mutations(result), creates(result)))


class TrainArrivalTests(TrainCase):
    """#2324 criterion 6: the comment stays on the task PR, and verify-train finds it whether the PR reached the train
    through the queue, a train replay or a merge commit of its own."""

    def run_a(self, a, work):
        comment = owner_comment(RECORDED_URL, recorded_comment(a.lines), identifier=7022409272)
        result = self.train(work, ["2126"], self.world.train_state([a], {2126: [comment]}))
        self.assertLines(result, 0, self.joins(a, RECORDED_URL, a.lines) + self.applied(a, RECORDED_URL, a.lines)
                         + [self.include(a), "verify-train: 1 joined, 0 dropped, 0 errors"])

    def merged_train(self, a, name):
        work = self.world.clone(name)
        dc.git_in(work, "checkout", "-q", "-b", TRAIN, "origin/main")
        dc.git_in(work, "merge", "-q", "--no-ff", "--no-edit", self.head(a))
        return work, dc.git_in(work, "rev-parse", "HEAD")

    def test_queue_replay_and_merge_commit(self):
        a = self.world.train_pr(2126, 2081, bad=5)
        queue, first = self.merged_train(a, "queue")
        with self.subTest(arrival="queue"):
            self.run_a(a, queue)
        newer = dc.make_commit(self.world.main, {dc.PROJECT_PATH: self.world.project, PAGE: page_at(self.world.main),
                                                 "newer.txt": "x\n"}, "[tools] Newer main")
        self.world.publish(newer, "main")
        self.world.main = newer
        self.world.fetch()
        replay, second = self.merged_train(a, "replay")
        self.assertNotEqual(first, second)
        with self.subTest(arrival="train replay"):
            self.run_a(a, replay)
        files = {dc.PROJECT_PATH: self.world.project, PAGE: page_at(self.world.main), "newer.txt": "x\n",
                 "head-%s-2126.txt" % self.world.tag: "x\n"}
        files.update({"own-%s-2126-%d.txt" % (self.world.tag, index): "x\n" for index in range(5)})
        files["lane-%s-2126.txt" % self.world.tag] = "x\n"
        merge = dc.make_commit(a.head, files, dc.message("[tools] Merge main", "Lane: High\nRefs #2081"), newer)
        self.world.publish(merge, a.branch)
        with self.subTest(arrival="merge commit"):
            self.run_a(a, self.world.clone("merge"))


class TrainAuthorTests(TrainCase):
    """#2324 criterion 7: another account's comment with the same heading is ignored."""

    def test_only_another_accounts_comment_drops_the_pr_with_its_problem(self):
        c = self.world.train_pr(9, 5, bad=1)
        other = owner_comment(url(9, 77), train_body(c.lines), login="someone", identifier=77)
        result = self.train(self.world.clone("t"), ["9"], self.world.train_state([c], {9: [other]}))
        self.assertLines(result, 2, [
            "verify-train: PR #9: drop: " + c.lines[0], "verify-train: PR #9: needs a product-owner exemption: "
            + c.lines[0], train_log("refused", 9, self.head(c)[:8], url(9, 77),
                                  "not posted by " + OWNER),
            "verify-train: include: none",
            "verify-train: 0 joined, 1 dropped, 0 errors"])

    def test_an_owner_comment_beside_another_accounts_copy_joins(self):
        c = self.world.train_pr(9, 5, bad=1)
        other = owner_comment(url(9, 77), train_body(c.lines), login="someone", identifier=77)
        mine = owner_comment(RECORDED_URL, train_body(c.lines), identifier=78)
        result = self.train(self.world.clone("t"), ["9"], self.world.train_state([c], {9: [other, mine]}))
        self.assertLines(result, 0, self.joins(c, RECORDED_URL, c.lines) + [
            train_log("refused", 9, self.head(c)[:8], url(9, 77),
                      "not posted by " + OWNER)]
            + self.applied(c, RECORDED_URL, c.lines)
            + [self.include(c), "verify-train: 1 joined, 0 dropped, 0 errors"])

    def test_recorded_case_changes_disposition_only_with_author(self):
        pr = self.world.train_pr(2126, 2081, bad=5)
        work = self.world.clone("authors")
        for login, code in (("another-account", 2), (OWNER, 0)):
            with self.subTest(login=login):
                comment = owner_comment(RECORDED_URL, recorded_comment(pr.lines), login=login, identifier=7022409272)
                state = self.world.train_state([pr], {2126: [comment]})
                result = self.world.execute(["verify-train", "2126", "--apply", "--train", TRAIN], state, work)
                self.assertEqual((code, ""), (result.code, result.err))
                lines = result.out.splitlines()
                if login == OWNER:
                    self.assertEqual(self.joins(pr, RECORDED_URL, pr.lines), lines[:7])
                    self.assertNoWrites(result)
                else:
                    self.assertIn("verify-train: PR #2126: drop: " + pr.lines[0], lines)
                    self.assertNotIn(": EXEMPT ", result.out)
                    self.assertEqual("Not Ready", status_of(result, 2081))
                    self.assertEqual(1, len(posts(result)))


class TrainQuestionTests(TrainCase):
    """#2324 criterion 9: a PR needing an exemption gets one product-owner Question, never a comment or a wiki entry;
    the owner's answer on it unlocks record; verify-train takes no record input."""

    def setUp(self):
        TrainCase.setUp(self)
        self.d = self.world.train_pr(10, 6, bad=2)
        self.work = self.world.clone("t")
        self.title = question_title(self.d, self.d.lines)

    def test_a_pr_needing_an_exemption_files_one_question_and_a_rerun_files_none(self):
        args = ["10", "--apply", "--train", TRAIN]
        result = self.train(self.work, args, self.world.train_state([self.d]))
        drops = ["verify-train: PR #10: drop: " + line for line in self.d.lines]
        needs = ["verify-train: PR #10: needs a product-owner exemption: " + line for line in self.d.lines]
        tail = ["verify-train: include: none", "verify-train: 0 joined, 1 dropped, 0 errors"]
        self.assertLines(result, 2, drops + needs + ["verify-train: PR #10: issue #6 set Not Ready",
                                                     "verify-train: PR #10: question #901 filed"] + tail)
        self.assertEqual(1, len(creates(result)))
        self.assertEqual(self.title, result.final["new_issue"]["title"])
        self.assertIn("```\n%s\n```\n" % "\n".join(self.d.lines), result.final["new_issue"]["body"])
        self.assertTrue(result.final["new_issue"]["body"].endswith(
            "To approve every line, reply with exactly `approved`. To approve only some, reply `approved:` and then "
            "those lines, one per line, copied from the block. Any other reply approves nothing.\n"))
        rerun = self.train(self.work, args, result.final)
        self.assertLines(rerun, 2, drops + needs + ["verify-train: PR #10: issue #6 set Not Ready",
                                                    "verify-train: PR #10: question #901 already open"] + tail)
        self.assertEqual([], creates(rerun))
        pr = self.world.checkout(self.d)
        state = rerun.final
        filed = state["new_issue"]
        number = str(filed["number"])
        source = filed["url"] + "#issuecomment-1"
        state["slurp_raw"] = {number: [[dict(owner_comment(source, ANSWER, identifier=1),
                                            created_at=ANSWER_AT, updated_at=ANSWER_AT)]]}
        state["pr_list"] = [{"number": pr.number, "headRefName": pr.branch}]
        unlocked = self.world.execute(args_for(pr, source=source), state, pr.work)
        self.assertResult(unlocked, 0, self.success(pr, unlocked, address=url(10, 9002)))
        self.assertEqual(1, len(posts(unlocked)))
        self.assertIn("**Source:** " + source, unlocked.final["comments"]["10"][-1]["body"])

    def test_current_iteration_question_is_left_to_the_product_owner(self):
        state = self.world.train_state([self.d])
        state["items"][-1]["iteration"] = "MVP1"
        line = ("verify-train: PR #10: question not filed: new-issue: Question of #1: the parent's iteration MVP1 "
                "is the current iteration; nothing but a Task of a Requirement under work is placed in it, "
                "only the product owner adds anything else (#2337); the product owner adds it")
        applied = self.train(self.work, ["10", "--apply", "--train", TRAIN], state)
        asked = self.world.execute(["ask", "10"], applied.final, self.work)

        self.assertEqual(([], []), (creates(applied), creates(asked)))
        self.assertEqual(("Not Ready", "Not Ready"), (status_of(applied, 6), status_of(asked, 6)))
        with self.subTest(command="verify-train --apply"):
            self.assertEqual((2, [line, "verify-train: include: none", "verify-train: 0 joined, 1 dropped, 0 errors"]),
                             (applied.code, applied.out.splitlines()[-3:]))
        with self.subTest(command="ask"):
            self.assertResult(asked, 2, line)

    def test_verify_train_takes_no_record_input(self):
        for extra in (["--quote", QUOTE], ["--received", RECEIVED], ["--source", SOURCE], ["--line", "x"],
                      ["--apply"], ["--train", TRAIN], ["--apply", "--train", "bad name"]):
            with self.subTest(extra=extra):
                result = self.world.execute(["verify-train", "10", *extra], self.world.train_state([self.d]),
                                            self.work)
                self.assertResult(result, 1, USAGE)
                self.assertEqual([], result.calls)


class QuestionFilingTests(TrainCase):
    def answered(self, state):
        filed = state["new_issue"]
        source = filed["url"] + "#issuecomment-1"
        state["slurp_raw"] = {str(filed["number"]): [[dict(
            owner_comment(source, ANSWER, identifier=1), created_at=ANSWER_AT, updated_at=ANSWER_AT)]]}
        return source

    def test_ask_uses_the_train_question_and_record_accepts_its_answer(self):
        pr = self.world.checkout(self.world.train_pr(10, 6, bad=1))
        state = self.world.train_state([pr], pr_list=[{"number": pr.number, "headRefName": pr.branch}])
        result = self.world.execute(["ask", "10"], state, pr.work)
        self.assertEqual(0, result.code)
        self.assertIn("question #901 filed", result.out)
        self.assertEqual(question_title(pr, pr.lines), result.final["new_issue"]["title"])
        self.assertEqual([], posts(result))
        writes = mutations(result)
        self.assertEqual(1, len(writes))
        self.assertIn("item=PVTI_added_901", writes[0])
        self.assertTrue(any(arg.startswith("iteration=") for arg in writes[0]), writes)
        rerun = self.world.execute(["ask", "10"], result.final, pr.work)
        self.assertIn("question #901 already open", rerun.out)
        self.assertNoWrites(rerun)
        recorded = self.world.execute(args_for(pr, source=self.answered(rerun.final)), rerun.final, pr.work)
        self.assertEqual((0, 1), (recorded.code, len(posts(recorded))))

    def test_an_existing_approval_leaves_only_the_uncovered_line_on_the_question(self):
        pr = self.world.train_pr(10, 6, bad=2, body="Closes #6\nRefs #1\nLane: Standard\n")
        state = self.world.train_state([pr], {10: [owner_comment(FIRST_URL, train_body(pr.lines[:1]))]})
        result = self.train(self.world.clone("uncovered"), ["10", "--apply", "--train", TRAIN], state)
        self.assertEqual((2, "Not Ready", 1, 1), (result.code, status_of(result, 6),
                                                 len(creates(result)), len(posts(result))))
        self.assertIn("```\n%s\n```" % pr.lines[1], result.final["new_issue"]["body"])
        self.assertNotIn(pr.lines[0], result.final["new_issue"]["body"])

    def test_a_question_does_not_promise_to_clear_a_non_exempt_problem(self):
        pr = self.world.train_pr(10, 6, bad=1, body="Closes #6\nRefs #1\nLane: Standard\n")
        result = self.train(self.world.clone("uncovered-body"), ["10", "--apply", "--train", TRAIN],
                            self.world.train_state([pr]))
        self.assertEqual(2, result.code, result.out)
        self.assertEqual(1, len(creates(result)))
        self.assertIn("drop: the body has no Head: <sha> line", result.out)
        body = " ".join(result.final["new_issue"]["body"].split())
        self.assertIn("The PR joins the train only if no delivery-check problems remain.", body)

    def test_recording_question_one_leaves_question_two_with_only_the_new_problem(self):
        pr = self.world.checkout(self.world.train_pr(10, 6, bad=2))
        line_a, line_b = pr.lines
        other = owner_comment(FIRST_URL, train_body([line_b]))
        state = self.world.train_state([pr], {10: [other]}, pr_list=[{"number": 10, "headRefName": pr.branch}],
                                       new_issues=[{"number": n, "url": "https://github.com/%s/issues/%d" % (fake.SLUG, n)}
                                                   for n in (901, 902)])
        args = ["10", "--apply", "--train", TRAIN]
        first = self.train(pr.work, args, state)
        self.assertEqual((2, 1), (first.code, len(creates(first))))
        self.assertEqual(question_title(pr, [line_a]), first.final["new_issue"]["title"])
        self.assertIn("```\n%s\n```" % line_a, first.final["new_issue"]["body"])
        source = self.answered(first.final)
        recorded = self.world.execute(args_for(pr, lines=[line_a], source=source), first.final, pr.work)
        self.assertEqual((0, 1), (recorded.code, len(posts(recorded))))
        approval = recorded.final["comments"]["10"][-1]
        old_question = recorded.final["rest_issues"]["901"].copy()
        self.world.main = dc.make_commit(self.world.main, {dc.PROJECT_PATH: self.world.project, PAGE: read_page(pr)},
                                         "[tools] Bring the recorded wiki entry to main")
        self.world.publish(self.world.main, "main")
        dc.git_in(pr.work, "fetch", "-q", "origin", "main")
        state = recorded.final
        state["main_sha"] = self.world.main
        state["delivered_prs"] = self.world.train_state([pr])["delivered_prs"]
        state["comments"]["10"] = [approval]
        second = self.train(pr.work, args, state)
        self.assertEqual((2, 1), (second.code, len(creates(second))))
        self.assertIn("EXEMPT %s (approved %s)" % (line_a, approval["html_url"]), second.out)
        self.assertEqual(question_title(pr, [line_b]), second.final["new_issue"]["title"])
        self.assertIn("```\n%s\n```" % line_b, second.final["new_issue"]["body"])
        self.assertEqual(old_question, second.final["rest_issues"]["901"])
        refused = self.world.execute(args_for(pr, lines=[line_b], source=source), second.final, pr.work)
        self.assertEqual(2, refused.code)
        self.assertIn("line not asked", refused.out)
        self.assertNoWrites(refused)


class RecordAnswerTests(RecordCase):
    """#2324 criterion 9: record, with every argument well formed, refuses unless its source is the product owner's
    approving answer on this PR's exemption Question; nothing is posted, written or committed. (A missing argument:
    ArgumentTests.test_input_without_a_quote_a_time_a_line_or_a_source_is_refused_before_any_call.)"""

    def test_each_source_that_is_not_the_owners_approving_answer_is_refused(self):
        pr = self.prepared()
        before_page, before_head = read_page(pr), head_of(pr)
        rows = [("quote not in the answer", {"quote": "Q-2334: exempt these"}, {}),
                ("wrong question", {}, {"title": "Q-3-exemption: approve delivery-check lines on PR #8"}),
                ("not by %s" % OWNER, {}, {"login": "someone"}),
                ("line not asked", {}, {"lines": pr.lines[:1]}),
                (APPROVAL_REFUSAL, {"quote": "Do not grant this exemption"},
                 {"answer": "Do not grant this exemption"}),
                ("line not approved: " + pr.lines[1], {"quote": "approved:"},
                 {"answer": "approved:\n" + pr.lines[0]}),
                # Fix round 1: the answer's form is exact (only surrounding blank lines and carriage returns drop).
                (APPROVAL_REFUSAL, {"quote": "approved "}, {"answer": "approved "}),
                (APPROVAL_REFUSAL, {"quote": " approved"}, {"answer": " approved"}),
                ("answer approves an unasked line: " + pr.lines[0] + " ", {"quote": "approved:"},
                 {"answer": "approved:\n%s \n%s" % (pr.lines[0], pr.lines[1])}),
                # Fix round 1: the source must be a comment on the Question issue in this repository.
                ("not a question comment", {"source": SOURCE.replace("DiscipledChurch/multipli", "someone/other")}, {}),
                ("not a question comment", {}, {"kind": "Task"}),
                ("not a question comment", {}, {"pull_request": True}),
                ("not a question comment", {"source": SOURCE.replace("#issuecomment-1", "#issuecomment-2")}, {})]
        for reason, arguments, question in rows:
            with self.subTest(reason=reason, arguments=arguments, question=question):
                result = self.world.run(pr, args_for(pr, **arguments), question=question)
                self.assertResult(result, 2, "record-exemption: PR #7: refused: the source is not the product owner's "
                                  "answer on the exemption question for PR #7: " + reason)
                self.assertUntouched(pr, result, before_page, before_head)


class RecordAnswerTimeTests(RecordCase):
    def test_an_edited_owner_answer_is_refused_at_both_times(self):
        pr = self.prepared()
        before = read_page(pr), head_of(pr)
        question = {"answer": "rejected", "created_at": "2026-11-20T15:00:00Z"}
        state = self.world.state(pr, question=question)
        answer = state["slurp_raw"]["2334"][0][0]
        answer.update(body="approved", updated_at="2026-11-20T16:00:00Z")
        for received in ("received by 10:00:00 EST", "received by 11:00:00 EST"):
            with self.subTest(received=received):
                result = self.world.execute(args_for(pr, received=received), state, pr.work)
                self.assertResult(result, 2, "record-exemption: PR #7: refused: the source is not the product owner's "
                                  "answer on the exemption question for PR #7: the answer was edited after it was "
                                  "posted; ask the product owner to post a new answer")
                self.assertUntouched(pr, result, *before)

    def test_owner_answer_must_match_received_time(self):
        pr = self.prepared()
        before = read_page(pr), head_of(pr)
        result = self.world.run(pr, args_for(pr), question={"created_at": "2026-11-20T15:11:13Z"})
        self.assertEqual(2, result.code)
        self.assertIn("received time %s is not the answer's time received by 10:11:13 EST" % RECEIVED, result.out)
        self.assertUntouched(pr, result, *before)

    def test_fixed_est_in_winter_and_summer(self):
        for day, hour, expected, refused in (("2026-01-15", "21", "16", "17"), ("2026-07-15", "16", "11", "12")):
            with self.subTest(day=day):
                world = World(self)
                pr = self.prepared(world=world)
                before = read_page(pr), head_of(pr)
                answer = {"created_at": "%sT%s:00:00Z" % (day, hour)}
                invalid = world.run(pr, args_for(pr, received="received by %s:00:00 EST" % refused), question=answer)
                self.assertEqual(2, invalid.code)
                self.assertIn("the answer's time received by %s:00:00 EST" % expected, invalid.out)
                self.assertUntouched(pr, invalid, *before)
                valid = world.run(pr, args_for(pr, received="received by %s:00:00 EST" % expected), question=answer)
                self.assertResult(valid, 0, self.success(pr, valid))


class RecordQuestionSnapshotTests(RecordCase):
    FIRST_PAGE = {"nodes": [{"body": "other", "author": {"login": "someone"}, "createdAt": ANSWER_AT,
                             "updatedAt": ANSWER_AT, "url": SOURCE + "00"}] * 100, "hasNextPage": True}

    def check_snapshot(self, pr, state, reason, pages):
        before = read_page(pr), head_of(pr)
        result = self.world.execute(args_for(pr, lines=pr.lines[1:]), state, pr.work)
        self.assertEqual(2, result.code, result.out)
        self.assertIn(reason, result.out)
        reads = [call for call in result.calls if call[:2] == ["api", "graphql"]
                 and any("query ExemptionQuestion(" in arg for arg in call)]
        self.assertEqual(pages, len(reads), result.calls)
        self.assertFalse(any(arg == "repos/DiscipledChurch/multipli/issues/2334"
                             or arg.startswith("repos/DiscipledChurch/multipli/issues/2334/comments")
                             or "query ExemptionQuestionEdited(" in arg for call in result.calls for arg in call))
        self.assertUntouched(pr, result, *before)

    def test_the_unanswered_snapshot_is_read_only_once(self):
        pr = self.prepared()
        state = self.world.state(pr, question={"lines": pr.lines}, exemption_question_pages=[
            {"nodes": []}, {"body": question_body(pr.lines[:1])}])
        self.check_snapshot(pr, state, "no answer", 1)

    def test_paged_answers_require_an_unchanged_question(self):
        pr = self.prepared()
        for changed in ("lastEditedAt", "updatedAt"):
            with self.subTest(changed=changed):
                state = self.world.state(pr, question={"lines": pr.lines}, exemption_question_pages=[
                    self.FIRST_PAGE,
                    {"body": question_body(pr.lines[:1]), changed: "2026-11-20T15:11:13Z"}])
                self.check_snapshot(pr, state, "the Question changed during the read", 2)
        state = self.world.state(pr, exemption_question_pages=[self.FIRST_PAGE, {}])
        valid = self.world.execute(args_for(pr), state, pr.work)
        self.assertResult(valid, 0, self.success(pr, valid))
        self.assertEqual(1, len(posts(valid)))
        self.assertTrue(any("endCursor=1" in call for call in valid.calls))

    def test_task_and_question_for_another_pr_are_refused_using_the_snapshot(self):
        pr = self.prepared()
        for question, reason in (({"kind": "Task"}, "not a question comment"),
                                 ({"title": question_title(pr._replace(number=8), pr.lines)}, "wrong question")):
            with self.subTest(question=question):
                state = self.world.state(pr, question={"lines": pr.lines, **question})
                self.check_snapshot(pr, state, reason, 1)
        state = self.world.state(pr, question={"lines": pr.lines}, exemption_question_pages=[
            {"repository": {"nameWithOwner": "someone/other"}}])
        self.check_snapshot(pr, state, "not a question comment", 1)


class RecordAnswerScopeTests(RecordCase):
    def test_whitespace_only_surrounding_lines_are_dropped(self):
        pr = self.prepared()
        result = self.world.run(pr, args_for(pr), question={"answer": " \t\r\napproved\r\n \t\r\n"})
        self.assertResult(result, 0, self.success(pr, result))

    def test_partial_answer_records_only_the_selected_line(self):
        pr = self.prepared()
        result = self.world.run(pr, args_for(pr, lines=pr.lines[:1], quote="approved:"),
                                question={"lines": pr.lines, "answer": "approved:\r\n" + pr.lines[0]})
        self.assertResult(result, 0, self.success(pr, result, lines=pr.lines[:1]))
        self.assertIn("\n" + pr.lines[0] + "\n", result.final["comments"]["7"][-1]["body"])
        self.assertNotIn(pr.lines[1], result.final["comments"]["7"][-1]["body"])
        self.assertNotIn(pr.lines[1], read_page(pr))

    def test_question_edited_after_answer_refuses_old_and_new_lines(self):
        pr = self.prepared()
        before = read_page(pr), head_of(pr)
        for line in pr.lines:
            with self.subTest(line=line):
                result = self.world.run(pr, args_for(pr, lines=[line]), question={
                    "lines": pr.lines, "title": question_title(pr, pr.lines[:1]), "edited_at": "2026-11-20T15:11:13Z"})
                self.assertEqual(2, result.code)
                self.assertIn("the Question was edited after the answer", result.out)
                self.assertUntouched(pr, result, *before)
        valid = self.world.run(pr, args_for(pr), question={"edited_at": "2026-11-20T15:11:11Z"})
        self.assertResult(valid, 0, self.success(pr, valid))


class RecordAnswerFormTests(RecordCase):
    def test_an_unasked_line_in_partial_approval_refuses_an_asked_request(self):
        pr = self.prepared()
        before = read_page(pr), head_of(pr)
        result = self.world.run(pr, args_for(pr, lines=pr.lines[:1], quote="approved:"), question={
            "answer": "approved:\n" + "\n".join(pr.lines)})
        self.assertEqual(2, result.code)
        self.assertIn("answer approves an unasked line: " + pr.lines[1], result.out)
        self.assertUntouched(pr, result, *before)

    def test_free_text_approval_names_the_two_fixed_forms(self):
        pr = self.prepared()
        before = read_page(pr), head_of(pr)
        answer = "I approve both lines listed above"
        result = self.world.run(pr, args_for(pr, quote=answer), question={"answer": answer})
        self.assertEqual(2, result.code)
        self.assertIn(APPROVAL_REFUSAL, result.out)
        self.assertUntouched(pr, result, *before)


class TrainLogTests(TrainCase):
    """#2324 criterion 10: each exemption applied, unused or refused in a run is logged once with the PR, the commit
    and the reason, after every PR line; a refusal by verify or the wiki check overrides delivery-check's."""

    def test_every_disposition_is_logged_once_with_a_commit(self):
        c = self.world.train_pr(11, 7, bad=2, body=None)
        head = self.head(c)
        self.world.bodies[11] = "Closes #7\nRefs #1\nLane: Standard\n"
        gone, closing = "commit 1a2b3c4d has no Refs #7 line", "commit %s holds a closing keyword" % c.lines[1][7:15]
        body_line = "the body has no Head: <sha> line"
        comments = [owner_comment(FIRST_URL, train_body([c.lines[0], gone]), identifier=501),
                    owner_comment(SECOND_URL, train_body([closing, body_line]), identifier=502),
                    owner_comment(url(11, 503), train_body([c.lines[1]]), login="someone", identifier=503)]
        report = Path(self.world.dir, "mixed-exemptions.md")
        result = self.train(self.world.clone("t"), ["11", "11", "--report", str(report)],
                            self.world.train_state([c], {11: comments}))
        refusal = "refused: comment %s: not exemptable: %s" % (SECOND_URL, closing)
        self.assertLines(result, 2, [
            "verify-train: PR #11: EXEMPT %s (approved %s)" % (c.lines[0], FIRST_URL),
            "verify-train: PR #11: drop: " + body_line, "verify-train: PR #11: drop: " + c.lines[1],
            "verify-train: PR #11: note: " + refusal,
            "verify-train: PR #11: needs a product-owner exemption: " + c.lines[1],
            train_log("refused", 11, head[:8], url(11, 503),
                      "not posted by " + OWNER),
            train_log("refused", 11, c.lines[1][7:15], SECOND_URL,
                      "refused entry ; " + refusal.removeprefix("refused: "), closing),
            train_log("refused", 11, head[:8], SECOND_URL,
                      "refused entry ; " + refusal.removeprefix("refused: "), body_line),
            *self.applied(c, FIRST_URL, c.lines[:1]),
            train_log("unused", 11, "1a2b3c4d", FIRST_URL, "%s (%s)" % (gone, FIRST_URL), gone),
            "verify-train: include: none", "verify-train: 0 joined, 1 dropped, 0 errors"])
        self.assertEqual("### Delivery exemptions (review)\n\n" + result.out, report.read_text())

    def test_a_refused_stale_entry_is_logged_and_does_not_drop_a_covered_pr(self):
        pr = self.world.train_pr(12, 7, bad=1)
        stale = "commit 1a2b3c4d has no Refs #7 line"
        comments = [owner_comment(FIRST_URL, train_body(pr.lines), identifier=501),
                    owner_comment(SECOND_URL, train_body([stale], wiki=link(999)), identifier=502)]
        result = self.train(self.world.clone("stale-refusal"), ["12", "--apply", "--train", TRAIN],
                            self.world.train_state([pr], {12: comments}))
        self.assertEqual(0, result.code, result.out)
        self.assertIn(self.include(pr), result.out.splitlines())
        self.assertIn("EXEMPT %s (approved %s)" % (pr.lines[0], FIRST_URL), result.out)
        refused = [line for line in result.out.splitlines() if line.startswith("verify-train: exemption refused:")]
        self.assertEqual(2, len(refused))
        self.assertIn(SECOND_URL, refused[0])
        self.assertIn(stale, refused[0])
        self.assertIn("verify-train: PR #12: note: unresolved exemption wiki link:", result.out)
        self.assertNoWrites(result)

    def refused(self, comment, flags=None, bad=1, code=2):
        """verify-train over one PR with `comment`: its lines (exit `code`) and the PR."""
        c = self.world.train_pr(12, 7, bad=bad)
        result = self.train(self.world.clone("t"), ["12"], self.world.train_state([c], {12: [comment(c)]},
                                                                                   **(flags or {})))
        self.assertEqual(code, result.code)
        return result.out.splitlines(), c

    def test_a_comment_verify_refuses_logs_its_entry_refused(self):
        lines, c = self.refused(lambda c: owner_comment(FIRST_URL, train_body(c.lines, wiki=""), identifier=501))
        why = "refused: comment %s: no wiki entry link" % FIRST_URL
        self.assertIn("verify-train: PR #12: drop: " + c.lines[0], lines)
        self.assertIn("verify-train: PR #12: drop: " + why, lines)
        self.assertEqual([train_log("refused", 12, c.lines[0][7:15], FIRST_URL,
                                   why.removeprefix("refused: "), c.lines[0])],
                         [line for line in lines if line.startswith("verify-train: exemption ")])
        self.assertEqual([], [line for line in lines if "EXEMPT" in line])

    def test_an_unresolved_wiki_link_logs_the_entry_refused(self):
        lines, c = self.refused(lambda c: owner_comment(url(12, 999), train_body(c.lines), identifier=999))
        why = ("unresolved exemption wiki link: PR #12 %s: entry DE-1 does not link back to %s" % (link(1), url(12, 999)))
        self.assertIn("verify-train: PR #12: drop: " + c.lines[0], lines)
        self.assertIn("verify-train: PR #12: drop: " + why, lines)
        self.assertEqual([train_log("refused", 12, c.lines[0][7:15], url(12, 999),
                                   why.split("PR #12 ", 1)[1], c.lines[0]),
                          train_log("refused", 12, self.head(c)[:8], url(12, 999), why.split("PR #12 ", 1)[1])],
                         [line for line in lines if line.startswith("verify-train: exemption ")])

    def test_a_verify_that_cannot_read_the_comments_is_an_error_and_logs_the_entry_refused(self):
        lines, c = self.refused(lambda c: owner_comment(FIRST_URL, train_body(c.lines), identifier=501),
                                {"fail_slurp_after": 1}, code=3)
        why = ("error: reading the comments: gh api repos/DiscipledChurch/multipli/issues/12/comments failed (exit 1): "
               "fake gh: HTTP 502: Bad Gateway")
        self.assertEqual(["verify-train: PR #12: " + why,
                          train_log("refused", 12, c.lines[0][7:15], FIRST_URL,
                                    why, c.lines[0]),
                          "verify-train: include: none", "verify-train: 0 joined, 0 dropped, 1 errors"], lines)

    def test_a_refusal_of_the_second_owner_comment_leaves_the_first_applied(self):
        closing = "commit 1a2b3c4d holds a closing keyword"
        c = self.world.train_pr(13, 7, bad=2)
        comments = [owner_comment(FIRST_URL, train_body(c.lines[:1]), identifier=501),
                    owner_comment(SECOND_URL, train_body([c.lines[1], closing]), identifier=502)]
        result = self.train(self.world.clone("t2"), ["13"], self.world.train_state([c], {13: comments}))
        why = "refused: comment %s: not exemptable: %s" % (SECOND_URL, closing)
        logged = [line for line in result.out.splitlines() if line.startswith("verify-train: exemption ")]
        self.assertIn("verify-train: PR #13: drop: " + why, result.out.splitlines())
        self.assertEqual(["verify-train: PR #13: EXEMPT %s (approved %s)" % (c.lines[0], FIRST_URL)],
                         [line for line in result.out.splitlines() if "EXEMPT" in line])
        self.assertEqual([
            train_log("refused", 13, "1a2b3c4d", SECOND_URL,
                      "refused entry ; " + why.removeprefix("refused: "), closing),
            *self.applied(c, FIRST_URL, c.lines[:1]),
            train_log("refused", 13, c.lines[1][7:15], SECOND_URL,
                      why.removeprefix("refused: "), c.lines[1])], logged)

    def test_an_unresolved_wiki_link_refuses_only_the_comments_that_hold_it(self):
        """Fix round 1: the second owner comment's DE-2 link doesn't link back; the first comment's entry stays
        applied."""
        c = self.world.train_pr(14, 7, bad=2)
        other = url(14, 999)
        comments = [owner_comment(FIRST_URL, train_body(c.lines[:1]), identifier=501),
                    owner_comment(other, train_body(c.lines[1:], wiki=link(2)), identifier=999)]
        result = self.train(self.world.clone("t3"), ["14"], self.world.train_state([c], {14: comments}))
        why = "unresolved exemption wiki link: PR #14 %s: entry DE-2 does not link back to %s" % (link(2), other)
        self.assertLines(result, 2, [
            "verify-train: PR #14: EXEMPT %s (approved %s)" % (c.lines[0], FIRST_URL),
            "verify-train: PR #14: drop: " + c.lines[1],
            "verify-train: PR #14: drop: " + why,
            "verify-train: PR #14: needs a product-owner exemption: " + c.lines[1],
            *self.applied(c, FIRST_URL, c.lines[:1]),
            train_log("refused", 14, c.lines[1][7:15], other,
                      why.split("PR #14 ", 1)[1], c.lines[1]),
            train_log("refused", 14, self.head(c)[:8], other, why.split("PR #14 ", 1)[1]),
            "verify-train: include: none", "verify-train: 0 joined, 1 dropped, 0 errors"])

    def test_verify_runs_on_a_failing_pr_and_its_refusal_drops_the_exempt_line(self):
        lines, c = self.refused(lambda c: owner_comment(FIRST_URL, train_body(c.lines[:1], wiki=""), identifier=501),
                                bad=2)
        why = "refused: comment %s: no wiki entry link" % FIRST_URL
        self.assertEqual(["verify-train: PR #12: drop: " + c.lines[1], "verify-train: PR #12: drop: " + c.lines[0],
                          "verify-train: PR #12: drop: " + why,
                          "verify-train: PR #12: needs a product-owner exemption: " + c.lines[1],
                          "verify-train: PR #12: needs a product-owner exemption: " + c.lines[0],
                          train_log("refused", 12, c.lines[0][7:15], FIRST_URL,
                                    why.removeprefix("refused: "), c.lines[0]),
                          "verify-train: include: none", "verify-train: 0 joined, 1 dropped, 0 errors"], lines)


class TrainDispositionTests(TrainCase):
    def test_a_whole_comment_refusal_covering_no_current_problem_is_a_note(self):
        pr = self.world.train_pr(12, 7, bad=0)
        stale = "commit 1a2b3c4d has no Refs #7 line"
        body = train_body([stale]).replace("**Source:** %s\n" % SOURCE, "")
        comment = owner_comment(FIRST_URL, body)
        result = self.train(self.world.clone("whole-refusal"), ["12", "--apply", "--train", TRAIN],
                            self.world.train_state([pr], {12: [comment]}))
        reason = "refused exemption %s by %s: no link" % (FIRST_URL, OWNER)
        self.assertLines(result, 0, [
            "verify-train: PR #12: joins: no delivery problems (head %s)" % self.head(pr),
            "verify-train: PR #12: note: " + reason,
            train_log("refused", 12, self.head(pr)[:8], FIRST_URL, "no link"),
            self.include(pr), "verify-train: 1 joined, 0 dropped, 0 errors"])
        self.assertNoWrites(result)

    def test_unused_only_exemptions_leave_no_delivery_problems(self):
        pr = self.world.train_pr(12, 7, bad=0)
        unused = "commit 1a2b3c4d has no Refs #7 line"
        comment = owner_comment(FIRST_URL, train_body([unused]))
        result = self.train(self.world.clone("unused"), ["12"], self.world.train_state([pr], {12: [comment]}))
        self.assertLines(result, 0, [
            "verify-train: PR #12: joins: no delivery problems (head %s)" % self.head(pr),
            train_log("unused", 12, "1a2b3c4d", FIRST_URL, "%s (%s)" % (unused, FIRST_URL), unused),
            self.include(pr), "verify-train: 1 joined, 0 dropped, 0 errors"])

    def test_a_stale_refusal_without_any_current_problem_never_drops_the_pr(self):
        pr = self.world.train_pr(12, 7, bad=0)
        unused = "commit 1a2b3c4d has no Refs #7 line"
        comment = owner_comment(FIRST_URL, train_body([unused], wiki=link(999)))
        result = self.train(self.world.clone("stale-only"), ["12", "--apply", "--train", TRAIN],
                            self.world.train_state([pr], {12: [comment]}))
        self.assertEqual(0, result.code, result.out)
        self.assertIn(self.include(pr), result.out.splitlines())
        self.assertIn("verify-train: PR #12: note: unresolved exemption wiki link:", result.out)
        self.assertNoWrites(result)

    def test_wiki_refusal_naming_one_comment_preserves_another_sharing_its_link(self):
        pr = self.world.train_pr(14, 7, bad=2)
        other = url(14, 999)
        comments = [owner_comment(FIRST_URL, train_body(pr.lines[:1]), identifier=501),
                    owner_comment(other, train_body(pr.lines[1:]), identifier=999)]
        result = self.train(self.world.clone("shared"), ["14"], self.world.train_state([pr], {14: comments}))
        why = "unresolved exemption wiki link: PR #14 %s: entry DE-1 does not link back to %s" % (link(1), other)
        self.assertLines(result, 2, [
            "verify-train: PR #14: EXEMPT %s (approved %s)" % (pr.lines[0], FIRST_URL),
            "verify-train: PR #14: drop: " + pr.lines[1], "verify-train: PR #14: drop: " + why,
            "verify-train: PR #14: needs a product-owner exemption: " + pr.lines[1],
            *self.applied(pr, FIRST_URL, pr.lines[:1]),
            train_log("refused", 14, pr.lines[1][7:15], other, why.split("PR #14 ", 1)[1], pr.lines[1]),
            train_log("refused", 14, self.head(pr)[:8], other, why.split("PR #14 ", 1)[1]),
            "verify-train: include: none", "verify-train: 0 joined, 1 dropped, 0 errors"])

    def test_each_invalid_comment_has_its_own_refusal_and_refused_entries(self):
        pr = self.world.train_pr(13, 7, bad=2)
        missing_wiki = train_body(pr.lines[:1], wiki="")
        missing_source = train_body(pr.lines[1:]).replace("**Source:** %s\n" % SOURCE, "")
        comments = [owner_comment(FIRST_URL, missing_wiki, identifier=501),
                    owner_comment(SECOND_URL, missing_source, identifier=502)]
        result = self.train(self.world.clone("invalid"), ["13"], self.world.train_state([pr], {13: comments}))
        first = "refused: comment %s: no wiki entry link" % FIRST_URL
        second = "refused: comment %s: no link" % SECOND_URL
        lines = result.out.splitlines()
        self.assertEqual(2, result.code)
        for problem in (*pr.lines, first, second):
            self.assertIn("verify-train: PR #13: drop: " + problem, lines)
        self.assertEqual([], [line for line in lines if "EXEMPT" in line])
        self.assertIn(train_log("refused", 13, pr.lines[1][7:15], SECOND_URL,
                               second.removeprefix("refused: "), pr.lines[1]), lines)


class TrainLogIdentityTests(TrainCase):
    def test_each_passing_comment_is_logged_once_for_the_same_problem(self):
        pr = self.world.train_pr(12, 7, bad=1)
        comments = [owner_comment(FIRST_URL, train_body(pr.lines), identifier=501),
                    owner_comment(SECOND_URL, train_body(pr.lines), identifier=502)]
        result = self.train(self.world.clone("duplicate"), ["12", "12"],
                            self.world.train_state([pr], {12: comments}))
        self.assertLines(result, 0, [
            *self.joins(pr, FIRST_URL, pr.lines), *self.applied(pr, FIRST_URL, pr.lines),
            *self.applied(pr, SECOND_URL, pr.lines),
            self.include(pr), "verify-train: 1 joined, 0 dropped, 0 errors"])

    def test_a_comment_with_two_missing_parts_is_logged_once(self):
        pr = self.world.train_pr(12, 7, bad=1)
        body = train_body(pr.lines).replace('- "%s", %s\n' % (QUOTE, RECEIVED), "")
        body = body.replace("**Source:** %s\n" % SOURCE, "")
        comment = owner_comment(FIRST_URL, body)
        result = self.train(self.world.clone("missing"), ["12"], self.world.train_state([pr], {12: [comment]}))
        self.assertEqual(2, result.code)
        self.assertEqual([
            "verify-train: exemption refused: PR #12 commit %s comment %s comment: no quote ; no link"
            % (self.head(pr)[:8], FIRST_URL)],
            [line for line in result.out.splitlines() if line.startswith("verify-train: exemption ")])


class TrainWikiDispositionTests(TrainCase):
    def test_a_link_only_refusal_refuses_its_holders_and_keeps_their_problems(self):
        pr = self.world.train_pr(12, 7, bad=3)
        wrong_link = link(999)
        other = url(12, 999)
        comments = [owner_comment(FIRST_URL, train_body(pr.lines[:1]), identifier=501),
                    owner_comment(SECOND_URL, train_body(pr.lines[1:2], wiki=wrong_link), identifier=502),
                    owner_comment(other, train_body(pr.lines[2:], wiki=wrong_link), identifier=999)]
        result = self.train(self.world.clone("links"), ["12"], self.world.train_state([pr], {12: comments}))
        why = "unresolved exemption wiki link: PR #12 %s: the page has no entry DE-999" % wrong_link
        self.assertLines(result, 2, [
            "verify-train: PR #12: EXEMPT %s (approved %s)" % (pr.lines[0], FIRST_URL),
            "verify-train: PR #12: drop: " + pr.lines[1], "verify-train: PR #12: drop: " + pr.lines[2],
            "verify-train: PR #12: drop: " + why,
            "verify-train: PR #12: needs a product-owner exemption: " + pr.lines[1],
            "verify-train: PR #12: needs a product-owner exemption: " + pr.lines[2],
            *self.applied(pr, FIRST_URL, pr.lines[:1]),
            train_log("refused", 12, pr.lines[1][7:15], SECOND_URL,
                      why.split("PR #12 ", 1)[1], pr.lines[1]),
            train_log("refused", 12, pr.lines[2][7:15], other, why.split("PR #12 ", 1)[1], pr.lines[2]),
            train_log("refused", 12, self.head(pr)[:8], SECOND_URL, why.split("PR #12 ", 1)[1]),
            train_log("refused", 12, self.head(pr)[:8], other, why.split("PR #12 ", 1)[1]),
            "verify-train: include: none", "verify-train: 0 joined, 1 dropped, 0 errors"])


class TrainArgumentCorrectionTests(unittest.TestCase):
    def test_delivery_check_rejects_the_standalone_expect_head_flag(self):
        with patch.object(delivery_check, "check", return_value=0) as check, redirect_stderr(StringIO()) as err:
            self.assertEqual(1, delivery_check.main(["12", "--expect-head", "abcd1234" * 5]))
        check.assert_not_called()
        self.assertEqual(delivery_check.USAGE + "\n", err.getvalue())
    def test_a_git_valid_train_branch_can_include_plus(self):
        self.assertEqual(([10], "train/release+1"),
                         record_exemption.train_arguments(["10", "--apply", "--train", "train/release+1"]))

    def test_a_train_branch_git_rejects_is_a_usage_error(self):
        self.assertIsNone(record_exemption.train_arguments(["10", "--apply", "--train", "train/a..b"]))


class TrainOwnerCheckCorrectionTests(unittest.TestCase):
    def test_a_wiki_read_error_is_reported_after_verify_refuses(self):
        run = Mock(pr=10)
        run.wiki_check.return_value = (3, [], "exemption-wiki-check: wiki read failed")
        refused = "refused: verification refused"
        with patch.object(record_exemption, "verify_comments",
                          side_effect=record_exemption.Stop(2, "record-exemption: PR #10: " + refused)):
            for kind in ("applied", "unused"):
                with self.subTest(kind=kind):
                    claimed = [(kind, FIRST_URL, "commit 1a2b3c4d has no Refs #6 line")]
                    result = record_exemption.owner_checks(run, [], claimed)
                    self.assertEqual(([], [record_exemption.Refusal(None, refused, "verification refused", True)],
                                      {None: "error: exemption-wiki-check: wiki read failed"}), result)

    def test_a_wiki_check_still_runs_after_verify_has_a_read_error(self):
        run = Mock(pr=10)
        run.wiki_check.return_value = (0, [], "")
        error = "error: reading the comments: verify read failed"
        claimed = [("applied", FIRST_URL, "commit 1a2b3c4d has no Refs #6 line")]
        with patch.object(record_exemption, "verify_comments",
                          side_effect=record_exemption.Stop(3, "record-exemption: PR #10: " + error)):
            self.assertEqual(([], [], {None: error}), record_exemption.owner_checks(run, [], claimed))
        run.wiki_check.assert_called_once()

class TrainRefusalLogCorrectionTests(unittest.TestCase):
    def test_refused_entries_use_the_first_word_bounded_commit_token(self):
        for subject, commit in (
                ("problem on commit 1a2b3c4d", "1a2b3c4d"),
                ("problem on commit 1A2B3C4D, see commit 0badcafe for details", "1A2B3C4D"),
                ("recommit 1a2b3c4d, commit 112233445, then commit 0badcafe.", "0badcafe"),
                ("recommit 1a2b3c4d, or commit 112233445", "abcd1234")):
            with self.subTest(subject=subject):
                line = "refused exemption entry (%s): %s" % (FIRST_URL, subject)
                log = record_exemption.refusal_log([line], "abcd1234" * 5, {})
                self.assertEqual([("refused", commit, FIRST_URL, subject, "refused entry")], log)

    def test_a_read_error_replaces_each_whole_comment_reason(self):
        head = "abcd1234" * 5
        entry = "commit 1a2b3c4d has no Refs #6 line"
        error = "error: reading the comments: verify read failed"
        other_url = url(10, 503)
        output = ["ignored exemption %s by someone: not posted by %s" % (SECOND_URL, OWNER),
                  "refused exemption %s by %s: no quote" % (other_url, OWNER),
                  "exempt (approved %s): %s" % (FIRST_URL, entry)]
        with patch.object(record_exemption.Run, "gh", return_value={"headRefOid": head}), patch.object(
                record_exemption.Run, "delivery_check", return_value=(0, output, "")), patch.object(
                record_exemption.Run, "wiki_check", return_value=(0, [], "")), patch.object(
                record_exemption, "owner_comments", side_effect=record_exemption.Stop(
                    3, "record-exemption: PR #10: " + error)):
            verdict = record_exemption.train_pr(10)
        self.assertEqual("error", verdict.state)
        self.assertEqual([("refused", head[:8], SECOND_URL, None, error),
                          ("refused", head[:8], other_url, None, error),
                          ("refused", "1a2b3c4d", FIRST_URL, entry, error)],
                         verdict.log)


class TrainSummaryCorrectionTests(unittest.TestCase):
    def test_an_apply_failure_counts_the_pr_only_as_an_error(self):
        verdicts = [record_exemption.Verdict(pr) for pr in (10, 11, 12)]
        for verdict, state in zip(verdicts, ("drop", "joins", "drop")):
            verdict.state = state
            verdict.head = "abcd1234" * 5
        out = StringIO()
        with patch.object(record_exemption, "train_pr", side_effect=verdicts), patch.object(
                record_exemption, "closing_task", return_value=(7, {})), patch.object(
                record_exemption, "apply_drop",
                side_effect=[record_exemption.set_status.Failure("status write failed"), None]), redirect_stdout(out):
            code = record_exemption.verify_train([10, 11, 12], TRAIN)
        self.assertEqual((3, ["verify-train: PR #10: error: cannot set Not Ready: status write failed",
                              "verify-train: include: #11@" + verdicts[1].head,
                              "verify-train: 1 joined, 1 dropped, 1 errors"]), (code, out.getvalue().splitlines()))

class TrainSnapshotTests(TrainCase):
    def test_comment_edits_invalidate_every_original_claim_at_both_boundaries(self):
        pr = self.world.train_pr(12, 7)
        work = self.world.clone("edited")
        report = Path(self.world.dir, "edited.md")
        original = owner_comment(FIRST_URL, train_body(pr.lines))
        removed = dict(original, body=train_body(pr.lines[:1]))
        requoted = dict(original, body=original["body"].replace(QUOTE, "An edited quote"))
        retimed = dict(original, updated_at="2026-11-26T12:00:00Z")
        renamed = dict(original, html_url=SECOND_URL)
        for reads in ([original, removed], [original, requoted], [original, retimed], [original, renamed],
                      [original, original, removed], [original, original, retimed]):
            with self.subTest(boundary=len(reads), edit=reads[-1]):
                state = self.world.train_state([pr], {12: [reads[-1]]},
                                               train_comment_reads={"12": [[comment] for comment in reads]})
                result = self.train(work, ["12", "--apply", "--train", TRAIN, "--report", str(report)], state)
                self.assertEqual((2, "Not Ready"), (result.code, status_of(result, 7)))
                self.assertNotIn(": EXEMPT ", result.out)
                for entry in pr.lines:
                    self.assertIn("verify-train: PR #12: drop: " + entry, result.out.splitlines())
                    line = ("verify-train: exemption refused: PR #12 commit %s comment %s entry %s: "
                            "the comment changed during the check" % (entry[7:15], FIRST_URL, entry))
                    self.assertEqual(1, result.out.splitlines().count(line))
                    self.assertEqual(1, report.read_text().splitlines().count(line))

    def test_apply_requires_a_unique_local_linked_task_even_for_a_joining_pr(self):
        pr = self.world.train_pr(8, 4, bad=0)
        work = self.world.clone("closing-table")
        for references, keywords, reason in (
                ([dc.closing_reference(4, "other")], "Closes #4", "closing issue DiscipledChurch/other#4 is in another repository"),
                ([dc.closing_reference(4), dc.closing_reference(5)], "Closes #4", "closing issues are ambiguous: #4, #5"),
                ([], "Closes #4", "closing Task #4 is not linked as a closing issue"),
                ([], "Closes #4\nCloses #5", "closing keywords are ambiguous and none is linked: #4, #5"),
                ([], "", "cannot set Not Ready: no closing Task")):
            with self.subTest(reason=reason):
                state = self.world.train_state([pr])
                metadata = state["delivered_prs"]["8"]
                metadata.update(closingIssuesReferences=references,
                                body="- Head: %s\n\n%s\nRefs #1\nLane: Standard\n" % (pr.head[:8], keywords))
                result = self.train(work, ["8", "--apply", "--train", TRAIN], state)
                self.assertEqual(3, result.code)
                self.assertIn("verify-train: PR #8: error: " + reason, result.out.splitlines())
                self.assertIn("verify-train: include: none", result.out.splitlines())
                self.assertNoWrites(result)

    def test_report_write_failure_prints_the_complete_normal_results_once(self):
        pr = self.world.train_pr(12, 7, bad=1)
        work = self.world.clone("bad-report")
        state = self.world.train_state([pr], {12: [owner_comment(FIRST_URL, train_body(pr.lines))]})
        normal = self.train(work, ["12"], state)
        path = Path(self.world.dir, "missing", "report.md")
        failed = self.train(work, ["12", "--report", str(path)], state)
        self.assertEqual(3, failed.code)
        self.assertEqual(normal.out.splitlines(), failed.out.splitlines()[:-1])
        self.assertIn("verify-train: error: report not written: %s: " % path, failed.out.splitlines()[-1])

    def test_disappearing_stale_claim_is_a_note_even_with_an_unrelated_drop(self):
        pr = self.world.train_pr(12, 7, bad=0, body="Closes #7\nRefs #1\nLane: Standard\n")
        stale = "commit 1a2b3c4d has no Refs #7 line"
        comment = owner_comment(FIRST_URL, train_body([stale]))
        state = self.world.train_state([pr], {12: [comment]}, train_comment_reads={"12": [[comment], [], []]})
        result = self.train(self.world.clone("stale"), ["12", "12"], state)
        self.assertEqual(2, result.code)
        self.assertIn("verify-train: PR #12: drop: the body has no Head: <sha> line", result.out)
        self.assertIn("verify-train: PR #12: note: refused: no exemption comment by " + OWNER, result.out)
        self.assertEqual(1, result.out.splitlines().count(
            "verify-train: exemption refused: PR #12 commit 1a2b3c4d comment %s entry %s: "
            "comment no longer present when verified" % (FIRST_URL, stale)))

    def test_head_moving_between_metadata_and_delivery_check_is_an_error(self):
        pr = self.world.train_pr(8, 4, bad=1)
        moved = dc.make_commit(pr.head, {PAGE: page_at(pr.head)}, dc.message("[tools] New head", "Lane: Standard\nRefs #4"))
        self.world.publish(moved, "moved")
        self.world.bodies[8] = "- Head: %s\n\nCloses #4\nRefs #1\nLane: Standard\n" % moved[:8]
        state = self.world.train_state([pr], train_head_reads=[pr.head, moved])
        result = self.train(self.world.clone("moving"), ["8", "--apply", "--train", TRAIN], state)
        self.assertEqual(3, result.code)
        self.assertIn("verify-train: PR #8: error: head moved from %s to %s" % (pr.head, moved), result.out)
        self.assertNoWrites(result)

    def test_apply_refuses_a_feature_or_pull_request_as_closing_issue(self):
        pr = self.world.train_pr(8, 4, bad=1)
        work = self.world.clone("closing")
        for metadata in ({"type": {"name": "Feature"}}, {"pull_request": {"url": "https://example.invalid/pull/4"}}):
            with self.subTest(metadata=metadata):
                state = self.world.train_state([pr])
                state["rest_issues"]["4"].update(metadata)
                result = self.train(work, ["8", "--apply", "--train", TRAIN], state)
                self.assertEqual(3, result.code)
                self.assertIn("verify-train: PR #8: error: closing issue #4 is not a Task", result.out)
                self.assertNoWrites(result)

    def test_a_comment_deleted_between_verify_and_wiki_check_is_refused(self):
        pr = self.world.train_pr(12, 7, bad=1)
        comment = owner_comment(FIRST_URL, train_body(pr.lines), identifier=501)
        state = self.world.train_state([pr], {12: [comment]}, train_comment_reads={"12": [[comment], [comment], []]})
        result = self.train(self.world.clone("deleted"), ["12"], state)
        self.assertEqual(2, result.code)
        self.assertIn("comment no longer present when verified", result.out)
        self.assertNotIn(": EXEMPT ", result.out)


class TrainWikiSnapshotTests(unittest.TestCase):
    @staticmethod
    def checked_train(comments, output, wiki, comment_reads=None):
        patches = (patch.object(record_exemption.Run, "gh", return_value={"headRefOid": "abcd1234" * 5}),
                   patch.object(record_exemption.Run, "delivery_check", return_value=(0, output, "")),
                   patch.object(record_exemption.Run, "wiki_check", return_value=wiki))
        with patches[0], patches[1], patches[2], patch.object(
                delivery_check, "main_owner_login", return_value=OWNER), patch.object(
                record_exemption.set_status, "gh", return_value={"commit": {"sha": "abcd1234" * 5}}), patch.object(
                delivery_check, "read_comments", side_effect=comment_reads or [comments]):
            return record_exemption.train_pr(12)

    def test_link_only_refusal_uses_verified_comment_body_without_a_fresh_read(self):
        entry = "commit 1a2b3c4d has no Refs #7 line"
        other = "commit 0badcafe has no Refs #7 line"
        wrong_link = link(999)
        original = owner_comment(FIRST_URL, train_body([entry], wiki=wrong_link))
        edited = owner_comment(FIRST_URL, train_body([entry]))
        unchanged = owner_comment(SECOND_URL, train_body([other]))
        wiki = "unresolved exemption wiki link: PR #12 %s: the page has no entry DE-999" % wrong_link
        output = ["exempt (approved %s): %s" % (source, line) for source, line in ((FIRST_URL, entry), (SECOND_URL, other))]
        verdict = self.checked_train([original, unchanged], output, (2, [wiki], wiki),
                                     [[original, unchanged], [edited, unchanged]])
        self.assertEqual("drop", verdict.state)
        self.assertIn(entry, verdict.problems)
        self.assertEqual(["verify-train: PR #12: EXEMPT %s (approved %s)" % (other, SECOND_URL)],
                         [line for line in verdict.lines if ": EXEMPT " in line])

    def test_verify_stop_and_wiki_refusal_are_both_printed_and_logged(self):
        wiki = "unresolved exemption wiki link: PR #12 %s: the page has no entry DE-999" % link(999)
        refusal = "refused: no exemption comment by %s" % OWNER
        entry = "commit 1a2b3c4d has no Refs #7 line"
        with patch.object(record_exemption, "verify_comments", side_effect=record_exemption.Stop(
                2, "record-exemption: PR #12: " + refusal)):
            verdict = self.checked_train([], ["exempt (approved %s): %s" % (FIRST_URL, entry)], (2, [wiki], wiki))
        output = StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp, "summary.md")
            with patch.object(record_exemption, "train_pr", return_value=verdict), redirect_stdout(output):
                self.assertEqual(2, record_exemption.verify_train([12], None, report))
            self.assertEqual("### Delivery exemptions (review)\n\n" + output.getvalue(), report.read_text())
        lines = output.getvalue().splitlines()
        for reason in (refusal, wiki):
            self.assertIn("verify-train: PR #12: note: " + reason, lines)
        expected = [
            train_log("refused", 12, entry[7:15], FIRST_URL, "comment no longer present when verified", entry),
            train_log("refused", 12, "abcd1234", "none", refusal.removeprefix("refused: ") + " ; " +
                      wiki.split("PR #12 ", 1)[1])]
        self.assertEqual(expected, [line for line in lines if line.startswith("verify-train: exemption refused:")])

    def test_an_unmatched_wiki_diagnostic_cannot_revoke_an_unrelated_approval(self):
        entry = "commit 1a2b3c4d has no Refs #7 line"
        comment = owner_comment(FIRST_URL, train_body([entry]))
        wiki = "unresolved exemption wiki link: PR #12 %s: the page has no entry DE-999" % link(999)
        verdict = self.checked_train([comment], ["exempt (approved %s): %s" % (FIRST_URL, entry)], (2, [wiki], wiki))
        self.assertEqual("joins", verdict.state, verdict.lines)
        self.assertIn("verify-train: PR #12: note: " + wiki, verdict.lines)
        self.assertIn("verify-train: PR #12: EXEMPT %s (approved %s)" % (entry, FIRST_URL), verdict.lines)

    def test_a_comment_url_inside_the_malformed_wiki_link_is_not_the_source(self):
        wrong_link = SECOND_URL
        line = "unresolved exemption wiki link: PR #12 %s: the link is malformed" % wrong_link
        self.assertTrue(record_exemption.refuses(line, FIRST_URL, {wrong_link: [FIRST_URL]}))
        self.assertFalse(record_exemption.refuses(line, SECOND_URL, {wrong_link: [FIRST_URL]}))

    def test_wiki_read_errors_use_each_comments_own_failure_or_the_first_failure(self):
        urls = (FIRST_URL, SECOND_URL, url(12, 999))
        entries = ["commit %08x has no Refs #7 line" % n for n in range(1, 4)]
        comments = [owner_comment(address, train_body([entry])) for address, entry in zip(urls, entries)]
        printed = ["exempt (approved %s): %s" % pair for pair in zip(urls, entries)]
        wiki = [(0, [], ""), (3, [], "second read failed"), (3, [], "third read failed")]
        head = "abcd1234" * 5
        with patch.object(record_exemption.Run, "gh", return_value={"headRefOid": head}), patch.object(
                record_exemption.Run, "delivery_check", return_value=(0, printed, "")), patch.object(
                record_exemption.Run, "wiki_check", side_effect=wiki), patch.object(
                record_exemption, "owner_comments", return_value=comments):
            verdict = record_exemption.train_pr(12)
        self.assertEqual(("error", ["verify-train: PR #12: error: second read failed"]),
                         (verdict.state, verdict.lines))
        output = StringIO()
        with patch.object(record_exemption, "train_pr", return_value=verdict), redirect_stdout(output):
            self.assertEqual(3, record_exemption.verify_train([12], None))
        for address, entry, reason in zip(urls, entries, ("second read failed", "second read failed", "third read failed")):
            for commit, subject in ((entry[7:15], "entry " + entry), (head[:8], "comment")):
                line = "verify-train: exemption refused: PR #12 commit %s comment %s %s: error: %s" % (
                    commit, address, subject, reason)
                self.assertEqual(1, output.getvalue().splitlines().count(line))


class TrainWikiDiagnosticsTests(TrainCase):
    def test_both_wiki_refusals_are_logged_once_per_subject_and_report(self):
        pr = self.world.train_pr(12, 7, bad=1)
        body = train_body(pr.lines, wiki=link(998)).replace("**Exempt lines:**",
                                                           "**Wiki entry:** %s\n\n**Exempt lines:**" % link(999))
        report = Path(self.world.dir, "wiki-refusals.md")
        state = self.world.train_state([pr], {12: [owner_comment(FIRST_URL, body)]})
        result = self.train(self.world.clone("wiki-refusals"), ["12", "12", "--report", str(report)], state)
        self.assertEqual(2, result.code)
        reasons = " ; ".join("%s: the page has no entry DE-%d" % (link(n), n) for n in (998, 999))
        for commit, entry in ((pr.lines[0][7:15], pr.lines[0]), (self.head(pr)[:8], None)):
            line = train_log("refused", 12, commit, FIRST_URL, reasons, entry)
            self.assertEqual(1, result.out.splitlines().count(line))
            self.assertEqual(1, report.read_text().splitlines().count(line))


class TrainReportedHeadTests(unittest.TestCase):
    def test_head_in_pass_and_problem_output_must_match_metadata(self):
        first, changed = "1234abcd" * 5, "0987fedc" * 5
        lines = ((0, delivery_check.PASSED % (12, changed)),
                 (2, "the body's Head: %s isn't the PR head %s" % (first[:8], changed)))
        for code, line in lines:
            with self.subTest(code=code), patch.object(
                    record_exemption.Run, "gh", return_value={"headRefOid": first}), patch.object(
                    record_exemption.Run, "delivery_check", return_value=(code, [line], line)):
                verdict = record_exemption.train_pr(12)
                self.assertEqual("error", verdict.state)
                self.assertEqual(["verify-train: PR #12: error: head moved from %s to %s" % (first, changed)], verdict.lines)


class TrainExemptionKeyTests(TrainCase):
    def test_two_refused_comments_with_one_entry_keep_separate_log_lines(self):
        pr = self.world.train_pr(12, 7, bad=1)
        comments = [owner_comment(address, train_body(pr.lines, wiki=link(999)), identifier=identifier)
                    for address, identifier in ((FIRST_URL, 501), (SECOND_URL, 502))]
        result = self.train(self.world.clone("two-refused"), ["12", "12"], self.world.train_state([pr], {12: comments}))
        lines = [line for line in result.out.splitlines() if line.startswith("verify-train: exemption refused:")]
        self.assertEqual(4, len(lines))
        for address in (FIRST_URL, SECOND_URL):
            self.assertEqual(2, sum((" comment %s " % address) in line for line in lines))

    def test_a_verified_second_comment_keeps_a_problem_covered(self):
        pr = self.world.train_pr(12, 7, bad=1)
        for comments in (
                [owner_comment(FIRST_URL, train_body(pr.lines, wiki=link(999)), identifier=501),
                 owner_comment(SECOND_URL, train_body(pr.lines), identifier=502)],
                [owner_comment(SECOND_URL, train_body(pr.lines), identifier=502),
                 owner_comment(FIRST_URL, train_body(pr.lines, wiki=link(999)), identifier=501)]):
            with self.subTest(first=comments[0]["html_url"]):
                state = self.world.train_state([pr], {12: comments})
                result = self.train(self.world.clone("covered-%s" % comments[0]["id"]),
                                    ["12", "12", "--apply", "--train", TRAIN], state)
                self.assertEqual(0, result.code)
                self.assertIn(self.include(pr), result.out.splitlines())
                self.assertIn("EXEMPT %s (approved %s)" % (pr.lines[0], SECOND_URL), result.out)
                self.assertEqual(1, result.out.count("exemption applied:"))
                self.assertEqual(2, result.out.count("exemption refused:"))
                self.assertEqual("Ready", status_of(result, 7))
                self.assertNoWrites(result)

    def test_changed_drop_problems_post_once_at_the_same_head(self):
        pr = self.world.train_pr(12, 7, bad=2)
        work = self.world.clone("changed-drop")
        args = ["12", "--apply", "--train", TRAIN]
        comment = owner_comment(FIRST_URL, train_body(pr.lines[:1]))
        new_issues = [{"number": n, "url": "https://github.com/%s/issues/%d" % (fake.SLUG, n)} for n in (901, 902)]
        first = self.train(work, args, self.world.train_state([pr], {12: [comment]}, new_issues=new_issues))
        self.assertEqual((2, 1), (first.code, len(posts(first))))
        first.final["comments"]["12"][0]["body"] = train_body(pr.lines[:1], wiki=link(999))
        changed = self.train(work, args, first.final)
        self.assertEqual((2, 1), (changed.code, len(posts(changed))))
        previous, latest = [comment["body"] for comment in changed.final["comments"]["7"]]
        self.assertNotIn(pr.lines[0], previous)
        self.assertIn(pr.lines[0], latest)
        self.assertIn(pr.lines[1], latest)
        self.assertEqual([], posts(self.train(work, args, changed.final)))


class SharedVerificationTests(unittest.TestCase):
    def test_only_delivery_checks_added_ambiguity_suffix_is_removed(self):
        entry = "commit 1a2b3c4d has no Refs #6 line"
        body = train_body([entry, entry + ": ambiguous commit"])
        comment = owner_comment(FIRST_URL, body)
        output, _ = delivery_check.exemption_report([], ["1a2b3c4d" + "0" * 32, "1a2b3c4d" + "1" * 32],
                                                   [comment], OWNER)
        verdict = TrainWikiSnapshotTests.checked_train([comment], output, (0, [], ""))
        self.assertEqual([entry, entry + ": ambiguous commit"], [row[-2] for row in verdict.log])

        head = "1a2b3c4d" + "0" * 32
        metadata = {"headRefOid": head, "headRefName": "issue-6-test", "body": "Closes #6"}
        printed = StringIO()
        with redirect_stdout(printed), patch.multiple(
                delivery_check, own_task_problems=Mock(return_value=[]), closed_task=Mock(return_value=6),
                is_commit=Mock(return_value=True), main_owner_login=Mock(return_value=OWNER),
                read_comments=Mock(return_value=[comment]), parent_number=Mock(return_value=None),
                head_problems=Mock(return_value=[]), sha_problems=Mock(return_value=[]),
                text_problems=Mock(return_value=[]), own_commits=Mock(return_value=[{"oid": head}]),
                commit_problems=Mock(return_value=[]), exemption_report=Mock(return_value=(output, False))):
            with patch.multiple(delivery_check.set_status, gh=Mock(side_effect=[metadata, {"commit": {"sha": head}}]),
                                issue=Mock(return_value={"body": "Lane: Standard"})):
                self.assertEqual(0, delivery_check.check(12, expected_head=head))
        expected = "refused exemption entry (%s): %s: ambiguous commit" % (FIRST_URL, entry)
        self.assertEqual([expected, expected, delivery_check.PASSED % (12, head)], printed.getvalue().splitlines())

    def test_missing_owner_does_not_match_deleted_author(self):
        run = Mock(pr=12)
        run.guarded.side_effect = ["abcd1234" * 5, None,
                                   [owner_comment(FIRST_URL, train_body(["entry"]), login=None)]]
        run.refuse.side_effect = record_exemption.Stop(2, "no owner comment")
        with self.assertRaisesRegex(record_exemption.Stop, "no owner comment"):
            record_exemption.owner_comments(run)


class RegistrationTests(unittest.TestCase):
    """Criteria 1 and 12: command references are limited to the documented entry points, and the runner is registered."""

    # G5: L2137 -> L2139-L2141 ../../../.process/scripts/qa-gate-check.py:L525-L552
    def test_script_references_are_limited_to_the_approved_files(self):
        # QA also runs this check in an exported source tree without an index.
        found = subprocess.run(["git", "-C", ROOT, "-c", "grep.fallbackToNoIndex=true",
                                "grep", "-l", "record-exemption.sh"], capture_output=True, text=True)
        self.assertEqual(0, found.returncode, found.stderr)
        # T1b checks the required invocation separately in each of these loop entry points.
        loops = {".process/adapters/codex/hourly-train-build.md", ".process/adapters/codex/twice-daily-merge-train.md",
                 ".process/adapters/codex/codex-review.md"}
        names = [name for name in found.stdout.splitlines() if not name.startswith(".process-records/plans/") and name not in loops]
        fixture = ".claude/scripts/tests/fixtures/pr-2126-comment-recorded.md"
        replay = ".claude/scripts/tests/run_pr_2126_replay.py"
        config = ".process/project.json"
        token = "record-exemption.sh"
        page = (Path(ROOT)/fixture).read_text()
        self.assertEqual(page.count(token),1)
        self.assertIn("`.claude/scripts/record-exemption.sh verify-train 2126`",page)
        replay_lines = [line.strip() for line in (Path(ROOT)/replay).read_text().splitlines() if token in line]
        self.assertEqual(replay_lines,[
            'real ../delivery-check.sh and ../record-exemption.sh run from that clone with the fake `gh` (fake-gh/) first on PATH,',
            'RECORD = os.path.abspath(os.path.join(here, "..", "record-exemption.sh"))'])
        self.assert_registered_verifier(json.loads((Path(ROOT)/config).read_bytes()))
        schedule_test = ".process/scripts/tests/run_codex_scheduled_prompts.py"
        schedule_source = (Path(ROOT)/schedule_test).read_text()
        self.assertEqual(schedule_source.count(token), 1)
        commands = [node.value for node in ast.walk(ast.parse(schedule_source))
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and token in node.value]
        self.assertEqual(commands, [token + " verify-train"])
        self.assertEqual(sorted([fixture,replay,config,schedule_test,".claude/scripts/record-exemption.sh", ".claude/scripts/record_exemption.py",
                                 ".claude/scripts/tests/run_record_exemption.py",
                                 ".claude/scripts/tests/run_train_exemption_boundary.py",
                                 ".claude/scripts/tests/run_train_exemption_flow.py", ".process/project/train.md",
                                 ".claude/skills/record-exemption/SKILL.md",
                                 ".github/skills/record-exemption/SKILL.md",
                                 # The shared process ships the recorder and its entry point.
                                 ".process/scripts/record-exemption.sh", ".process/scripts/record_exemption.py"]),
                         sorted(names))

    def assert_registered_verifier(self,config):
        verifier = config["train"]["exemptionVerifier"]
        self.assertEqual(verifier,".claude/scripts/record-exemption.sh")
        self.assertEqual(json.dumps(config).count("record-exemption.sh"),1)

    def test_an_extra_project_verifier_reference_is_refused(self):
        config = json.loads((Path(ROOT)/".process/project.json").read_bytes())
        config["unexpectedCommand"] = [config["train"]["exemptionVerifier"],"record"]
        with self.assertRaises(AssertionError):
            self.assert_registered_verifier(config)

    def test_the_runner_is_registered(self):
        with open(os.path.join(ROOT, ".claude", "scripts", "preflight.py"), encoding="utf-8") as f:
            self.assertIn('".claude/scripts/tests/run_record_exemption.py": ("wiki",),', f.read())


if __name__ == "__main__":
    unittest.main()
