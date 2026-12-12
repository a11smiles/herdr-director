"""Tests for ../trunk-check. Each test copies trunk-check, trunk-check.py, review-scope.py, qa-gate-check.py and
set_status.py into a scratch .process/scripts/ beside its own .process/project.json (and the hook library set_status
loads), builds temporary git repositories (a bare origin that holds the pull requests' refs/pull/<n>/head, the author's
clone that makes them, and the clone the script runs in), and runs the wrapper with the fake gh (fake-gh-trunk-check/)
first on PATH and a fixture delivery command, so no test reaches GitHub or any host. The python3 the wrapper runs is this
runner's own interpreter. The data is synthetic: PR #7 in example-org/example-repo. Each TestCase class covers one
criterion of #2355, named in its docstring.

Usage: python3 -I -B run_trunk_check.py
"""
import collections
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
REPO_ROOT = os.path.dirname(os.path.dirname(SCRIPTS))
FAKE_GH = os.path.join(HERE, "fake-gh-trunk-check")
REAL_PROJECT = os.path.join(REPO_ROOT, ".process", "project.json")
REAL_SCHEMA = os.path.join(REPO_ROOT, ".process", "project.schema.json")
SLUG = "example-org/example-repo"
PR = 7
SINCE = "2026-11-16T22:18:00-05:00"
GENERATED = "generated/index.md"
NAMES = ["base", "closing", "merge-main", "no-stack", "generated-files", "checks", "code-scanning", "alerts",
         "threads", "delivery", "head-unchanged"]
LINE = re.compile(r"(\S+) (PASS|FAIL|UNSETTLED): (.+)")
USAGE = "usage: trunk-check <pr> [--task <n> | --queue <queue.json>] [--json]"
Result = collections.namedtuple("Result", "code out err calls")

DELIVERY_FIXTURE = '''import json, os, subprocess, sys
pr, mode, record = sys.argv[1:4]
cwd = os.path.realpath(os.getcwd())
alternates = os.path.exists(os.path.join(cwd, "objects", "info", "alternates"))
with open(record, "a", encoding="utf-8") as f:
    f.write(json.dumps({"pr": pr, "cwd": cwd, "alternates": alternates,
                        "git_env": sorted(n for n in os.environ if n in ("GIT_DIR", "GIT_OBJECT_DIRECTORY"))}) + "\\n")
for _ in range(2):  # the fixture's own gh reads, as the project's delivery check makes its own
    subprocess.run(["gh", "api", "repos/example-org/example-repo/pulls/" + pr], capture_output=True)
if mode == "ok":
    print("exempt (approved https://example.org/c/1): the body has no Lane: line")
    print("exempt (approved https://example.org/c/2): commit abc has no Refs line")
    print("PR #%s: no problem found" % pr)
elif mode == "problems":
    print("exempt (approved https://example.org/c/1): the body has no Lane: line")
    for n in range(1, 8):
        print("problem number %d" % n)
    raise SystemExit(2)
elif mode == "broke":
    print("error: cannot reach the host", file=sys.stderr)
    raise SystemExit(3)
elif mode == "limited":
    print("error: rate limited", file=sys.stderr)
    raise SystemExit(75)
elif mode == "limited3":
    print("delivery-check: gh pr view failed (exit 75): gh gate: refused", file=sys.stderr)
    raise SystemExit(3)
elif mode == "spawn":  # a long-lived child, as the project's delivery check's own gh and git are
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    with open(record + ".child", "w", encoding="utf-8") as f:
        f.write(str(child.pid))
    child.wait()
elif mode == "chatty":
    for n in range(500):
        print("noise line %d" % n)
    raise SystemExit(2)
'''


def run_node(name, conclusion="SUCCESS", status="COMPLETED"):
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion}


def git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


