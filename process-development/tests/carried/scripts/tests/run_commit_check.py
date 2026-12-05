"""Tests for ../commit-check.py. Each test builds a fake repository in a temporary folder: a bare origin and a local
clone that holds .process/project.json and the branch under test, from which the script runs. The fake `gh`
(fake-gh-commit-check/) answers `gh pr view`, `gh pr list` and `gh api repos/<slug>/issues/<n>` from a JSON file, so no
test calls a code host. It is separate from .claude/scripts/tests/fake-gh/ because that fake names one repository, which
a kit file under .process/ may not (architect's ruling, 18:21 EST on 2026-11-13). Each TestCase class covers one rule of
commit-check.py, named in its docstring.

Usage: python3 -I -B run_commit_check.py   (runs ../commit-check.py with this interpreter, and once through
../commit-check). The tests of the pre-push hook write the hook form commit-check documents (HOOK) into a fake
repository; the repository's own .githooks/pre-push shares the agent notes and is not under test here.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
from attribution_fixtures import SCRIPTS as scripts
script = os.path.join(scripts, "commit-check.py")
wrapper = os.path.join(scripts, "commit-check")
fake_gh = os.path.join(here, "fake-gh-commit-check")
ZEROS = "0" * 40
MINIMAL = {"name": "sample", "owners": {"owner": ["everything"]}, "labels": {"type": ["bug"]},
           "matrix": [{"id": "tests", "command": ["true"]}]}
RULES = {"branch": r"^issue-([1-9][0-9]*)-.+$",
         "closing": (r"(?i)(?<![A-Za-z0-9_])(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*(?::\s*)?"
                     r"(?:(?:[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})?#"
                     r"|https?://(?:www\.)?github\.com/[^/\s]{1,100}/[^/\s]{1,100}/issues/)([0-9]+)"),
         "refs": r"^[ \t]*(?:[-*][ \t]+)?Refs[ \t]+#([0-9]+)"}
FULL = dict(MINIMAL, repository={"host": "github", "slug": "owner/repo", "defaultBranch": "main"}, commitCheck=RULES)
BRANCH = "issue-7-work"
GOOD_BODY = "Summary.\n\nCloses #7\nRefs #3\nLane: High\nHead: @HEAD@\n"
ISSUES = {"7": {"body": "- Lane: High (hooks and scripts)\n",
                "parent_issue_url": "https://api.github.com/repos/owner/repo/issues/3"}}


def git(cwd, *args):
    result = subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                             "-c", "init.defaultBranch=main", "-C", cwd] + list(args),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if result.returncode != 0:
        raise AssertionError("git %r failed: %s" % (args, result.stderr))
    return result.stdout.strip()


def message(subject="[tools] change", lane="Lane: High", refs="Refs #7"):
    """A commit message: the subject, then each given line (None leaves it out) on its own line."""
    return "\n\n".join([subject] + [line for line in (lane, refs) if line is not None])


class Result(object):
    def __init__(self, code, out, err, calls):
        self.code, self.out, self.err, self.calls = code, out, err, calls
        # A problem line is "commit-check: <branch>: <problem>"; other lines (a note, a failure) have no branch.
        self.problems = [line.split(": ", 2)[2] for line in err.splitlines()
                         if line.startswith("commit-check: ") and len(line.split(": ", 2)) == 3
                         and " " not in line.split(": ", 2)[1]]


class Fake(object):
    """A bare origin with main, and a local clone on `branch` with no commits of its own yet."""

    def __init__(self, test, project=None, branch=BRANCH, prs=None, issues=None, object_format=None):
        self.root = tempfile.mkdtemp(prefix="commit-check-test-")
        test.addCleanup(shutil.rmtree, self.root)
        self.branch = branch
        self.origin = os.path.join(self.root, "origin.git")
        self.local = os.path.join(self.root, "local")
        git(self.root, "init", "-q", "--bare", "-b", "main", *(["--object-format=" + object_format] if object_format else []),
            self.origin)
        git(self.root, "clone", "-q", self.origin, self.local)
        os.makedirs(os.path.join(self.local, ".process"))
        self.project(FULL if project is None else project)
        self.write({"a.txt": "a1\n"})
        git(self.local, "add", "-A")
        git(self.local, "commit", "-q", "-m", "base")
        git(self.local, "push", "-q", "origin", "HEAD:refs/heads/main")
        git(self.local, "checkout", "-q", "-b", branch)
        self.state = {"prs": {branch: {"body": GOOD_BODY}} if prs is None else prs, "open": [],
                      "issues": ISSUES if issues is None else issues}
        self.count = 0

    def project(self, values):
        with open(os.path.join(self.local, ".process", "project.json"), "w") as f:
            json.dump(values, f)

    def write(self, files):
        for path, text in files.items():
            with open(os.path.join(self.local, path), "w") as f:
                f.write(text)

    def commit(self, text=None):
        """Commits one new file with the message `text` (a good one by default); returns the full SHA."""
        self.count += 1
        name = "c%d.txt" % self.count
        self.write({name: "%d\n" % self.count})
        git(self.local, "add", name)
        git(self.local, "commit", "-q", "-m", message() if text is None else text)
        return git(self.local, "rev-parse", "HEAD")

    def run(self, args=(), stdin=None, command=None, fail=None, timeout=None):
        """Runs the script; a run that outlasts `timeout` seconds is killed and has the exit code None."""
        state, log = os.path.join(self.root, "state.json"), os.path.join(self.root, "gh.log")
        with open(state, "w") as f:
            f.write(json.dumps(self.state).replace("@HEAD@", git(self.local, "rev-parse", "HEAD")))
        open(log, "w").close()
        env = {"PATH": fake_gh + os.pathsep + os.environ["PATH"], "HOME": self.root, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "FAKE_GH_STATE": state, "FAKE_GH_LOG": log, "LANG": "C"}
        if fail:
            env["FAKE_GH_FAIL"] = fail
        argv = (command or [sys.executable, "-I", "-B", script]) + list(args)
        try:
            result = subprocess.run(argv, cwd=self.local, env=env, input=stdin, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return Result(None, "", "timed out after %s seconds" % timeout, [])
        with open(log) as f:
            calls = [json.loads(line) for line in f if line.strip()]
        return Result(result.returncode, result.stdout, result.stderr, calls)


class CommitCheckCase(unittest.TestCase):
    def setUp(self):
        self.fake = Fake(self)

    def refused(self, result, *problems):
        """Asserts a refusal (exit 1, nothing on stdout) that names exactly these problems."""
        self.assertEqual(1, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual(sorted(problems), sorted(result.problems), result.err)


class CleanPushTests(CommitCheckCase):
    """commit_check: a branch whose commits and PR body meet every rule passes, with one summary line."""

    def test_a_branch_with_good_commits_and_body_passes(self):
        self.fake.commit()
        self.fake.commit()
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 2 commits, no problems found\n" % BRANCH, result.out)
        self.assertEqual("", result.err)

    def test_a_bulleted_lane_line_with_a_reason_is_read(self):
        self.fake.commit(message(lane="- Lane: High (hooks and scripts)"))
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertIn("no problems found", result.out)

    def test_the_wrapper_runs_the_check(self):
        self.assertTrue(os.path.isfile(wrapper), "the wrapper commit-check is missing")
        self.fake.commit()
        result = self.fake.run(command=["bash", wrapper])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 1 commit, no problems found\n" % BRANCH, result.out)


class CommitLaneTests(CommitCheckCase):
    """commit_check: each commit since main needs exactly one Lane: line naming Trivial, Standard or High, and the
    task issue's lane."""

    def test_a_commit_with_no_lane_line_is_named(self):
        sha = self.fake.commit(message(lane=None))
        self.refused(self.fake.run(), "commit %s has no Lane: line" % sha[:8])

    def test_a_commit_with_two_lane_lines_is_named(self):
        sha = self.fake.commit(message(lane="Lane: High\nLane: High"))
        self.refused(self.fake.run(), "commit %s has 2 Lane: lines; it needs exactly one" % sha[:8])

    def test_a_lane_word_that_is_not_a_lane_is_named(self):
        sha = self.fake.commit(message(lane="Lane: Medium"))
        self.refused(self.fake.run(), "commit %s's Lane: line names Medium, not Trivial, Standard or High" % sha[:8])

    def test_a_lane_other_than_the_task_issues_is_named(self):
        sha = self.fake.commit(message(lane="Lane: Standard"))
        self.refused(self.fake.run(), "commit %s's Lane: line names Standard, but #7's is High" % sha[:8])

    def test_every_commit_with_a_gap_is_named(self):
        first = self.fake.commit(message(lane=None))
        self.fake.commit()
        third = self.fake.commit(message(refs=None))
        self.refused(self.fake.run(), "commit %s has no Lane: line" % first[:8], "commit %s has no Refs #7 line" % third[:8])


