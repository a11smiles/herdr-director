"""Tests for ../complete-check and ../complete-check.py. Unit tests copy complete-check.py, its wrapper and
qa-gate-check.py (whose helpers it loads) into .process/scripts/ of a fresh temporary checkout beside a synthetic
.process/project.json, a fake qa-gate-check wrapper and a fake gh first on PATH. The fakes answer from a JSON state file
the test writes, and log each call; nothing reaches GitHub or a real repository.
RealBindingTests instead runs the actual nested gate with a temporary local git remote, archive, executable delivery
contract and runner. Only tracker metadata is isolated there; no fake PASS gate is installed.

Usage: python3 -I -B run_complete_check.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(here, "..")
HEAD = "0123456789abcdef0123456789abcdef01234567"
STALE = "fedcba9876543210fedcba9876543210fedcba98"
SLUG = "example-owner/example-repo"
PROJECT = {"name": "synthetic", "owners": {}, "labels": {}, "repository": {"host": "github", "slug": SLUG,
                                                                         "defaultBranch": "trunk"}}
USAGE = "usage: complete-check <task number> <pr number>"
PASSED = "Task #12, PR #7: complete-check passes at " + HEAD
FAKE_GH = r'''
import json, os, sys
state = json.load(open(os.environ["FAKE_STATE"]))
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(["gh"] + sys.argv[1:]) + "\n")
args = sys.argv[1:]
def answer(key):
    if key + "_exit" in state:
        sys.stderr.write(state.get(key + "_error", "fake gh failed") + "\n")
        sys.exit(state[key + "_exit"])
    print(json.dumps(state[key]))
if args[:2] == ["pr", "view"]:
    answer("view")
elif args[:2] == ["issue", "view"]:
    answer("issue")
else:
    sys.exit("fake gh: unexpected %s" % args)
'''
# The fake qa-gate-check logs its arguments and folder, prints FAKE_GATE_OUT and FAKE_GATE_ERR, and exits FAKE_GATE_EXIT.
FAKE_GATE = ('printf "%s\\n" "$PWD" "$@" > "$FAKE_GATE_LOG"\nprintf "%s" "$FAKE_GATE_OUT"\n'
             'printf "%s" "$FAKE_GATE_ERR" >&2\nexit "$FAKE_GATE_EXIT"\n')
GATE_PASSED = "PR #7: every scripted gate line passes at %s\nneeds QA: G3\n" % HEAD


def task(lane_lines=("- Lane: High (it changes a delivery gate).",)):
    return "\n".join(["### Outcome", "", "Something.", "", "### Context", ""] + list(lane_lines))


def pr_body(*qa_lines):
    return "\n".join(["## Summary", "", "Closes #12", "Refs #3", "Lane: High", "Head: " + HEAD, ""] + list(qa_lines))


def reference(number, slug=SLUG):
    owner, name = slug.split("/")
    return {"number": number, "repository": {"owner": {"login": owner}, "name": name}}


REAL_GH = r'''
import json, os, sys
state = json.load(open(os.environ["FAKE_STATE"]))
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as stream:
    stream.write(json.dumps(["gh"] + args) + "\n")
if args[:2] == ["pr", "view"]:
    value = state["view"]
    if "snapshot_views" in state:
        index = state.get("view_index", 0)
        value = state["snapshot_views"][min(index, len(state["snapshot_views"]) - 1)]
        state["view_index"] = index + 1
        with open(os.environ["FAKE_STATE"], "w") as stream:
            json.dump(state, stream)
        with open(os.environ["FAKE_LOG"], "a") as stream:
            stream.write(json.dumps(["snapshot", value]) + "\n")
elif args[:2] == ["issue", "view"]:
    value = state["issues"][args[2]]
    if "snapshot_issues" in state:
        index = state.get("issue_index", 0)
        value = state["snapshot_issues"][min(index, len(state["snapshot_issues"]) - 1)]
        state["issue_index"] = index + 1
        with open(os.environ["FAKE_STATE"], "w") as stream:
            json.dump(state, stream)
elif args[:2] == ["pr", "checks"]:
    value = [{"name": "CodeQL", "bucket": "pass"}]
elif args[:2] == ["pr", "list"]:
    value = [dict(state["view"], number=7, createdAt="2026-01-01T00:00:00Z")]
elif args[:2] == ["api", "graphql"]:
    value = {"data": {"repository": {"pullRequest": {"reviewThreads": {
        "nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}}}
elif args[0] == "api":
    value = []
else:
    sys.exit("unexpected tracker command: " + repr(args))
print(json.dumps(value))
'''


class RealBindingTests(unittest.TestCase):
    """Real wrappers/gate/git/archive/runner; only tracker responses are isolated.

    The synthetic project's delivery check verifies the requested PR and checkout,
    then executes its runner. It is deliberately an executable project contract,
    not a replacement qa-gate-check or a constant successful delivery response.
    """

    def write(self, *args, **kwargs):
        return CompleteCase.write(self, *args, **kwargs)

    def git(self, *args):
        done = subprocess.run(["git", "-C", self.root, *args], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="complete-binding-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "repo")
        self.scripts = os.path.join(self.root, ".process", "scripts")
        os.makedirs(self.scripts)
        self.git("init", "-b", "trunk")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        self.write(os.path.join(self.root, ".process", "project.json"), json.dumps(dict(
            PROJECT, matrix=[{"id": "unit", "command": ["true"]}], gate=[])))
        self.git("add", ".")
        self.git("commit", "-m", "fixture base")
        remote = os.path.join(self.tmp, "origin.git")
        subprocess.run(["git", "clone", "--bare", self.root, remote], capture_output=True, check=True)
        self.git("remote", "add", "origin", remote)
        self.write(os.path.join(self.scripts, "tests", "run_fixture.py"),
                   'import unittest\nclass Test(unittest.TestCase):\n'
                   '    def test_arithmetic(self): self.assertEqual(2 + 2, 4)\n'
                   'if __name__ == "__main__": unittest.main()\n')
        self.git("add", ".")
        self.git("commit", "-m", "fixture runner")
        self.head = self.git("rev-parse", "HEAD")
        self.git("push", "origin", "HEAD:refs/heads/fixture")
        for name in ("complete-check", "complete-check.py", "qa-gate-check", "qa-gate-check.py", "queue-sim.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), os.path.join(self.scripts, name))
        self.write(os.path.join(self.scripts, "delivery-check"),
                   'set -eu\ntest "$1" = 7\ntest "$(git rev-parse HEAD)" = "$FIXTURE_HEAD"\n'
                   'printf "%s\\n" "$PWD" "$@" >> "$DELIVERY_LOG"\n'
                   'python3 -I -B .process/scripts/tests/run_fixture.py\n')
        self.bin = os.path.join(self.tmp, "bin")
        self.write(os.path.join(self.bin, "gh"), "#!%s -I\n%s" % (sys.executable, REAL_GH), 0o755)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.log = os.path.join(self.tmp, "log")
        self.delivery_log = os.path.join(self.tmp, "delivery-log")
        self.state = {"view": {"headRefOid": self.head, "body": self.body(), "baseRefName": "trunk",
                               "headRefName": "issue-17-parent", "mergeable": "MERGEABLE",
                               "closingIssuesReferences": [reference(12)]},
                      "issues": {"12": {"body": "Lane: High"}, "17": {"body": "Lane: Trivial"}}}

    def body(self, closing="Closes #12", qa=True):
        return "\n".join([closing, "Refs #3", "Lane: High", "Head: " + self.head,
                          "| Row | Command | Head | Exit | Summary | Result |",
                          "| --- | --- | --- | --- | --- | --- |",
                          "| unit | test | %s | 0 | passed | PASS |" % self.head,
                          "QA: PASS at " + self.head if qa else ""])

    def run_check(self, number="12"):
        views = self.state.get("snapshot_views", [self.state["view"]])
        nested_head = views[min(1, len(views) - 1)]["headRefOid"]
        self.git("push", "--force", "origin", nested_head + ":refs/pull/7/head")
        state_path = os.path.join(self.tmp, "state.json")
        self.write(state_path, json.dumps(self.state))
        environment = dict(os.environ, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
                           FAKE_STATE=state_path, FAKE_LOG=self.log, FIXTURE_HEAD=self.head,
                           DELIVERY_LOG=self.delivery_log)
        done = subprocess.run(["bash", os.path.join(self.scripts, "complete-check"), number, "7"],
                              capture_output=True, text=True, cwd=self.tmp, env=environment, timeout=30)
        print("CLI %s/7: exit=%s stdout=%r stderr=%r" % (number, done.returncode, done.stdout, done.stderr))
        return done

    def assert_result(self, number, code, text):
        done = self.run_check(number)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        self.assertIn(text, done.stdout + done.stderr)

    def test_literal_high12_trivial17_bypass(self):
        self.state["view"]["body"] = self.body(qa=False)
        self.assert_result("12", 1, "no line QA: PASS")
        self.assert_result("17", 1, "DoC 9: PR #7 closes task #12, not supplied task #17")

    def test_same_lane_pairs_bind_identity_and_execute_nested_gate(self):
        for lane_name in ("Trivial", "Standard", "High"):
            with self.subTest(lane=lane_name):
                self.state["issues"] = {n: {"body": "Lane: " + lane_name} for n in ("12", "17")}
                self.state["view"]["body"] = self.body(qa=lane_name != "Trivial")
                self.assert_result("12", 0, "complete-check passes")
                self.assertTrue(os.path.isfile(self.delivery_log), "real nested delivery was not invoked")
                with open(self.delivery_log) as stream:
                    self.assertIn(self.root + "\n7\n", stream.read())
                self.assert_result("17", 1, "not supplied task #17")

    def test_queued_keyword_forms_and_native_repository_case(self):
        self.state["view"]["closingIssuesReferences"] = [reference(12, SLUG.upper())]
        self.assert_result("12", 0, "complete-check passes")
        self.state["view"].update(baseRefName="queue", closingIssuesReferences=[])
        for closing in ("ClOsEs:\n#12", "FIXED " + SLUG.upper() + "#12",
                        "resolves https://github.com/" + SLUG + "/issues/12"):
            with self.subTest(closing=closing):
                self.state["view"]["body"] = self.body(closing)
                self.assert_result("12", 0, "complete-check passes")
                self.assert_result("17", 1, "not supplied task #17")

    def test_unusable_native_metadata_is_bad_input(self):
        for refs in (None, {}, [reference(12), reference(17)], [reference(12, "foreign/repo")],
                     [{}], [reference(True)], [reference(0)], [reference("12")],
                     [{"number": 12, "repository": {"owner": {}, "name": "example-repo"}}],
                     [{"number": 12, "repository": {"owner": {"login": "example-owner"}}}]):
            with self.subTest(refs=refs):
                self.state["view"]["closingIssuesReferences"] = refs
                self.assert_result("12", 2, "complete-check:")

    def test_unusable_body_selection_is_bad_input(self):
        self.state["view"].update(baseRefName="queue", closingIssuesReferences=[])
        for closing in ("", "Closes #12\nFixes #17", "Closes foreign/repo#12", "Closes #012",
                        "Closes https://github.com/foreign/repo/issues/12", "Closes #" + "1" * 4301):
            with self.subTest(closing=closing):
                self.state["view"]["body"] = self.body(closing)
                self.assert_result("12", 2, "complete-check:")

    def test_native_precedence_and_body_disagreement(self):
        self.state["view"]["closingIssuesReferences"] = [reference(17)]
        self.assert_result("12", 1, "not supplied task #12")
        self.assert_result("17", 1, "DoC 9: GitHub closes #17")

    def test_real_trivial_nested_failure_survives(self):
        self.state["issues"]["12"]["body"] = "Lane: Trivial"
        self.state["view"]["body"] = self.body(qa=False)
        self.state["view"]["mergeable"] = "CONFLICTING"
        self.assert_result("12", 1, "G18: GitHub reports CONFLICTING")

    def test_native_match_cannot_hide_missing_body_or_native_disagreement(self):
        self.state["view"]["body"] = self.body("")
        self.assert_result("12", 1, "G20: the body has 0 closing lines")
        self.state["view"].update(body=self.body(), closingIssuesReferences=[])
        self.assert_result("12", 1, "DoC 9: GitHub closes nothing")

    def test_missing_native_list_is_bad_input(self):
        del self.state["view"]["closingIssuesReferences"]
        self.assert_result("12", 2, "closingIssuesReferences")


class SnapshotTests(unittest.TestCase):
    """Two real commits and the unmodified nested gate; tracker reads model an intervening update."""

    write = RealBindingTests.write
    git = RealBindingTests.git
    body = RealBindingTests.body
    run_check = RealBindingTests.run_check
    assert_result = RealBindingTests.assert_result

    def setUp(self):
        RealBindingTests.setUp(self)
        self.a = dict(self.state["view"])
        self.write(os.path.join(self.root, "revision.txt"), "second commit\n")
        self.git("add", "revision.txt")
        self.git("commit", "-m", "fixture second head")
        self.head = self.git("rev-parse", "HEAD")
        self.git("push", "origin", "HEAD:refs/heads/fixture")
        self.b = dict(self.a, headRefOid=self.head, body=self.body(qa=False))
        self.b_qa = dict(self.b, body=self.body())
        self.assertNotEqual(self.a["headRefOid"], self.b["headRefOid"])

    def test_reviewer_a_to_b_without_qa_and_stable_controls(self):
        self.state["snapshot_views"] = [self.b]
        self.assert_result("12", 1, "no line QA: PASS at " + self.head)
        self.state["snapshot_views"] = [self.b_qa]
        self.assert_result("12", 0, "complete-check passes at " + self.head)
        self.state["snapshot_views"] = [self.a, self.b]
        self.assert_result("12", 1, "snapshot")

    def test_a_to_b_to_a_cannot_hide_the_nested_head(self):
        self.state["snapshot_views"] = [self.a, self.b, self.a]
        self.assert_result("12", 1, "snapshot")

    def test_body_only_qa_removal_refuses(self):
        self.state["snapshot_views"] = [self.b_qa, self.b, self.b]
        self.assert_result("12", 1, "snapshot")

    def test_head_change_after_nested_gate_refuses_even_with_qa(self):
        self.state["snapshot_views"] = [self.a, self.a, self.b_qa]
        self.assert_result("12", 1, "snapshot")

    def test_closing_identity_change_after_gate_refuses(self):
        changed = dict(self.b_qa, closingIssuesReferences=[reference(17)])
        self.state["snapshot_views"] = [self.b_qa, self.b_qa, changed]
        self.assert_result("12", 1, "snapshot")

    def test_task_lane_change_cannot_reuse_trivial_authorization(self):
        self.state["snapshot_views"] = [self.b]
        self.state["snapshot_issues"] = [{"body": "Lane: Trivial"}, {"body": "Lane: High"}]
        self.assert_result("12", 1, "snapshot")


class CompleteCase(unittest.TestCase):
    """A temporary checkout holding .process/scripts/complete-check.py, qa-gate-check.py, a fake qa-gate-check, a
    project.json and a fake gh."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "repo")
        self.scripts = os.path.join(self.root, ".process", "scripts")
        os.makedirs(self.scripts)
        for name in ("complete-check.py", "complete-check", "qa-gate-check.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), os.path.join(self.scripts, name))
        self.write(os.path.join(self.scripts, "qa-gate-check"), FAKE_GATE, 0o755)
        self.project_path = os.path.join(self.root, ".process", "project.json")
        self.write(self.project_path, json.dumps(PROJECT))
        self.bin = os.path.join(self.tmp, "bin")
        self.write(os.path.join(self.bin, "gh"), "#!%s -I\n%s" % (sys.executable, FAKE_GH), 0o755)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.log = os.path.join(self.tmp, "log")
        self.gate_log = os.path.join(self.tmp, "gate-log")
        self.gate = {"FAKE_GATE_OUT": GATE_PASSED, "FAKE_GATE_ERR": "", "FAKE_GATE_EXIT": "0"}
        self.state = {"view": {"headRefOid": HEAD, "body": pr_body("QA: PASS at " + HEAD),
                               "closingIssuesReferences": [reference(12)]}, "issue": {"body": task()}}

    def write(self, path, text, mode=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        if mode:
            os.chmod(path, mode)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def gate_call(self):
        """The fake qa-gate-check's folder and arguments, or None when it didn't run."""
        if not os.path.exists(self.gate_log):
            return None
        with open(self.gate_log) as f:
            return f.read().splitlines()

    def run_check(self, *args, wrapper=False):
        self.write(os.path.join(self.tmp, "state.json"), json.dumps(self.state))
        environment = dict(os.environ, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
                           FAKE_STATE=os.path.join(self.tmp, "state.json"), FAKE_LOG=self.log,
                           FAKE_GATE_LOG=self.gate_log, **self.gate)
        command = ["bash", os.path.join(self.scripts, "complete-check")] if wrapper else \
            [sys.executable, "-I", "-B", os.path.join(self.scripts, "complete-check.py")]
        return subprocess.run(command + list(args or ["12", "7"]), capture_output=True, text=True, env=environment,
                              cwd=self.tmp, timeout=60)

    def assert_fails(self, *lines):
        done = self.run_check()
        self.assertEqual((done.returncode, done.stderr), (1, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), list(lines))

    def assert_passes(self, **kwargs):
        done = self.run_check(**kwargs)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), [PASSED])