class Fixture:
    """origin.git (bare), author (makes the pull requests) and work (the clone the script runs in)."""

    def __init__(self, root, default="main"):
        self.default = default
        self.origin, self.author, self.work = (os.path.join(root, name) for name in ("origin.git", "author", "work"))
        self.prs = {}
        git(root, "init", "--bare", "-q", "-b", default, self.origin)
        git(self.origin, "config", "uploadpack.allowAnySHA1InWant", "true")
        os.mkdir(self.author)
        git(self.author, "init", "-q", "-b", default)
        for key, value in (("user.name", "t"), ("user.email", "t@example.org"), ("commit.gpgsign", "false")):
            git(self.author, "config", key, value)
        git(self.author, "remote", "add", "origin", self.origin)
        self.commit({"README.txt": "base", ".process/project.json": "{}"})
        git(self.author, "push", "-q", "origin", default)
        git(root, "clone", "-q", self.origin, self.work)

    def commit(self, files, message="c"):
        for name, text in files.items():
            path = os.path.join(self.author, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        git(self.author, "add", "-A")
        git(self.author, "commit", "-q", "-m", message)
        return git(self.author, "rev-parse", "HEAD")

    def pull_request(self, number, *commits, start=None):
        """Branch pr-<number> from `start` (default: the default branch) with one commit per dict of files, pushed and
        published as refs/pull/<number>/head; the SHA of each commit."""
        git(self.author, "checkout", "-q", "-B", "pr-%d" % number, start or self.default)
        shas = [self.commit(files) for files in commits]
        self.publish(number)
        return shas

    def publish(self, number):
        git(self.author, "push", "-q", "-f", "origin", "pr-%d" % number)
        self.prs[number] = git(self.author, "rev-parse", "pr-%d" % number)
        git(self.origin, "update-ref", "refs/pull/%d/head" % number, self.prs[number])

    def advance_default(self, files):
        """The default branch gains `files`."""
        git(self.author, "checkout", "-q", self.default)
        self.commit(files, "main only")
        git(self.author, "push", "-q", "origin", self.default)

    def merge_default(self, number, files):
        """The default branch gains `files` and the pull request merges it, as updating from main does."""
        self.advance_default(files)
        git(self.author, "checkout", "-q", "pr-%d" % number)
        git(self.author, "merge", "-q", "--no-edit", self.default)
        self.publish(number)

    def refs(self):
        return git(self.work, "for-each-ref") + "\n" + git(self.work, "rev-parse", "HEAD")


class TrunkCase(unittest.TestCase):
    """A scratch project, repositories, scenario and fixture delivery command per test, and run_script()."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="trunk-check-test-")
        self.addCleanup(self._dir.cleanup)
        self.root = os.path.realpath(self._dir.name)
        self.scripts = os.path.join(self.root, "proj", ".process", "scripts")
        os.makedirs(self.scripts)
        for name in ("trunk-check", "trunk-check.py", "train-assemble.py", "review-scope.py", "qa-gate-check.py", "set_status.py",
                     "criteria.py", "train_project.py", "gh_process.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), self.scripts)
        shutil.copytree(os.path.join(REPO_ROOT, ".claude", "hooks", "lib"),
                        os.path.join(self.root, "proj", ".claude", "hooks", "lib"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.bin = os.path.join(self.root, "bin")
        os.mkdir(self.bin)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.tmp = os.path.join(self.root, "tmp")
        os.mkdir(self.tmp)
        self.log = os.path.join(self.root, "calls.jsonl")
        self.scenario_file = os.path.join(self.root, "scenario.json")
        self.record = os.path.join(self.root, "delivery.jsonl")
        self.fixture = os.path.join(self.root, "delivery_fixture.py")
        with open(self.fixture, "w", encoding="utf-8") as f:
            f.write(DELIVERY_FIXTURE)
        self.fx = None

    def repository(self, default="main"):
        self.fx = Fixture(self.root, default)
        return self.fx

    def project(self, mode="ok", since=SINCE, generated=None, default="main", delivery=None):
        return {"repository": {"slug": SLUG, "defaultBranch": default},
                "review": {"noStackSince": since,
                           "deliveryCheck": delivery or [sys.executable, self.fixture, "<pr>", mode, self.record]},
                "train": {"generatedFiles": [GENERATED] if generated is None else generated}}

    def write_project(self, project):
        with open(os.path.join(self.root, "proj", ".process", "project.json"), "w", encoding="utf-8") as f:
            f.write(project if isinstance(project, str) else json.dumps(project))

    def scenario(self, **over):
        """Write the fake gh's scenario: PR #7's head and every pull request the fixture published open."""
        data = {"base": self.fx.default, "head": self.fx.prs.get(PR, "0" * 40), "created": "2026-11-20T12:00:00Z",
                "closing": [42], "rollup": True, "contexts": [run_node("Analyze (csharp)"), run_node("build")],
                "main_head": git(self.fx.origin, "rev-parse", self.fx.default),
                "threads": [[True]], "alerts": 0, "fail": {}, "end_head": None,
                "open": [[{"number": n, "head": h} for n, h in sorted(self.fx.prs.items())]]}
        data.update(over)
        with open(self.scenario_file, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return data

    def env(self, extra=None):
        env = dict(os.environ, PATH=os.pathsep.join([FAKE_GH, self.bin, os.environ.get("PATH", "")]),
                   TMPDIR=self.tmp, FAKE_GH_LOG=self.log, FAKE_GH_SCENARIO=self.scenario_file,
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        env.update(extra or {})
        return env

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            lines = [json.loads(line) for line in f if line.strip()]
        os.remove(self.log)
        return lines

    def deliveries(self):
        if not os.path.exists(self.record):
            return []
        with open(self.record, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def run_script(self, args=("7", "--task", "42"), project=None, cwd=None, extra=None, scenario=True):
        """Run the wrapper; a PR made by the fixture and a default scenario are used unless the test set its own."""
        self.write_project(self.project() if project is None else project)
        if scenario is True and not os.path.exists(self.scenario_file):
            self.scenario()
        done = subprocess.run([os.path.join(self.scripts, "trunk-check"), *args], capture_output=True, text=True,
                              cwd=cwd or (self.fx.work if self.fx else self.root), env=self.env(extra))
        return Result(done.returncode, done.stdout, done.stderr, self.calls())

    def standard(self, **override):
        """One clean PR #7 on the default branch and its scenario; the SHAs of its commit."""
        self.repository()
        shas = self.fx.pull_request(PR, {"feature.txt": "x"})
        self.scenario(**override)
        return shas

    def lines(self, result, code=None):
        """The result's lines by name; asserts the exit code first (`code`, when given)."""
        if code is not None:
            self.assertEqual(result.code, code, "stdout: %s\nstderr: %s" % (result.out, result.err))
        found = {}
        for text in result.out.splitlines():
            match = LINE.fullmatch(text)
            if match:
                found[match.group(1)] = (match.group(2), match.group(3))
        return found

    def assertLine(self, result, name, status, contains="", code=None):
        found = self.lines(result, code)
        self.assertIn(name, found, "no %s line in:\n%s\n%s" % (name, result.out, result.err))
        self.assertEqual(found[name][0], status, "%s: %s" % (name, found[name][1]))
        self.assertIn(contains, found[name][1])


class TestLines(TrunkCase):
    """Criterion 1: the eleven lines, in order, each PASS, FAIL or UNSETTLED with its evidence."""

    def test_a_clean_pr_passes_every_line_in_order(self):
        self.standard()
        result = self.run_script()
        self.assertEqual(result.code, 0, result.out + result.err)
        names = [LINE.fullmatch(text).group(1) for text in result.out.splitlines()[:-1]]
        self.assertEqual(names, NAMES)
        found = self.lines(result)
        self.assertEqual(set(status for status, _ in found.values()), {"PASS"})
        self.assertEqual((found["base"][1], found["closing"][1], found["merge-main"][1]),
                         ("base is main", "closes #42 (--task)", "clean onto origin/main"))
        self.assertIn("head %s at start and end" % self.fx.prs[PR][:12], found["head-unchanged"][1])
        self.assertRegex(result.out.splitlines()[-1],
                         r"trunk-check #7 %s: 11 PASS, 0 FAIL, 0 UNSETTLED; details \S+" % self.fx.prs[PR][:12])

    def test_base_other_than_the_default_branch_fails(self):
        self.standard(base="develop")
        self.assertLine(self.run_script(), "base", "FAIL", "develop", 2)

    def test_closing_names_the_task_or_fails_or_is_unsettled_without_one(self):
        self.standard(closing=[41, 43])
        self.assertLine(self.run_script(), "closing", "FAIL", "#41", 2)
        self.assertLine(self.run_script(("7", "--task", "43")), "closing", "PASS", "closes #43 (--task)")
        self.assertLine(self.run_script(("7",)), "closing", "UNSETTLED", "no task: pass --task <n> or --queue", 4)

    def queue_file(self, items):
        path = os.path.join(self.root, "queue.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(items if isinstance(items, str) else json.dumps({"items": items, "summary": {}}))
        return path

    def test_the_queue_file_names_the_task_of_the_one_item_for_the_pr(self):
        self.standard(closing=[42, 43])
        path = self.queue_file([{"issue": 43, "pr": 7}, {"issue": 50, "pr": 9}, {"issue": 51, "pr": None}])
        self.assertLine(self.run_script(("7", "--queue", path)), "closing", "PASS", "closes #43 (queue)")
        path = self.queue_file([{"issue": 50, "pr": 7}])
        self.assertLine(self.run_script(("7", "--queue", path)), "closing", "FAIL", "closes #42, #43, not #50 (queue)", 2)

    def test_a_queue_without_the_pr_or_with_it_twice_is_unsettled(self):
        self.standard()
        path = self.queue_file([{"issue": 50, "pr": 9}])
        self.assertLine(self.run_script(("7", "--queue", path)), "closing", "UNSETTLED", "PR #7 is not in %s" % path, 4)
        path = self.queue_file([{"issue": 42, "pr": 7}, {"issue": 43, "pr": 7}])
        self.assertLine(self.run_script(("7", "--queue", path)), "closing", "UNSETTLED", "PR #7 is in %s 2 times" % path, 4)

    def test_a_queue_file_that_cant_be_read_or_is_the_wrong_shape_is_exit_1(self):
        self.standard()
        for content in ("{not json", '{"items": 3}', '{"items": [{"pr": 7}]}', '{"items": [{"issue": "x", "pr": 7}]}',
                        '{"rows": []}'):
            result = self.run_script(("7", "--queue", self.queue_file(content)))
            self.assertEqual((result.code, result.out, result.calls), (1, "", []), content)
            self.assertIn("queue.json", result.err)
        result = self.run_script(("7", "--queue", os.path.join(self.root, "missing.json")))
        self.assertEqual((result.code, result.calls), (1, []))

    def test_merge_main_conflict_fails_and_lists_five_paths_then_a_count(self):
        self.repository()
        names = ["c%d.txt" % n for n in range(7)]
        self.fx.pull_request(PR, {name: "pr" for name in names})
        self.fx.advance_default({name: "main" for name in names})
        self.scenario()
        result = self.run_script()
        self.assertLine(result, "merge-main", "FAIL", "c0.txt", 2)
        evidence = self.lines(result)["merge-main"][1]
        self.assertIn("c4.txt", evidence)
        self.assertNotIn("c5.txt", evidence)
        self.assertIn("+2 more", evidence)
        found = re.search(r"details (\S+)", result.out)
        self.assertIsNotNone(found, result.out)
        listed = found.group(1)
        with open(os.path.join(os.path.dirname(listed), "conflicts.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read().split(), names)

    def test_merge_main_replays_only_the_head_and_main_never_another_pr(self):
        self.repository()
        self.fx.pull_request(PR, {"shared.txt": "seven"})
        self.fx.pull_request(8, {"shared.txt": "eight"})
        self.scenario()
        self.assertLine(self.run_script(), "merge-main", "PASS", "clean onto origin/main", 0)

    def test_no_stack_fails_naming_the_other_pr_and_five_shared_commits_then_a_count(self):
        self.repository()
        first = self.fx.pull_request(8, *[{"s%d.txt" % n: "x"} for n in range(7)])
        self.fx.pull_request(PR, {"mine.txt": "x"}, start="pr-8")
        self.scenario()
        result = self.run_script()
        self.assertLine(result, "no-stack", "FAIL", "#8", 2)
        evidence = self.lines(result)["no-stack"][1]
        for sha in first[-5:]:
            self.assertIn(sha[:12], evidence)
        self.assertNotIn(first[0][:12], evidence)
        self.assertIn("+2 more", evidence)

    def test_no_stack_is_not_asked_of_a_pr_created_at_or_before_the_since_time(self):
        self.repository()
        self.fx.pull_request(8, {"s.txt": "x"})
        self.fx.pull_request(PR, {"mine.txt": "x"}, start="pr-8")
        for created in ("2026-11-16T20:00:00Z", "2026-11-17T03:18:00Z"):
            self.scenario(created=created)
            self.assertLine(self.run_script(), "no-stack", "PASS", "before")
        self.scenario(created="2026-11-17T03:18:01Z")
        self.assertLine(self.run_script(), "no-stack", "FAIL", "#8")

    def test_no_stack_passes_when_no_other_pr_shares_a_commit(self):
        self.repository()
        self.fx.pull_request(8, {"s.txt": "x"})
        self.fx.pull_request(PR, {"mine.txt": "x"})
        self.scenario()
        self.assertLine(self.run_script(), "no-stack", "PASS", "no commit is shared", 0)

    def test_generated_files_fail_when_the_pr_edits_one(self):
        self.repository()
        self.fx.pull_request(PR, {GENERATED: "edited"})
        self.scenario()
        self.assertLine(self.run_script(), "generated-files", "FAIL", GENERATED, 2)

    def test_generated_files_ignore_a_file_that_only_arrived_by_merging_main(self):
        self.repository()
        self.fx.pull_request(PR, {"feature.txt": "x"})
        self.fx.merge_default(PR, {GENERATED: "main's edit"})
        self.scenario()
        for entry in (GENERATED, {"path": GENERATED, "command": ["never-run"]}):
            with self.subTest(entry=entry):
                self.assertLine(self.run_script(project=self.project(generated=[entry])),
                                "generated-files", "PASS", "none of 1 train-generated files", 0)

    def test_checks_fail_on_a_failing_check_and_are_unsettled_while_pending_never_fail(self):
        self.standard(contexts=[run_node("Analyze (csharp)"), run_node("build", "FAILURE")])
        self.assertLine(self.run_script(), "checks", "FAIL", "build", 2)
        self.scenario(contexts=[run_node("Analyze (csharp)"), run_node("build", None, "IN_PROGRESS")])
        result = self.run_script()
        self.assertLine(result, "checks", "UNSETTLED", "pending", 4)
        self.assertEqual([n for n, (s, _) in self.lines(result).items() if s == "FAIL"], [])

    def test_a_skipped_or_neutral_check_passes_and_no_checks_at_all_fails(self):
        self.standard(contexts=[run_node("Analyze (csharp)"), run_node("a", "SKIPPED"), run_node("b", "NEUTRAL")])
        self.assertLine(self.run_script(), "checks", "PASS", "3 checks pass or are skipped", 0)
        self.scenario(contexts=[run_node("Analyze (csharp)"), run_node("a", "CANCELLED")])
        self.assertLine(self.run_script(), "checks", "FAIL", "check a is cancel", 2)
        self.scenario(contexts=[], rollup=False)
        result = self.run_script()
        self.assertLine(result, "checks", "FAIL", "no checks")
        self.assertLine(result, "code-scanning", "UNSETTLED", "no code-scanning check")

    def test_a_head_with_no_code_scanning_check_is_unsettled_never_pass(self):
        self.standard(contexts=[run_node("build")])
        result = self.run_script()
        self.assertLine(result, "code-scanning", "UNSETTLED",
                        "no code-scanning check; the project's documented exception may apply", 4)

    def test_code_scanning_fails_when_not_a_pass_and_is_unsettled_while_pending(self):
        self.standard(contexts=[run_node("CodeQL", "SKIPPED"), run_node("build")])
        self.assertLine(self.run_script(), "code-scanning", "FAIL", "CodeQL", 2)
        self.scenario(contexts=[run_node("CodeQL", None, "QUEUED"), run_node("build")])
        self.assertLine(self.run_script(), "code-scanning", "UNSETTLED", "pending", 4)

    def test_status_contexts_count_as_checks(self):
        self.standard(contexts=[run_node("CodeQL"), {"__typename": "StatusContext", "context": "ci", "state": "ERROR"}])
        self.assertLine(self.run_script(), "checks", "FAIL", "ci", 2)
        self.scenario(contexts=[run_node("CodeQL"), {"__typename": "StatusContext", "context": "ci", "state": "PENDING"}])
        self.assertLine(self.run_script(), "checks", "UNSETTLED", "pending", 4)

    def test_open_code_scanning_alerts_fail(self):
        self.standard(alerts=2)
        self.assertLine(self.run_script(), "alerts", "FAIL", "2", 2)

    def test_alerts_over_two_pages_are_counted_from_one_paginated_invocation(self):
        self.standard(alerts=120)
        result = self.run_script()
        self.assertLine(result, "alerts", "FAIL", "120 code-scanning alerts", 2)
        alerts = [c for c in result.calls if "code-scanning/alerts" in " ".join(c)]
        self.assertEqual(len(alerts), 1)
        self.assertIn("--paginate", alerts[0])
        self.assertIn("per_page=100", " ".join(alerts[0]))
        self.assertIn("numbers 0, 1, 2, 3, 4, +115 more in alerts.txt", self.lines(result)["alerts"][1])

    def test_closing_issues_and_checks_are_read_to_their_last_page(self):
        self.standard(closing=list(range(100, 250)),
                      contexts=[run_node("Analyze (csharp)")] + [run_node("c%d" % n) for n in range(248)]
                      + [run_node("late", "FAILURE")])
        result = self.run_script(("7", "--task", "249"))
        self.assertLine(result, "closing", "PASS", "#249")
        self.assertLine(result, "checks", "FAIL", "check late is fail", 2)
        self.assertEqual(len([c for c in result.calls if "reviewThreads" in " ".join(c)]), 3)

    def test_unresolved_threads_fail_on_any_page(self):
        self.standard(threads=[[True], [True, False]])
        result = self.run_script()
        self.assertLine(result, "threads", "FAIL", "1", 2)
        self.assertEqual(len([c for c in result.calls if "reviewThreads" in " ".join(c)]), 2)

    def test_delivery_exit_0_passes_and_counts_the_exempt_lines(self):
        self.standard()
        result = self.run_script()
        self.assertLine(result, "delivery", "PASS", "2 exempt", 0)

    def test_delivery_exit_2_fails_quoting_each_non_exempt_line_up_to_five_then_a_count(self):
        self.standard()
        result = self.run_script(project=self.project("problems"))
        self.assertLine(result, "delivery", "FAIL", "problem number 1", 2)
        evidence = self.lines(result)["delivery"][1]
        self.assertIn("problem number 5", evidence)
        self.assertNotIn("problem number 6", evidence)
        self.assertNotIn("exempt (approved", evidence)
        self.assertIn("+2 more", evidence)
        self.assertRegex(evidence, r"delivery\.log")

    def test_delivery_other_exit_is_unsettled_and_the_run_exits_3(self):
        self.standard()
        result = self.run_script(project=self.project("broke"))
        self.assertLine(result, "delivery", "UNSETTLED", "exit 3", 3)

    def test_delivery_runs_in_the_scratch_repository_with_the_pr_number_filled(self):
        self.standard()
        self.run_script()
        record = self.deliveries()
        self.assertEqual([r["pr"] for r in record], ["7"])
        self.assertEqual(os.path.dirname(record[0]["cwd"]), self.tmp)
        self.assertTrue(os.path.basename(record[0]["cwd"]).startswith("trunk-check-"))
        self.assertTrue(record[0]["alternates"])

    def test_a_moved_head_makes_every_line_unsettled_naming_both_heads(self):
        self.standard(end_head="b" * 40)
        result = self.run_script()
        found = self.lines(result, 4)
        self.assertEqual(sorted(found), sorted(NAMES))
        self.assertEqual(set(status for status, _ in found.values()), {"UNSETTLED"})
        self.assertTrue(all("head moved during the check" in text for name, (_, text) in found.items()
                            if name != "head-unchanged"))
        self.assertIn("head moved: %s -> %s" % (self.fx.prs[PR][:12], "b" * 12), found["head-unchanged"][1])
        self.assertIn("b" * 12, found["head-unchanged"][1])
        self.assertIn(self.fx.prs[PR][:12], found["head-unchanged"][1])


class TestGeneratedResolvers(TrunkCase):
    """The assembler's resolver objects coexist with the legacy list of protected exact paths."""

    def test_command_resolvers_protect_matching_files_without_running_commands(self):
        self.repository()
        self.fx.pull_request(PR, {GENERATED: "edited"})
        self.scenario()
        marker = os.path.join(self.root, "resolver-was-run")
        command = [sys.executable, "-c", "open(%r, 'w').close()" % marker]
        for pattern in (GENERATED, "generated/*.md"):
            with self.subTest(pattern=pattern):
                result = self.run_script(project=self.project(generated=[{"path": pattern, "command": command}]))
                self.assertLine(result, "generated-files", "FAIL", GENERATED, 2)
                self.assertFalse(os.path.exists(marker))

    def test_history_resolvers_leave_authored_files_editable(self):
        self.repository()
        self.fx.pull_request(PR, {"docs/ADR-1.md": "## Change history\n| new row |\n"})
        self.scenario()
        entries = [{"path": GENERATED, "command": ["never-run"]},
                   {"path": "docs/ADR-*.md", "keepBothRows": "## Change history"}]
        self.assertLine(self.run_script(project=self.project(generated=entries)),
                        "generated-files", "PASS", "none of 1 train-generated files", 0)
        self.assertLine(self.run_script(project=self.project(generated=entries[1:])),
                        "generated-files", "PASS", "none of 0 train-generated files", 0)

    def test_legacy_paths_stay_exact_when_mixed_with_resolvers(self):
        self.repository()
        self.fx.pull_request(PR, {GENERATED: "edited"})
        self.scenario()
        resolver = {"path": "other/*.md", "command": ["never-run"]}
        self.assertLine(self.run_script(project=self.project(generated=[GENERATED, resolver])),
                        "generated-files", "FAIL", GENERATED, 2)
        self.assertLine(self.run_script(project=self.project(generated=["generated/*.md", resolver])),
                        "generated-files", "PASS", "none of 2 train-generated files", 0)

    def test_malformed_resolvers_fail_before_github_reads(self):
        for entry in ({"command": ["generate"]}, {"path": ""}, {"path": GENERATED},
                      {"path": GENERATED, "command": []}, {"path": GENERATED, "command": "generate"},
                      {"path": GENERATED, "command": [""]}, {"path": GENERATED, "keepBothRows": ""},
                      {"path": GENERATED, "keepBothRows": []},
                      {"path": GENERATED, "command": ["generate"], "keepBothRows": "## History"},
                      {"path": GENERATED, "command": ["generate"], "unknown": True}):
            with self.subTest(entry=entry):
                result = self.run_script(project=self.project(generated=[entry]), scenario=False)
                self.assertEqual((result.code, result.out, result.calls), (1, "", []))
                self.assertIn("train.generatedFiles", result.err)


class TestExitCodes(TrunkCase):
    """Criteria 2 and 9: 0, 1, 2, 3, 4, 75 and 130."""

    def test_the_docstring_says_the_reviewer_sets_nothing_on_exit_4(self):
        with open(os.path.join(SCRIPTS, "trunk-check.py"), encoding="utf-8") as f:
            self.assertIn("the reviewer sets nothing on 4", f.read())

    def test_bad_arguments_print_the_usage_line_and_exit_1(self):
        self.standard()
        for args in ((), ("0",), ("abc",), ("7", "8"), ("7", "--task"), ("7", "--task", "x"), ("7", "--task", "0"),
                     ("7", "--task", "5", "--task", "6"), ("7", "--json", "--json"), ("7", "--bogus"),
                     ("7", "--task", "5", "--queue", "q.json"), ("7", "--queue")):
            result = self.run_script(args)
            self.assertEqual((result.code, result.out, result.calls), (1, "", []), args)
            self.assertEqual(result.err.strip(), USAGE, args)

    def test_an_unreadable_project_or_a_missing_repository_is_exit_1_naming_the_key(self):
        self.standard()
        self.assertEqual(self.run_script(project="{not json").code, 1)
        project = self.project()
        del project["repository"]["slug"]
        result = self.run_script(project=project)
        self.assertEqual(result.code, 1)
        self.assertIn("repository.slug", result.err)

    def test_a_present_but_malformed_new_key_is_exit_1_naming_it(self):
        self.standard()
        cases = (("review.noStackSince", lambda p: p["review"].update(noStackSince="yesterday")),
                 ("review.noStackSince", lambda p: p["review"].update(noStackSince="2026-11-16T22:18:00")),
                 ("train.generatedFiles", lambda p: p["train"].update(generatedFiles="wiki/x.md")),
                 ("train.generatedFiles", lambda p: p["train"].update(generatedFiles=[3])),
                 ("review.deliveryCheck", lambda p: p["review"].update(deliveryCheck="bash")),
                 ("review.deliveryCheck", lambda p: p["review"].update(deliveryCheck=[])))
        for key, damage in cases:
            project = self.project()
            damage(project)
            result = self.run_script(project=project)
            self.assertEqual((result.code, result.out, result.calls), (1, "", []), key)
            self.assertIn(key, result.err)

    def test_a_failed_gh_call_is_exit_3_with_one_line(self):
        self.standard(fail={"read": "error"})
        result = self.run_script()
        self.assertEqual(result.code, 3)
        self.assertEqual(len(result.err.strip().splitlines()), 1)
        self.assertNotIn("Traceback", result.err)

    def test_gh_output_that_isnt_json_is_exit_3_one_line(self):
        self.standard()
        for step in ("read", "alerts", "end"):
            self.scenario(fail={step: "notjson"})
            self.assertThreeOneLine(self.run_script(), step)

    def test_gh_json_of_the_wrong_shape_is_exit_3_one_line(self):
        self.standard()
        for step, shape in (("read", "nodata"), ("read", "nopr"), ("read", "badhead"), ("read", "nodes"),
                            ("read", "nocursor"), ("alerts", "object"), ("end", "nodata"), ("end", "nopr")):
            self.scenario(fail={step: shape})
            self.assertThreeOneLine(self.run_script(), "%s %s" % (step, shape))

    def assertThreeOneLine(self, result, what):
        self.assertEqual(result.code, 3, "%s: %s%s" % (what, result.out, result.err))
        self.assertEqual(len(result.err.strip().splitlines()), 1, what)
        self.assertNotIn("Traceback", result.err)

    def test_a_git_failure_is_exit_3(self):
        self.standard()
        git(self.fx.origin, "update-ref", "-d", "refs/pull/%d/head" % PR)
        self.assertThreeOneLine(self.run_script(), "git")

    def checkpoint(self):
        return os.path.join(self.tmp, "process", "trunk-check", "checkpoint-%d.json" % PR)

    def rerun_log(self, result):
        """run.log of the run `result` printed its details for; empty when it wrote none."""
        found = re.search(r"details (\S+)", result.out)
        self.assertIsNotNone(found, result.out)
        path = os.path.join(os.path.dirname(found.group(1)), "run.log")
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read()

    def interrupted_run(self, **change):
        """A run that a rate limit on the alerts read stops, with `change` to the repository or project made after it
        and the rerun's result; the checkpoint the first run left is checked on the way."""
        self.standard(fail={"alerts": "ratelimit"})
        result = self.run_script(("7", "--task", "42"))
        self.assertEqual(result.code, 75, result.out + result.err)
        with open(self.checkpoint(), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(sorted(saved["results"]), ["generated-files", "merge-main"])
        self.assertEqual(saved["key"]["task"], 42)
        self.assertEqual(len(self.deliveries()), 1)
        if "advance" in change:
            self.fx.advance_default({"later.txt": "x"})
        self.scenario()
        return self.run_script(change.get("args", ("7", "--task", "42")), project=change.get("project"))

    def test_a_rate_limit_writes_a_checkpoint_and_a_rerun_with_identical_inputs_reuses_it(self):
        result = self.interrupted_run()
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertIn("resumed merge-main, generated-files from %s" % self.checkpoint(), self.rerun_log(result))
        self.assertEqual(len(self.deliveries()), 2, "delivery is read again on every run")
        self.assertEqual(sorted(self.lines(result)), sorted(NAMES))
        self.assertFalse(os.path.exists(self.checkpoint()))

    def test_a_rerun_after_the_default_branch_moved_recomputes(self):
        result = self.interrupted_run(advance=True)
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertNotIn("resumed", self.rerun_log(result))

    def test_a_rerun_after_project_json_changed_recomputes(self):
        result = self.interrupted_run(project=self.project(generated=[GENERATED, "other/file.md"]))
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertNotIn("resumed", self.rerun_log(result))

    def test_a_rerun_with_another_task_recomputes(self):
        result = self.interrupted_run(args=("7", "--task", "43"))
        self.assertNotIn("resumed", self.rerun_log(result))

    def test_a_rerun_after_the_head_moved_recomputes(self):
        self.standard(fail={"end": "exit75"})
        self.assertEqual(self.run_script().code, 75)
        self.fx.pull_request(PR, {"more.txt": "x"})
        self.scenario()
        result = self.run_script()
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertNotIn("resumed", self.rerun_log(result))

    def test_a_checkpoint_that_does_not_parse_is_discarded_never_trusted(self):
        self.standard()
        os.makedirs(os.path.dirname(self.checkpoint()))
        with open(self.checkpoint(), "w", encoding="utf-8") as f:
            f.write('{"key": ')
        result = self.run_script()
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertNotIn("resumed", self.rerun_log(result))
        self.assertFalse(os.path.exists(self.checkpoint()))

    def test_the_gate_refusal_exit_75_also_ends_with_75(self):
        self.standard(fail={"read": "exit75"})
        self.assertEqual(self.run_script().code, 75)
        self.scenario(fail={"end": "ratelimit"})
        self.assertEqual(self.run_script().code, 75)

    def test_a_delivery_rate_limit_is_exit_75_with_a_checkpoint_apart_from_exit_3(self):
        self.standard()
        for mode in ("limited", "limited3"):
            result = self.run_script(project=self.project(mode))
            self.assertEqual(result.code, 75, "%s: %s%s" % (mode, result.out, result.err))
            self.assertTrue(os.path.isfile(self.checkpoint()), mode)
            os.remove(self.checkpoint())
        self.assertEqual(self.run_script(project=self.project("broke")).code, 3)
        self.assertFalse(os.path.exists(self.checkpoint()))

    def test_a_rate_limit_inside_the_real_delivery_checker_is_exit_75(self):
        with open(REAL_PROJECT, encoding="utf-8") as f:
            real = json.load(f).get("review", {}).get("deliveryCheck")
        self.assertEqual(real, ["bash", ".claude/scripts/delivery-check.sh", "<pr>"])
        self.standard(fail={"delivery-read": "exit75"})
        command = [os.path.join(REPO_ROOT, real[1]) if word == real[1] else word for word in real]
        result = self.run_script(project=self.project(delivery=command))
        self.assertEqual(result.code, 75, result.out + result.err)
        self.assertTrue(os.path.isfile(self.checkpoint()))

    def test_two_simultaneous_runs_of_one_pr_and_head_get_folders_of_their_own(self):
        self.standard()
        self.write_project(self.project())
        runs = [subprocess.Popen([os.path.join(self.scripts, "trunk-check"), "7", "--task", "42"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=self.fx.work,
                                 env=self.env()) for _ in range(2)]
        outputs = [run.communicate(timeout=120) for run in runs]
        self.assertEqual([run.returncode for run in runs], [0, 0], outputs)
        found = [re.search(r"details (\S+)", out) for out, _ in outputs]
        self.assertNotIn(None, found, outputs)
        self.assertEqual(len(set(os.path.dirname(match.group(1)) for match in found)), 2)

    def started_run(self, sleeping):
        """A run stopped at `sleeping`'s gh call; the process, once that call has been made."""
        self.standard(sleep=sleeping)
        self.write_project(self.project())
        process = subprocess.Popen([os.path.join(self.scripts, "trunk-check"), "7", "--task", "42"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=self.fx.work,
                                   env=self.env())
        deadline = time.time() + 60
        while time.time() < deadline and process.poll() is None and not (
                os.path.exists(self.log) and len(self.calls_peek()) >= 5):
            time.sleep(0.1)
        time.sleep(0.3)
        return process

    def test_sigint_and_sigterm_exit_130_with_one_line_and_remove_what_the_run_made(self):
        for turn, number in enumerate((signal.SIGINT, signal.SIGTERM)):
            if turn:
                self.setUp()  # a fresh scratch project and repositories for the second signal
            process = self.started_run("end")
            before = self.fx.refs()
            process.send_signal(number)
            out, err = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 130, out + err)
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertNotIn("Traceback", err)
            self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith("trunk-check-")], [])
            folders = os.path.join(self.tmp, "process", "trunk-check")
            self.assertEqual(os.listdir(folders) if os.path.isdir(folders) else [], [])
            self.assertEqual(self.fx.refs(), before)

    def calls_peek(self):
        with open(self.log, encoding="utf-8") as f:
            return [line for line in f if line.strip()]


class TestScratch(TrunkCase):
    """Criterion 3: merges run in a scratch repository under TMPDIR that borrows the checkout's objects; nothing is
    changed or pushed."""

    def test_the_scratch_repository_borrows_the_objects_and_is_removed_after_every_exit(self):
        self.standard()
        for project, code in ((self.project(), 0), (self.project("problems"), 2), (self.project("broke"), 3),
                              (self.project("limited"), 75)):
            self.assertEqual(self.run_script(project=project).code, code)
            self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith("trunk-check-")], [])
        self.scenario(contexts=[run_node("Analyze (csharp)"), run_node("build", None, "QUEUED")])
        self.assertEqual(self.run_script().code, 4)
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith("trunk-check-")], [])
        self.assertEqual(len(self.deliveries()), 5)
        self.assertTrue(all(r["alternates"] for r in self.deliveries()))

    def test_the_checkouts_refs_and_the_origins_are_byte_identical_after_every_exit_with_a_stale_default(self):
        self.repository()
        self.fx.pull_request(PR, {"feature.txt": "x"})
        self.fx.advance_default({"main.txt": "x"})  # the clone's origin/main stays behind origin's main
        self.scenario()
        before = (self.fx.refs(), git(self.fx.origin, "for-each-ref"))
        for project, change, code in ((self.project(), {}, 0), (self.project("problems"), {}, 2),
                                      (self.project("broke"), {}, 3), (self.project(), {"fail": {"end": "exit75"}}, 75),
                                      (self.project(), {"contexts": [run_node("CodeQL", None, "QUEUED")]}, 4)):
            self.scenario(**change)
            result = self.run_script(project=project)
            self.assertEqual(result.code, code, result.out + result.err)
            self.assertEqual((self.fx.refs(), git(self.fx.origin, "for-each-ref")), before, code)
        self.assertTrue(self.deliveries())