class CommitRefsTests(CommitCheckCase):
    """commit_check: each commit needs a Refs line for the task, in the form project.json's commitCheck.refs gives."""

    def test_a_commit_with_no_refs_line_is_named(self):
        sha = self.fake.commit(message(refs=None))
        self.refused(self.fake.run(), "commit %s has no Refs #7 line" % sha[:8])

    def test_a_commit_that_refs_another_issue_is_named(self):
        sha = self.fake.commit(message(refs="Refs #8"))
        self.refused(self.fake.run(), "commit %s has no Refs #7 line" % sha[:8])


class BranchTests(CommitCheckCase):
    """commit_check: the branch must match commitCheck.branch, and its number must be the task the PR closes."""

    def test_a_branch_number_other_than_the_closed_task_is_named(self):
        fake = Fake(self, branch="issue-8-work", prs={"issue-8-work": {"body": GOOD_BODY}})
        fake.commit()
        self.refused(fake.run(), "branch issue-8-work names #8, but the PR closes #7")

    def test_a_branch_that_is_no_task_branch_has_no_number_to_check(self):
        fake = Fake(self, branch="performance-review-3", prs={"performance-review-3": {"body": GOOD_BODY}})
        fake.commit()
        result = fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: performance-review-3: 1 commit, no problems found\n", result.out)


