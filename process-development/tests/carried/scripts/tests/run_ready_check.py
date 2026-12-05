"""Tests for ../ready-check. Each test copies ready-check and ready-check.py into a scratch .process/scripts/ beside
its own .process/project.json, and runs it with the fake gh (fake-gh-ready-check/) first on PATH, so no test calls
the tracker. The python3 the wrapper runs is this runner's own interpreter. The data is synthetic: task #30 in
example-org/example-repo, its parent #20 and its blocker #10. A ready task is the base state; each test changes one
thing. Each TestCase class covers one condition of definition-of-ready.md, named in its docstring.

Usage: python3 -I -B run_ready_check.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.realpath(os.path.join(HERE,"../../../../kit/scripts"))
if os.path.basename(os.path.dirname(os.path.dirname(HERE))) == ".process":
    SCRIPTS = os.path.dirname(HERE)
FAKE_GH = os.path.join(HERE, "fake-gh-ready-check")
SLUG = "example-org/example-repo"
API = "https://api.github.com/repos/" + SLUG + "/issues/"
PATH = "repos/" + SLUG + "/issues/"
BRANCH = "issue-30-ready"
PROJECT = {"repository": {"slug": SLUG, "defaultBranch": "main"},
           "labels": {"question": "question", "blocked": "on-hold"}}
MINIMAL = {"repository": {"slug": SLUG}}
REPORTED = (
    "Condition 3 reported, not checked: every product-owner ruling the criteria depend on is quoted with its time, "
    "and none is awaited.",
    "Condition 4 reported, not checked: the acceptance criteria are complete and testable.",
    "Condition 6 reported, not checked: the lane is the highest one risk-lanes.md matches.",
    "Condition 8 reported, not checked: every file the task will edit is claimed, with no overlap.",
    "Condition 9 reported, not checked: QA's probe inputs and planned mutants are in the brief.",
)
HOLDS = {n: "Condition %d holds." % n for n in (1, 2, 3, 5, 6, 7)}


def issue(number, parent=None, body="", labels=(), kind=None, state="open"):
    return {"number": number, "title": "Issue %d" % number, "state": state, "body": body, "url": API + str(number),
            "labels": [{"name": name} for name in labels], "type": None if kind is None else {"name": kind},
            "parent_issue_url": None if parent is None else API + str(parent)}


def comment(body):
    return {"body": body}


def ready():
    """The fake gh state of a ready task: #30 under #20, with a resolved Question each, blocked by merged #10."""
    return {
        "issues": {
            PATH + "30": issue(30, 20, "Criteria.\n\n- Lane: High (a gate change)\n"),
            PATH + "20": issue(20, None, "Parent.\nLane: High\n"),
            PATH + "10": issue(10, None, state="closed"),
        },
        "lists": {
            PATH + "30/sub_issues": [issue(31, 30, kind="Question")],
            PATH + "20/sub_issues": [issue(30, 20), issue(21, 20, labels=["question"]),
                                     issue(22, 20, kind="Question", state="closed")],
            PATH + "31/comments": [comment("Asked."), comment(" Closed 2026-11-13. \n")],
            PATH + "21/comments": [comment("Closed 2026-11-12.")],
            PATH + "30/dependencies/blocked_by": [issue(10)],
        },
        "closing": {SLUG + "#10": [{"number": 11, "state": "MERGED", "merged": True, "headRefOid": "0" * 40}]},
    }


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com", GIT_COMMITTER_NAME="Test",
               GIT_COMMITTER_EMAIL="test@example.com", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", repo, *args], env=env, capture_output=True, text=True, check=True).stdout.strip()