class TestDefinition(TrunkCase):
    """Criterion 4: the docstring is the one definition, and the wrapper is the extensionless entry point."""

    def docstring(self):
        with open(os.path.join(SCRIPTS, "trunk-check.py"), encoding="utf-8") as f:
            text = f.read()
        return text.split('"""')[1] if text.startswith('"""') else ""

    def test_the_docstring_names_the_usage_every_line_and_every_exit_code(self):
        doc = self.docstring()
        self.assertIn("Usage: " + USAGE[len("usage: "):], doc)
        for name in NAMES:
            self.assertIn(name, doc)
        for word in ("PASS", "FAIL", "UNSETTLED", "exit", "75", "130", "$TMPDIR/process/trunk-check/"):
            self.assertIn(word, doc)

    def test_the_wrapper_is_an_executable_bash_exec_of_the_python_file(self):
        path = os.path.join(SCRIPTS, "trunk-check")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(text.startswith("#!/usr/bin/env bash\n"))
        self.assertIn('exec python3 -I -B "$(dirname "$0")/trunk-check.py" "$@"', text)
        self.assertTrue(os.access(path, os.X_OK))


class TestProjectValues(TrunkCase):
    """Criterion 5: every project value comes from project.json, and each new key is in the schema."""

    def test_another_default_branch_since_time_generated_file_and_delivery_command_are_followed(self):
        self.repository("trunk")
        self.fx.pull_request(PR, {"other/gen.md": "x"})
        self.scenario(base="trunk")
        project = self.project(since="2030-01-01T00:00:00+00:00", generated=["other/gen.md"], default="trunk")
        result = self.run_script(project=project)
        self.assertLine(result, "base", "PASS", "trunk")
        self.assertLine(result, "generated-files", "FAIL", "other/gen.md")
        self.assertLine(result, "no-stack", "PASS", "before")
        self.assertLine(result, "merge-main", "PASS", "trunk")

    def test_the_slug_is_read_from_project_json(self):
        self.standard()
        project = self.project()
        project["repository"]["slug"] = "other-org/other-repo"
        result = self.run_script(project=project)
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertTrue(any("owner=other-org" in c and "name=other-repo" in c for c in
                            [" ".join(call) for call in result.calls if "reviewThreads" in " ".join(call)]))

    def test_the_script_names_no_project_value(self):
        with open(os.path.join(SCRIPTS, "trunk-check.py"), encoding="utf-8") as f:
            text = f.read()
        for word in ("wiki/decisions", "claude/scripts", "delivery-check.sh", "2026-11-16", "refs/heads/main"):
            self.assertNotIn(word, text)
        for key in ("noStackSince", "generatedFiles", "deliveryCheck", "defaultBranch"):
            self.assertIn(key, text)

    def test_the_schema_has_each_new_key_as_optional_with_a_description(self):
        with open(REAL_SCHEMA, encoding="utf-8") as f:
            schema = json.load(f)["properties"]
        for section, key in (("review", "noStackSince"), ("review", "deliveryCheck"), ("train", "generatedFiles")):
            entry = schema[section]["properties"].get(key)
            self.assertIsNotNone(entry, "%s.%s" % (section, key))
            self.assertTrue(entry.get("description"), key)
            self.assertNotIn(key, schema[section].get("required", []))