class BodyTests(CommitCheckCase):
    """commit_check: the PR body follows the delivery check's body rules: one closing keyword, for the task; no local
    path; one Lane: line, the task's; a Refs line for the task's parent."""

    def body(self, text, *problems):
        self.fake.state["prs"][BRANCH] = {"body": text + "\nHead: @HEAD@\n"}
        self.fake.commit()
        self.refused(self.fake.run(), *problems)

    def test_a_body_with_no_closing_keyword_is_named(self):
        self.body("Refs #3\nLane: High\n", "the PR body has 0 closing keywords; it needs exactly one, such as Closes #<task>")

    def test_a_body_with_two_closing_keywords_is_named(self):
        self.body("Closes #7\nCloses #7\nRefs #3\nLane: High\n",
                  "the PR body has 2 closing keywords; it needs exactly one, such as Closes #<task>")

    def test_a_body_that_closes_two_issues_is_named(self):
        self.body("Closes #7\nFixes #9\nRefs #3\nLane: High\n",
                  "the PR body has 2 closing keywords; it needs exactly one, such as Closes #<task>")

    def test_a_body_with_a_local_path_is_named(self):
        self.body(GOOD_BODY + "See /Users/someone/notes.txt\n", "the PR body holds a local path: /Users/someone/notes.txt")

    def test_a_one_megabyte_body_of_repeated_closes_is_checked_within_a_minute(self):
        self.fake.state["prs"][BRANCH] = {"body": GOOD_BODY + ".closes" * 150000}
        self.fake.commit()
        result = self.fake.run(timeout=60)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 1 commit, no problems found\n" % BRANCH, result.out)

    def test_a_body_with_a_home_private_or_tmp_path_is_named(self):
        for path in ("/home/dev/notes.txt", "/private/var/out.log", "/tmp/scratch"):
            with self.subTest(path=path):
                fake = Fake(self)
                fake.state["prs"][BRANCH] = {"body": GOOD_BODY + "See %s\n" % path}
                fake.commit()
                self.refused(fake.run(), "the PR body holds a local path: %s" % path)

    def test_a_body_that_also_closes_an_issue_in_another_form_is_named(self):
        for other in ("Fixes owner/repo#9", "Resolves https://github.com/owner/repo/issues/9"):
            with self.subTest(other=other):
                fake = Fake(self)
                fake.state["prs"][BRANCH] = {"body": GOOD_BODY + other + "\n"}
                fake.commit()
                self.refused(fake.run(),
                             "the PR body has 2 closing keywords; it needs exactly one, such as Closes #<task>")

    def test_a_body_that_closes_another_issue_first_names_only_the_closing_count(self):
        self.body("Closes #9\nCloses #7\nRefs #3\nLane: High\n",
                  "the PR body has 2 closing keywords; it needs exactly one, such as Closes #<task>")

    def test_a_task_issue_with_no_lane_line_is_named(self):
        self.fake.state["issues"] = {"7": {"body": "No lane here.\n", "parent_issue_url": ISSUES["7"]["parent_issue_url"]}}
        self.fake.commit()
        self.refused(self.fake.run(), "#7 has no Lane: line to check against")

    def test_a_body_with_no_lane_line_is_named(self):
        self.body("Closes #7\nRefs #3\n", "the PR body has no Lane: line")

    def test_a_body_with_two_lane_lines_is_named(self):
        self.body(GOOD_BODY + "Lane: High\n", "the PR body has 2 Lane: lines; it needs exactly one")

    def test_a_body_lane_other_than_the_task_issues_is_named(self):
        self.body("Closes #7\nRefs #3\nLane: Trivial\n", "the PR body's Lane: line names Trivial, but #7's is High")

    def test_a_body_with_no_parent_refs_line_is_named(self):
        self.body("Closes #7\nLane: High\n", "the PR body has no Refs #3 line")

    def test_a_body_that_refs_another_issue_than_the_parent_is_named(self):
        self.body("Closes #7\nRefs #4\nLane: High\n", "the PR body has no Refs #3 line")

    def test_a_task_with_no_parent_needs_no_refs_line(self):
        self.fake.state["issues"] = {"7": {"body": "Lane: High\n", "parent_issue_url": None}}
        self.fake.state["prs"][BRANCH] = {"body": "Closes #7\nLane: High\nHead: @HEAD@\n"}
        self.fake.commit()
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertIn("no problems found", result.out)

    def test_every_gap_in_the_body_is_named_together(self):
        self.body("Closes #7\nLane: High\nLane: High\n", "the PR body has 2 Lane: lines; it needs exactly one",
                  "the PR body has no Refs #3 line")


