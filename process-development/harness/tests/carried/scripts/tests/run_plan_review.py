"""Tests for ../plan-review (the plan record and Codex approval in plan_review.py). Each test builds a throwaway git
repository in a temporary folder, with its own .process/project.json, and runs the script there as a child process
with this interpreter (-I -B). `gh` is the fake in fake-gh-plan-review and `codex` the fake in fake-codex
(PLAN_REVIEW_CODEX); no test reaches GitHub or a real model. Each TestCase class covers one rule, named in its
docstring.

Usage: python3 -I -B run_plan_review.py
"""
import ast
import atexit
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(here, "..", "plan_review.py")
WRAPPER = os.path.join(here, "..", "plan-review")
FAKE_GH = os.path.join(here, "fake-gh-plan-review")
FAKE_CODEX = os.path.join(here, "fake-codex", "codex")
with open(os.path.join(here, "..", "..", "project.json"), encoding="utf-8") as _project:
    SLUG = json.load(_project)["repository"]["slug"]
APPROVED = b"VERDICT: APPROVED\nEvery criterion is covered.\n"
REJECTED = b"VERDICT: REJECTED\nCriterion 2 has no test.\n"


class Result:
    def __init__(self, completed):
        self.code = completed.returncode
        self.out = completed.stdout
        self.err = completed.stderr


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "init.defaultBranch=trunk",
                    *args], cwd=cwd, check=True, capture_output=True, text=True)


def body(criteria, branch=None):
    """An issue body: an optional Context Branch line, then the acceptance criteria as `- [ ] k. text` items."""
    lines = ["### Outcome", "", "Something.", "", "### Acceptance criteria", ""]
    lines += ["- [ ] %d. %s" % (k, text) for k, text in enumerate(criteria, 1)]
    lines += ["", "### Context", "", "- Lane: High"]
    if branch:
        lines.append("- Branch: `%s`, from the newest open PR's head, else main" % branch)
    return "\n".join(lines) + "\n"


SCOPE = ("a.py", "docs/x.md")


def plan(criteria, skip=(), bare=(), scope=SCOPE, findings=()):
    """A plan with a `## Criterion k` section per criterion, each quoting the criterion and adding a line of its own;
    `skip` leaves a criterion out, `bare` leaves its heading with no quote and no other line. `findings` are
    (id, text) pairs, each given a `## Finding <id>` section that quotes the text and adds a line of its own. A
    `## Scope` section lists `scope`, one path per line; `scope` None leaves the section out."""
    lines = ["# Plan", ""]
    for k, text in enumerate(criteria, 1):
        if k in skip:
            continue
        lines += ["## Criterion %d" % k, ""]
        if k not in bare:
            lines += ["> %s" % text, "", "Build it with a test first.", ""]
    for name, text in findings:
        lines += ["## Finding %s" % name, "", "> %s" % text, "", "Fix it with a test first.", ""]
    if scope is not None:
        lines += ["## Scope", ""] + ["- `%s`" % path for path in scope] + [""]
    return "\n".join(lines) + "\n"


def default_branch(number, title):
    """The `issue-<n>-<slug>` branch the fixture checks out when the issue body names none: the title without its
    leading `[area] `, lowercased, every run outside a-z0-9 a hyphen, cut to 40 characters and trimmed."""
    words = re.sub(r"[^a-z0-9]+", "-", re.sub(r"^\[[^\]]*\]\s*", "", title).lower())[:40].strip("-")
    return "issue-%d-%s" % (number, words or "x")


STARTS = []