class TestOptIn(TrunkCase):
    """Criterion 6: a project.json without this task's keys prints one line naming the key and exits 0."""

    def test_each_missing_key_is_named_and_nothing_is_called(self):
        keys = (("review.noStackSince", lambda p: p["review"].pop("noStackSince")),
                ("train.generatedFiles", lambda p: p["train"].pop("generatedFiles")),
                ("review.deliveryCheck", lambda p: p["review"].pop("deliveryCheck")))
        for key, remove in keys:
            project = self.project()
            remove(project)
            result = self.run_script(project=project, cwd=self.root, scenario=False)
            self.assertEqual((result.code, result.out.splitlines(), result.err, result.calls),
                             (0, ["trunk-check: project.json has no %s; the capability is off." % key], "", []), key)

    def test_a_minimal_project_names_the_first_missing_key(self):
        minimal = {"repository": {"slug": SLUG, "defaultBranch": "main"}}
        result = self.run_script(project=minimal, cwd=self.root, scenario=False)
        self.assertEqual((result.code, result.out.strip()),
                         (0, "trunk-check: project.json has no review.noStackSince; the capability is off."))


class TestGitHubUse(TrunkCase):
    """Criterion 7: gh only through set_status.gh, batched reads, a counted maximum of calls, no `gh project`."""

    def own(self, calls):
        """trunk-check's own gh invocations: the delivery check's reads are counted apart."""
        return [call for call in calls if call[:2] == ["api", "graphql"] or "code-scanning/alerts" in " ".join(call)]

    def test_a_small_run_makes_three_invocations_of_its_own_and_the_delivery_checks_two(self):
        self.standard()
        result = self.run_script()
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertEqual([call[:2] for call in result.calls[:1]], [["api", "graphql"]])
        self.assertEqual(len(self.own(result.calls)), 3)
        self.assertEqual(len(result.calls), 5)
        self.assertTrue(all(call[0] == "api" for call in result.calls))

    def test_two_extra_pages_make_five_invocations_of_its_own(self):
        self.repository()
        self.fx.pull_request(PR, {"f.txt": "x"})
        self.scenario(threads=[[True] * 100, [True] * 50],
                      contexts=[run_node("Analyze (csharp)")] + [run_node("c%d" % n) for n in range(249)])
        result = self.run_script()
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertEqual(len(self.own(result.calls)), 5)

    def test_a_next_page_of_open_prs_is_one_more_invocation(self):
        self.repository()
        self.fx.pull_request(PR, {"f.txt": "x"})
        self.fx.pull_request(8, {"g.txt": "x"})
        self.scenario(open=[[{"number": 7, "head": self.fx.prs[7]}], [{"number": 8, "head": self.fx.prs[8]}]])
        self.assertEqual(len(self.own(self.run_script().calls)), 4)

    def test_the_real_delivery_checker_reads_the_task_and_its_parent(self):
        with open(REAL_PROJECT, encoding="utf-8") as f:
            project = json.load(f)
        real = project["review"].get("deliveryCheck")
        self.assertIsNotNone(real, "this project's review.deliveryCheck")
        self.standard(delivery_slug=project["repository"]["slug"])
        command = [os.path.join(REPO_ROOT, word) if word == real[1] else word for word in real]
        result = self.run_script(project=self.project(delivery=command))
        self.assertEqual(len(self.own(result.calls)), 3, result.out + result.err)
        issue_path = "repos/" + project["repository"]["slug"] + "/issues/"
        for number in ("42", "40"):
            self.assertEqual(result.calls.count(["api", issue_path + number]), 1)
        self.assertEqual(len(result.calls), 8, result.out + result.err + "\n" + "\n".join(
            " ".join(call)[:100] for call in result.calls))

    def test_the_docstring_states_the_most_calls(self):
        with open(os.path.join(SCRIPTS, "trunk-check.py"), encoding="utf-8") as f:
            text = f.read()
        self.assertRegex(text, r"at most 3 \+ R")

    def test_the_g19_rules_are_imported_from_qa_gate_check_not_copied(self):
        self.standard(alerts=1, threads=[[False]], contexts=[run_node("CodeQL"), run_node("build", "FAILURE")])
        path = os.path.join(self.scripts, "qa-gate-check.py")
        with open(path, "a", encoding="utf-8") as f:
            f.write('\n\ndef alert_problems(alerts):\n    return ["G19: SENTINEL-ALERTS"]\n'
                    '\n\ndef thread_problems(threads):\n    return ["G19: SENTINEL-THREADS"]\n')
        result = self.run_script()
        self.assertLine(result, "alerts", "FAIL", "SENTINEL-ALERTS")
        self.assertLine(result, "threads", "FAIL", "SENTINEL-THREADS")
        with open(os.path.join(SCRIPTS, "trunk-check.py"), encoding="utf-8") as f:
            self.assertNotIn("SCANNING = re.compile", f.read())