class HeadMissingTests(CommitCheckCase):
    """A supplied body needs a Head token in delivery-check's exact, case-sensitive grammar."""

    def test_missing_and_unparsed_head_lines_are_refused(self):
        head = self.fake.commit()
        rows = ["", "Head:", "Head: ``", "head: " + head, "HEAD: " + head,
                "hEaD: " + head, "Head: " + head.upper(), "Head: " + head.swapcase(),
                "Head: " + head[:6], "Head: " + head + "a", "Head: " + head + "_",
                "Head: " + head + "Z", "Head: " + head + "0", "Head : " + head,
                "Heading: " + head, "Ηead: " + head, "Head： " + head,
                "text Head: " + head, "> Head: " + head, "**Head:** " + head,
                "-Head: " + head, "Head:\u00a0" + head, "\u00a0Head: " + head]
        for line in rows:
            with self.subTest(line=line):
                self.fake.state["prs"][BRANCH]["body"] = "Closes #7\nRefs #3\nLane: High\n" + line
                self.refused(self.fake.run(), "the body has no Head: <sha> line")

    def test_minimal_project_body_file_still_needs_head(self):
        self.fake.project(MINIMAL)
        self.fake.commit()
        self.fake.write({"body.md": "Lane: High\n"})
        self.refused(self.fake.run(["--body-file", "body.md"]), "the body has no Head: <sha> line")


class HeadMismatchTests(CommitCheckCase):
    """Every parsed Head must identify the resolved checked commit, including mixed duplicates."""

    def test_stale_full_prefix_and_mixed_heads_are_refused(self):
        stale = self.fake.commit()
        head = self.fake.commit()
        for tokens in ((stale,), (stale[:7],), (head, stale), (stale, head), (stale, stale)):
            with self.subTest(tokens=tokens):
                self.fake.state["prs"][BRANCH]["body"] = (
                    "Closes #7\nRefs #3\nLane: High\n" + "\n".join("Head: " + token for token in tokens))
                self.refused(self.fake.run(), *["the body's Head: %s isn't the PR head %s" % (token, head)
                                              for token in tokens if token != head])

    def test_pre_push_uses_pushed_commit_instead_of_checkout(self):
        pushed = self.fake.commit()
        checkout = self.fake.commit()
        self.fake.state["prs"][BRANCH]["body"] = GOOD_BODY
        line = "refs/heads/%s %s refs/heads/%s %s\n" % (BRANCH, pushed, BRANCH, ZEROS)
        self.refused(self.fake.run(["--pre-push", "origin", "url"], stdin=line),
                     "the body's Head: %s isn't the PR head %s" % (checkout, pushed),
                     "the PR body names %s, which isn't an ancestor of the pushed commit %s" % (checkout, pushed[:8]))


class HeadMatchingTests(CommitCheckCase):
    """Matching prefixes, duplicates and delivery-check's allowed formatting remain accepted."""

    def test_matching_head_grammar_and_duplicates_pass(self):
        head = self.fake.commit()
        rows = ["Head: " + head, "Head:" + head[:7], "Head:\t" + head[:10],
                " \tHead: `" + head + "`", "- Head: " + head, "\t*\tHead: " + head,
                "Head: " + head + "\r\n", "Head: " + head + "-suffix", "Head: " + head + ".",
                "Head: " + head + "é", "Head: `" + head, "```\nHead: " + head + "\n```",
                "Head: " + head + "\nHead: " + head[:7], "Head: " + head + "\nHead: " + head]
        for line in rows:
            with self.subTest(line=line):
                self.fake.state["prs"][BRANCH]["body"] = "Closes #7\nRefs #3\nLane: High\n" + line
                result = self.fake.run()
                self.assertEqual(0, result.code, result.err)
                self.assertEqual([], result.problems)

    def test_each_optional_project_key_can_be_omitted_with_matching_head(self):
        self.fake.commit()
        for key in RULES:
            with self.subTest(key=key):
                self.fake.project(dict(FULL, commitCheck={name: value for name, value in RULES.items() if name != key}))
                result = self.fake.run()
                self.assertEqual(0, result.code, result.err)