class PassingTests(CompleteCase):
    def test_installed_alias_uses_registered_project_for_nested_gate(self):
        release = os.path.join(self.tmp, "release")
        os.makedirs(release)
        shutil.move(self.scripts, os.path.join(release, "scripts"))
        shutil.copy2(os.path.join(SCRIPTS, "train_project.py"), os.path.join(release, "scripts"))
        self.write(os.path.join(release, "release-manifest.json"), "{}")
        alias = os.path.join(self.tmp, "home", ".process")
        os.makedirs(os.path.dirname(alias))
        os.symlink(release, alias)
        self.scripts = os.path.join(alias, "scripts")
        self.gate["PROCESS_PROJECT_ROOT"] = self.root
        self.assert_passes(wrapper=True)
        self.assertEqual(self.gate_call(), [self.root, "7"])

    def test_a_high_task_with_qa_pass_at_the_head_passes(self):
        self.assert_passes(wrapper=True)
        self.assertIn(["gh", "pr", "view", "7", "--repo", SLUG, "--json",
                       "headRefOid,body,closingIssuesReferences"], self.calls())
        self.assertIn(["gh", "issue", "view", "12", "--repo", SLUG, "--json", "body"], self.calls())
        self.assertEqual(self.gate_call(), [self.root, "7"])

    def test_a_standard_task_with_qa_pass_at_the_head_passes(self):
        self.state["issue"]["body"] = task(["Lane: Standard"])
        self.assert_passes()

    def test_a_trivial_task_passes_without_a_qa_line(self):
        self.state["issue"]["body"] = task(["Lane: Trivial"])
        self.state["view"]["body"] = pr_body()
        self.assert_passes()