class TestOutput(TrunkCase):
    """Criterion 8: at most 40 stdout lines, detail in files whose paths are printed, never a whole log."""

    def test_stdout_is_at_most_forty_lines_and_never_the_delivery_log(self):
        self.standard()
        self.fx.pull_request(8, *[{"s%d.txt" % n: "x"} for n in range(8)])
        names = ["c%d.txt" % n for n in range(50)]
        self.fx.pull_request(PR, {name: "pr" for name in names}, start="pr-8")
        self.fx.advance_default({name: "main" for name in names})
        self.scenario()
        result = self.run_script(project=self.project("chatty"))
        self.assertEqual(result.code, 2, result.out + result.err)
        self.assertLessEqual(len(result.out.splitlines()), 40)
        for raw in ("noise line 5", "noise line 499", "c6.txt", "c49.txt"):
            self.assertNotIn(raw, result.out)
        self.assertIn("+45 more", self.lines(result)["merge-main"][1])
        self.assertIn("+3 more", self.lines(result)["no-stack"][1])
        log = re.search(r"\(log (\S*delivery\.log)\)", result.out)
        self.assertIsNotNone(log, result.out)
        self.assertTrue(os.path.isfile(log.group(1)))

    def test_the_detail_file_and_the_delivery_log_are_in_the_run_folder_under_tmpdir(self):
        self.standard()
        result = self.run_script(project=self.project("chatty"))
        found = re.search(r"details (\S+)", result.out)
        self.assertIsNotNone(found, result.out)
        details = found.group(1)
        self.assertTrue(details.startswith(os.path.join(self.tmp, "process", "trunk-check") + os.sep), details)
        self.assertEqual(os.path.basename(details), "trunk.json")
        with open(os.path.join(os.path.dirname(details), "delivery.log"), encoding="utf-8") as f:
            self.assertIn("noise line 499", f.read())
        with open(details, encoding="utf-8") as f:
            document = json.load(f)
        self.assertEqual([line["name"] for line in document["lines"]], NAMES)

    def test_json_prints_the_one_line_document_instead(self):
        self.standard()
        result = self.run_script(("7", "--task", "42", "--json"))
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertEqual(len(result.out.strip().splitlines()), 1)
        document = json.loads(result.out)
        self.assertEqual([line["name"] for line in document["lines"]], NAMES)
        self.assertEqual(document.get("pr"), PR)
        self.assertEqual(document.get("head"), self.fx.prs[PR])