class BodyShaTests(CommitCheckCase):
    """commit_check: a SHA in the PR body must be a commit here (unless all digits), an ancestor of the pushed commit,
    or a merge commit in the default branch's history, as the delivery check requires."""

    def with_body(self, text):
        """Commits once and gives the PR the body `text` (with {sha} the commit's first 10 digits); returns the SHA."""
        sha = self.fake.commit()
        self.fake.state["prs"][BRANCH] = {"body": text.format(sha=sha[:10])}
        return sha

    def test_an_unknown_sha_is_named(self):
        self.with_body(GOOD_BODY + "See deadbee1234.\n")
        self.refused(self.fake.run(), "the PR body names deadbee1234, which isn't a commit in this repository")

    def test_an_ancestor_sha_and_a_number_are_not_problems(self):
        self.with_body(GOOD_BODY + "Built in {sha}, after 1234567 attempts.\n")
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertIn("1 commit, no problems found", result.out)

    def test_a_commit_that_is_not_an_ancestor_is_named(self):
        git(self.fake.local, "checkout", "-q", "-b", "side", "main")
        other = self.fake.commit()
        git(self.fake.local, "checkout", "-q", BRANCH)
        head = self.with_body(GOOD_BODY + "See %s.\n" % other[:10])
        self.refused(self.fake.run(), "the PR body names %s, which isn't an ancestor of the pushed commit %s"
                     % (other[:10], head[:8]))

    def test_a_plain_commit_on_the_default_branch_after_the_branch_point_is_named(self):
        git(self.fake.local, "checkout", "-q", "main")
        later = self.fake.commit()
        git(self.fake.local, "push", "-q", "origin", "main")
        git(self.fake.local, "checkout", "-q", BRANCH)
        head = self.with_body(GOOD_BODY + "See %s.\n" % later[:10])
        self.refused(self.fake.run(), "the PR body names %s, which isn't an ancestor of the pushed commit %s"
                     % (later[:10], head[:8]))

    def test_a_merge_commit_in_the_default_branch_history_is_not_a_problem(self):
        git(self.fake.local, "checkout", "-q", "-b", "side", "main")
        self.fake.commit()
        git(self.fake.local, "checkout", "-q", "main")
        git(self.fake.local, "merge", "-q", "--no-ff", "-m", "merge side", "side")
        merge = git(self.fake.local, "rev-parse", "HEAD")
        git(self.fake.local, "push", "-q", "origin", "main")
        git(self.fake.local, "checkout", "-q", BRANCH)
        self.with_body(GOOD_BODY + "Merged in %s.\n" % merge[:10])
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertIn("1 commit, no problems found", result.out)


class StackedBranchTests(CommitCheckCase):
    """commit_check: a branch's own commits leave out those of each open PR created before its PR (every other open PR
    when it has none yet), which are checked on their own PRs."""

    def setUp(self):
        super(StackedBranchTests, self).setUp()
        git(self.fake.local, "checkout", "-q", "-b", "issue-6-parent", "main")
        self.parent = self.fake.commit(message(refs="Refs #6"))
        git(self.fake.local, "checkout", "-q", BRANCH)
        git(self.fake.local, "merge", "-q", "--ff-only", "issue-6-parent")
        self.child = self.fake.commit()
        self.fake.state["prs"][BRANCH] = {"body": GOOD_BODY, "number": 60}
        self.fake.state["open"] = [{"number": 50, "headRefName": "issue-6-parent", "headRefOid": self.parent}]

    def test_a_branch_stacked_on_an_open_pr_checks_only_its_own_commit(self):
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 1 commit, no problems found\n" % BRANCH, result.out)

    def test_a_parent_that_has_no_open_pr_is_checked_with_the_branch(self):
        self.fake.state["open"] = []
        self.refused(self.fake.run(), "commit %s has no Refs #7 line" % self.parent[:8])

    def test_an_open_pr_created_after_this_one_is_not_left_out(self):
        self.fake.state["open"][0]["number"] = 70
        self.refused(self.fake.run(), "commit %s has no Refs #7 line" % self.parent[:8])

    def test_a_branch_with_no_pr_yet_leaves_out_every_open_pr(self):
        self.fake.state["prs"] = {}
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 1 commit, no problems found\n" % BRANCH, result.out)

    def test_an_open_pr_head_that_is_not_here_is_read_from_its_remote_branch(self):
        git(self.fake.local, "push", "-q", "origin", "issue-6-parent")
        self.fake.state["open"][0]["headRefOid"] = "1" * 40
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 1 commit, no problems found\n" % BRANCH, result.out)

    def test_an_open_pr_head_that_is_not_a_sha_is_left_out_and_never_read_as_an_option(self):
        output = os.path.join(self.fake.root, "option-output")
        self.fake.state["open"][0]["headRefOid"] = "--output=" + output
        self.refused(self.fake.run(), "commit %s has no Refs #7 line" % self.parent[:8])
        self.assertFalse(os.path.exists(output))

    def test_an_open_pr_already_on_the_branch_with_the_same_number_is_not_left_out(self):
        self.fake.state["open"] = [{"number": 60, "headRefName": BRANCH, "headRefOid": self.parent}]
        self.refused(self.fake.run(), "commit %s has no Refs #7 line" % self.parent[:8])