def start_repository():
    """The folder of a git repository whose one commit holds .process/project.json (naming the repository slug) and
    whose refs/remotes/origin/main is that commit (project.json also names the Codex plan-reviewer agent), built once per process and removed at its end; tests copy it, which
    is far faster than running git to build one each."""
    if not STARTS:
        folder = tempfile.mkdtemp(prefix="plan-review-start-")
        atexit.register(shutil.rmtree, folder, True)
        os.makedirs(os.path.join(folder, ".process"))
        with open(os.path.join(folder, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump({"repository": {"slug": SLUG}, "codex": {"agents": {"codex-plan-reviewer": "plan approvals"}}}, f)
        git(folder, "init", "-q")
        git(folder, "add", "-A")
        git(folder, "commit", "-q", "-m", "start")
        git(folder, "update-ref", "refs/remotes/origin/main", "HEAD")
        STARTS.append(os.path.realpath(folder))
    return STARTS[0]


class Repository:
    """A synthetic repository with project.json naming the repository slug, the fake gh and fake codex on the
    environment, and a helper per command."""

    def __init__(self, test, title="[tooling] Developers craft a plan and get Codex approval", criteria=("First.",
                 "Second."), branch=None, number=2320, issue_body=None):
        self.test = test
        self.number = number
        self.criteria = list(criteria)
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="plan-review-test-"))
        test.addCleanup(shutil.rmtree, self.root, True)
        self.main = os.path.join(self.root, "main")
        # A copy of the start commit with origin/main at it, and the issue's branch checked out, as in a task worktree.
        shutil.copytree(start_repository(), self.main, symlinks=True)
        self.branch = branch or default_branch(number, title)
        git(self.main, "checkout", "-q", "-b", self.branch)
        self.issue_file = os.path.join(self.root, "issue.json")
        self.gh_log = os.path.join(self.root, "gh.log")
        self.codex_log = os.path.join(self.root, "codex.log")
        self.queue = os.path.join(self.root, "queue")
        os.makedirs(self.queue)
        self.set_issue(title, issue_body if issue_body is not None else body(self.criteria, branch))
        self.env = dict(os.environ, PATH=FAKE_GH + os.pathsep + os.environ["PATH"], FAKE_GH_ISSUE=self.issue_file,
                        FAKE_GH_LOG=self.gh_log, FAKE_GH_REPO=SLUG, PLAN_REVIEW_CODEX=FAKE_CODEX, FAKE_CODEX_LOG=self.codex_log,
                        FAKE_CODEX_QUEUE=self.queue, PROCESS_STATE_DIR=os.path.join(self.root, "state"))

    def hint(self, session):
        """The session hint plan-review wrote for the Codex session `session`, or None."""
        path = os.path.join(self.root, "state", "session-hints", "codex", session + ".json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def set_issue(self, title, issue_body):
        with open(self.issue_file, "w", encoding="utf-8") as f:
            json.dump({"title": title, "body": issue_body}, f)

    def replies(self, *texts):
        """Fake Codex answers its Nth call with the Nth of `texts` (bytes), and every later call with the last."""
        for name in os.listdir(self.queue):
            os.remove(os.path.join(self.queue, name))
        for k, text in enumerate(texts, 1):
            with open(os.path.join(self.queue, str(k)), "wb") as f:
                f.write(text)

    def codex_calls(self):
        if not os.path.exists(self.codex_log):
            return []
        with open(self.codex_log, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def plan_file(self, text, name="plan.md"):
        path = os.path.join(self.root, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def run(self, *args, cwd=None, command=None, timeout=60, env=None):
        argv = command or [sys.executable, "-I", "-B", SCRIPT]
        try:
            return Result(subprocess.run([*argv, *args], cwd=cwd or self.main, capture_output=True, encoding="utf-8",
                                         errors="backslashreplace", timeout=timeout, env=env or self.env))
        except subprocess.TimeoutExpired:
            raise AssertionError("plan-review %s hung for %d seconds" % (" ".join(args), timeout))

    def path(self, **kwargs):
        return self.run("path", str(self.number), **kwargs)

    def git(self, *args):
        git(self.main, *args)

    def write(self, relative, text):
        """Write `text` to the file `relative` in the worktree, making its folder."""
        path = os.path.join(self.main, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def base(self, files):
        """Commit `files` ({relative path: text}) and make that commit origin/main, so they are the merge base."""
        for relative, text in files.items():
            self.write(relative, text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def gate(self):
        return self.run("gate", str(self.number))

    def record_file(self):
        return os.path.join(self.main, ".process-records", "plans", "issue-%d-%s.json" % (self.number, self.slug))

    slug = "developers-craft-a-plan-and-get-codex-ap"


class PathTests(unittest.TestCase):
    """path (criteria 3 and 4): one deterministic record path per issue, computed from the issue only."""

    def assertPath(self, repo, slug, **kwargs):
        result = repo.path(**kwargs)
        self.assertEqual((0, os.path.join(repo.main, ".process-records", "plans", slug + ".json") + "\n"),
                         (result.code, result.out), result.err)

    def test_the_branch_line_names_the_path(self):
        repo = Repository(self, title="[tooling] Something else", branch="issue-2320-the-branch-slug")
        self.assertPath(repo, "issue-2320-the-branch-slug")

    def test_without_a_branch_line_the_title_names_the_path_cut_to_forty_characters(self):
        repo = Repository(self, title="[tooling] Developers craft a plan and get Codex approval before any work")
        self.assertPath(repo, "issue-2320-developers-craft-a-plan-and-get-codex-ap")

    def test_a_branch_line_for_another_issue_number_is_ignored_and_only_the_first_branch_line_counts(self):
        for name, issue_body in (
                ("a higher number", body(("First.",), "issue-2321-someone-else")),
                ("a lower number", body(("First.",), "issue-2319-someone-else")),
                ("a second Branch line for this issue after a first for another",
                 body(("First.",), "issue-2321-someone-else") + "- Branch: `issue-2320-second-line`\n")):
            with self.subTest(name):
                self.assertPath(Repository(self, title="[tooling] Fall back to me", issue_body=issue_body),
                                "issue-2320-fall-back-to-me")

    def test_non_ascii_characters_in_the_title_become_hyphens(self):
        repo = Repository(self, title="[tooling] Café déjà vu")
        self.assertPath(repo, "issue-2320-caf-d-j-vu")

    def test_a_title_empty_after_stripping_is_refused_with_no_slug(self):
        for title in ("[tooling] ", "[tooling] ---", "日本語"):
            with self.subTest(title=title):
                result = Repository(self, title=title).path()
                self.assertEqual((2, ""), (result.code, result.out))
                self.assertIn("no slug", result.err)

    def test_a_cut_that_lands_on_a_hyphen_is_trimmed(self):
        repo = Repository(self, title="[tooling] " + "a" * 39 + " b")  # slug aaa...a-b, the 40th character is "-"
        self.assertPath(repo, "issue-2320-" + "a" * 39)

    def test_only_the_leading_area_tag_is_removed_and_leading_hyphens_are_trimmed(self):
        repo = Repository(self, title="[tooling] -- Keep [this] tag")
        self.assertPath(repo, "issue-2320-keep-this-tag")
        # an empty tag is removed too: left in, its hyphen would use up one of the 40 characters
        self.assertPath(Repository(self, title="[] " + "a" * 45), "issue-2320-" + "a" * 40)

    def test_two_runs_and_a_second_worktree_on_another_branch_give_the_same_path(self):
        repo = Repository(self)
        expected = os.path.join(repo.main, ".process-records", "plans",
                                "issue-2320-developers-craft-a-plan-and-get-codex-ap.json")
        first = repo.path()
        self.assertEqual((0, expected + "\n"), (first.code, first.out), first.err)
        self.assertEqual(first.out, repo.path().out)
        other = os.path.join(repo.root, "dev")
        git(repo.main, "worktree", "add", "-q", "-b", "issue-2320-x-dev", other)
        second = repo.path(cwd=other)
        self.assertEqual(0, second.code, second.err)
        self.assertEqual(expected.replace(repo.main, other) + "\n", second.out)

    def test_a_failed_gh_call_exits_3(self):
        repo = Repository(self)
        repo.env["FAKE_GH_FAIL"] = "HTTP 502"
        result = repo.path()
        self.assertEqual((3, ""), (result.code, result.out))
        self.assertIn("HTTP 502", result.err)

    def test_a_gh_answer_whose_title_or_body_is_not_a_string_exits_3_for_every_command(self):
        answers = {"an int title": (5, "body"), "a null title": (None, "body"), "an int body": ("Title", 5),
                   "a null body": ("Title", None), "a list title": (["x"], "body")}
        for name, (title, issue_body) in answers.items():
            for command in ("path", "check", "submit", "revise", "store", "gate"):
                with self.subTest(answer=name, command=command):
                    repo = Repository(self)
                    repo.set_issue(title, issue_body)
                    args = [command, "2320"] + ([repo.plan_file("# Plan\n")] if command in ("check", "submit",
                                                                                           "revise") else [])
                    result = repo.run(*args)
                    self.assertEqual((3, ""), (result.code, result.out), result.err)
                    self.assertEqual("plan-review: gh returned an unexpected answer for issue 2320\n", result.err)

    def test_outside_a_git_worktree_is_refused(self):
        repo = Repository(self)
        result = repo.path(cwd=tempfile.mkdtemp(prefix="plan-review-nogit-", dir=repo.root))
        self.assertEqual(2, result.code)

    def test_the_issue_number_must_be_digits(self):
        result = Repository(self).run("path", "abc")
        self.assertEqual((1, ""), (result.code, result.out))

    def test_the_issue_number_has_no_leading_zero_and_at_most_nine_digits(self):
        repo = Repository(self)
        for text in ("0", "01", "1234567890", "-1"):
            with self.subTest(number=text):
                result = repo.run("path", text)
                self.assertEqual((1, ""), (result.code, result.out))
                self.assertIn("is not an issue number", result.err)

    def test_the_wrapper_runs_the_script(self):
        repo = Repository(self)
        result = repo.path(command=["bash", WRAPPER])
        self.assertEqual(0, result.code, result.err)
        self.assertTrue(result.out.endswith("issue-2320-developers-craft-a-plan-and-get-codex-ap.json\n"))


class ArgumentCountTests(unittest.TestCase):
    """path, check, store and gate take a fixed number of arguments, and submit and revise exactly an issue and a plan
    besides `--timeout S`: any other count exits 1 with the usage, before gh is asked anything."""

    def test_a_wrong_number_of_arguments_exits_1_with_the_usage_and_asks_gh_nothing(self):
        for args in (("path",), ("path", "2320", "x"), ("check", "2320"), ("check", "2320", "a.md", "b.md"),
                     ("store",), ("store", "2320", "x"), ("gate",), ("gate", "2320", "x"),
                     ("submit", "2320", "--timeout", "5"), ("submit", "2320", "a.md", "b.md", "--timeout", "5"),
                     ("revise", "2320", "--timeout", "5"), ("revise", "2320", "a.md", "b.md", "--timeout", "5")):
            with self.subTest(args=args):
                repo = Repository(self)
                result = repo.run(*args)
                self.assertEqual((1, ""), (result.code, result.out), result.err)
                self.assertIn("usage: plan-review", result.err)
                self.assertFalse(os.path.exists(repo.gh_log))


class FakeGhTests(unittest.TestCase):
    """The fake gh (a test double the other tests rely on): it answers only `issue view <n> --repo <slug> --json
    title,body` and exits 2, printing nothing, for any other command, so a script that asks gh something else fails."""

    def gh(self, repo, *args):
        return repo.run(*args, command=[os.path.join(FAKE_GH, "gh")])

    def test_it_answers_the_one_expected_command(self):
        repo = Repository(self)
        result = self.gh(repo, "issue", "view", "2320", "--repo", SLUG, "--json", "title,body")
        self.assertEqual(0, result.code, result.err)
        with open(repo.issue_file, encoding="utf-8") as f:
            self.assertEqual(json.load(f), json.loads(result.out))

    def test_it_refuses_any_other_command_with_exit_2_and_no_output(self):
        repo = Repository(self)
        for args in (("pr", "list"), ("issue", "view", "2320", "--repo", "other/name", "--json", "title,body"),
                     ("issue", "view", "2320", "--repo", SLUG, "--json", "title"),
                     ("issue", "view", "2320", "--repo", SLUG, "--json", "title,body", "--web"),
                     ("issue", "list", "2320", "--repo", SLUG, "--json", "title,body")):
            with self.subTest(args=args):
                result = self.gh(repo, *args)
                self.assertEqual((2, ""), (result.code, result.out), result.err)
                self.assertIn("unsupported command", result.err)


CRITERIA = ["Given any new work, then a plan.", "Given a plan, when it is submitted, then Codex validates it.",
            "Given Codex approves, then it is saved.", "Given the same issue, then the same path.",
            "Given the skill, then it calls a script.", "Given Codex is down, then no work.",
            "Given a plan omitting one, then it is refused."]


class CheckTests(unittest.TestCase):
    """check (criterion 7): a plan must have, for every acceptance criterion k, a `## Criterion k` section that quotes
    the criterion and has text of its own beyond the quote; otherwise it is refused naming the missing numbers, ascending."""

    def check(self, text, criteria=CRITERIA, issue_body=None):
        repo = Repository(self, criteria=criteria, issue_body=issue_body)
        result = repo.run("check", "2320", repo.plan_file(text))
        self.assertEqual([], repo.codex_calls())
        self.assertFalse(os.path.exists(repo.record_file()))
        return result

    def assertMissing(self, text, numbers, criteria=CRITERIA, issue_body=None):
        result = self.check(text, criteria, issue_body)
        self.assertEqual((2, ""), (result.code, result.out), result.err)
        self.assertEqual("Missing criteria: %s\n" % numbers, result.err)

    def test_a_plan_covering_every_criterion_passes(self):
        result = self.check(plan(CRITERIA))
        self.assertEqual(0, result.code, result.err)

    def test_one_criterion_left_out_is_named(self):
        self.assertMissing(plan(CRITERIA, skip=(4,)), "4")

    def test_missing_criteria_are_named_in_ascending_order(self):
        with self.subTest("two left out of a plan, the later one first"):
            self.assertMissing(plan(CRITERIA, skip=(7, 2)), "2, 7")
        with self.subTest("the issue lists its criteria out of order"):
            items = ["- [ ] %d. %s" % (k, "Item %d is done." % k) for k in (5, 2, 4, 1, 3)]
            issue = "### Acceptance criteria\n\n" + "\n".join(items) + "\n\n### Context\n"
            self.assertMissing("# Plan\n", "1, 2, 3, 4, 5", issue_body=issue)

    def test_a_section_that_does_not_quote_the_criterion_verbatim_is_missing(self):
        rows = {
            "a heading with no quote and no other line": (plan(CRITERIA, bare=(3,)), "3"),
            "a heading with other lines but no quote": (
                plan(CRITERIA).replace("> " + CRITERIA[2], "We will do something else."), "3"),
            "a quote that changes a word": (plan(CRITERIA).replace("Given the skill, then it calls a script.",
                                                                    "Given the skill, then it calls two."), "5"),
            "a quote that differs only in case": (plan(CRITERIA).replace(
                "Given the skill, then it calls a script.", "given the skill, then it calls a script."), "5"),
        }
        for name, (text, numbers) in rows.items():
            with self.subTest(name):
                self.assertMissing(text, numbers)

    def test_a_quote_with_no_other_line_is_missing(self):
        text = plan(CRITERIA).replace("Build it with a test first.\n", "", 3)  # criteria 1 to 3 lose their line
        self.assertMissing(text, "1, 2, 3")

    def test_text_on_the_quotes_own_line_counts_as_text_of_its_own(self):
        text = plan(CRITERIA).replace("> " + CRITERIA[0] + "\n\nBuild it with a test first.\n",
                                      "> " + CRITERIA[0] + " We build it with a test first.\n")
        self.assertEqual(0, self.check(text).code)

    def test_a_quote_wrapped_only_in_quote_marks_or_emphasis_is_missing(self):
        text = plan(CRITERIA)
        for k, wrap in ((1, '"%s"'), (2, "**%s**"), (3, "_%s_"), (4, "`%s`")):
            text = text.replace("> %s\n\nBuild it with a test first.\n" % CRITERIA[k - 1], "> %s\n" % (wrap % CRITERIA[k - 1]), 1)
        self.assertMissing(text, "1, 2, 3, 4")

    def test_the_quote_is_compared_with_whitespace_normalized_and_may_wrap(self):
        text = plan(CRITERIA).replace("> Given Codex approves, then it is saved.",
                                      "> Given  Codex approves,\n> then it\n> is saved.")
        self.assertEqual(0, self.check(text).code)
        # runs of whitespace inside the issue's own criterion are normalized too
        spaced = ("Two  spaces   here.",)
        self.assertEqual(0, self.check(plan(spaced), criteria=spaced).code)
        self.assertEqual(0, self.check(plan(spaced).replace("Two  spaces   here.", "Two spaces here.", 1),
                                       criteria=spaced).code)

    def test_a_section_that_only_repeats_the_quote_has_no_text_of_its_own(self):
        text = plan(CRITERIA).replace("> %s\n\nBuild it with a test first.\n" % CRITERIA[0],
                                      "> %s\n> %s\n" % (CRITERIA[0], CRITERIA[0]), 1)
        self.assertMissing(text, "1")

    def test_the_quote_must_sit_under_its_own_heading(self):
        text = plan(CRITERIA, skip=(2,)) + "\n## Notes\n\n> %s\n\nMore.\n" % CRITERIA[1]
        self.assertMissing(text, "2")

    def test_a_criterion_10_heading_does_not_stand_in_for_criterion_1_and_the_reverse(self):
        many = ["Item %d is done." % k for k in range(1, 10)] + ["Item 1 is done. Item 10 is logged."]
        self.assertMissing(plan(many, skip=(1,)), "1", many)
        self.assertMissing(plan(many, skip=(10,)), "10", many)

    def test_a_missing_plan_file_is_refused(self):
        repo = Repository(self)
        result = repo.run("check", "2320", os.path.join(repo.root, "absent.md"))
        self.assertEqual((2, ""), (result.code, result.out))

    def test_an_issue_with_no_acceptance_criteria_is_refused(self):
        repo = Repository(self, issue_body="### Outcome\n\nNothing.\n")
        result = repo.run("check", "2320", repo.plan_file("# Plan\n"))
        self.assertEqual(2, result.code)
        self.assertIn("no acceptance criteria", result.err)

    def test_a_ticked_criterion_counts_the_same(self):
        repo = Repository(self, issue_body=body(CRITERIA).replace("- [ ] 1.", "- [x] 1."))
        self.assertEqual(0, repo.run("check", "2320", repo.plan_file(plan(CRITERIA))).code)


class Records:
    """Helpers shared by the submit, revise, store and gate tests."""

    def load(self, repo):
        self.assertTrue(os.path.exists(repo.record_file()), "no record was written")
        with open(repo.record_file(), encoding="utf-8") as f:
            return json.load(f)

    def submit(self, repo, text=None, *extra):
        return repo.run("submit", "2320", repo.plan_file(text if text is not None else plan(repo.criteria)), *extra)

    def revise(self, repo, text, *extra):
        return repo.run("revise", "2320", repo.plan_file(text), *extra)

    def changed(self, repo, note="Changed."):
        return plan(repo.criteria) + "\n## Notes\n\n" + note + "\n"

    def edit(self, repo, change):
        """Apply `change` to the stored record and write it back; the edited record."""
        record = self.load(repo)
        change(record)
        with open(repo.record_file(), "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
        return record

    def write_raw(self, repo, text):
        """Put `text` in the record's file as it is, whatever it holds."""
        os.makedirs(os.path.dirname(repo.record_file()))
        with open(repo.record_file(), "w", encoding="utf-8") as f:
            f.write(text)

    def assertRefusedUnchanged(self, repo, result, cause, before):
        """Refused with exit 2 naming `cause`, with no new Codex call (the one earlier call stands) and the record as it was."""
        self.assertEqual(2, result.code, result.err)
        self.assertIn(cause, result.err)
        self.assertEqual(1, len(repo.codex_calls()))
        self.assertEqual(before, self.load(repo))


class SubmitTests(Records, unittest.TestCase):
    """submit and revise (criteria 2 and 8): Codex reviews each plan version; a rejection is stored with the version it
    rejected, and the developer revises until Codex approves."""

    def test_submit_asks_codex_with_the_criteria_and_the_plan_and_records_version_1(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        text = plan(repo.criteria)
        result = self.submit(repo, text)
        self.assertEqual(0, result.code, result.err)
        calls = repo.codex_calls()
        self.assertEqual(1, len(calls))
        args = calls[0]["args"]
        self.assertEqual("exec", args[0])
        self.assertEqual(["-o"], args[-3:-2])
        self.assertEqual("-", args[-1])
        self.assertIn("VERDICT: APPROVED", calls[0]["prompt"])
        for criterion in repo.criteria:
            self.assertIn(criterion, calls[0]["prompt"])
        self.assertIn(text, calls[0]["prompt"])
        record = self.load(repo)
        self.assertEqual(["schema", "issue", "branch", "criteria", "versions", "approved"], list(record))
        self.assertEqual((1, 2320, "issue-2320-" + repo.slug), (record["schema"], record["issue"], record["branch"]))
        self.assertEqual([{"number": 1, "text": "First."}, {"number": 2, "text": "Second."}], record["criteria"])
        version = record["versions"][0]
        self.assertEqual(["version", "submittedAt", "sha256", "text", "reviews"], list(version))
        self.assertEqual((1, text), (version["version"], version["text"]))
        self.assertRegex(version["submittedAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(hashlib.sha256(text.encode("utf-8")).hexdigest(), version["sha256"])
        review = version["reviews"][0]
        self.assertEqual(["result", "reviewer", "reviewerVersion", "at", "text"], list(review))
        self.assertEqual(("approved", "codex", "codex-cli fake 1.0", APPROVED.decode()),
                         (review["result"], review["reviewer"], review["reviewerVersion"], review["text"]))
        self.assertRegex(review["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_the_prompt_lists_the_issues_criteria_numbered_and_verbatim_before_the_plan(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        self.assertEqual(0, self.submit(repo, "# Plan\n\n## Criterion 1\n\n> First.\n\nOwn text.\n\n## Criterion 2\n\n"
                                              "> Second.\n\nOwn text.\n\n## Scope\n\n- `a.py`\n").code)
        prompt = repo.codex_calls()[0]["prompt"]
        self.assertIn("criteria of\nissue #2320, verbatim", prompt)
        self.assertIn("## Acceptance criteria\n\n1. First.\n2. Second.\n\n## Plan\n\n# Plan\n", prompt)

    def test_a_rejection_is_stored_with_the_version_it_rejected_and_revise_adds_the_next_version(self):
        repo = Repository(self)
        repo.replies(REJECTED, APPROVED)
        first = plan(repo.criteria)
        self.assertEqual(0, self.submit(repo, first).code)
        rejected = self.load(repo)
        self.assertEqual(1, len(rejected["versions"]))
        self.assertEqual(("rejected", REJECTED.decode()), tuple(rejected["versions"][0]["reviews"][0][k]
                                                                 for k in ("result", "text")))
        self.assertIsNone(rejected["approved"])
        second = self.changed(repo)
        result = self.revise(repo, second)
        self.assertEqual(0, result.code, result.err)
        record = self.load(repo)
        self.assertEqual([1, 2], [v["version"] for v in record["versions"]])
        self.assertEqual([first, second], [v["text"] for v in record["versions"]])
        self.assertEqual(["rejected"], [r["result"] for r in record["versions"][0]["reviews"]])
        self.assertEqual(REJECTED.decode(), record["versions"][0]["reviews"][0]["text"])
        self.assertEqual(["approved"], [r["result"] for r in record["versions"][1]["reviews"]])

    def test_third_review_needs_a_director_decision_before_approval(self):
        repo = EscalationTests.repository(self)
        repo.replies(REJECTED, REJECTED, APPROVED)
        self.assertEqual(0, self.submit(repo).code)
        self.assertEqual(5, self.revise(repo, self.changed(repo, "One.")).code)
        blocked = self.revise(repo, self.changed(repo, "Two."))
        self.assertEqual(5, blocked.code, blocked.err)
        with open(json.loads(blocked.out)["decisionFile"], "w") as f:
            json.dump({"evidence": "The corrected plan addresses the criterion 2 finding."}, f)
        self.assertEqual(0, self.revise(repo, self.changed(repo, "Two.")).code)
        record = self.load(repo)
        self.assertEqual([1, 2, 3], [v["version"] for v in record["versions"]])
        self.assertEqual([["rejected"], ["rejected"], ["approved"]],
                         [[r["result"] for r in v["reviews"]] for v in record["versions"]])

    def test_the_result_is_printed_as_one_json_object(self):
        repo = Repository(self)
        repo.replies(REJECTED, APPROVED)
        first = self.submit(repo)
        self.assertEqual('{"issue": 2320, "version": 1, "result": "rejected", "record": %s}\n'
                         % json.dumps(repo.record_file()), first.out)
        second = self.revise(repo, self.changed(repo))
        self.assertEqual('{"issue": 2320, "version": 2, "result": "approved", "record": %s}\n'
                         % json.dumps(repo.record_file()), second.out)

    def test_revise_with_no_record_is_refused(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        result = self.revise(repo, plan(repo.criteria))
        self.assertEqual((2, ""), (result.code, result.out))
        self.assertEqual([], repo.codex_calls())
        self.assertFalse(os.path.exists(repo.record_file()))

    def test_revise_right_after_an_approval_is_refused(self):
        repo = Repository(self)
        repo.replies(APPROVED, APPROVED)
        self.assertEqual(0, self.submit(repo).code)
        before = self.load(repo)
        self.assertRefusedUnchanged(repo, self.revise(repo, self.changed(repo)), "rejected", before)

    def test_revise_with_the_text_of_the_rejected_version_is_refused(self):
        repo = Repository(self)
        repo.replies(REJECTED, APPROVED)
        text = plan(repo.criteria)
        self.assertEqual(0, self.submit(repo, text).code)
        before = self.load(repo)
        self.assertRefusedUnchanged(repo, self.revise(repo, text), "differ", before)

    def test_a_revise_that_changes_only_trailing_whitespace_is_a_change(self):
        repo = Repository(self)
        repo.replies(REJECTED, APPROVED)
        text = plan(repo.criteria)
        self.assertEqual(0, self.submit(repo, text).code)
        result = self.revise(repo, text + "\n")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([text, text + "\n"], [v["text"] for v in self.load(repo)["versions"]])

    def test_submit_after_a_rejection_is_refused(self):
        repo = Repository(self)
        repo.replies(REJECTED, APPROVED)
        self.assertEqual(0, self.submit(repo).code)
        before = self.load(repo)
        for text in (self.changed(repo), plan(repo.criteria)):  # changed text, and the rejected text again
            with self.subTest(identical=text == plan(repo.criteria)):
                self.assertRefusedUnchanged(repo, self.submit(repo, text), "revise", before)

    def test_submit_of_the_approved_text_again_is_refused(self):
        repo = Repository(self)
        repo.replies(APPROVED, APPROVED)
        text = plan(repo.criteria)
        self.assertEqual(0, self.submit(repo, text).code)
        result = self.submit(repo, text)
        self.assertEqual(2, result.code)
        self.assertIn("nothing to submit", result.err)
        self.assertEqual(1, len(repo.codex_calls()))

    def test_submit_and_revise_run_check_first_and_leave_no_record_and_no_codex_call(self):
        repo = Repository(self)
        repo.replies(REJECTED, APPROVED)
        short = plan(repo.criteria, skip=(2,))
        result = self.submit(repo, short)
        self.assertEqual((2, "Missing criteria: 2\n"), (result.code, result.err))
        self.assertEqual(([], False), (repo.codex_calls(), os.path.exists(repo.record_file())))
        self.assertEqual(0, self.submit(repo).code)
        before = self.load(repo)
        result = self.revise(repo, short)
        self.assertEqual((2, "Missing criteria: 2\n"), (result.code, result.err))
        self.assertEqual((1, before), (len(repo.codex_calls()), self.load(repo)))


class StoreTests(Records, unittest.TestCase):
    """store and gate (criterion 3): an approval is stored with its version, hash, time and reviewer, only from an
    approving review, and a record whose branch isn't the issue's is refused."""

    def test_an_approval_is_stored_with_version_hash_time_and_reviewer(self):
        repo = Repository(self)
        repo.replies(REJECTED, APPROVED)
        self.assertEqual(0, self.submit(repo).code)
        self.assertIsNone(self.load(repo)["approved"])
        self.assertEqual(0, self.revise(repo, self.changed(repo)).code)
        record = self.load(repo)
        second = record["versions"][1]
        self.assertIsNotNone(record["approved"], "the approval was not stored")
        self.assertEqual(["version", "sha256", "at", "reviewer", "reviewerVersion"], list(record["approved"]))
        self.assertEqual({"version": 2, "sha256": second["sha256"], "at": second["reviews"][0]["at"],
                          "reviewer": "codex", "reviewerVersion": "codex-cli fake 1.0"}, record["approved"])

    def test_store_writes_the_approval_from_the_latest_approving_review_and_is_idempotent(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        self.assertEqual(0, self.submit(repo).code)
        stored = self.load(repo)["approved"]
        self.edit(repo, lambda record: record.update(approved=None))
        result = repo.run("store", "2320")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(stored, self.load(repo)["approved"])
        with open(repo.record_file(), "rb") as f:
            first = f.read()
        self.assertEqual(0, repo.run("store", "2320").code)
        with open(repo.record_file(), "rb") as f:
            self.assertEqual(first, f.read())
        # the stored reviewer is the approving review's own, whatever it names
        self.edit(repo, lambda record: (record["versions"][0]["reviews"][-1].update(reviewer="other"),
                                        record.update(approved=None)))
        self.assertEqual(0, repo.run("store", "2320").code)
        self.assertEqual(dict(stored, reviewer="other"), self.load(repo)["approved"])

    def test_store_is_refused_unless_the_latest_review_approved(self):
        repo = Repository(self)
        repo.replies(REJECTED)
        self.assertEqual(0, self.submit(repo).code)
        before = self.load(repo)
        result = repo.run("store", "2320")
        self.assertEqual((2, ""), (result.code, result.out))
        self.assertIn("approved", result.err)
        self.assertEqual(before, self.load(repo))

    def test_store_with_no_record_is_refused(self):
        result = Repository(self).run("store", "2320")
        self.assertEqual(2, result.code)

    def test_submit_revise_and_store_refuse_a_record_whose_branch_differs_from_the_issues(self):
        repo = Repository(self)
        repo.replies(REJECTED, APPROVED)
        self.assertEqual(0, self.submit(repo).code)
        self.edit(repo, lambda record: record.update(branch="issue-2320-other"))
        before = self.load(repo)
        for result in (self.revise(repo, self.changed(repo)), self.submit(repo, self.changed(repo)),
                       repo.run("store", "2320")):
            self.assertEqual(2, result.code, result.err)
            self.assertIn("branch", result.err)
        self.assertEqual((1, before), (len(repo.codex_calls()), self.load(repo)))


class UnavailableTests(Records, unittest.TestCase):
    """Codex unavailable and the verdict parser (criterion 6): a missing binary, a nonzero exit, a timeout, empty
    output or no valid first line is an `unavailable` review, never an approval, exit 4; only the first non-blank
    line decides, and it must be exactly `VERDICT: APPROVED` or `VERDICT: REJECTED`."""

    def assertUnavailable(self, repo, result, reason):
        self.assertEqual(4, result.code, result.err)
        self.assertIn("unavailable", result.err)
        record = self.load(repo)
        review = record["versions"][-1]["reviews"][-1]
        self.assertEqual(["result", "reviewer", "reviewerVersion", "at", "reason"], list(review))
        self.assertEqual("unavailable", review["result"])
        self.assertIn(reason, review["reason"])
        self.assertIsNone(record["approved"])
        self.assertEqual(2, repo.run("gate", "2320").code)
        self.assertEqual("unavailable", json.loads(result.out)["result"])

    def test_a_missing_codex_binary_is_unavailable(self):
        repo = Repository(self)
        repo.env["PLAN_REVIEW_CODEX"] = os.path.join(repo.root, "no-such-codex")
        self.assertUnavailable(repo, self.submit(repo), "no-such-codex")
        self.assertEqual("unknown", self.load(repo)["versions"][0]["reviews"][0]["reviewerVersion"])

    def test_a_nonzero_exit_is_unavailable_even_with_an_approving_answer_and_carries_the_end_of_stderr(self):
        for name, stderr, kept, dropped in (("a short message", "quota exhausted for today", "exit 3: quota exhausted for today", None),
                                            ("a long one is cut to its last 300 characters",
                                             "HEAD" + "x" * 400 + "TAIL", "xxTAIL", "HEAD")):
            with self.subTest(name):
                repo = Repository(self)
                repo.replies(APPROVED)
                repo.env["FAKE_CODEX_EXIT"] = "3"
                repo.env["FAKE_CODEX_STDERR"] = stderr
                self.assertUnavailable(repo, self.submit(repo), kept)
                reason = self.load(repo)["versions"][0]["reviews"][0]["reason"]
                if dropped:
                    self.assertNotIn(dropped, reason)
                    self.assertEqual(300, len(reason.split(": ", 1)[1]))

    def test_a_timeout_is_unavailable(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        repo.env["FAKE_CODEX_SLEEP"] = "30"
        self.assertUnavailable(repo, self.submit(repo, None, "--timeout", "2"), "timed out")

    def test_empty_or_missing_output_is_unavailable(self):
        for reply, missing in ((b"", False), (b" \n\n\t\n", False), (APPROVED, True)):  # missing: Codex writes no file
            with self.subTest(reply=reply, missing=missing):
                repo = Repository(self)
                repo.replies(reply)
                if missing:
                    repo.env["FAKE_CODEX_NOANSWER"] = "1"
                self.assertUnavailable(repo, self.submit(repo), "empty")

    def test_a_first_line_that_isnt_exactly_a_verdict_is_unavailable(self):
        for reply in (b"Looks good.\nVERDICT: APPROVED\n", b"  VERDICT: APPROVED\n", b"VERDICT: APPROVED.\n",
                      b"VERDICT:APPROVED\n", b"VERDICT: MAYBE\n", b"VERDICT: approved\nLooks fine.\n"):
            with self.subTest(reply=reply):
                repo = Repository(self)
                repo.replies(reply)
                self.assertUnavailable(repo, self.submit(repo), "verdict")

    def test_output_that_is_not_utf8_is_unavailable(self):
        repo = Repository(self)
        repo.replies(b"\xff\xfeVERDICT: APPROVED\n")
        self.assertUnavailable(repo, self.submit(repo), "not UTF-8")

    def test_a_bom_blank_lines_and_trailing_whitespace_are_skipped(self):
        repo = Repository(self)
        repo.replies(b"\xef\xbb\xbf\n  \n\nVERDICT: APPROVED \t\r\nFine.\n")
        result = self.submit(repo)
        self.assertEqual(0, result.code, result.err)
        record = self.load(repo)
        self.assertEqual("approved", record["versions"][0]["reviews"][0]["result"])
        self.assertEqual(1, record["approved"]["version"])

    def test_later_lines_never_change_a_rejection(self):
        repo = Repository(self)
        repo.replies(b"VERDICT: REJECTED\nI would say VERDICT: APPROVED if criterion 2 were covered.\nAPPROVED\n")
        result = self.submit(repo)
        self.assertEqual(0, result.code, result.err)
        record = self.load(repo)
        self.assertEqual("rejected", record["versions"][0]["reviews"][0]["result"])
        self.assertIsNone(record["approved"])

    def test_submit_again_after_unavailable_with_the_same_text_adds_a_review_to_the_same_version(self):
        repo = Repository(self)
        repo.replies(b"", APPROVED)
        text = plan(repo.criteria)
        self.assertEqual(4, self.submit(repo, text).code)
        result = self.submit(repo, text)
        self.assertEqual(0, result.code, result.err)
        record = self.load(repo)
        self.assertEqual(1, len(record["versions"]))
        self.assertEqual(["unavailable", "approved"], [r["result"] for r in record["versions"][0]["reviews"]])
        self.assertEqual(1, record["approved"]["version"])

    def test_submit_again_after_unavailable_with_changed_text_adds_a_version_and_keeps_the_unreviewed_one(self):
        repo = Repository(self)
        repo.replies(b"", APPROVED)
        first = plan(repo.criteria)
        self.assertEqual(4, self.submit(repo, first).code)
        second = self.changed(repo)
        result = self.submit(repo, second)
        self.assertEqual(0, result.code, result.err)
        record = self.load(repo)
        self.assertEqual([1, 2], [v["version"] for v in record["versions"]])
        self.assertEqual([first, second], [v["text"] for v in record["versions"]])
        self.assertEqual([["unavailable"], ["approved"]],
                         [[r["result"] for r in v["reviews"]] for v in record["versions"]])
        self.assertEqual(2, record["approved"]["version"])

    def test_the_timeout_defaults_to_900_seconds_and_is_read_from_the_option(self):
        spec = importlib.util.spec_from_file_location("plan_review_under_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for arguments, seconds in ((["2320", "plan.md"], 900), (["2320", "--timeout", "2.5", "plan.md"], 2.5)):
            with self.subTest(arguments=arguments):
                self.assertEqual((2320, "plan.md", seconds), module.parse_timeout(arguments))
        repo = Repository(self)  # and a fractional timeout is accepted by the command
        repo.replies(APPROVED)
        self.assertEqual(0, self.submit(repo, None, "--timeout", "2.5").code)

    def test_revise_after_unavailable_is_refused(self):
        repo = Repository(self)
        repo.replies(b"", APPROVED)
        self.assertEqual(4, self.submit(repo).code)
        result = self.revise(repo, self.changed(repo))
        self.assertEqual(2, result.code)
        self.assertEqual(1, len(repo.codex_calls()))

    def test_a_bad_timeout_is_refused(self):
        repo = Repository(self)
        for value in ("0", "x", "-3", "-1", "abc", "inf", "-inf", "nan"):
            with self.subTest(value=value):
                result = self.submit(repo, None, "--timeout", value)
                self.assertEqual(1, result.code)
                self.assertIn("--timeout needs a positive number", result.err)
        result = self.submit(repo, None, "--timeout")
        self.assertEqual(1, result.code)
        self.assertIn("--timeout needs a positive number", result.err)
        self.assertNotIn("Traceback", result.err)

    def test_a_timeout_above_a_day_is_refused_and_a_day_is_accepted(self):
        for value in ("1e30", "1e400", "9223372036", "86401"):
            with self.subTest(value=value):
                repo = Repository(self)
                repo.replies(APPROVED)
                result = self.submit(repo, None, "--timeout", value)
                self.assertEqual(1, result.code, result.err)
                self.assertIn("--timeout needs a positive number", result.err)
                self.assertNotIn("Traceback", result.err)
        repo = Repository(self)
        repo.replies(APPROVED)
        self.assertEqual(0, self.submit(repo, None, "--timeout", "86400").code)


class GateTests(Records, unittest.TestCase):
    """gate (criteria 1, 5 and 6): exit 0 only for a record that validates whole and holds a stored approval;
    every other state exits 2, each naming its cause. A fully self-consistent forgery passes: that only the script
    writes the record is a workflow rule, not something gate proves."""

    def approved(self, *replies):
        repo = Repository(self)
        repo.replies(*(replies or (APPROVED,)))
        self.assertIn(self.submit(repo).code, (0, 4))  # approved or rejected, or unavailable
        return repo

    def assertRefused(self, repo, cause):
        result = repo.run("gate", "2320")
        self.assertEqual((2, ""), (result.code, result.out), result.err)
        self.assertIn(cause, result.err)

    def test_a_record_that_validates_with_a_stored_approval_passes(self):
        repo = self.approved()
        result = repo.run("gate", "2320")
        self.assertEqual(0, result.code, result.err)

    def test_no_record_is_refused(self):
        self.assertRefused(Repository(self), "no record")

    def test_a_last_review_that_rejected_is_refused(self):
        self.assertRefused(self.approved(REJECTED), "rejected")

    def test_a_last_review_that_is_unavailable_is_refused(self):
        self.assertRefused(self.approved(b""), "Codex has not reviewed version 1")

    def test_an_approving_review_that_was_never_stored_is_refused(self):
        repo = self.approved()
        self.edit(repo, lambda record: record.update(approved=None))
        self.assertRefused(repo, "run plan-review store")

    def test_a_version_whose_text_was_edited_after_the_review_is_refused(self):
        repo = self.approved()
        self.edit(repo, lambda record: record["versions"][0].update(text=record["versions"][0]["text"] + "\nExtra.\n"))
        self.assertRefused(repo, "sha256")

    def test_a_hand_written_approval_with_no_approving_review_is_refused(self):
        for name, earlier_approved in (("only a rejecting review", False), ("an approving review before the last", True)):
            with self.subTest(name):
                repo = self.approved(REJECTED)
                def forge(record):
                    version = record["versions"][0]
                    if earlier_approved:
                        version["reviews"].insert(0, dict(version["reviews"][0], result="approved"))
                    record["approved"] = {"version": 1, "sha256": version["sha256"],
                                          "at": version["reviews"][0]["at"], "reviewer": "codex",
                                          "reviewerVersion": "codex-cli fake 1.0"}
                self.edit(repo, forge)
                self.assertRefused(repo, "approved review")

    def test_an_approval_naming_an_earlier_version_is_checked_against_that_version(self):
        repo = self.approved()
        def forge(record):
            first = record["versions"][0]
            text = first["text"] + "\nSecond.\n"
            review = dict(first["reviews"][0], at="2021-01-01T00:00:00Z")
            second = {"version": 2, "submittedAt": first["submittedAt"], "text": text, "reviews": [review],
                      "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
            record["versions"].append(second)
            # version 1 named, but with version 2's hash and time
            record["approved"].update(sha256=second["sha256"], at=review["at"])
        self.edit(repo, forge)
        self.assertRefused(repo, "sha256")

    def test_a_record_with_no_version_or_a_version_with_no_review_is_not_approved_and_never_crashes(self):
        version = json.loads(self.shaped())["versions"][0]
        for name, text, cause in (("no versions", self.shaped(versions=[], approved=None), "the record has no version"),
                                  ("a version with no review", self.shaped(versions=[dict(version, reviews=[])],
                                                                           approved=None),
                                   "Codex has not reviewed version 1")):
            with self.subTest(name):
                repo = Repository(self)
                self.write_raw(repo, text)
                self.assertRefused(repo, cause)

    def test_an_approval_whose_time_reviewer_or_hash_differs_from_its_review_is_refused(self):
        for key, value in (("at", "2020-01-01T00:00:00Z"), ("reviewer", "me"), ("sha256", "0" * 64)):
            with self.subTest(key=key):
                repo = self.approved()
                self.edit(repo, lambda record: record["approved"].update({key: value}))
                self.assertRefused(repo, key)

    def test_an_approval_naming_a_version_outside_the_record_is_refused(self):
        for number in (0, -1, 2):  # 0 and -1 would index from the end; 2 is one past the last of one version
            with self.subTest(version=number):
                repo = self.approved()
                self.edit(repo, lambda record: record["approved"].update(version=number))
                self.assertRefused(repo, "not in the record")

    def test_a_review_whose_result_is_not_approved_rejected_or_unavailable_is_refused(self):
        for result in ("maybe", "APPROVED"):
            for position in (0, 1):  # before the approving review, and after it (the second review)
                with self.subTest(result=result, position=position):
                    repo = self.approved()
                    # an unknown review: only the result check can refuse it (the approval check names another cause)
                    self.edit(repo, lambda record: record["versions"][0]["reviews"].insert(
                        position, dict(record["versions"][0]["reviews"][0], result=result)))
                    self.assertRefused(repo, "has a review with result")

    def test_a_record_whose_branch_differs_from_the_issues_is_refused(self):
        repo = self.approved()
        self.edit(repo, lambda record: record.update(branch="issue-2320-other"))
        self.assertRefused(repo, "branch")

    def test_a_record_for_another_issue_is_refused(self):
        for issue in (2321, "2320"):  # another number, and the right number as a string
            with self.subTest(issue=issue):
                repo = self.approved()
                self.edit(repo, lambda record: record.update(issue=issue))
                self.assertRefused(repo, "issue")

    def test_versions_must_be_numbered_from_1_in_order(self):
        repo = self.approved()
        self.edit(repo, lambda record: record["versions"][0].update(version=2))
        self.assertRefused(repo, "numbered")

    def shaped(self, **changes):
        """A record that validates, with `changes` applied to it; its one version holds an approving review."""
        text = "Plan."
        review = {"result": "approved", "reviewer": "codex", "reviewerVersion": "v", "at": "2020-01-01T00:00:00Z"}
        version = {"version": 1, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "text": text,
                   "reviews": [review]}
        record = {"schema": 1, "issue": 2320, "branch": "issue-2320-" + Repository.slug, "versions": [version],
                  "approved": {"version": 1, "sha256": version["sha256"], "at": review["at"], "reviewer": "codex"}}
        record.update(changes)
        return json.dumps(record)

    def test_a_record_that_is_not_the_expected_shape_is_refused_not_crashed(self):
        version = json.loads(self.shaped())["versions"][0]
        for text in ("not json", "[]", '{"schema": 1}', '{"schema": 1, "issue": 2320, "branch": "issue-2320-%s", '
                     '"versions": [{"version": 1}], "approved": null}' % Repository.slug,
                     self.shaped(versions=None),  # TypeError: not iterable
                     self.shaped(versions=[dict(version, reviews=5)]),  # TypeError: reviews is not a list
                     self.shaped(versions=[dict(version, text=5)]),  # AttributeError: text has no encode
                     self.shaped(versions=[dict(version, reviews=[])])):  # IndexError: approved names no review
            with self.subTest(text=text):
                repo = Repository(self)
                self.write_raw(repo, text)
                result = repo.run("gate", "2320")
                self.assertEqual(2, result.code, result.err)
                self.assertNotIn("Traceback", result.err)

    def test_a_record_file_holding_json_null_is_a_shape_error_and_is_never_overwritten(self):
        repo = Repository(self)
        self.write_raw(repo, "null")
        for result in (self.submit(repo), repo.run("gate", "2320"), repo.run("store", "2320")):
            self.assertEqual(2, result.code, result.err)
            self.assertIn("not the expected shape", result.err)
        with open(repo.record_file(), encoding="utf-8") as f:
            self.assertEqual("null", f.read())
        self.assertEqual([], repo.codex_calls())

    def test_submit_and_revise_refuse_a_record_that_fails_the_same_validation(self):
        repo = self.approved(REJECTED)
        self.edit(repo, lambda record: record["versions"][0].update(sha256="0" * 64))
        for result in (self.revise(repo, self.changed(repo)), self.submit(repo, self.changed(repo))):
            self.assertEqual(2, result.code, result.err)
            self.assertIn("sha256", result.err)
        self.assertEqual(1, len(repo.codex_calls()))


A_PY = "import functools\n\n\n@functools.cache\ndef compute(n):\n    return n * 2\n\n\ndef helper():\n    return 1\n"
BASE_FILES = {"a.py": A_PY, "b.py": "value = 1\n"}
CONFORMS = b"CONFORMANCE: CONFORMS\nEvery change is work the plan describes.\n"
DEVIATES = b"CONFORMANCE: DEVIATES\nAdds an unrelated retry loop to compute.\nIt is in no criterion.\n"
KINDS = ("qa", "train-qa", "daily-merge-qa")
FINDING = "The refund total drops a cent."


def forged_version(record, text, *results):
    """Add to `record` a version holding `text` with one review per result, valid to the last byte; the approval
    follows the last review when it approved. The other runners use it to build records without Codex."""
    number = len(record["versions"]) + 1
    reviews = [{"result": result, "reviewer": "codex", "reviewerVersion": "codex-cli fake 1.0",
                "at": "2021-01-0%dT00:00:00Z" % number} for result in results]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    record["versions"].append({"version": number, "submittedAt": "2021-01-01T00:00:00Z", "sha256": digest,
                               "text": text, "reviews": reviews})
    if results and results[-1] == "approved":
        record["approved"] = {"version": number, "sha256": digest, "at": reviews[-1]["at"], "reviewer": "codex",
                              "reviewerVersion": "codex-cli fake 1.0"}


TASK_NUMBER = 3
TASK_TITLE = "[tooling] The task"
TASK_BRANCH = "issue-3-the-task"
TASK_CRITERIA = ["First criterion."]
TASK_PLAN = plan(TASK_CRITERIA)


class Worktree:
    """The runners of start-task and preflight use it: a git repository in the folder `work`, on the branch of task #3
    with origin/main at its start commit, holding a plan record Codex approved for the task (the plan's scope is a.py
    and docs/x.md). Every edit goes through the methods, so a test builds each state the gate refuses from this one."""

    @classmethod
    def at(cls, work):
        """The Worktree in the folder `work` (made if need be), copied from one built once per process."""
        if not cls.templates:
            folder = tempfile.mkdtemp(prefix="plan-review-worktree-")
            atexit.register(shutil.rmtree, folder, True)
            cls.templates.append(os.path.realpath(folder))
            cls(cls.templates[0])
        shutil.copytree(cls.templates[0], work, symlinks=True, dirs_exist_ok=True)
        return cls(work, build=False)

    templates = []

    def __init__(self, work, build=True):
        self.work = work
        self.record_file = os.path.join(work, ".process-records", "plans", TASK_BRANCH + ".json")
        if build:
            self.build()

    def build(self):
        os.makedirs(os.path.dirname(self.record_file), exist_ok=True)
        os.makedirs(os.path.join(self.work, ".process"), exist_ok=True)
        with open(os.path.join(self.work, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump({"repository": {"slug": SLUG}}, f)
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "start")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "-b", TASK_BRANCH)
        digest = hashlib.sha256(TASK_PLAN.encode("utf-8")).hexdigest()
        review = {"result": "approved", "reviewer": "codex", "reviewerVersion": "codex-cli fake 1.0",
                  "at": "2026-11-24T10:00:00Z", "text": "VERDICT: APPROVED\n"}
        self.save({"schema": 1, "issue": TASK_NUMBER, "branch": TASK_BRANCH,
                   "criteria": [{"number": 1, "text": TASK_CRITERIA[0]}],
                   "versions": [{"version": 1, "submittedAt": "2026-11-24T09:00:00Z", "sha256": digest,
                                 "text": TASK_PLAN, "reviews": [review]}],
                   "approved": {"version": 1, "sha256": digest, "at": review["at"], "reviewer": "codex",
                                "reviewerVersion": review["reviewerVersion"]}})

    def git(self, *args):
        git(self.work, *args)

    def save(self, record):
        with open(self.record_file, "w", encoding="utf-8") as f:
            json.dump(record, f)

    def edit(self, change):
        """Apply `change` to the stored record and write it back."""
        with open(self.record_file, encoding="utf-8") as f:
            record = json.load(f)
        change(record)
        self.save(record)

    def write(self, relative, text):
        path = os.path.join(self.work, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def raw(self, text):
        """Put `text` in the record's file as it is."""
        with open(self.record_file, "w", encoding="utf-8") as f:
            f.write(text)

    def drop(self):
        os.remove(self.record_file)

    def issue_file(self, path):
        """Write the task's issue (title and body, as the fake gh answers `issue view`) to `path`."""
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"title": TASK_TITLE, "body": body(TASK_CRITERIA)}, f)


# gh as the gate sees it in the start-task and preflight runners: `issue view` is answered from the file PLAN_ISSUE and
# never logged (those runners assert the exact calls their scripts make); every other call goes to the fake gh
# FAKE_GH_REAL of the runner.
GH_ISSUE = """#!/usr/bin/env python3
import os, sys
if sys.argv[1:3] == ["issue", "view"]:
    with open(os.environ["PLAN_ISSUE"], encoding="utf-8") as f:
        sys.stdout.write(f.read())
    sys.exit(0)
os.execv(os.environ["FAKE_GH_REAL"], [os.environ["FAKE_GH_REAL"]] + sys.argv[1:])
"""


def install_issue_gh(folder):
    """Put the dispatching `gh` (GH_ISSUE) in the folder, made if need be."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "gh")
    with open(path, "w") as f:
        f.write(GH_ISSUE)
    os.chmod(path, 0o755)


MISSING = "plan-review: no approved plan for issue 3: missing step: "
CHANGED_AFTER = MISSING + "Codex approval (version 2 changed the plan after version 1 was approved)"
MALFORMED = "plan-review: the record <record> is malformed: "
FINDING_TEXT = "The total drops a cent."


def without_reviews(record):
    record["versions"][0].update(reviews=[])
    record.update(approved=None)


def review_as(result):
    def change(record):
        record["versions"][0]["reviews"][0].update(result=result)
        record.update(approved=None)
    return change


def next_version(*results):
    return lambda record: forged_version(record, TASK_PLAN + "\nNew.\n", *results)


def with_finding(kind):
    finding = {"id": "F1", "kind": kind, "text": FINDING_TEXT, "at": "2026-11-24T11:00:00Z", "afterVersion": 1}
    return lambda record: record.update(findings=[finding])


def switched(*args):
    """A Worktree change: git `args` (a checkout of another branch or of a detached head)."""
    return lambda world: world.git(*args)


def edits(change):
    """A Worktree change: the record edited by `change`."""
    return lambda world: world.edit(change)


# What start-task and preflight refuse, by criterion of #2321: each row is (a change to the approved Worktree, the line
# the gate prints, with <record> for the record's path). Both runners build every state here and expect the same line.
REFUSED = {
    1: {"no record": (lambda world: world.drop(), MISSING + "craft a plan and submit it (no record at <record>)"),
        "no review": (edits(without_reviews), MISSING + "submit (Codex has not reviewed version 1)"),
        "only an unavailable review": (edits(review_as("unavailable")),
                                       MISSING + "submit (Codex has not reviewed version 1)"),
        "a rejection": (edits(review_as("rejected")),
                        MISSING + "Codex approval (version 1 was rejected; revise the plan)"),
        "an approval that was never stored": (edits(lambda record: record.update(approved=None)),
                                              MISSING + "Codex approval (run plan-review store)")},
    3: {"version 2 unreviewed": (edits(next_version()), CHANGED_AFTER),
        "version 2 rejected": (edits(next_version("rejected")), CHANGED_AFTER),
        "version 2 unavailable": (edits(next_version("unavailable")), CHANGED_AFTER)},
    4: {"a %s finding" % kind: (edits(with_finding(kind)), MISSING + "plan the %s finding F1 and get Codex approval "
                                "(approved version 1 predates it)" % kind) for kind in KINDS},
    5: {"a path outside the scope": (lambda world: world.write("b.py", "value = 1\n"),
                                     "plan-review: the diff adds work outside the approved plan (version 1): b.py "
                                     "(not in scope)"),
        "work in the scope with no conformance review": (
            lambda world: world.write("a.py", "value = 1\n"),
            "plan-review: missing step: Codex conformance review of the diff (run plan-review conform 3)")},
    6: {"another issue's branch": (switched("checkout", "-q", "-b", "issue-9-other"),
                                   "plan-review: the record does not match: its branch issue-3-the-task is not the "
                                   "current branch issue-9-other"),
        "the base branch": (switched("checkout", "-q", "trunk"),
                            "plan-review: the record does not match: its branch issue-3-the-task is not the current "
                            "branch trunk"),
        "a detached head": (switched("checkout", "-q", "--detach"),
                            "plan-review: the record does not match: its branch issue-3-the-task is not the current "
                            "branch a detached HEAD"),
        "a record for another issue": (edits(lambda record: record.update(issue=2)),
                                       "plan-review: the record does not match: it is for issue 2, not issue 3")},
    7: {"a JSON list": (lambda world: world.raw("[]"), MALFORMED + "not the expected shape"),
        "no versions": (edits(lambda record: record.pop("versions")), MALFORMED + "not the expected shape"),
        "a findings entry without an id": (edits(lambda record: record.update(findings=[{"kind": "qa"}])),
                                           MALFORMED + "findings entry 1 has no valid id"),
        "an approval past the versions": (edits(lambda record: record["approved"].update(version=4)),
                                          MALFORMED + "approved names version 4, which is not in the record"),
        "an edited text": (edits(lambda record: record["versions"][0].update(text="Edited.")),
                           MALFORMED + "version 1's sha256 does not match its text")},
}
# Unreadable records: the line starts with this (the error text after it is the system's).
UNREADABLE_PREFIX = "plan-review: can't read the record <record>: "


def directory_in_place(world):
    world.drop()
    os.mkdir(world.record_file)


UNREADABLE = {"a directory in its place": directory_in_place, "invalid JSON": lambda world: world.raw("not json")}


class Worked(Records, unittest.TestCase):
    """Helpers for the gate's rules about the work: a repository whose merge base holds a.py and b.py, and a plan
    Codex approved for it (its scope is a.py and docs/x.md)."""

    def approved(self, *replies):
        """The repository with version 1 submitted and approved; Codex's later answers are `replies`."""
        repo = Repository(self)
        repo.base(BASE_FILES)
        repo.replies(APPROVED, *replies)
        self.assertEqual(0, self.submit(repo).code)
        return repo

    def forge_version(self, record, text, *results):
        forged_version(record, text, *results)

    def assertRefusedWith(self, result, line):
        """Exit 2, nothing on stdout, and stderr exactly `plan-review: <line>`."""
        self.assertEqual((2, "", "plan-review: %s\n" % line), (result.code, result.out, result.err))

    def assertStep(self, repo, step):
        self.assertRefusedWith(repo.gate(), "no approved plan for issue 2320: missing step: " + step)


class MissingStepTests(Worked):
    """gate (criterion 1): a record that isn't approved is refused naming the missing step: craft and submit, submit,
    or Codex approval."""

    def test_no_record_names_crafting_and_submitting_a_plan(self):
        repo = Repository(self)
        self.assertStep(repo, "craft a plan and submit it (no record at %s)" % repo.record_file())

    def test_a_latest_version_with_no_review_or_only_unavailable_reviews_names_submit(self):
        repo = Repository(self)
        repo.replies(b"")
        self.assertEqual(4, self.submit(repo).code)
        self.assertStep(repo, "submit (Codex has not reviewed version 1)")
        repo = Repository(self)
        repo.replies(APPROVED)
        self.assertEqual(0, self.submit(repo).code)
        self.edit(repo, lambda record: (record["versions"][0].update(reviews=[]), record.update(approved=None)))
        self.assertStep(repo, "submit (Codex has not reviewed version 1)")

    def test_a_rejected_latest_version_names_codex_approval(self):
        repo = Repository(self)
        repo.replies(REJECTED)
        self.assertEqual(0, self.submit(repo).code)
        self.assertStep(repo, "Codex approval (version 1 was rejected; revise the plan)")

    def test_an_approval_that_was_never_stored_names_the_store_command(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        self.assertEqual(0, self.submit(repo).code)
        self.edit(repo, lambda record: record.update(approved=None))
        self.assertStep(repo, "Codex approval (run plan-review store)")
        self.assertEqual(0, repo.run("store", "2320").code)
        self.assertEqual(0, repo.gate().code)


class ChangedPlanTests(Worked):
    """submit and gate (criterion 3): a plan changed after its approval is a new version, and the gate refuses until
    Codex approves that version; the approval keeps naming the earlier version meanwhile."""

    LINE = "Codex approval (version 2 changed the plan after version 1 was approved)"

    def test_submit_of_a_changed_plan_after_an_approval_adds_the_next_version_and_asks_codex(self):
        repo = self.approved(REJECTED)
        result = self.submit(repo, self.changed(repo))
        self.assertEqual(0, result.code, result.err)
        record = self.load(repo)
        self.assertEqual([1, 2], [v["version"] for v in record["versions"]])
        self.assertEqual(["rejected"], [r["result"] for r in record["versions"][1]["reviews"]])
        self.assertEqual(1, record["approved"]["version"])
        self.assertEqual(2, len(repo.codex_calls()))

    def test_version_2_unreviewed_rejected_or_unavailable_is_refused_until_it_is_approved(self):
        repo = self.approved()
        self.edit(repo, lambda record: self.forge_version(record, self.changed(repo)))
        self.assertStep(repo, self.LINE)
        for name, reply, code in (("rejected", REJECTED, 0), ("unavailable", b"", 4)):
            with self.subTest(name):
                repo = self.approved(reply)
                self.assertEqual(code, self.submit(repo, self.changed(repo)).code)
                self.assertEqual(1, self.load(repo)["approved"]["version"])
                self.assertStep(repo, self.LINE)

    def test_the_gate_passes_once_version_2_is_approved(self):
        repo = self.approved(APPROVED)
        self.assertEqual(0, self.submit(repo, self.changed(repo)).code)
        self.assertEqual(2, self.load(repo)["approved"]["version"])
        self.assertEqual(0, repo.gate().code, repo.gate().err)

    def test_a_rejected_version_2_is_revised_until_approved(self):
        repo = self.approved(REJECTED, APPROVED)
        self.assertEqual(0, self.submit(repo, self.changed(repo)).code)
        self.assertStep(repo, self.LINE)
        self.assertEqual(0, self.revise(repo, self.changed(repo, "Again.")).code)
        self.assertEqual(0, repo.gate().code, repo.gate().err)

    def test_the_gate_names_the_approved_version_on_stdout_when_it_passes(self):
        repo = self.approved(APPROVED)
        self.assertEqual('{"issue": 2320, "version": 1, "result": "approved"}\n', repo.gate().out)
        self.assertEqual(0, self.submit(repo, self.changed(repo)).code)
        self.assertEqual('{"issue": 2320, "version": 2, "result": "approved"}\n', repo.gate().out)

    def test_the_same_text_after_an_approval_is_not_a_new_version(self):
        repo = self.approved()
        result = self.submit(repo)
        self.assertEqual(2, result.code)
        self.assertIn("nothing to submit", result.err)
        self.assertEqual(1, len(self.load(repo)["versions"]))
        self.assertEqual('{"issue": 2320, "version": 1, "result": "approved"}\n', repo.gate().out)


class ScopeSectionTests(Worked):
    """check, submit and revise (criteria 4 and 5): a plan has a `## Scope` section whose list lines are exactly
    `- \\`<path>\\``, one repository-relative path each; anything else is refused naming the line."""

    def test_a_plan_without_a_scope_section_is_refused_by_check_submit_and_revise(self):
        repo = Repository(self)
        repo.replies(REJECTED, APPROVED)
        text = plan(repo.criteria, scope=None)
        for result in (repo.run("check", "2320", repo.plan_file(text)), self.submit(repo, text)):
            self.assertEqual(2, result.code, result.err)
            self.assertIn("no ## Scope section", result.err)
        self.assertEqual(([], False), (repo.codex_calls(), os.path.exists(repo.record_file())))
        self.assertEqual(0, self.submit(repo).code)
        result = self.revise(repo, text)
        self.assertEqual(2, result.code, result.err)
        self.assertIn("no ## Scope section", result.err)
        self.assertEqual(1, len(repo.codex_calls()))

    def test_a_malformed_scope_line_is_refused_naming_the_line(self):
        for line in ("- a.py", "- `a.py` and more", "- ``", "- `/etc/passwd`", "- `../up.py`", "* `a.py`",
                     "-  `a.py`", "- `docs/`", "If the build needs more, stop.", "`a.py`", "  - `a.py`"):
            with self.subTest(line=line):
                repo = Repository(self)
                text = plan(repo.criteria, scope=None) + "## Scope\n\n- `a.py`\n%s\n" % line
                result = repo.run("check", "2320", repo.plan_file(text))
                self.assertEqual(2, result.code, result.err)
                self.assertIn("malformed scope line: %s" % line.strip(), result.err)

    def test_check_submit_and_revise_refuse_a_prose_line_in_the_scope_naming_it(self):
        repo = Repository(self)
        repo.replies(APPROVED, REJECTED)
        prose = plan(repo.criteria, scope=None) + "## Scope\n\n- `a.py`\n\nIf the build needs more, stop.\n"
        for result in (repo.run("check", "2320", repo.plan_file(prose)), self.submit(repo, prose)):
            self.assertEqual(2, result.code, result.err)
            self.assertIn("malformed scope line: If the build needs more, stop.", result.err)
        self.assertEqual(([], False), (repo.codex_calls(), os.path.exists(repo.record_file())))
        self.assertEqual(0, self.submit(repo).code)
        result = self.revise(repo, prose)
        self.assertEqual(2, result.code, result.err)
        self.assertIn("malformed scope line: If the build needs more, stop.", result.err)
        self.assertEqual(1, len(repo.codex_calls()))

    def test_a_scope_section_with_no_path_is_refused_and_blank_lines_are_allowed(self):
        repo = Repository(self)
        empty = plan(repo.criteria, scope=None) + "## Scope\n\n\n"
        result = repo.run("check", "2320", repo.plan_file(empty))
        self.assertEqual(2, result.code, result.err)
        self.assertIn("no path", result.err)
        spaced = plan(repo.criteria, scope=None) + "## Scope\n\n- `a.py`\n\n\n- `docs/x.md`\n\n"
        self.assertEqual(0, repo.run("check", "2320", repo.plan_file(spaced)).code)


class FindingTests(Worked):
    """finding and gate (criterion 4): a QA, train QA or daily-merge QA finding is recorded before its fix starts, and
    the gate then requires an approved version, newer than the finding, with a `## Finding <id>` section that quotes
    it and has text of its own."""

    def finding(self, repo, kind, name="F1", text=FINDING):
        return repo.run("finding", "2320", kind, name, repo.plan_file(text, "finding.md"))

    def with_finding(self, kind, *replies):
        repo = self.approved(*replies)
        result = self.finding(repo, kind)
        self.assertEqual(0, result.code, result.err)
        return repo

    def test_a_finding_is_recorded_with_its_text_time_and_the_version_it_follows(self):
        for kind in KINDS:
            with self.subTest(kind):
                repo = self.with_finding(kind)
                entry = self.load(repo)["findings"][0]
                self.assertEqual(["id", "kind", "text", "at", "afterVersion"], list(entry))
                self.assertEqual(("F1", kind, FINDING, 1), (entry["id"], entry["kind"], entry["text"],
                                                           entry["afterVersion"]))
                self.assertRegex(entry["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_the_unchanged_approved_plan_is_refused_after_a_finding(self):
        for kind in KINDS:
            with self.subTest(kind):
                repo = self.with_finding(kind)
                self.assertStep(repo, "plan the %s finding F1 and get Codex approval (approved version 1 predates it)"
                                % kind)

    def test_check_submit_and_revise_refuse_a_plan_with_no_section_for_the_finding(self):
        repo = self.with_finding("qa", REJECTED)
        quote_only = plan(repo.criteria) + "\n## Finding F1\n\n> %s\n" % FINDING
        for text in (plan(repo.criteria), quote_only):
            for result in (repo.run("check", "2320", repo.plan_file(text)), self.submit(repo, text)):
                self.assertEqual(2, result.code, result.err)
                self.assertIn("Missing findings: F1", result.err)
        self.assertEqual(1, len(repo.codex_calls()))

    def test_a_version_with_the_finding_section_is_refused_until_approved_and_then_passes(self):
        for kind in KINDS:
            with self.subTest(kind):
                repo = self.with_finding(kind, b"", APPROVED)
                text = plan(repo.criteria, findings=[("F1", FINDING)])
                self.assertEqual(4, self.submit(repo, text).code)
                self.assertStep(repo, "Codex approval (version 2 changed the plan after version 1 was approved)")
                self.assertEqual(0, self.submit(repo, text).code)
                self.assertEqual(2, self.load(repo)["approved"]["version"])
                self.assertEqual(0, repo.gate().code, repo.gate().err)

    def test_a_version_approved_without_the_finding_section_is_refused(self):
        repo = self.with_finding("train-qa")
        self.edit(repo, lambda record: self.forge_version(record, self.changed(repo), "approved"))
        self.assertStep(repo, "plan the train-qa finding F1 and get Codex approval (approved version 2 has no "
                              "## Finding F1 section)")

    def test_a_later_finding_needs_a_newer_version_again(self):
        repo = self.with_finding("qa", APPROVED)
        self.assertEqual(0, self.submit(repo, plan(repo.criteria, findings=[("F1", FINDING)])).code)
        self.assertEqual(0, self.finding(repo, "daily-merge-qa", "F2", "Another finding.").code)
        self.assertEqual(2, self.load(repo)["findings"][1]["afterVersion"])
        self.assertStep(repo, "plan the daily-merge-qa finding F2 and get Codex approval (approved version 2 "
                              "predates it)")

    def test_finding_refuses_a_bad_kind_a_bad_or_repeated_id_and_an_unreadable_file(self):
        repo = self.approved()
        good = repo.plan_file(FINDING, "finding.md")
        rows = {"a bad kind": ("nit", "F1", good), "an empty id": ("qa", "", good), "a leading hyphen": ("qa", "-F", good),
                "a space": ("qa", "F 1", good), "an id of 41 characters": ("qa", "F" * 41, good),
                "a missing file": ("qa", "F1", os.path.join(repo.root, "absent.md")),
                "a blank file": ("qa", "F1", repo.plan_file("  \n", "blank.md"))}
        before = self.load(repo)
        for name, (kind, ident, path) in rows.items():
            with self.subTest(name):
                result = repo.run("finding", "2320", kind, ident, path)
                self.assertEqual((2, ""), (result.code, result.out), result.err)
                self.assertNotIn("Traceback", result.err)
                self.assertEqual(before, self.load(repo))
        self.assertEqual(0, repo.run("finding", "2320", "qa", "F" * 40, good).code)
        result = repo.run("finding", "2320", "train-qa", "F" * 40, good)
        self.assertEqual(2, result.code)
        self.assertIn("already", result.err)
        self.assertEqual(1, len(self.load(repo)["findings"]))

    def test_finding_with_no_record_or_a_wrong_number_of_arguments_is_refused(self):
        repo = Repository(self)
        result = self.finding(repo, "qa")
        self.assertEqual(2, result.code, result.err)
        self.assertFalse(os.path.exists(repo.record_file()))
        result = repo.run("finding", "2320", "qa", "F1")
        self.assertEqual((1, ""), (result.code, result.out))
        self.assertIn("usage: plan-review", result.err)


class ScopedDiffTests(Worked):
    """gate (criterion 5): the task's diff is everything that differs from the merge base of HEAD and origin/main,
    committed or not, deletions and renames included, untracked files too, the record excepted; each changed path must
    be a scope path of the approved version, compared as a whole string."""

    def assertOutside(self, repo, paths):
        self.assertRefusedWith(repo.gate(), "the diff adds work outside the approved plan (version 1): %s "
                                            "(not in scope)" % paths)

    def test_a_change_outside_the_scope_is_refused_naming_each_path(self):
        rows = {
            "a change to b.py": (lambda r: r.write("b.py", "value = 2\n"), "b.py"),
            "a deletion of b.py": (lambda r: os.remove(os.path.join(r.main, "b.py")), "b.py"),
            "a rename of a.py to c.py": (lambda r: r.git("mv", "a.py", "c.py"), "c.py"),
            "an untracked docs/y.md": (lambda r: r.write("docs/y.md", "y\n"), "docs/y.md"),
            "docs/x.md.bak, which docs/x.md does not cover": (lambda r: r.write("docs/x.md.bak", "x\n"),
                                                               "docs/x.md.bak"),
            "xdocs/x.md, which docs/x.md does not cover": (lambda r: r.write("xdocs/x.md", "x\n"), "xdocs/x.md"),
            "a committed change to b.py": (lambda r: (r.write("b.py", "value = 3\n"), r.git("commit", "-qam", "w")),
                                           "b.py"),
            "two paths, sorted": (lambda r: (r.write("docs/y.md", "y\n"), r.write("b.py", "value = 4\n")),
                                  "b.py, docs/y.md"),
        }
        for name, (change, paths) in rows.items():
            with self.subTest(name):
                repo = self.approved()
                change(repo)
                self.assertOutside(repo, paths)

    def test_the_plan_record_is_not_part_of_the_diff(self):
        repo = self.approved()
        self.assertTrue(os.path.exists(repo.record_file()))
        self.assertEqual(0, repo.gate().code, repo.gate().err)
        repo.git("add", "-f", repo.record_file())
        repo.git("commit", "-qm", "record")
        self.assertEqual(0, repo.gate().code, repo.gate().err)
        self.assertEqual('{"issue": 2320, "version": 1, "result": "approved"}\n', repo.gate().out)

    def test_a_git_failure_exits_3(self):
        repo = self.approved()
        repo.git("update-ref", "-d", "refs/remotes/origin/main")
        result = repo.gate()
        self.assertEqual((3, ""), (result.code, result.out), result.err)
        self.assertIn("plan-review: git", result.err)


class ConformanceTests(Worked):
    """conform and gate (criterion 5): Codex judges whether each change inside the scope is work the plan describes;
    the answer is recorded against the diff's hash and the approved version, and the gate refuses without a
    `conforms` for exactly the current diff."""

    NEEDED = "plan-review: missing step: Codex conformance review of the diff (run plan-review conform 2320)\n"
    CHANGES = {
        "unrelated behavior inside an approved function": (A_PY.replace("return n * 2", "return n * 2 + unrelated()"),
                                                           "+    return n * 2 + unrelated()"),
        "a deleted function": (A_PY.replace("\n\ndef helper():\n    return 1\n", ""), "-def helper():"),
        "a changed decorator": (A_PY.replace("@functools.cache", "@functools.lru_cache(maxsize=None)"),
                                "+@functools.lru_cache(maxsize=None)"),
        "a renamed function": (A_PY.replace("def helper", "def helper_two"), "+def helper_two():"),
    }

    def conform(self, repo, *extra):
        return repo.run("conform", "2320", *extra)

    def test_a_change_in_scope_with_no_conformance_review_is_refused_naming_the_step(self):
        repo = self.approved()
        repo.write("a.py", A_PY + "\n\ndef added():\n    return 2\n")
        result = repo.gate()
        self.assertEqual((2, "", self.NEEDED), (result.code, result.out, result.err))
        self.assertEqual(1, len(repo.codex_calls()))

    def test_a_deviation_is_recorded_printed_and_refused_by_the_gate(self):
        for name, (text, marker) in self.CHANGES.items():
            with self.subTest(name):
                repo = self.approved(DEVIATES)
                repo.write("a.py", text)
                result = self.conform(repo)
                self.assertEqual(2, result.code, result.err)
                self.assertIn("Adds an unrelated retry loop to compute.", result.err)
                self.assertIn("It is in no criterion.", result.err)
                prompt = repo.codex_calls()[1]["prompt"]
                for expected in (plan(repo.criteria), "diff --git a/a.py b/a.py", marker, "CONFORMANCE: CONFORMS",
                                 "CONFORMANCE: DEVIATES"):
                    self.assertIn(expected, prompt)
                entry = self.load(repo)["conformance"][0]
                self.assertEqual(["diffSha256", "approvedVersion", "result", "reviewer", "reviewerVersion", "at",
                                  "text"], list(entry))
                self.assertRegex(entry["diffSha256"], r"^[0-9a-f]{64}$")
                self.assertEqual((1, "deviates", "codex", DEVIATES.decode()),
                                 (entry["approvedVersion"], entry["result"], entry["reviewer"], entry["text"]))
                self.assertRefusedWith(repo.gate(), "the diff deviates from the approved plan (version 1): "
                                                    "Adds an unrelated retry loop to compute.")

    def test_adding_a_file_to_the_scope_needs_the_new_version_approved_and_a_conformance_review_of_it(self):
        repo = Repository(self)
        repo.base(BASE_FILES)
        repo.replies(APPROVED, b"", APPROVED, CONFORMS)
        self.assertEqual(0, self.submit(repo, plan(repo.criteria, scope=("a.py",))).code)
        repo.write("b.py", "value = 2\n")
        outside = "the diff adds work outside the approved plan (version 1): b.py (not in scope)"
        self.assertRefusedWith(repo.gate(), outside)
        widened = plan(repo.criteria, scope=("a.py", "b.py"))
        self.assertEqual(4, self.submit(repo, widened).code)  # Codex is unavailable: version 2 is submitted, unreviewed
        self.assertStep(repo, "Codex approval (version 2 changed the plan after version 1 was approved)")
        self.assertEqual(0, self.submit(repo, widened).code)  # Codex approves version 2
        self.assertRefusedWith(repo.gate(), self.NEEDED[len("plan-review: "):-1])
        self.assertEqual(0, self.conform(repo).code)
        self.assertEqual(0, repo.gate().code, repo.gate().err)
        self.assertEqual(2, self.load(repo)["conformance"][0]["approvedVersion"])

    def test_codex_gets_exactly_the_text_the_recorded_hash_covers(self):
        for name, data in (("a plain file", b"plain\n"), ("a file with bytes that aren't UTF-8", b"\xff\xfe bytes\n")):
            with self.subTest(name):
                repo = self.approved(CONFORMS)
                repo.write("a.py", A_PY.replace("return n * 2", "return n * 3"))
                repo.write("docs/x.md", "")
                with open(os.path.join(repo.main, "docs", "x.md"), "wb") as f:
                    f.write(data)
                self.assertEqual(0, self.conform(repo).code)
                prompt = repo.codex_calls()[1]["prompt"]
                shown = prompt.split("\n## Diff\n\n", 1)[1]
                self.assertTrue(shown.endswith("\n"))
                self.assertEqual(self.load(repo)["conformance"][0]["diffSha256"],
                                 hashlib.sha256(shown[:-1].encode("utf-8")).hexdigest())

    def test_a_conforming_diff_passes_until_any_further_change_to_it(self):
        repo = self.approved(CONFORMS)
        repo.write("a.py", A_PY.replace("return n * 2", "return n * 3"))
        result = self.conform(repo)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("conforms", json.loads(result.out)["result"])
        self.assertEqual("conforms", self.load(repo)["conformance"][0]["result"])
        self.assertEqual(0, repo.gate().code, repo.gate().err)
        repo.write("a.py", A_PY.replace("return n * 2", "return n * 3") + "#")  # one byte more
        self.assertEqual((2, self.NEEDED), (repo.gate().code, repo.gate().err))
        self.assertEqual(0, self.conform(repo).code)
        self.assertEqual(0, repo.gate().code, repo.gate().err)
        repo.write("docs/x.md", "A new file in scope.\n")  # untracked, and inside the scope
        self.assertEqual((2, self.NEEDED), (repo.gate().code, repo.gate().err))
        self.assertEqual(0, self.conform(repo).code)
        repo.write("docs/x.md", "A new file in scope!\n")
        self.assertEqual((2, self.NEEDED), (repo.gate().code, repo.gate().err))

    def test_repeat_conformance_preserves_the_verdict_without_another_reviewer_call(self):
        for verdict, code in ((CONFORMS, 0), (DEVIATES, 2)):
            with self.subTest(verdict=verdict):
                repo = self.approved(verdict)
                repo.write("a.py", A_PY + "# more\n")
                first = self.conform(repo)
                second = self.conform(repo)
                self.assertEqual((code, first.out, first.err), (second.code, second.out, second.err))
                self.assertEqual(1, len(self.load(repo)["conformance"]))
                self.assertEqual(2, len(repo.codex_calls()))  # one plan review plus one conformance review

    def test_a_conformance_for_an_earlier_approved_version_is_refused_after_a_new_approval(self):
        repo = self.approved(CONFORMS, APPROVED)
        repo.write("a.py", A_PY + "# more\n")
        self.assertEqual(0, self.conform(repo).code)
        self.assertEqual(0, repo.gate().code, repo.gate().err)
        self.assertEqual(0, self.submit(repo, self.changed(repo)).code)
        self.assertEqual(2, self.load(repo)["approved"]["version"])
        self.assertEqual((2, self.NEEDED), (repo.gate().code, repo.gate().err))

    def test_second_deviation_requires_a_director_decision_for_the_exact_corrected_diff(self):
        repo = self.approved(DEVIATES, DEVIATES, CONFORMS)
        for i in range(2):
            repo.write("a.py", A_PY + "# attempt %s\n" % i)
            self.assertEqual(2, self.conform(repo).code)
        repo.write("a.py", A_PY + "# corrected\n")
        blocked = self.conform(repo)
        self.assertEqual(2, blocked.code)
        self.assertIn("Director", blocked.err)
        self.assertEqual(3, len(repo.codex_calls()))
        receipt = json.loads(blocked.out)["decisionFile"]
        with open(receipt, "w") as f:
            json.dump({"evidence": "Independent QA verified criterion 1 on the corrective diff."}, f)
        repo.write("a.py", A_PY + "# other change\n")
        self.assertEqual(2, self.conform(repo).code)
        repo.write("a.py", A_PY + "# corrected\n")
        self.assertEqual(0, self.conform(repo).code)
        self.assertEqual(0, self.conform(repo).code)
        self.assertEqual(4, len(repo.codex_calls()))
        self.assertEqual(3, len(self.load(repo)["conformance"]))

    def test_codex_unavailable_is_recorded_exit_4_and_the_gate_refuses(self):
        for name, reply, exit_code in (("a failing codex", CONFORMS, "3"), ("no first line", b"Fine.\nCONFORMANCE: "
                                                                                           b"CONFORMS\n", "0")):
            with self.subTest(name):
                repo = self.approved(reply)
                repo.env["FAKE_CODEX_EXIT"] = exit_code
                repo.write("a.py", A_PY + "# more\n")
                result = self.conform(repo)
                self.assertEqual(4, result.code, result.err)
                entry = self.load(repo)["conformance"][0]
                self.assertEqual(["diffSha256", "approvedVersion", "result", "reviewer", "reviewerVersion", "at",
                                  "reason"], list(entry))
                self.assertEqual("unavailable", entry["result"])
                self.assertRefusedWith(repo.gate(), "missing step: Codex conformance review (Codex was unavailable)")

    def test_conform_refuses_when_an_earlier_step_fails_and_asks_codex_nothing(self):
        repo = self.approved()
        repo.write("b.py", "value = 2\n")
        result = self.conform(repo)
        self.assertEqual(2, result.code, result.err)
        self.assertIn("outside the approved plan", result.err)
        result = self.conform(Repository(self))
        self.assertEqual(2, result.code, result.err)
        self.assertIn("missing step: craft a plan", result.err)
        self.assertEqual(1, len(repo.codex_calls()))
        self.assertNotIn("conformance", self.load(repo))

    def test_conform_with_an_empty_diff_asks_codex_nothing(self):
        repo = self.approved()
        result = self.conform(repo)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(1, len(repo.codex_calls()))
        self.assertNotIn("conformance", self.load(repo))

    def test_conform_takes_an_issue_and_an_optional_timeout_only(self):
        repo = self.approved(CONFORMS)
        repo.write("a.py", A_PY + "# more\n")
        for args in ((), ("2320", "x"), ("2320", "--timeout")):
            result = repo.run("conform", *args)
            self.assertEqual(1, result.code, result.err)
        self.assertEqual(0, self.conform(repo, "--timeout", "30").code)


OLD_FOLDER = ".process/plans"
NEW_FOLDER = ".process-records/plans"
CLOSED_NAME = "issue-1111-closed-work.json"
CLOSED_MARKER = "CLOSED-RECORD-MARKER"
OTHER_NAME = "issue-1112-other-work.json"
OTHER_MARKER = "OTHER-RECORD-MARKER"
HOOK_MARKER = "HOOK-SCRIPT-MARKER"


def history(number, branch, criteria):
    """A record with a rejected version 1, an approved version 2 that covers finding F1, that finding and one
    conformance entry: every kind of history a record holds."""
    record = {"schema": 1, "issue": number, "branch": branch,
              "criteria": [{"number": k, "text": text} for k, text in enumerate(criteria, 1)], "versions": [],
              "approved": None}
    forged_version(record, plan(criteria), "rejected")
    forged_version(record, plan(criteria, findings=[("F1", FINDING)]), "approved")
    record["findings"] = [{"id": "F1", "kind": "qa", "text": FINDING, "at": "2021-01-03T00:00:00Z",
                           "afterVersion": 1}]
    record["conformance"] = [{"diffSha256": "a" * 64, "approvedVersion": 2, "result": "conforms", "reviewer": "codex",
                              "reviewerVersion": "codex-cli fake 1.0", "at": "2021-01-04T00:00:00Z",
                              "text": CONFORMS.decode()}]
    return record


class RelocatedRecordTests(Worked):
    """#2805 criterion 1: with the records moved from .process/plans to .process-records/plans, the normal entry points
    (.process/scripts/plan-review in a repository laid out as the project is) keep every earlier version, review,
    finding and conformance traceable, write fresh records at the new location, accept a legitimate later approval,
    detect an altered historical record and show a moved record in a task's diff as a rename."""

    def laid_out(self, repo, files=None):
        """Commit the scripts and `files` into the repository as origin/main, so plan-review runs from its layout;
        the command that runs it."""
        scripts = {}
        for name in ("plan-review", "plan_review.py", "agent_logs.py"):
            with open(os.path.join(here, "..", name), encoding="utf-8") as f:
                scripts[".process/scripts/" + name] = f.read()
        repo.base({**scripts, **(files or {})})
        return ["bash", os.path.join(repo.main, ".process", "scripts", "plan-review")]

    def at(self, repo, folder, name):
        return os.path.join(repo.main, *folder.split("/"), name)

    def active_path(self, repo):
        return self.at(repo, NEW_FOLDER, "issue-2320-%s.json" % repo.slug)

    def content(self, record):
        return json.dumps(record, indent=2) + "\n"

    def left_under(self, repo, folder):
        path = os.path.join(repo.main, *folder.split("/"))
        return sorted(os.listdir(path)) if os.path.isdir(path) else []

    def move(self, repo, *names):
        os.makedirs(os.path.join(repo.main, *NEW_FOLDER.split("/")), exist_ok=True)
        for name in names:
            repo.git("mv", OLD_FOLDER + "/" + name, NEW_FOLDER + "/" + name)

    def moved(self):
        """(repository, the command that runs plan-review, each record's bytes before the move): a closed and an
        active record with their history committed at the old folder as origin/main, then moved by `git mv`,
        committed and merged."""
        repo = Repository(self)
        closed = history(1111, "issue-1111-closed-work", ["First."])
        active = history(2320, repo.branch, repo.criteria)
        names = (CLOSED_NAME, "issue-2320-%s.json" % repo.slug)
        entry = self.laid_out(repo, {OLD_FOLDER + "/" + names[0]: self.content(closed),
                                     OLD_FOLDER + "/" + names[1]: self.content(active)})
        before = {}
        for name in names:
            with open(self.at(repo, OLD_FOLDER, name), "rb") as f:
                before[name] = f.read()
        self.move(repo, *names)
        repo.git("commit", "-qm", "move the records")
        repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
        return repo, entry, before

    def record(self, repo):
        with open(self.active_path(repo), encoding="utf-8") as f:
            return json.load(f)

    def test_a_moved_closed_and_active_record_stay_whole_and_traceable_and_the_gate_reads_the_moved_one(self):
        repo, entry, before = self.moved()
        for name, original in before.items():
            with open(self.at(repo, NEW_FOLDER, name), "rb") as f:
                self.assertEqual(original, f.read(), name)
            traced = subprocess.run(["git", "log", "--follow", "--name-only", "--format=", "--",
                                     NEW_FOLDER + "/" + name], cwd=repo.main, capture_output=True, text=True,
                                    check=True).stdout
            self.assertIn(OLD_FOLDER + "/" + name, traced.split("\n"))
        self.assertEqual([], self.left_under(repo, OLD_FOLDER))
        result = repo.run("gate", "2320", command=entry)
        self.assertEqual((0, '{"issue": 2320, "version": 2, "result": "approved"}\n'), (result.code, result.out),
                         result.err)

    def test_a_fresh_submit_and_path_use_the_new_folder_only(self):
        repo = Repository(self)
        entry = self.laid_out(repo)
        repo.replies(APPROVED)
        expected = self.active_path(repo)
        result = repo.run("path", "2320", command=entry)
        self.assertEqual((0, expected + "\n"), (result.code, result.out), result.err)
        result = repo.run("submit", "2320", repo.plan_file(plan(repo.criteria)), command=entry)
        self.assertEqual(0, result.code, result.err)
        self.assertTrue(os.path.exists(expected))
        self.assertEqual([], self.left_under(repo, OLD_FOLDER))

    def test_a_later_approval_of_a_moved_record_keeps_its_history_and_passes_the_gate(self):
        repo, entry, before = self.moved()
        old = self.record(repo)
        repo.replies(APPROVED)
        other = "Another finding."
        result = repo.run("finding", "2320", "qa", "F2", repo.plan_file(other, "finding.md"), command=entry)
        self.assertEqual(0, result.code, result.err)
        text = plan(repo.criteria, findings=[("F1", FINDING), ("F2", other)])
        result = repo.run("submit", "2320", repo.plan_file(text), command=entry)
        self.assertEqual(0, result.code, result.err)
        new = self.record(repo)
        self.assertEqual(old["versions"], new["versions"][:2])
        self.assertEqual(old["findings"], new["findings"][:1])
        self.assertEqual(["F2"], [finding["id"] for finding in new["findings"][1:]])
        self.assertEqual(old["conformance"], new["conformance"])
        self.assertEqual((3, "approved"), (new["versions"][2]["version"], new["versions"][2]["reviews"][-1]["result"]))
        self.assertEqual(3, new["approved"]["version"])
        self.assertEqual([], self.left_under(repo, OLD_FOLDER))
        result = repo.run("gate", "2320", command=entry)
        self.assertEqual((0, '{"issue": 2320, "version": 3, "result": "approved"}\n'), (result.code, result.out),
                         result.err)

    def test_an_altered_historical_record_is_refused_by_the_gate_and_revise(self):
        repo, entry, before = self.moved()
        altered = self.record(repo)
        altered["versions"][0]["text"] = altered["versions"][0]["text"].replace("Build", "Built", 1)
        with open(self.active_path(repo), "w", encoding="utf-8") as f:
            f.write(self.content(altered))
        line = "plan-review: the record %s is malformed: version 1's sha256 does not match its text\n" \
               % self.active_path(repo)
        repo.replies(APPROVED)
        for args in (("gate", "2320"), ("revise", "2320", repo.plan_file(plan(repo.criteria)))):
            result = repo.run(*args, command=entry)
            self.assertEqual((2, "", line), (result.code, result.out, result.err), args[0])

    def test_a_moved_record_in_a_task_diff_is_a_rename_until_its_bytes_change(self):
        repo = Repository(self)
        closed = history(1111, "issue-1111-closed-work", [CLOSED_MARKER])
        entry = self.laid_out(repo, {**BASE_FILES, OLD_FOLDER + "/" + CLOSED_NAME: self.content(closed)})
        moved = (OLD_FOLDER + "/" + CLOSED_NAME, NEW_FOLDER + "/" + CLOSED_NAME)
        repo.replies(APPROVED, CONFORMS)
        result = repo.run("submit", "2320", repo.plan_file(plan(repo.criteria, scope=("a.py", *moved))), command=entry)
        self.assertEqual(0, result.code, result.err)
        self.move(repo, CLOSED_NAME)
        repo.write("a.py", A_PY.replace("return n * 2", "return n * 3"))
        result = repo.run("conform", "2320", command=entry)
        self.assertEqual(0, result.code, result.err)
        prompt = repo.codex_calls()[1]["prompt"]
        self.assertIn("rename from " + moved[0], prompt)
        self.assertIn("rename to " + moved[1], prompt)
        self.assertNotIn(CLOSED_MARKER, prompt)
        self.assertEqual(0, repo.run("gate", "2320", command=entry).code)
        with open(self.at(repo, NEW_FOLDER, CLOSED_NAME), "a", encoding="utf-8") as f:
            f.write(" ")
        result = repo.run("gate", "2320", command=entry)
        self.assertEqual((2, ConformanceTests.NEEDED), (result.code, result.err))
        self.assertEqual(0, repo.run("conform", "2320", command=entry).code)
        self.assertIn(CLOSED_MARKER, repo.codex_calls()[2]["prompt"])
        first, second = self.record(repo)["conformance"]
        self.assertNotEqual(first["diffSha256"], second["diffSha256"])

    def test_other_moves_keep_their_content_in_a_task_diff(self):
        repo = Repository(self)
        closed = history(1111, "issue-1111-closed-work", [CLOSED_MARKER])
        other = history(1112, "issue-1112-other-work", [OTHER_MARKER])
        hook = ("scripts/pre-commit.sh", ".githooks/pre-commit.sh")
        elsewhere = (OLD_FOLDER + "/" + OTHER_NAME, ".process-records/elsewhere/" + OTHER_NAME)
        entry = self.laid_out(repo, {**BASE_FILES, hook[0]: "#!/bin/sh\necho " + HOOK_MARKER + "\n",
                                     OLD_FOLDER + "/" + CLOSED_NAME: self.content(closed),
                                     elsewhere[0]: self.content(other)})
        moved = (OLD_FOLDER + "/" + CLOSED_NAME, NEW_FOLDER + "/" + CLOSED_NAME)
        repo.replies(APPROVED, CONFORMS)
        scope = ("a.py", *moved, *hook, *elsewhere)
        result = repo.run("submit", "2320", repo.plan_file(plan(repo.criteria, scope=scope)), command=entry)
        self.assertEqual(0, result.code, result.err)
        self.move(repo, CLOSED_NAME)
        for old, new in (hook, elsewhere):
            os.makedirs(os.path.dirname(os.path.join(repo.main, *new.split("/"))), exist_ok=True)
            repo.git("mv", old, new)
        repo.write("a.py", A_PY.replace("return n * 2", "return n * 3"))
        result = repo.run("conform", "2320", command=entry)
        self.assertEqual(0, result.code, result.err)
        prompt = repo.codex_calls()[1]["prompt"]
        self.assertIn("rename from " + moved[0], prompt)
        self.assertNotIn(CLOSED_MARKER, prompt)
        for marker, (old, new) in ((HOOK_MARKER, hook), (OTHER_MARKER, elsewhere)):
            self.assertIn(marker, prompt)
            self.assertNotIn("rename from " + old, prompt)
            deletion = self.file_block(prompt, old)
            self.assertIn("deleted file mode", deletion[0])
            self.assertIn("--- a/" + old, deletion)
            self.assertTrue(any(line.startswith("-") and marker in line for line in deletion), old)
            addition = self.file_block(prompt, new)
            self.assertIn("new file mode", addition[0])
            self.assertIn("+++ b/" + new, addition)
            self.assertTrue(any(line.startswith("+") and marker in line for line in addition), new)

    def file_block(self, prompt, path):
        """The lines of the patch's section for `path`, after its `diff --git` line; none when it has no section."""
        for section in prompt.split("\ndiff --git ")[1:]:
            lines = section.split("\n")
            if lines[0] == "a/%s b/%s" % (path, path):
                return lines[1:]
        return [""]


class MatchTests(Worked):
    """gate (criterion 6): a record for another issue, or whose branch isn't the checked-out branch, is refused as not
    matching, a non-issue branch and a detached head included."""

    def test_a_record_for_another_issue_is_refused_as_not_matching(self):
        repo = self.approved()
        self.edit(repo, lambda record: record.update(issue=2321))
        self.assertRefusedWith(repo.gate(), "the record does not match: it is for issue 2321, not issue 2320")

    def test_a_record_whose_branch_is_not_the_issues_is_refused_as_not_matching(self):
        repo = self.approved()
        self.edit(repo, lambda record: record.update(branch="issue-2320-other"))
        self.assertRefusedWith(repo.gate(), "the record does not match: its branch 'issue-2320-other' is not the "
                                            "issue's %r" % repo.branch)

    def test_the_checked_out_branch_must_be_the_records_branch(self):
        rows = {"another issue's branch": (lambda r: r.git("checkout", "-q", "-b", "issue-2999-other"),
                                           "issue-2999-other"),
                "the base branch": (lambda r: r.git("checkout", "-q", "trunk"), "trunk"),
                "a detached head": (lambda r: r.git("checkout", "-q", "--detach"), "a detached HEAD")}
        for name, (switch, current) in rows.items():
            with self.subTest(name):
                repo = self.approved()
                switch(repo)
                self.assertRefusedWith(repo.gate(), "the record does not match: its branch %s is not the current "
                                                    "branch %s" % (repo.branch, current))


class FailClosedTests(Worked):
    """gate (criterion 7): a record that is missing, unreadable or malformed is refused, and the line names its path
    and the problem; nothing raises."""

    def malformed(self, path):
        return "the record %s is malformed: " % path

    def test_every_unreadable_or_malformed_record_is_refused_naming_the_path_and_the_problem(self):
        def raw(text):
            return lambda repo: self.write_raw(repo, text)

        def directory(repo):
            os.makedirs(repo.record_file())

        def edited(change):
            return lambda repo: (self.submit_approved(repo), self.edit(repo, change))

        rows = {
            "a directory in its place": (directory, "can't read the record %s: "),
            "invalid JSON": (raw("not json"), "can't read the record %s: "),
            "a JSON list": (raw("[]"), "the record %s is malformed: not the expected shape"),
            "a record without versions": (raw(json.dumps({"schema": 1, "issue": 2320, "approved": None,
                                                          "branch": "issue-2320-" + Repository.slug})),
                                          "the record %s is malformed: not the expected shape"),
            "a findings entry without an id": (
                edited(lambda record: record.update(findings=[{"kind": "qa", "text": "t", "at": "x",
                                                               "afterVersion": 1}])),
                "the record %s is malformed: findings entry 1"),
            "a conformance entry without a result": (
                edited(lambda record: record.update(conformance=[{"diffSha256": "0" * 64, "approvedVersion": 1}])),
                "the record %s is malformed: conformance entry 1"),
            "an approval past the versions": (edited(lambda record: record["approved"].update(version=5)),
                                              "the record %s is malformed: approved names version 5, which is not in "
                                              "the record"),
            "an edited text": (edited(lambda record: record["versions"][0].update(text="Edited.\n")),
                               "the record %s is malformed: version 1's sha256 does not match its text"),
            "versions out of order": (edited(lambda record: record["versions"][0].update(version=2)),
                                      "the record %s is malformed: the versions are not numbered 1 to k in order"),
        }
        for name, (prepare, problem) in rows.items():
            with self.subTest(name):
                repo = Repository(self)
                repo.base(BASE_FILES)
                repo.replies(APPROVED)
                prepare(repo)
                result = repo.gate()
                self.assertEqual((2, ""), (result.code, result.out), result.err)
                self.assertNotIn("Traceback", result.err)
                self.assertTrue(result.err.startswith("plan-review: " + problem % repo.record_file()), result.err)

    def submit_approved(self, repo):
        self.assertEqual(0, self.submit(repo).code)

    def test_a_record_with_an_unusable_findings_or_conformance_list_never_crashes(self):
        for key in ("findings", "conformance"):
            for value in (5, "x", {"a": 1}, [5], [None], [[]]):
                with self.subTest(key=key, value=value):
                    repo = self.approved()
                    self.edit(repo, lambda record: record.update({key: value}))
                    result = repo.gate()
                    self.assertEqual((2, ""), (result.code, result.out), result.err)
                    self.assertIn("the record %s is malformed" % repo.record_file(), result.err)
                    self.assertNotIn("Traceback", result.err)


ROOT = os.path.realpath(os.path.join(here, "..", "..", ".."))
ARCHITECT = os.path.join(ROOT, ".process", "roles", "architect.md")
SKILL =os.path.join(ROOT, ".claude", "skills", "plan-approval", "SKILL.md")
MIRROR = os.path.join(ROOT, ".github", "skills", "plan-approval", "SKILL.md")
WORKFLOW = os.path.join(ROOT, ".process", "workflows", "plan-approval.md")
DEVELOPER = os.path.join(ROOT, ".process", "roles", "developer.md")


def text_of(test, path):
    test.assertTrue(os.path.exists(path), "%s does not exist" % path)
    with open(path, encoding="utf-8") as f:
        return f.read()


def front_matter(text):
    parts = text.split("---\n", 2)
    return parts[1] if text.startswith("---\n") and len(parts) == 3 else None


class SkillTests(unittest.TestCase):
    """The skill and its workflow (criterion 5): the skill and its mirror have the same front matter, point at the
    workflow and name each command, and the workflow says the agent never writes the record or calls Codex itself."""

    def test_the_skill_and_its_mirror_have_matching_front_matter_and_point_at_the_workflow(self):
        skill, mirror = text_of(self, SKILL), text_of(self, MIRROR)
        self.assertIsNotNone(front_matter(skill))
        self.assertEqual(front_matter(skill), front_matter(mirror))
        self.assertIn("name: plan-approval", front_matter(skill))
        for text in (skill, mirror):
            self.assertIn(".process/workflows/plan-approval.md", text)

    def test_the_skill_names_each_command(self):
        for path in (SKILL, MIRROR):
            text = text_of(self, path)
            for command in ("path", "check", "submit", "revise", "store", "gate"):
                with self.subTest(path=os.path.relpath(path, ROOT), command=command):
                    self.assertIn("plan-review %s" % command, text)

    def test_the_workflow_says_the_agent_never_writes_the_record_or_calls_codex_itself(self):
        text = " ".join(text_of(self, WORKFLOW).split())
        self.assertIn("never writes or edits the record", text)
        self.assertIn("never calls Codex itself", text)
        self.assertIn(".process-records/plans/issue-<n>-<slug>.json", text)
        for command in ("path", "check", "submit", "revise", "store", "gate"):
            self.assertIn("plan-review %s" % command, text)


class ApprovalClaimTests(unittest.TestCase):
    """The claim about what gate proves (criterion 5): the workflow and the script's docstring say gate refuses a record
    that fails validation and that only-the-script-writes is a workflow rule, and never claim gate rejects an approval
    for not having been written by the script."""

    def test_the_workflow_says_exactly_what_gate_refuses_and_calls_script_only_writing_a_rule(self):
        text = " ".join(text_of(self, WORKFLOW).split())
        self.assertIn("a rule the agent follows, not something `gate` can prove", text)
        self.assertIn("`gate` refuses any record that fails validation", text)
        for cause in ("edited plan text", "a hand-written approval without its approving review",
                      "a branch or numbering mismatch"):
            self.assertIn(cause, text)
        self.assertNotIn("script did not write", text)
        self.assertIn("Exit 0 only for a record that validates whole with a stored approval", text)
        self.assertNotIn("genuine", text)

    def test_the_script_docstring_says_the_same_and_never_claims_a_forgery_is_caught(self):
        text = " ".join(text_of(self, SCRIPT).split())
        self.assertIn("It does not prove the script wrote the record", text)
        self.assertIn("a workflow rule the agent follows", text)
        self.assertNotIn("never passes", text)
        self.assertNotIn("genuine", text)

    def test_the_skill_and_its_mirror_claim_no_more(self):
        for path in (SKILL, MIRROR):
            text = " ".join(text_of(self, path).split())
            with self.subTest(path=os.path.relpath(path, ROOT)):
                self.assertNotIn("did not write", text)
                self.assertNotIn("never passes", text)
                self.assertNotIn("genuine", text)

    def test_the_check_floor_is_worded_as_the_code_applies_it_and_never_as_one_more_line(self):
        workflow = " ".join(text_of(self, WORKFLOW).split())
        self.assertIn("quoting criterion k verbatim plus text of its own beyond the quote", workflow)
        tree = ast.parse(text_of(self, SCRIPT))
        covers = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "covers")
        docstring = " ".join(ast.get_docstring(covers).split())
        self.assertIn("text of its own beyond the quote", docstring)
        self.assertNotIn("one more line", workflow)
        self.assertNotIn("one more", docstring)

    def test_the_workflow_states_the_timeout_ceiling(self):
        self.assertIn("at most 86400", " ".join(text_of(self, WORKFLOW).split()))


class CheckRulesDocTests(unittest.TestCase):
    """The workflow and the roles (criteria 4 to 7): the workflow documents the scope, the finding register, the
    conformance review and what each caller refuses; the architect records a finding before any fix starts and the
    developer runs the conformance review before handing back."""

    def test_the_workflow_documents_the_scope_findings_conformance_and_the_callers(self):
        text = " ".join(text_of(self, WORKFLOW).split())
        for words in ("## Scope", "plan-review finding <n> <kind> <id> <finding.md>", "## Finding <id>",
                      "plan-review conform <n>", "start-task.sh", "preflight.sh", "does not match",
                      "outside the approved plan", "no record at", "is malformed", "Exit 0 only for a record that "
                      "validates whole with a stored approval"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_architect_records_each_finding_before_any_fix_starts(self):
        text = " ".join(text_of(self, ARCHITECT).split())
        self.assertIn("plan-review finding", text)
        self.assertIn("before any fix starts", text)

    def test_the_developer_runs_the_conformance_review_before_handing_back(self):
        text = " ".join(text_of(self, DEVELOPER).split())
        self.assertIn("plan-review conform <n>", text)


class RoleTests(unittest.TestCase):
    """The developer role (criterion 1): its first step, before any code change, names the four triggers (new work, a
    QA finding, a train QA finding, a daily-merge QA finding), the plan-approval skill and the gate."""

    def test_the_developer_role_plans_before_any_code_change(self):
        text = " ".join(text_of(self, DEVELOPER).split())
        self.assertLess(text.find("## 0. Plan before any code change"), text.find("## 1. Build against the criteria"))
        self.assertGreater(text.find("## 0. Plan before any code change"), -1)
        step = text[text.find("## 0. Plan before any code change"):text.find("## 1. Build against the criteria")]
        for trigger in ("new work", "a QA finding", "a train QA finding", "a daily-merge QA finding"):
            with self.subTest(trigger=trigger):
                self.assertIn(trigger, step)
        self.assertIn("plan-approval skill", step)
        self.assertIn("plan-review gate <n>", step)
        self.assertIn("exits 0", step)
        self.assertIn("no code change", step)


THREAD_STARTED = json.dumps({"type": "thread.started", "thread_id": "t-plan"}) + "\n"


class PlanReviewDeclaresItsSession(Records, unittest.TestCase):
    """#2408 criterion 1: every Codex run plan-review starts is a session in Codex's log, declared as
    codex-plan-reviewer from the first `thread.started` event, whatever the run's end."""

    def declared(self, repo):
        self.assertEqual({"role": "codex-plan-reviewer"}, repo.hint("t-plan"))

    def test_the_codex_command_runs_json_events_and_persists_the_session(self):
        spec = importlib.util.spec_from_file_location("plan_review_under_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(["exec", "--sandbox", "read-only", "--json", "--skip-git-repo-check", "-C", "/r", "-o", "/a",
                          "-"], module.codex_command("/r", "/a")[1:])

    def test_the_first_thread_started_event_declares_the_session_even_after_a_warning_line(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        repo.env["FAKE_CODEX_EVENTS"] = "WARNING: proceeding without PATH aliases\n" + THREAD_STARTED
        self.assertEqual(0, self.submit(repo).code)
        self.declared(repo)

    def test_only_the_first_thread_started_event_declares_and_other_events_declare_nothing(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        other = json.dumps({"type": "turn.started", "thread_id": "t-other"}) + "\n"
        second = json.dumps({"type": "thread.started", "thread_id": "t-second"}) + "\n"
        repo.env["FAKE_CODEX_EVENTS"] = other + THREAD_STARTED + second
        self.assertEqual(0, self.submit(repo).code)
        self.declared(repo)
        self.assertEqual([None, None], [repo.hint("t-other"), repo.hint("t-second")])

    def test_a_thread_id_that_is_not_a_plain_session_id_declares_nothing_and_the_reader_goes_on(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        bad = ('{"type": "thread.started", "thread_id": %s}\n' % value for value in
               ('"../../x"', '"a/b"', '"a\\u0000b"', '""', "123", "null", "[]"))
        repo.env["FAKE_CODEX_EVENTS"] = "".join(bad) + THREAD_STARTED
        self.assertEqual(0, self.submit(repo).code)
        self.declared(repo)
        written = [name for _, _, names in os.walk(os.path.join(repo.root, "state")) for name in names]
        self.assertEqual(["t-plan.json"], written)

    def test_a_run_with_no_thread_started_event_is_unavailable_and_stores_no_approval(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        repo.env["FAKE_CODEX_EVENTS"] = ""
        result = self.submit(repo)
        self.assertEqual(4, result.code, result.err)
        self.assertIn("no session id", self.load(repo)["versions"][0]["reviews"][0]["reason"])
        self.assertEqual(2, repo.run("gate", "2320").code)

    def test_a_run_that_exits_nonzero_after_thread_started_is_still_declared(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        repo.env.update(FAKE_CODEX_EVENTS=THREAD_STARTED, FAKE_CODEX_EXIT="3")
        self.assertEqual(4, self.submit(repo).code)
        self.declared(repo)

    def test_a_project_that_does_not_list_the_plan_reviewer_is_refused_before_codex_is_launched(self):
        """Copilot round 1 (PR #2433): the launcher validates its agent against the target project's list."""
        for name, project in (("no codex.agents", {"repository": {"slug": SLUG}}),
                              ("agent not listed", {"repository": {"slug": SLUG},
                                                    "codex": {"agents": {"codex-reviewer": "x"}}})):
            with self.subTest(name):
                repo = Repository(self)
                repo.replies(APPROVED)
                with open(os.path.join(repo.main, ".process", "project.json"), "w", encoding="utf-8") as f:
                    json.dump(project, f)
                result = self.submit(repo)
                self.assertEqual(2, result.code, result.err)
                self.assertIn("codex-plan-reviewer", result.err)
                self.assertIn("codex.agents", result.err)
                self.assertEqual([], repo.codex_calls())
                self.assertFalse(os.path.exists(repo.record_file()))

    def test_an_interrupt_while_waiting_kills_and_reaps_the_child_and_propagates(self):
        """Copilot round 1 (PR #2433): Popen needs the cleanup subprocess.run did on any exit."""
        import io
        from unittest import mock
        spec = importlib.util.spec_from_file_location("plan_review_under_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        calls = []

        class Child:
            stdin, stdout, stderr = io.StringIO(), io.StringIO(""), io.StringIO("")
            returncode = -9

            def wait(self, timeout=None):
                calls.append("wait")
                if calls.count("wait") == 1:
                    raise KeyboardInterrupt()
                return self.returncode

            def kill(self):
                calls.append("kill")

        with mock.patch.object(module.subprocess, "Popen", return_value=Child()):
            with self.assertRaises(KeyboardInterrupt):
                module.run_codex("/r", "prompt", "/a", 5)
        self.assertEqual(["wait", "kill", "wait"], calls)

    def test_a_run_killed_by_the_timeout_before_any_event_is_unavailable_and_declares_nothing(self):
        """Live runs (.plans/briefs/codex-live-run-2408.md): killed before `thread.started`, Codex has no rollout."""
        repo = Repository(self)
        repo.replies(APPROVED)
        repo.env.update(FAKE_CODEX_EVENTS="", FAKE_CODEX_SLEEP="30")
        self.assertEqual(4, self.submit(repo, None, "--timeout", "2").code)
        self.assertIn("timed out", self.load(repo)["versions"][0]["reviews"][0]["reason"])
        self.assertEqual([], [name for _, _, names in os.walk(os.path.join(repo.root, "state")) for name in names])

    def test_a_run_that_hangs_past_the_timeout_after_thread_started_is_still_declared(self):
        repo = Repository(self)
        repo.replies(APPROVED)
        repo.env.update(FAKE_CODEX_EVENTS=THREAD_STARTED, FAKE_CODEX_SLEEP="30")
        self.assertEqual(4, self.submit(repo, None, "--timeout", "2").code)
        self.declared(repo)


# A stand-in for set-status.sh (PLAN_REVIEW_SET_STATUS): it logs its arguments as one JSON line to FAKE_STATUS_LOG and
# exits FAKE_STATUS_EXIT (default 0).
FAKE_STATUS = r'''#!%(python)s -I
import json, os, sys
with open(os.environ["FAKE_STATUS_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
sys.exit(int(os.environ.get("FAKE_STATUS_EXIT", "0")))
'''
MARKER = "<!-- plan-review-escalation: #2320 -->"
LOGIN = "plan-review-bot"  # the fake gh's authenticated login (FAKE_GH_LOGIN's default)
NEEDS_REVIEW = ["2320", "Needs Review"]


class EscalationTests(Records, unittest.TestCase):
    """#2791: plan-review counts the changed plans Codex reviewed after a rejection (criterion 1); at five without an
    approval it stops, leaves one escalation comment and sets Needs Review (criterion 2), and every later submit or
    revise does the same before any review (criterion 3)."""

    def repository(self, comments=None):
        """A Repository with the fake set-status and a comment store (`comments`, else its own)."""
        repo = Repository(self)
        status = os.path.join(repo.root, "set-status")
        with open(status, "w", encoding="utf-8") as f:
            f.write(FAKE_STATUS % {"python": sys.executable})
        os.chmod(status, 0o755)
        repo.status_log = os.path.join(repo.root, "status.log")
        repo.comments = comments or os.path.join(repo.root, "comments.json")
        repo.env.update(PLAN_REVIEW_SET_STATUS=status, FAKE_STATUS_LOG=repo.status_log, FAKE_GH_COMMENTS=repo.comments)
        return repo

    def history(self, repo, *versions):
        """Write issue 2320's record with one version per entry of `versions`, each a tuple of review results; every
        completed review's text names its version."""
        record = {"schema": 1, "issue": 2320, "branch": "issue-2320-" + repo.slug,
                  "criteria": [{"number": k, "text": text} for k, text in enumerate(repo.criteria, 1)],
                  "versions": [], "approved": None}
        for k, results in enumerate(versions, 1):
            forged_version(record, plan(repo.criteria) + "\n## Notes\n\nVersion %d.\n" % k, *results)
            for review in record["versions"][-1]["reviews"]:
                if review["result"] == "unavailable":
                    review["reason"] = "Codex timed out"
                else:
                    review["text"] = "VERDICT: %s\nFeedback on version %d.\n" % (review["result"].upper(), k)
        os.makedirs(os.path.dirname(repo.record_file()), exist_ok=True)
        with open(repo.record_file(), "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)

    def next_plan(self, repo):
        return repo.plan_file(plan(repo.criteria) + "\n## Notes\n\nThe next version.\n")

    def comments(self, repo):
        if not os.path.exists(repo.comments):
            return []
        with open(repo.comments, encoding="utf-8") as f:
            return json.load(f)

    def statuses(self, repo):
        if not os.path.exists(repo.status_log):
            return []
        with open(repo.status_log, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def escalation(self, repo, count, feedback):
        """The store holds one comment: the marker, the count and the feedback."""
        comments = self.comments(repo)
        self.assertEqual(1, len(comments), comments)
        self.assertIn(MARKER, comments[0]["body"])
        self.assertIn("%d rejected plans" % count, comments[0]["body"])
        self.assertIn(feedback, comments[0]["body"])

    def assertNotEscalated(self, repo):
        self.assertEqual(([], []), (self.comments(repo), self.statuses(repo)))

    def test_unavailable_retry_counts_only_its_definitive_rejection(self):
        repo = self.repository()
        self.history(repo, ("unavailable", "rejected"))
        repo.replies(APPROVED)
        result = repo.run("revise", "2320", self.next_plan(repo))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(1, len(repo.codex_calls()))
        self.assertNotEscalated(repo)

    def test_a_version_reviewed_after_an_approval_is_not_a_revision(self):
        """An approval ends a previous rejection sequence."""
        for reply, code in ((APPROVED, 0), (REJECTED, 5)):
            with self.subTest(reply=reply):
                repo = self.repository()
                self.history(repo, ("rejected",), ("rejected",), ("approved",), ("rejected",))
                repo.replies(reply)
                result = repo.run("revise", "2320", self.next_plan(repo))
                self.assertEqual(code, result.code, result.err)
                self.assertEqual(1, len(repo.codex_calls()))
                if code:
                    self.escalation(repo, 2, "Criterion 2 has no test.")
                    self.assertEqual([NEEDS_REVIEW], self.statuses(repo))
                else:
                    self.assertNotEscalated(repo)

    def test_second_plan_approved_proceeds(self):
        repo = self.repository()
        self.history(repo, ("rejected",))
        repo.replies(APPROVED)
        result = repo.run("revise", "2320", self.next_plan(repo))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(2, self.load(repo)["approved"]["version"])
        self.assertNotEscalated(repo)

    def test_second_rejection_escalates_once_and_stops(self):
        repo = self.repository()
        self.history(repo, ("rejected",))
        repo.replies(REJECTED)
        result = repo.run("revise", "2320", self.next_plan(repo))
        self.assertEqual(5, result.code, result.err)
        self.assertIn("escalated", result.err)
        self.assertEqual(1, len(repo.codex_calls()))
        self.assertEqual(2, len(self.load(repo)["versions"]))
        self.escalation(repo, 2, "Criterion 2 has no test.")
        self.assertEqual([NEEDS_REVIEW], self.statuses(repo))

    def test_resuming_an_exhausted_record_escalates_before_any_review(self):
        """submit, revise and revise with --timeout before the number: no Codex call, no version, one comment, a
        status update on each attempt."""
        repo = self.repository()
        self.history(repo, *[("rejected",)] * 6)
        for args in (("submit", "2320"), ("revise", "2320"), ("revise", "--timeout", "60", "2320")):
            with self.subTest(args=args):
                result = repo.run(*args, self.next_plan(repo))
                self.assertEqual(5, result.code, result.err)
        self.assertEqual([], repo.codex_calls())
        self.assertEqual(6, len(self.load(repo)["versions"]))
        self.escalation(repo, 6, "Feedback on version 6.")
        self.assertEqual([NEEDS_REVIEW] * 3, self.statuses(repo))

    def test_v20_history_requires_one_director_decision_for_the_exact_corrected_plan(self):
        repo = self.repository()
        self.history(repo, *([("rejected",)] * 10 + [("approved",)] + [("rejected",)] * 9))
        candidate = self.next_plan(repo)
        stopped = repo.run("revise", "2320", candidate)
        self.assertEqual(5, stopped.code, stopped.err)
        self.escalation(repo, 9, "Feedback on version 20.")
        receipt = json.loads(stopped.out)["decisionFile"]
        with open(receipt, "w") as f:
            json.dump({"evidence": "QA reproduced the written criterion gap; the correction addresses it."}, f)
        other = repo.plan_file(plan(repo.criteria) + "\nAn unrelated correction.\n")
        self.assertEqual(5, repo.run("revise", "2320", other).code)
        self.assertEqual([], repo.codex_calls())
        repo.replies(REJECTED)
        self.assertEqual(5, repo.run("revise", "2320", self.next_plan(repo)).code)
        self.assertFalse(os.path.exists(receipt))
        self.assertEqual(1, len(repo.codex_calls()))
        self.assertEqual(5, repo.run("revise", "2320", other).code)
        self.assertEqual(1, len(repo.codex_calls()))

    def test_an_unavailable_version_after_the_fifth_rejection_still_escalates(self):
        """Versions 2 to 6 rejected and version 7 only unavailable: the latest completed review is version 6's."""
        repo = self.repository()
        self.history(repo, *[("rejected",)] * 6, ("unavailable",))
        for command in ("submit", "revise"):
            with self.subTest(command=command):
                result = repo.run(command, "2320", self.next_plan(repo))
                self.assertEqual(5, result.code, result.err)
        self.assertEqual([], repo.codex_calls())
        self.escalation(repo, 6, "Feedback on version 6.")
        self.assertEqual([NEEDS_REVIEW] * 2, self.statuses(repo))

    def test_stale_clone_cannot_replace_newer_escalation_feedback(self):
        newer = self.repository()
        older = self.repository(newer.comments)
        self.history(older, ("rejected",), ("rejected",))
        self.history(newer, ("rejected",), ("rejected",), ("rejected",))
        for repo in (older, newer, older):
            self.assertEqual(5, repo.run("revise", "2320", self.next_plan(repo)).code)
        self.escalation(older, 3, "Feedback on version 3.")

    def test_same_version_legacy_escalation_is_replaced_once(self):
        repo = self.repository()
        self.history(repo, *[("rejected",)] * 6)
        old = (MARKER + "\nplan-review stopped automatic review of #2320: 5 plan revisions were reviewed by Codex after a "
               "rejection without an approval (limit 5). A person decides the next step.\n\n"
               "Latest unresolved feedback, on version 6:\n\n> Feedback on version 6.")
        with open(repo.comments, "w") as f:
            json.dump([{"id": 1, "body": old, "user": {"login": LOGIN}}], f)
        for _ in range(2):
            self.assertEqual(5, repo.run("revise", "2320", self.next_plan(repo)).code)
            self.escalation(repo, 6, "Feedback on version 6.")
            self.assertEqual(2, self.comments(repo)[0]["id"])
        self.assertEqual([], repo.codex_calls())

    def test_a_retry_completes_a_failed_status_update_without_a_second_comment(self):
        repo = self.repository()
        self.history(repo, *[("rejected",)] * 6)
        repo.env["FAKE_STATUS_EXIT"] = "1"
        self.assertEqual(3, repo.run("revise", "2320", self.next_plan(repo)).code)
        del repo.env["FAKE_STATUS_EXIT"]
        result = repo.run("revise", "2320", self.next_plan(repo))
        self.assertEqual(5, result.code, result.err)
        self.escalation(repo, 6, "Feedback on version 6.")
        self.assertEqual([NEEDS_REVIEW] * 2, self.statuses(repo))
        self.assertEqual([], repo.codex_calls())

    def test_a_retry_removes_a_duplicate_another_worker_left(self):
        """Two marked comments (another worker stopped before its cleanup) and a pending status update; a deletion
        answered with HTTP 404 still counts as done."""
        for gone in (False, True):
            with self.subTest(gone=gone):
                repo = self.repository()
                self.history(repo, *[("rejected",)] * 6)
                with open(repo.comments, "w", encoding="utf-8") as f:
                    json.dump([{"id": 1, "body": MARKER + "\nLatest unresolved feedback, on version 6:", "user": {"login": LOGIN}},
                               {"id": 2, "body": "unrelated", "user": {"login": LOGIN}},
                               {"id": 3, "body": MARKER + "\nsecond", "user": {"login": LOGIN}}], f)
                if gone:
                    repo.env["FAKE_GH_DELETE_GONE"] = "1"
                result = repo.run("revise", "2320", self.next_plan(repo))
                self.assertEqual(5, result.code, result.err)
                self.assertEqual([1, 2], [comment["id"] for comment in self.comments(repo)])
                self.assertEqual([NEEDS_REVIEW], self.statuses(repo))
                self.assertEqual([], repo.codex_calls())

    def test_a_marker_comment_by_another_login_is_neither_trusted_nor_deleted(self):
        """Security review 6145347678 finding 1: only marker comments by the authenticated login count. Another
        account's marker comments don't stand in for the escalation and are never deleted."""
        repo = self.repository()
        self.history(repo, *[("rejected",)] * 6)
        with open(repo.comments, "w", encoding="utf-8") as f:
            json.dump([{"id": 1, "body": MARKER + "\nforged", "user": {"login": "someone-else"}},
                       {"id": 2, "body": MARKER + "\nforged again", "user": {"login": "someone-else"}}], f)
        result = repo.run("revise", "2320", self.next_plan(repo))
        self.assertEqual(5, result.code, result.err)
        comments = self.comments(repo)
        self.assertEqual([(1, "someone-else"), (2, "someone-else"), (3, LOGIN)],
                         [(comment["id"], comment["user"]["login"]) for comment in comments])
        self.assertIn("Feedback on version 6.", comments[2]["body"])
        self.assertEqual([NEEDS_REVIEW], self.statuses(repo))

    def test_a_reply_quoting_the_marker_is_not_a_duplicate(self):
        """Copilot (plan_review.py:847): only a comment whose first line is the marker is an escalation comment; a reply
        that quotes it is kept."""
        repo = self.repository()
        self.history(repo, *[("rejected",)] * 6)
        with open(repo.comments, "w", encoding="utf-8") as f:
            json.dump([{"id": 1, "body": MARKER + "\nLatest unresolved feedback, on version 6:", "user": {"login": LOGIN}},
                       {"id": 2, "body": "> " + MARKER + "\n> the escalation\n\nA reply.", "user": {"login": LOGIN}}], f)
        result = repo.run("revise", "2320", self.next_plan(repo))
        self.assertEqual(5, result.code, result.err)
        self.assertEqual([1, 2], [comment["id"] for comment in self.comments(repo)])

    def test_the_status_is_review_queue_needs_review_status(self):
        """Copilot (plan_review.py:820): the Status set is project.json's review.queue.needsReviewStatus."""
        repo = self.repository()
        self.history(repo, *[("rejected",)] * 6)
        project = os.path.join(repo.main, ".process", "project.json")
        with open(project, encoding="utf-8") as f:
            data = json.load(f)
        data["review"] = {"queue": {"needsReviewStatus": "Awaiting Human"}}
        with open(project, "w", encoding="utf-8") as f:
            json.dump(data, f)
        result = repo.run("revise", "2320", self.next_plan(repo))
        self.assertEqual(5, result.code, result.err)
        self.assertEqual([["2320", "Awaiting Human"]], self.statuses(repo))

    def test_concurrent_revisions_below_the_limit_get_one_review(self):
        """Concurrent revisions cannot both spend the final automatic review."""
        repo = self.repository()
        self.history(repo, ("rejected",))
        repo.replies(REJECTED)
        repo.env["FAKE_CODEX_SLEEP"] = "1"
        codes, errors = self.concurrently(repo, repo)
        self.assertEqual([5, 5], codes, errors)
        self.assertEqual(1, len(repo.codex_calls()))
        self.assertEqual(2, len(self.load(repo)["versions"]))
        self.escalation(repo, 2, "Criterion 2 has no test.")

    def concurrently(self, *repos):
        """Run `revise` at once in each repository; the exit codes."""
        runs = [subprocess.Popen([sys.executable, "-I", "-B", SCRIPT, "revise", "2320", self.next_plan(repo)],
                                 cwd=repo.main, env=repo.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True) for repo in repos]
        return [run.wait(timeout=60) for run in runs], [run.communicate()[1] for run in runs]

    def test_concurrent_attempts_in_one_clone_leave_one_comment(self):
        repo = self.repository()
        self.history(repo, *[("rejected",)] * 6)
        codes, errors = self.concurrently(repo, repo)
        self.assertEqual([5, 5], codes, errors)
        self.escalation(repo, 6, "Feedback on version 6.")
        self.assertEqual([], repo.codex_calls())

    def test_concurrent_attempts_in_two_clones_leave_one_comment(self):
        """Two independent clones, each with an exhausted record, share one comment store; with and without both
        posting before either lists again."""
        for barrier in (False, True):
            with self.subTest(barrier=barrier):
                first = self.repository()
                second = self.repository(first.comments)
                for repo in (first, second):
                    self.history(repo, *[("rejected",)] * 6)
                    if barrier:
                        repo.env["FAKE_GH_POST_BARRIER"] = os.path.join(first.root, "barrier")
                if barrier:
                    os.makedirs(os.path.join(first.root, "barrier"))
                codes, errors = self.concurrently(first, second)
                self.assertEqual([5, 5], codes, errors)
                self.escalation(first, 6, "Feedback on version 6.")
                if barrier:
                    self.assertEqual([1], [comment["id"] for comment in self.comments(first)])
                for repo in (first, second):
                    self.assertEqual([], repo.codex_calls())
                    self.assertEqual([NEEDS_REVIEW], self.statuses(repo))


if __name__ == "__main__":
    unittest.main()