MOVER = '''#!%(python)s
import os, re, subprocess, sys
REAL, AUTHOR, FLAG = %(real)r, %(author)r, %(flag)r
args = sys.argv[1:]
if args[:1] == ["fetch"] and any(re.fullmatch(r"[0-9a-f]{40}", word) for word in args) and not os.path.exists(FLAG):
    open(FLAG, "w").close()  # the fetch that names the head by SHA is the second one: main moves just before it
    for step in (["checkout", "-q", "main"], ["add", "-A"], ["commit", "-q", "-m", "late"], ["push", "-q", "origin", "main"]):
        if step[0] == "add":
            open(os.path.join(AUTHOR, "late.txt"), "w").write("late")
        subprocess.run([REAL, "-C", AUTHOR, *step], check=True, capture_output=True)
os.execv(REAL, [REAL] + args)
'''


class TestCopilotFindings(TrunkCase):
    """Copilot's four findings on PR #2511: one base for every line (criteria 1.3 to 1.5, 7), an unchanged cursor is
    exit 3 (criterion 9), the full evidence in --json and trunk.json (criterion 8), a moved head is UNSETTLED (1.8)."""

    def test_a_default_branch_that_moves_during_the_check_makes_the_base_lines_unsettled(self):
        self.repository()
        self.fx.pull_request(PR, {"feature.txt": "x"})
        self.scenario()
        with open(os.path.join(self.bin, "git"), "w", encoding="utf-8") as f:
            f.write(MOVER % {"python": sys.executable, "real": shutil.which("git"), "author": self.fx.author,
                             "flag": os.path.join(self.root, "moved")})
        os.chmod(os.path.join(self.bin, "git"), 0o755)
        result = self.run_script()
        self.assertTrue(os.path.exists(os.path.join(self.root, "moved")), "main never moved: " + result.err)
        found = self.lines(result, 4)
        for name in ("merge-main", "no-stack", "generated-files"):
            self.assertEqual(found[name][0], "UNSETTLED", name)
            self.assertIn("default branch moved during the check", found[name][1])
        self.assertEqual([n for n, (s, _) in found.items() if s != "PASS" and n not in (
            "merge-main", "no-stack", "generated-files")], [])

    def test_a_next_page_that_repeats_its_cursor_is_exit_3_after_two_reads(self):
        self.standard(fail={"read": "samecursor"}, threads=[[True]] * 12)
        result = self.run_script()
        self.assertEqual(result.code, 3, result.out + result.err)
        self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)
        self.assertEqual(len([c for c in result.calls if "reviewThreads" in " ".join(c)]), 2)

    def test_a_review_thread_cursor_repeated_after_another_is_exit_3_before_it_is_requested_again(self):
        self.standard(fail={"read": "cyclecursor"})
        result = self.run_script()
        self.assertEqual(result.code, 3, result.out + result.err)
        self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)
        self.assertIn("threads cursor tA twice", result.err)
        reads = [c for c in result.calls if "reviewThreads" in " ".join(c)]
        self.assertEqual([[w for w in c if w.startswith("threads=")] for c in reads],
                         [[], ["threads=tA"], ["threads=tB"]])

    def test_json_and_trunk_json_keep_every_pr_number_and_sha_while_stdout_stays_short(self):
        self.repository()
        first = self.fx.pull_request(8, *[{"s%d.txt" % n: "x"} for n in range(7)])
        for number in range(9, 15):
            self.fx.pull_request(number, {"o%d.txt" % number: "x"}, start="pr-8")
        self.fx.pull_request(PR, {"mine.txt": "x"}, start="pr-8")
        self.scenario()
        result = self.run_script(("7", "--task", "42", "--json"))
        document = json.loads(result.out)
        with open(document["details"], encoding="utf-8") as f:
            saved = json.load(f)
        for lines in (document["lines"], saved["lines"]):
            evidence = {row["name"]: row["evidence"] for row in lines}["no-stack"]
            for number in range(8, 15):
                self.assertIn("#%d " % number, evidence)
            for sha in first:
                self.assertIn(sha[:12], evidence)
        text = self.lines(self.run_script(), 2)["no-stack"][1]
        self.assertLessEqual(len(text), 400)
        self.assertIn("+2 more", text)

    def test_a_head_force_pushed_before_the_fetch_makes_every_line_unsettled_never_exit_3(self):
        self.repository()
        old = self.fx.pull_request(PR, {"feature.txt": "x"})[0]
        self.scenario()
        git(self.fx.author, "commit", "-q", "--amend", "-m", "rewritten")
        self.fx.publish(PR)
        result = self.run_script()
        found = self.lines(result, 4)
        self.assertEqual(sorted(found), sorted(NAMES))
        self.assertEqual(set(status for status, _ in found.values()), {"UNSETTLED"})
        self.assertIn("head moved during the check", found["merge-main"][1])
        self.assertIn(old[:12], found["head-unchanged"][1])
        self.assertIn(self.fx.prs[PR][:12], found["head-unchanged"][1])

    def test_another_prs_force_pushed_head_makes_no_stack_unsettled_naming_it_never_exit_3(self):
        self.repository()
        self.fx.pull_request(8, {"s.txt": "x"})
        self.fx.pull_request(PR, {"mine.txt": "x"})
        self.scenario()
        git(self.fx.author, "checkout", "-q", "pr-8")
        git(self.fx.author, "commit", "-q", "--amend", "-m", "rewritten")
        self.fx.publish(8)
        found = self.lines(self.run_script(), 4)
        self.assertEqual(found["no-stack"][0], "UNSETTLED")
        self.assertIn("#8", found["no-stack"][1])
        self.assertEqual(found["merge-main"][0], "PASS")