class NoPullRequestTests(CommitCheckCase):
    """commit_check: a branch with no PR yet has its commits checked against the branch's number; the body, which
    doesn't exist, is not."""

    def test_a_branch_with_no_pr_checks_its_commits_and_says_the_body_is_not_checked(self):
        self.fake.state["prs"] = {}
        self.fake.commit()
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: no pull request for %s yet; its body is not checked\n" % BRANCH, result.err)

    def test_a_commit_is_checked_against_the_branch_number_without_a_pr(self):
        self.fake.state["prs"] = {}
        sha = self.fake.commit(message(refs="Refs #8"))
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertIn("commit-check: %s: commit %s has no Refs #7 line\n" % (BRANCH, sha[:8]), result.err)


class MinimalProjectTests(CommitCheckCase):
    """commit_check: a project.json with only its required keys skips the branch, closing, Refs, lane-lookup and PR
    parts, without failing or adding output, and still checks each commit's Lane: line."""

    def setUp(self):
        self.fake = Fake(self, project=MINIMAL)

    def test_a_good_commit_passes_with_one_summary_line_and_no_code_host_call(self):
        self.fake.commit(message(refs=None))
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 1 commit, no problems found\n" % BRANCH, result.out)
        self.assertEqual("", result.err)
        self.assertEqual([], result.calls)

    def test_a_commit_with_no_lane_line_is_still_refused(self):
        sha = self.fake.commit(message(lane=None, refs=None))
        self.refused(self.fake.run(), "commit %s has no Lane: line" % sha[:8])

    def test_the_default_branch_is_not_checked_when_it_is_main_without_a_configured_name(self):
        sha = self.fake.commit(message(lane=None, refs=None))
        lines = ("refs/heads/%s %s refs/heads/main %s\n" % (BRANCH, sha, ZEROS)
                 + "refs/heads/%s %s refs/heads/%s %s\n" % (BRANCH, sha, BRANCH, ZEROS))
        self.refused(self.fake.run(["--pre-push", "origin", "url"], stdin=lines),
                     "commit %s has no Lane: line" % sha[:8])

    def test_the_default_branch_is_not_checked_when_origins_head_names_it(self):
        git(self.fake.local, "branch", "-m", "main", "trunk")
        git(self.fake.local, "push", "-q", "origin", "trunk")
        git(self.fake.local, "remote", "set-head", "origin", "trunk")
        sha = self.fake.commit(message(lane=None, refs=None))
        lines = ("refs/heads/%s %s refs/heads/trunk %s\n" % (BRANCH, sha, ZEROS)
                 + "refs/heads/%s %s refs/heads/%s %s\n" % (BRANCH, sha, BRANCH, ZEROS))
        self.refused(self.fake.run(["--pre-push", "origin", "url"], stdin=lines),
                     "commit %s has no Lane: line" % sha[:8])

    def test_a_body_file_is_checked_for_its_lane_line(self):
        self.fake.commit(message(refs=None))
        path = os.path.join(self.fake.root, "body.md")
        with open(path, "w") as f:
            f.write("Summary.\nHead: %s\n" % git(self.fake.local, "rev-parse", "HEAD"))
        self.refused(self.fake.run(["--body-file", path]), "the PR body has no Lane: line")
        self.assertEqual([], self.fake.run(["--body-file", path]).calls)