class GateTests(CompleteCase):
    def test_missing_wrong_or_ambiguous_nested_head_evidence_refuses(self):
        for output in ("", "needs QA: G3\n", GATE_PASSED.replace(HEAD, STALE),
                       GATE_PASSED + GATE_PASSED, GATE_PASSED.replace("PR #7", "PR #8")):
            with self.subTest(output=output):
                self.gate["FAKE_GATE_OUT"] = output
                done = self.run_check()
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("snapshot", done.stdout)

    def test_a_failing_qa_gate_check_fails_and_its_failures_are_passed_on(self):
        self.gate.update(FAKE_GATE_OUT="G18: x doesn't merge\nDoC 9: y\nneeds QA: G3\n",
                         FAKE_GATE_ERR="qa-gate-check: git failed\n", FAKE_GATE_EXIT="1")
        self.assert_fails("qa-gate-check 7 exited 1:", "G18: x doesn't merge", "DoC 9: y", "qa-gate-check: git failed")
        self.state["issue"]["body"] = task(["Lane: Trivial"])
        self.assert_fails("qa-gate-check 7 exited 1:", "G18: x doesn't merge", "DoC 9: y", "qa-gate-check: git failed")
        for code in (2, 130):
            self.gate["FAKE_GATE_EXIT"] = str(code)
            self.assert_fails("qa-gate-check 7 exited %d:" % code, "G18: x doesn't merge", "DoC 9: y",
                              "qa-gate-check: git failed")