class TestCopilotReviewTwo(TrunkCase):
    """Copilot's second review of PR #2511: an interrupt ends the delivery check's whole process group before the scratch
    repository goes (criteria 3 and 9), and a moved head is exit 4 even when delivery failed (criteria 1.8 and 2)."""

    def test_sigterm_ends_the_delivery_checks_child_and_removes_the_scratch_repository(self):
        self.standard()
        self.write_project(self.project("spawn"))
        pid_file = self.record + ".child"
        process = subprocess.Popen([os.path.join(self.scripts, "trunk-check"), "7", "--task", "42"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=self.fx.work,
                                   env=self.env())
        deadline = time.time() + 90
        while time.time() < deadline and process.poll() is None and not os.path.exists(pid_file):
            time.sleep(0.1)
        self.assertTrue(os.path.exists(pid_file), "the delivery check never started its child")
        time.sleep(0.3)
        with open(pid_file, encoding="utf-8") as f:
            child = int(f.read())

        def reap():
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass  # the child has already exited, as it should have
        self.addCleanup(reap)
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 130, out + err)
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith("trunk-check-")], [])
        alive = True
        for _ in range(50):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.1)
        self.assertFalse(alive, "the delivery check's child outlived trunk-check")

    def test_a_delivery_timeout_ends_the_delivery_checks_child_and_removes_the_scratch_repository(self):
        self.standard()
        path = os.path.join(self.scripts, "trunk-check.py")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("DELIVERY_TIMEOUT = 900", text)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text.replace("DELIVERY_TIMEOUT = 900", "DELIVERY_TIMEOUT = 3"))  # this test's own copy only
        result = self.run_script(project=self.project("spawn"))
        self.assertEqual(result.code, 3, result.out + result.err)
        self.assertEqual(self.lines(result)["delivery"][0], "UNSETTLED")
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith("trunk-check-")], [])
        with open(self.record + ".child", encoding="utf-8") as f:
            child = int(f.read())

        def reap():
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass  # the child has already exited, as it should have
        self.addCleanup(reap)
        alive = True
        for _ in range(50):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.1)
        self.assertFalse(alive, "the delivery check's child outlived the timeout")

    def test_a_moved_head_is_exit_4_with_every_line_unsettled_even_when_delivery_failed(self):
        self.standard(end_head="b" * 40)
        result = self.run_script(project=self.project("broke"))
        found = self.lines(result, 4)
        self.assertEqual(set(status for status, _ in found.values()), {"UNSETTLED"})
        self.assertEqual(sorted(found), sorted(NAMES))