class PrePushTests(CommitCheckCase):
    """commit_check: with --pre-push, each pushed branch is checked from the lines git sends on stdin."""

    def push_line(self, sha, local="refs/heads/%s" % BRANCH, remote="refs/heads/%s" % BRANCH, old=ZEROS):
        return "%s %s %s %s\n" % (local, sha, remote, old)

    def test_a_pushed_branch_with_a_bad_commit_is_refused(self):
        sha = self.fake.commit(message(lane=None))
        self.refused(self.fake.run(["--pre-push", "origin", "url"], stdin=self.push_line(sha)),
                     "commit %s has no Lane: line" % sha[:8])

    def test_a_pushed_branch_with_good_commits_passes(self):
        sha = self.fake.commit()
        result = self.fake.run(["--pre-push", "origin", "url"], stdin=self.push_line(sha))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 1 commit, no problems found\n" % BRANCH, result.out)

    def test_a_deleted_ref_a_tag_and_the_default_branch_are_not_checked(self):
        sha = self.fake.commit(message(lane=None))
        stdin = (self.push_line(ZEROS, local="(delete)", old=sha)
                 + self.push_line(sha, local="refs/tags/v1", remote="refs/tags/v1")
                 + self.push_line(sha, remote="refs/heads/main") + self.push_line(sha))
        self.refused(self.fake.run(["--pre-push", "origin", "url"], stdin=stdin),
                     "commit %s has no Lane: line" % sha[:8])

    def test_a_commit_already_on_the_remote_branch_is_not_checked_again(self):
        old = self.fake.commit(message(lane="Lane: High\nLane: High"))
        git(self.fake.local, "push", "-q", "origin", BRANCH)
        sha = self.fake.commit()
        result = self.fake.run(["--pre-push", "origin", "url"], stdin=self.push_line(sha, old=old))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 1 commit, no problems found\n" % BRANCH, result.out)
        self.assertNotIn(old[:8], result.err)

    def test_a_remote_tip_this_clone_does_not_have_is_refused_until_fetched(self):
        sha = self.fake.commit()
        result = self.fake.run(["--pre-push", "origin", "url"], stdin=self.push_line(sha, old="a" * 40))
        self.assertEqual(2, result.code)
        self.assertEqual("", result.out)
        self.assertEqual(["commit-check: %s: the remote branch is at aaaaaaaaaa, which this clone doesn't have; "
                          "fetch, then push again" % BRANCH], result.err.splitlines())

    def test_a_sha256_repository_checks_only_the_commits_a_push_adds(self):
        fake = Fake(self, object_format="sha256")
        old = fake.commit(message(lane="Lane: High\nLane: High"))
        git(fake.local, "push", "-q", "origin", BRANCH)
        sha = fake.commit()
        self.assertEqual(64, len(sha))
        fake.state["prs"] = {}
        line = "refs/heads/%s %s refs/heads/%s %s\n" % (BRANCH, sha, BRANCH, old)
        result = fake.run(["--pre-push", "origin", "url"], stdin=line)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 1 commit, no problems found\n" % BRANCH, result.out)

    def test_a_new_branch_in_a_sha256_repository_is_checked_from_the_default_branch(self):
        fake = Fake(self, object_format="sha256")
        old = fake.commit(message(lane=None))
        sha = fake.commit()
        fake.state["prs"] = {}
        line = "refs/heads/%s %s refs/heads/%s %s\n" % (BRANCH, sha, BRANCH, "0" * 64)
        result = fake.run(["--pre-push", "origin", "url"], stdin=line)
        self.assertEqual(1, result.code, result.err)
        self.assertEqual(["commit %s has no Lane: line" % old[:8]], result.problems)

    def test_a_new_branch_is_checked_from_the_default_branch(self):
        old = self.fake.commit(message(lane="Lane: High\nLane: High"))
        sha = self.fake.commit()
        self.refused(self.fake.run(["--pre-push", "origin", "url"], stdin=self.push_line(sha)),
                     "commit %s has 2 Lane: lines; it needs exactly one" % old[:8])

    def test_only_the_commits_since_the_remote_default_branch_are_checked(self):
        old = self.fake.commit(message(lane=None))
        git(self.fake.local, "push", "-q", "origin", "HEAD:refs/heads/main")
        sha = self.fake.commit()
        result = self.fake.run(["--pre-push", "origin", "url"], stdin=self.push_line(sha))
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("commit-check: %s: 1 commit, no problems found\n" % BRANCH, result.out)
        self.assertNotIn(old[:8], result.err)