class QaLineTests(CompleteCase):
    def test_a_standard_or_high_task_without_a_qa_line_fails(self):
        self.state["view"]["body"] = pr_body("QA: FAIL at " + HEAD, "QA:PASS at " + HEAD, " QA: PASS at " + HEAD,
                                             "QA: PASS at %s " % HEAD, "Not QA: PASS at " + HEAD, "qa: pass at " + HEAD)
        self.assert_fails("DoC 3: the PR body has no line QA: PASS at " + HEAD)
        self.state["issue"]["body"] = task(["* Lane:\tStandard"])
        self.assert_fails("DoC 3: the PR body has no line QA: PASS at " + HEAD)

    def test_a_qa_pass_at_a_short_sha_fails(self):
        self.state["view"]["body"] = pr_body("QA: PASS at " + HEAD[:12])
        self.assert_fails("DoC 3: QA: PASS at %s is a short SHA, not the PR head %s" % (HEAD[:12], HEAD))

    def test_a_qa_pass_at_a_stale_or_other_case_sha_fails(self):
        self.state["view"]["body"] = pr_body("QA: PASS at " + STALE, "QA: PASS at " + HEAD.upper(),
                                             "QA: PASS at " + HEAD)
        self.assert_fails("DoC 3: QA: PASS at %s is not the PR head %s" % (STALE, HEAD),
                          "DoC 3: QA: PASS at %s is not the PR head %s" % (HEAD.upper(), HEAD))