class TestCopilotReviewThree(TrunkCase):
    """Copilot's third review of PR #2511: git's local environment variables never reach the scratch git, own_paths or
    the delivery check (criterion 3), and a hasNextPage that isn't a boolean is the wrong shape (criterion 9)."""

    def listing(self, folder):
        found = []
        for base, _, names in os.walk(folder):
            found += [os.path.join(base, name) for name in names]
        return sorted(found)

    def test_an_exported_git_dir_and_object_directory_leave_the_checkout_untouched(self):
        self.standard()
        self.fx.advance_default({"later.txt": "x"})
        self.scenario()
        git_dir = os.path.join(self.fx.work, ".git")
        with open(os.path.join(git_dir, "config"), encoding="utf-8") as f:
            config = f.read()
        before = (self.fx.refs(), self.listing(os.path.join(git_dir, "objects")))
        result = self.run_script(extra={"GIT_DIR": git_dir, "GIT_OBJECT_DIRECTORY": os.path.join(git_dir, "objects")})
        self.assertEqual(result.code, 0, result.out + result.err)
        with open(os.path.join(git_dir, "config"), encoding="utf-8") as f:
            self.assertEqual(f.read(), config)
        self.assertEqual((self.fx.refs(), self.listing(os.path.join(git_dir, "objects"))), before)
        self.assertEqual([r["git_env"] for r in self.deliveries()], [[]])

    def test_a_has_next_page_that_is_not_a_boolean_is_exit_3_before_any_page_is_decided(self):
        self.standard(fail={"read": "stringnext"})
        result = self.run_script()
        self.assertEqual(result.code, 3, result.out + result.err)
        self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)
        self.assertEqual(len([c for c in result.calls if "reviewThreads" in " ".join(c)]), 1)


class TestPortability(unittest.TestCase):
    """Criterion 12: no portability term in the new or changed kit files outside project.json and project/."""

    FILES = (".process/scripts/trunk-check", ".process/scripts/trunk-check.py",
             ".process/scripts/tests/run_trunk_check.py", ".process/scripts/tests/fake-gh-trunk-check/gh",
             ".process/scripts/tests/fake-gh-trunk-check/fake_gh.py", ".process/scripts/qa-gate-check.py")

    def test_no_term_appears_and_this_projects_values_are_in_project_json(self):
        with open(REAL_PROJECT, encoding="utf-8") as f:
            project = json.load(f)
        self.assertEqual(project["review"].get("noStackSince"), SINCE)
        self.assertEqual([entry["path"] for entry in project["train"]["generatedFiles"] if "command" in entry],
                         ["wiki/decisions/Decisions.md"])
        self.assertEqual(project["review"].get("deliveryCheck"), ["bash", ".claude/scripts/delivery-check.sh", "<pr>"])
        terms = project["portability"]["terms"]
        for name in self.FILES:
            with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as f:
                text = f.read().lower()
            for term in terms:
                self.assertNotIn(term.lower(), text, "%s names %s" % (name, term))


if __name__ == "__main__":
    unittest.main(verbosity=1, testRunner=unittest.TextTestRunner(stream=sys.stdout))