class FailureTests(CommitCheckCase):
    """commit_check: an unusable project.json, rule, base or code host exits 2 with one line on stderr."""

    def failed(self, result, text):
        self.assertEqual(2, result.code)
        self.assertEqual("", result.out)
        self.assertEqual(["commit-check: " + text], result.err.splitlines())

    def test_a_gh_failure_exits_2_with_its_message(self):
        self.fake.commit()
        self.failed(self.fake.run(fail="gh: authentication required"),
                    "gh pr view failed: gh: authentication required")

    def test_a_gh_failure_that_is_not_a_missing_pr_exits_2(self):
        self.fake.commit()
        self.failed(self.fake.run(fail="gh: no git remotes found"), "gh pr view failed: gh: no git remotes found")

    def test_a_pre_push_line_that_is_not_four_fields_exits_2(self):
        self.failed(self.fake.run(["--pre-push", "origin", "url"], stdin="garbage line\n"),
                    "unexpected pre-push line: 'garbage line'")

    def test_an_unknown_option_exits_2_with_the_usage(self):
        result = self.fake.run(["--bogus"])
        self.assertEqual(2, result.code)
        self.assertEqual("", result.out)
        self.assertTrue(result.err.startswith("commit-check: usage: commit-check [--base <ref>]"), result.err)

    def test_a_rule_without_one_capture_group_exits_2(self):
        self.fake.project(dict(FULL, commitCheck={"branch": r"^issue-[0-9]+$"}))
        self.fake.commit()
        self.failed(self.fake.run(), "project.json: commitCheck.branch needs exactly one capture group, the task number")

    def test_a_rule_with_two_capture_groups_exits_2(self):
        self.fake.project(dict(FULL, commitCheck={"refs": r"Refs #([0-9]+)(x)?"}))
        self.fake.commit()
        self.failed(self.fake.run(), "project.json: commitCheck.refs needs exactly one capture group, the task number")

    def test_a_missing_project_json_exits_2(self):
        os.remove(os.path.join(self.fake.local, ".process", "project.json"))
        self.failed(self.fake.run(), "no .process/project.json in %s" % os.path.realpath(self.fake.local))

    def test_an_unknown_default_branch_exits_2(self):
        self.fake.project(dict(FULL, repository={"host": "github", "slug": "owner/repo", "defaultBranch": "trunk"}))
        self.failed(self.fake.run(), "the default branch trunk isn't here as origin/trunk or trunk; fetch it")


class HookTests(unittest.TestCase):
    """.githooks/pre-push: git push runs commit-check, and a refused push sends nothing."""

    # The hook form commit-check documents: git's pre-push arguments go to `commit-check --pre-push`, and its exit code
    # is the hook's. The repository's own .githooks/pre-push shares the agent notes and never blocks, so it isn't this.
    HOOK = '#!/usr/bin/env bash\nexec bash "$(git rev-parse --show-toplevel)/.process/scripts/commit-check" --pre-push "$@"\n'

    def fake_with_hook(self, text):
        fake = Fake(self)
        hooks = os.path.join(fake.root, "hooks")
        os.makedirs(hooks)
        target = os.path.join(hooks, "pre-push")
        with open(target, "w") as f:
            f.write(self.HOOK)
        os.chmod(target, os.stat(target).st_mode | stat.S_IXUSR)
        shutil.copytree(scripts, os.path.join(fake.local, ".process", "scripts"),
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
        git(fake.local, "config", "core.hooksPath", hooks)
        fake.commit(text)
        return fake

    def push(self, fake):
        state, log = os.path.join(fake.root, "state.json"), os.path.join(fake.root, "gh.log")
        with open(state, "w") as f:
            f.write(json.dumps(fake.state).replace("@HEAD@", git(fake.local, "rev-parse", "HEAD")))
        env = {"PATH": fake_gh + os.pathsep + os.environ["PATH"], "HOME": fake.root, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "FAKE_GH_STATE": state, "FAKE_GH_LOG": log, "LANG": "C"}
        return subprocess.run(["git", "-C", fake.local, "push", "origin", BRANCH], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True)

    def test_a_push_with_a_bad_commit_is_refused_and_sends_nothing(self):
        fake = self.fake_with_hook(message(lane=None))
        result = self.push(fake)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("has no Lane: line", result.stderr)
        self.assertEqual("", git(fake.origin, "for-each-ref", "refs/heads/" + BRANCH))

    def test_a_push_with_good_commits_goes_through(self):
        fake = self.fake_with_hook(message())
        result = self.push(fake)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotEqual("", git(fake.origin, "for-each-ref", "refs/heads/" + BRANCH))


if __name__ == "__main__":
    unittest.main(verbosity=1)