def repository(root):
    """A git repository: main's commit, an open change's head on `blocker`, BRANCH started from that head, and an
    unrelated commit on `other`. Returns {name: sha}."""
    repo = os.path.join(root, "work")
    os.mkdir(repo)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "main")
    git(repo, "checkout", "-q", "-b", "blocker")
    git(repo, "commit", "-q", "--allow-empty", "-m", "the blocker's change")
    git(repo, "checkout", "-q", "-b", BRANCH)
    git(repo, "checkout", "-q", "-b", "other", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "another change")
    return repo, {name: git(repo, "rev-parse", name) for name in ("main", "blocker", BRANCH, "other")}


def run(args, state, project=PROJECT, project_text=None, with_repository=False, through_link=False, shared=False):
    """Run a copy of ready-check with `args`, the fake gh state and the project.json (a dict, or project_text as
    given; None for none); through_link runs it through a symlink to the scripts folder, in a folder with no
    project.json. Returns the CompletedProcess, with .calls (each gh argv)."""
    with tempfile.TemporaryDirectory(prefix="ready-check-") as root:
        scripts = os.path.join(root, ".process", "scripts")
        os.makedirs(scripts)
        for name in ("ready-check", "ready-check.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), scripts)
        if project_text is None and project is not None:
            project_text = json.dumps(project)
        if project_text is not None:
            with open(os.path.join(root, ".process", "project.json"), "w", encoding="utf-8") as f:
                f.write(project_text)
        bin_dir = os.path.join(root, "bin")
        os.mkdir(bin_dir)
        os.symlink(sys.executable, os.path.join(bin_dir, "python3"))
        cwd = root
        if with_repository:
            cwd, shas = repository(root)
            state = json.loads(json.dumps(state).replace("<blocker>", shas["blocker"]).replace("<other>", shas["other"]))
        state_file = os.path.join(root, "state.json")
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(state, f)
        log = os.path.join(root, "calls.jsonl")
        with open(log, "w", encoding="utf-8"):
            pass
        env = dict(os.environ, PATH=os.pathsep.join([FAKE_GH, bin_dir, os.environ.get("PATH", "")]),
                   FAKE_GH_STATE=state_file, FAKE_GH_LOG=log)
        if shared:
            scripts = SCRIPTS
            if os.path.basename(os.path.dirname(SCRIPTS)) == ".process":
                scripts = os.path.join(root,"release","scripts")
                os.makedirs(scripts)
                for name in ("ready-check", "ready-check.py", "train_project.py"):
                    shutil.copy2(os.path.join(SCRIPTS,name),scripts)
            env["PROCESS_PROJECT_ROOT"] = root
        if through_link:
            os.makedirs(os.path.join(root, "elsewhere", ".process"))
            os.symlink(scripts, os.path.join(root, "elsewhere", ".process", "scripts"))
            scripts = os.path.join(root, "elsewhere", ".process", "scripts")
        result = subprocess.run(["bash", os.path.join(scripts, "ready-check"), *args], cwd=cwd, env=env,
                                capture_output=True, text=True, timeout=60)
        with open(log, encoding="utf-8") as f:
            result.calls = [json.loads(line) for line in f if line.strip()]
    return result


class Check(unittest.TestCase):
    def test_a_merged_closing_pr_on_the_second_page_releases_its_task(self):
        state = ready()
        changes = [{"number":n,"state":"CLOSED","merged":False,"headRefOid":"a"*40} for n in range(1,101)]
        state["closing"][SLUG+"#10"] = changes + [{"number":101,"state":"MERGED","merged":True,"headRefOid":"b"*40}]
        result = run(["30"],state,shared=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertTrue(any("after=100" in call for call in result.calls))

    def test_only_a_peer_task_or_open_blocking_question_can_hold_typed_work(self):
        state = ready()
        state["issues"][PATH+"30"]["type"] = {"name":"Task"}
        edge = PATH+"30/dependencies/blocked_by"
        for candidate,expected in ((issue(3030,20,kind="Bug"),0),(issue(3021,3000,kind="Task"),0),
                                   (issue(19,20,kind="Task"),1),(issue(16,30,kind="Question"),1),
                                   (issue(16,30,kind="Question",state="closed"),0)):
            with self.subTest(candidate=candidate["number"],expected=expected):
                state["lists"][edge] = [candidate]
                result = run(["30"],state,shared=True)
                self.assertEqual(result.returncode,expected,result.stdout+result.stderr)
                if not expected:
                    self.assertIn("Condition 5 holds.",result.stdout)

    def assertFailsAlone(self, result, number):
        """Exit 1, condition `number` named as failed, and every other checked condition holding."""
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        failed = [line for line in lines if " failed" in line and line.startswith("Condition ")]
        self.assertEqual([line.split(" ")[1] for line in failed], [str(number)], result.stdout)
        self.assertIn("Not ready: condition %d failed." % number, lines)
        for other, line in HOLDS.items():
            if other != number:
                self.assertIn(line, lines)
        self.assertNotIn(HOLDS[number], lines)


class ReadyTask(Check):
    """A task meeting every checked condition exits 0, says so, and reports the conditions a person judges."""

    def test_ready_task_passes(self):
        # Through a symlinked scripts folder, project.json is still read beside the real one.
        for through_link in (False, True):
            with self.subTest(through_link=through_link):
                result = run(["30", "--branch", BRANCH], ready(), through_link=through_link)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                lines = result.stdout.splitlines()
                self.assertEqual(lines, [HOLDS[n] for n in (1, 2, 3, 5, 6, 7)] + list(REPORTED)
                                 + ["Ready: every checked condition holds."])
                self.assertEqual(result.stderr, "")

    def test_minimal_project_skips_the_blocked_label_without_output(self):
        state = ready()
        state["issues"][PATH + "30"]["labels"] = [{"name": "on-hold"}]
        state["lists"][PATH + "20/sub_issues"][1]["type"] = {"name": "Question"}
        result = run(["30", "--branch", BRANCH], state, project=MINIMAL)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(), [HOLDS[n] for n in (1, 2, 5, 6, 7)] + list(REPORTED)
                         + ["Ready: every checked condition holds."])

    def test_without_branch_condition_7_is_not_checked(self):
        result = run(["30"], ready())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(HOLDS[7], result.stdout.splitlines())
        self.assertIn(HOLDS[6], result.stdout.splitlines())


class Condition1(Check):
    """Condition 1: the task has no sub-issue that isn't a Question."""

    def test_task_sub_issue_not_a_question_fails(self):
        # The second row puts the Task on page 2, after 100 closed Questions.
        pages = {"first page": [], "second page": [issue(n, 30, kind="Question", state="closed")
                                                  for n in range(1000, 1099)]}
        for name, filler in pages.items():
            with self.subTest(name):
                state = ready()
                state["lists"][PATH + "30/sub_issues"] += filler + [issue(32, 30, kind="Task")]
                result = run(["30", "--branch", BRANCH], state)
                self.assertFailsAlone(result, 1)
                self.assertIn("Condition 1 failed: #30 has sub-issues that aren't Questions: #32.", result.stdout)


class Condition2(Check):
    """Condition 2: no open Question under the task or its parent; resolved is closed or a last comment
    `Closed YYYY-MM-DD.`."""

    def test_open_question_under_the_task_fails(self):
        state = ready()
        state["lists"][PATH + "31/comments"].append(comment("Still asking."))
        result = run(["30", "--branch", BRANCH], state)
        self.assertFailsAlone(result, 2)
        self.assertIn("Condition 2 failed: open Questions: #31.", result.stdout)

    def test_open_question_under_the_parent_fails(self):
        for name, body in {"invalid date": "Closed 2026-02-30.", "no period": "Closed 2026-11-12"}.items():
            with self.subTest(name):
                state = ready()
                state["lists"][PATH + "21/comments"] = [comment(body)]
                result = run(["30", "--branch", BRANCH], state)
                self.assertFailsAlone(result, 2)
                self.assertIn("Condition 2 failed: open Questions: #21.", result.stdout)

    def test_question_with_no_comments_is_open(self):
        state = ready()
        del state["lists"][PATH + "21/comments"]
        result = run(["30", "--branch", BRANCH], state)
        self.assertFailsAlone(result, 2)


class Condition3(Check):
    """Condition 3, checked part: the task doesn't carry project.json's labels.blocked."""

    def test_blocked_label_fails(self):
        state = ready()
        state["issues"][PATH + "30"]["labels"] = [{"name": "tooling"}, {"name": "on-hold"}]
        result = run(["30", "--branch", BRANCH], state)
        self.assertFailsAlone(result, 3)
        self.assertIn("Condition 3 failed: #30 carries the blocked label on-hold.", result.stdout)


class Condition5(Check):
    """Condition 5: every blocker is merged, or in the open change --branch starts from."""

    def test_unmerged_blocker_fails_even_when_closed(self):
        changes = {"open change elsewhere": {"state": "OPEN", "headRefOid": "<other>"},
                   "closed change in the branch": {"state": "CLOSED", "headRefOid": "<blocker>"}}
        for name, change in changes.items():
            with self.subTest(name):
                state = ready()
                state["closing"][SLUG + "#10"] = [dict(change, number=11, merged=False)]
                result = run(["30", "--branch", BRANCH], state, with_repository=True)
                self.assertFailsAlone(result, 5)
                self.assertIn("Condition 5 failed: blockers not merged or in the change the branch starts from: "
                              "#10.", result.stdout)

    def test_blocker_in_the_change_the_branch_starts_from_passes(self):
        state = ready()
        state["closing"][SLUG + "#10"] = [{"number": 12, "state": "CLOSED", "merged": False, "headRefOid": "<other>"},
                                          {"number": 11, "state": "OPEN", "merged": False, "headRefOid": "<blocker>"}]
        result = run(["30", "--branch", BRANCH], state, with_repository=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(HOLDS[5], result.stdout.splitlines())

    def test_open_change_without_branch_fails(self):
        state = ready()
        state["closing"][SLUG + "#10"] = [{"number": 11, "state": "OPEN", "merged": False, "headRefOid": "<blocker>"}]
        result = run(["30"], state, with_repository=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Not ready: condition 5 failed.", result.stdout.splitlines())

    def test_stacked_branch_with_base_passes(self):
        # The branch isn't created yet; --base names the blocker's open change, in either order.
        for args in (["--branch", "issue-30-stacked", "--base", "blocker"],
                     ["--base", "blocker", "--branch", "issue-30-stacked"]):
            with self.subTest(args):
                state = ready()
                state["closing"][SLUG + "#10"] = [{"number": 11, "state": "OPEN", "merged": False,
                                                   "headRefOid": "<blocker>"}]
                result = run(["30", *args], state, with_repository=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stdout.splitlines(), [HOLDS[n] for n in (1, 2, 3, 5, 6, 7)] + list(REPORTED)
                                 + ["Ready: every checked condition holds."])

    def test_wrong_base_fails(self):
        # With --base, the branch's own history doesn't count, even when it holds the blocker.
        for branch in ("issue-30-stacked", BRANCH):
            with self.subTest(branch):
                state = ready()
                state["closing"][SLUG + "#10"] = [{"number": 11, "state": "OPEN", "merged": False,
                                                   "headRefOid": "<blocker>"}]
                result = run(["30", "--branch", branch, "--base", "other"], state, with_repository=True)
                self.assertFailsAlone(result, 5)


class Condition6(Check):
    """Condition 6, checked part: exactly one `Lane:` line in risk-lanes.md's form."""

    def test_lane_lines_other_than_exactly_one_fail(self):
        bodies = {"none": "Criteria.\nLanes: High\n", "two": "- Lane: High\n* Lane: High\n",
                  "unknown word": "Lane: Medium\n", "lower case": "Lane: high\n", "no word": "Lane:\n"}
        for name, body in bodies.items():
            with self.subTest(name):
                state = ready()
                state["issues"][PATH + "30"]["body"] = body
                result = run(["30", "--branch", BRANCH], state)
                self.assertFailsAlone(result, 6)

    def test_body_null_fails(self):
        state = ready()
        state["issues"][PATH + "30"]["body"] = None
        self.assertFailsAlone(run(["30", "--branch", BRANCH], state), 6)

    def test_indented_tab_lane_line_passes(self):
        for body in ("\t-\tLane:\tTrivial", "  * Lane: Standard (a reason)\n"):
            with self.subTest(body):
                state = ready()
                state["issues"][PATH + "30"]["body"] = body
                result = run(["30", "--branch", BRANCH], state)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(HOLDS[6], result.stdout.splitlines())


class Condition7(Check):
    """Condition 7: the branch carries the task's number, never the parent's."""

    def test_branch_without_the_task_number_fails(self):
        for branch in ("issue-31-ready", "issue-300-ready", "issue-130-ready"):
            with self.subTest(branch):
                self.assertFailsAlone(run(["30", "--branch", branch], ready()), 7)

    def test_branch_with_the_parent_number_fails(self):
        for branch in ("issue-20-ready", "issue-30-20-ready"):
            with self.subTest(branch):
                result = run(["30", "--branch", branch], ready())
                self.assertFailsAlone(result, 7)
                self.assertIn("parent #20", result.stdout)


class BadInput(unittest.TestCase):
    """Bad input exits 2 and names the problem on stderr: arguments, a missing task, an unreadable project.json."""

    def assertBad(self, result, text):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(text, result.stderr)
        self.assertNotIn("Condition", result.stdout)

    def test_bad_arguments_exit_2(self):
        for args in ([], ["abc"], ["0"], ["-3"], ["30", "--branch"], ["30", "--other", "x"], ["30", "31"],
                     ["30", "--branch", ""]):
            with self.subTest(args):
                result = run(args, ready())
                self.assertBad(result, "usage: ready-check <task> [--branch <name>]")
                self.assertEqual(result.calls, [])
        with self.subTest("arguments before project.json"):
            self.assertBad(run(["abc"], ready(), project=None), "usage: ready-check <task> [--branch <name>]")

    def test_bad_base_arguments_exit_2(self):
        for args in (["30", "--base"], ["30", "--base", ""], ["30", "--base", "main", "--base", "main"],
                     ["30", "--branch", BRANCH, "--branch", BRANCH], ["30", "--bas", "main"]):
            with self.subTest(args):
                result = run(args, ready())
                self.assertBad(result, "usage: ready-check <task> [--branch <name>] [--base <ref>]\n")
                self.assertEqual(result.calls, [])

    def test_pull_request_number_exits_2(self):
        state = ready()
        state["issues"][PATH + "30"]["pull_request"] = {"url": "https://api.github.com/repos/" + SLUG + "/pulls/30"}
        result = run(["30", "--branch", BRANCH], state)
        self.assertBad(result, "#30 is a pull request, not an issue")
        self.assertEqual(result.calls, [["api", PATH + "30"]])

    def test_missing_task_exits_2(self):
        state = ready()
        del state["issues"][PATH + "30"]
        self.assertBad(run(["30"], state), "can't read #30")

    def test_unreadable_project_json_exits_2(self):
        for name, text in {"missing": None, "not JSON": "{", "no slug": json.dumps({"repository": {}}),
                           "slug not owner/name": json.dumps({"repository": {"slug": "only-owner"}}),
                           "slug with a trailing slash": json.dumps({"repository": {"slug": SLUG + "/"}}),
                           "labels not an object": json.dumps(dict(MINIMAL, labels=[]))}.items():
            with self.subTest(name):
                result = run(["30"], ready(), project=None, project_text=text)
                self.assertBad(result, "project.json")
                self.assertEqual(result.calls, [])


if __name__ == "__main__":
    unittest.main()