class LaneTests(CompleteCase):
    def test_a_task_without_exactly_one_lane_line_fails(self):
        self.state["issue"]["body"] = task(["Lane High", "- Lane:"])
        self.assert_fails("DoC 3: task #12 has 0 Lane: lines, not 1")
        self.state["issue"]["body"] = task(["Lane: Trivial", "- Lane: Trivial"])
        self.assert_fails("DoC 3: task #12 has 2 Lane: lines, not 1")

    def test_a_lane_word_that_isnt_a_lane_fails(self):
        self.state["issue"]["body"] = task(["Lane: trivial"])
        self.state["view"]["body"] = pr_body()
        self.assert_fails("DoC 3: task #12's lane trivial isn't one of Trivial, Standard, High")
        self.gate.update(FAKE_GATE_OUT="G18: x\n", FAKE_GATE_EXIT="1")
        self.assert_fails("qa-gate-check 7 exited 1:", "G18: x",
                          "DoC 3: task #12's lane trivial isn't one of Trivial, Standard, High")


class BadInputTests(CompleteCase):
    def assert_bad(self, message, *args):
        done = self.run_check(*args)
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertEqual(done.stderr.splitlines(), [message])
        self.assertIsNone(self.gate_call())

    def test_bad_arguments_exit_2(self):
        self.assert_bad(USAGE, "12")
        self.assert_bad(USAGE, "12", "7x")
        self.assert_bad(USAGE, "12", "7", "8")

    def test_no_such_pr_or_task_or_an_unreadable_project_json_exits_2(self):
        self.state["issue_exit"], self.state["issue_error"] = 1, "Could not resolve to an issue"
        self.assert_bad("complete-check: gh issue view 12 exited 1: Could not resolve to an issue")
        self.state["view_exit"], self.state["view_error"] = 1, "no pull requests found"
        self.assert_bad("complete-check: gh pr view 7 exited 1: no pull requests found")
        self.write(self.project_path, "{")
        done = self.run_check()
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertTrue(done.stderr.startswith("complete-check: %s can't be read" % self.project_path), done.stderr)

    def test_a_missing_qa_gate_check_py_exits_2(self):
        path = os.path.join(self.scripts, "qa-gate-check.py")
        os.remove(path)
        self.assert_bad("complete-check: %s can't be loaded: No such file or directory" % path)
        self.assert_bad(USAGE, "12")


if __name__ == "__main__":
    unittest.main()
