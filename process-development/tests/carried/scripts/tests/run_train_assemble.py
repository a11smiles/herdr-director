"""Tests for ../train-assemble. Each test copies train-assemble, train-assemble.py and the scripts and modules it loads
(set_status.py with its hook library, train-record.py, the delivery check) into a scratch repository's .process/ and
.claude/, and runs it with the fake gh (fake-gh-train-assemble/) first on PATH and TMPDIR in the scratch folder, so no
test calls GitHub or leaves files behind. The scratch folder also holds a bare origin, which the repository's `origin`
remote names by its local path, and a work clone in which the test builds each PR's commits and publishes them as
refs/pull/<n>/head, with GIT_ALLOW_PROTOCOL=file so git stays local. The data is synthetic: example/repo, the default
branch trunk, the project example-org #7, the Ready status `Approved` set by reviewer-bot, the Status field `Stage`.
The expected texts are literals or built here, never from the script. `--source <folder>` names a folder holding the
train-assemble.py to copy instead of the real one (how the mutants are planted).

Usage: python3 -I -B run_train_assemble.py [--source <folder>] [unittest options]
"""
import ast
import copy
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import attribution_fixtures as fx  # noqa: E402
import run_train_record as trr  # noqa: E402  (its schema evaluator only)

SCRIPTS = fx.SCRIPTS
PROCESS = trr.PROCESS
REPO = PROCESS
SOURCE = SCRIPTS  # the folder whose train-assemble.py is copied; `--source <folder>` replaces it
FAKE_GH = os.path.join(HERE, "fake-gh-train-assemble")
SLUG = "example/repo"
TRAIN = "train/2026-11-20-1330"
AT = "2026-11-20T17:00:00Z"
READY = "Approved"
ADR = "wiki/decisions/ADR-0001-First.md"
DECISIONS = "wiki/decisions/Decisions.md"
ONE, TWO = {DECISIONS: "| one |\n"}, {DECISIONS: "| two |\n"}  # two PRs' table rows in the generated index
OFF = "train-assemble: project.json has no train.%s; train assembly is off."
GENERATED = [
    {"path": DECISIONS, "command": ["python3", "-I", "-B", "tools/regen.py"]},
    {"path": "wiki/decisions/ADR-*.md", "keepBothRows": "## Change history"}]
PROJECT = {
    "repository": {"slug": SLUG, "defaultBranch": "trunk"},
    "tracker": {"owner": "example-org", "number": 7, "statusField": "Stage",
                "statuses": [{"name": "Todo", "setBy": ["lead"]}, {"name": READY, "setBy": ["reviewer-bot"]},
                             {"name": "Rejected", "setBy": ["reviewer-bot"]}]},
    "codex": {"reviewer": "reviewer-bot"},
    "train": {"branchPrefix": "train/", "promotions": ["01:30", "13:30"], "timeZone": "America/New_York",
              "generatedFiles": GENERATED, "exemptionCheck": ".claude/scripts/delivery_check.py"}}
BASE_FILES = {
    "a.txt": "base\n", "b.txt": "base\n", ".process/project.json": json.dumps({"productOwnerLogin": "owner-login"}),
    DECISIONS: "# Decisions\n\nbase index\n",
    ADR: "# ADR-0001\n\nContext text.\n\n## Change history\n\n"
         "| Date and time | Change | Justification | Decided by (quote) | Status |\n|---|---|---|---|---|\n"
         "| 2026-01-01 | first | reason | quote | accepted |\n",
    "tools/regen.py": "open('wiki/decisions/Decisions.md', 'w').write('regenerated\\n')\n",
    "tools/fail.py": "import sys\nsys.exit(1)\n",
    "tools/noisy.py": "for n in range(500):\n    print('noise line %d' % n)\n"
                      "open('wiki/decisions/Decisions.md', 'w').write('regenerated\\n')\n",
    "tools/slow.py": "import sys, time\nopen(sys.argv[1], 'w').write('x')\ntime.sleep(30)\n"}
INTERPRETERS = [sys.executable]
SHOWN = 200


def row(text):
    return "| 2026-02-0%s | %s | reason | quote | accepted |\n" % (text[-1], text)


def marker(head, verdict=READY):
    return "<!-- review-verdict head=%s verdict=%s at=2026-11-20T10:30:00Z -->" % (head, verdict)


def issue(number, status=READY, project=7, owner="example-org", updated="2026-11-20T10:00:00Z", comments=()):
    return {"number": number, "comments": {"nodes": [{"body": body} for body in comments]},
            "projectItems": {"nodes": [{"project": {"number": project, "owner": {"login": owner}},
                                        "fieldValueByName": {"name": status, "updatedAt": updated}}]}}


def node(number, head, created, state="OPEN", draft=False, base="trunk", files=(), comments=(), issues=None,
         committed="2026-11-20T09:00:00Z"):
    """A pull request as the fake gh serves it (the shape of the query's reply); `comments` are (url, body, login).
    `files` are served the way `files(first: 100)` serves them, the first 100 paths only: a script that takes a PR's
    paths from the read misses the rest, and one that takes them from git doesn't."""
    if issues is None:
        issues = [issue(number + 100, comments=[marker(head)])]
    return {"number": number, "state": state, "createdAt": created, "isDraft": draft, "baseRefName": base,
            "headRefName": "issue-%d-work" % number, "headRefOid": head,
            "commits": {"nodes": [{"commit": {"committedDate": committed}}]},
            "files": {"nodes": [{"path": path} for path in list(files)[:100]]},
            "comments": {"nodes": [{"url": url, "body": body, "author": {"login": login} if login else None}
                                   for url, body, login in comments]},
            "closingIssuesReferences": {"nodes": issues}}


def created(number):
    return "2026-11-20T%02d:00:00Z" % (number % 24)


def exemption(entries, link=True, quote=True):
    parts = ["### Product-owner delivery exemption", ""]
    if quote:
        parts += ['"exempt it", received by 10:00:00 EST', ""]
    if link:
        parts += ["https://example.com/decision", ""]
    return "\n".join(parts + ["```"] + entries + ["```"])


def block(record):
    return "<!-- train-record v1\n%s\n-->" % json.dumps(record, indent=2, ensure_ascii=False).replace(">", "\\u003e")


def project_with(**train):
    project = copy.deepcopy(PROJECT)
    project["train"].update(train)
    return project


class Result:
    def __init__(self, done, calls):
        self.rc, self.out, self.err, self.calls = done.returncode, done.stdout, done.stderr, calls

    @property
    def lines(self):
        return self.out.splitlines()

    @property
    def data(self):
        try:
            return json.loads(self.out)
        except ValueError:
            raise AssertionError("the output isn't one JSON object: %r %r" % (self.out[:200], self.err[:200]))


class Base(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="train-assemble-")
        self.root = os.path.realpath(self.scratch.name)
        self.home, self.tmp = os.path.join(self.root, "home"), os.path.join(self.root, "tmp")
        self.origin, self.work = os.path.join(self.root, "origin.git"), os.path.join(self.root, "work")
        self.repo = os.path.join(self.root, "repo")
        self.state_file, self.log_file = os.path.join(self.root, "state.json"), os.path.join(self.root, "calls.log")
        os.makedirs(self.tmp)
        os.makedirs(self.home)
        self.env = fx.environment(self.home, {"TMPDIR": self.tmp, "FAKE_GH_STATE": self.state_file,
                                              "FAKE_GH_LOG": self.log_file, "GIT_ALLOW_PROTOCOL": "file"},
                                  path_first=[FAKE_GH])
        self.state = {"prs": [], "train": []}
        self.push_state()
        self.build_origin()
        self.install(PROJECT)

    def tearDown(self):
        self.scratch.cleanup()

    def fresh(self):
        """A new scratch world for the next case of a loop."""
        self.tearDown()
        self.setUp()

    # ---- git ----

    def git(self, repo, *args):
        return fx.git(repo, self.env, *args).stdout.strip()

    def build_origin(self):
        self.git(self.root, "init", "-q", "--bare", "--initial-branch=trunk", self.origin)
        for path in (self.work, self.repo):
            self.git(self.root, "init", "-q", "--initial-branch=trunk", path)
            self.git(path, "remote", "add", "origin", self.origin)
        self.write(self.work, BASE_FILES)
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "-q", "-m", "base")
        self.git(self.work, "push", "-q", "origin", "trunk")

    def write(self, repo, files):
        for path, text in files.items():
            full = os.path.join(repo, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8", newline="") as f:
                f.write(text)

    def pr(self, number, files, parent="trunk"):
        """Commit `files` on a new branch from `parent` in the work clone and publish it as refs/pull/<n>/head; the
        commit's SHA."""
        self.git(self.work, "checkout", "-q", "-B", "pr-%d" % number, parent)
        self.write(self.work, files)
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "-q", "-m", "work of #%d" % number)
        sha = self.git(self.work, "rev-parse", "HEAD")
        self.git(self.work, "push", "-q", "-f", "origin", "%s:refs/pull/%d/head" % (sha, number))
        return sha

    def advance_trunk(self, files):
        self.git(self.work, "checkout", "-q", "trunk")
        self.write(self.work, files)
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "-q", "-m", "trunk moves")
        self.git(self.work, "push", "-q", "origin", "trunk")
        return self.git(self.work, "rev-parse", "HEAD")

    def refs(self):
        return self.git(self.origin, "for-each-ref", "--format=%(refname) %(objectname)")

    # ---- the scratch repository and the fake gh ----

    def install(self, project):
        scripts = os.path.join(self.repo, ".process", "scripts")
        claude = os.path.join(self.repo, ".claude", "scripts")
        os.makedirs(scripts, exist_ok=True)
        os.makedirs(claude, exist_ok=True)
        source = SOURCE
        for name in ("train-assemble", "gh_process.py", "train_project.py", "train-record.py", "train_record_block.py",
                     "train-record"):
            shutil.copy2(os.path.join(SCRIPTS, name), scripts)
        shutil.copy2(os.path.join(source, "train-assemble.py"), scripts)
        shutil.copy2(os.path.join(PROCESS, "delivery_check.py"), claude)
        with open(os.path.join(self.repo, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump(project, f)
        self.script = os.path.join(scripts, "train-assemble")

    def push_state(self):
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(self.state, f)

    def serve(self, prs, **extra):
        self.state.update(prs=prs, **extra)
        self.push_state()

    def train_pr(self, body="", draft=True, record=None, number=50):
        self.state["train"] = [{"number": number, "isDraft": draft, "body": block(record) if record else body,
                                "headRefOid": "0" * 40}]
        self.push_state()

    def calls(self):
        if not os.path.exists(self.log_file):
            return []
        with open(self.log_file, encoding="utf-8") as f:
            return [json.loads(line)["argv"] for line in f]

    # ---- running ----

    def run_script(self, *args, defaults=True, timeout=120):
        if not os.path.exists(self.script):
            self.fail("%s doesn't exist" % self.script)
        extra = []
        if defaults and "--at" not in args:
            extra += ["--at", AT]
        if defaults and "--train" not in args:
            extra += ["--train", TRAIN]
        try:
            done = subprocess.run([self.script, *args, *extra], env=self.env, capture_output=True, text=True,
                                  cwd=self.repo, timeout=timeout)
        except subprocess.TimeoutExpired:
            self.fail("the script was still running after %d seconds" % timeout)
        return Result(done, self.calls())

    def assembled(self, *args, expect=0):
        """The --json product of a run that ends with exit code `expect`."""
        done = self.run_script("--json", *args)
        self.assertEqual(done.rc, expect, done.out + done.err)
        self.assertEqual(done.err, "")
        return done.data

    def run_folders(self):
        folder = os.path.join(self.tmp, "process", "train-assemble")
        return [name for name in (os.listdir(folder) if os.path.isdir(folder) else [])
                if os.path.isdir(os.path.join(folder, name))]

    def state_files(self):
        folder = os.path.join(self.tmp, "process", "train-assemble")
        return [name for name in (os.listdir(folder) if os.path.isdir(folder) else []) if name.startswith("state-")]

    def git_log(self, data):
        with open(os.path.join(data["folder"], "git.log"), encoding="utf-8") as f:
            return f.read()

    def merges(self, data):
        return [line for line in self.git_log(data).splitlines() if line.startswith("$ git -c merge.conflictStyle")]

    def prs(self, data, key="included"):
        return [item["pr"] for item in data[key]]

    def publish(self, data, number=50, mutate=None):
        """Push the run's train branch to origin and make the train PR's description hold the run's record."""
        clone = os.path.join(data["folder"], "clone")
        self.git(clone, "push", "-q", "-f", self.origin, "%s:refs/heads/%s" % (data["train"], data["train"]))
        with open(data["record"], encoding="utf-8") as f:
            record = json.load(f)
        if mutate:
            mutate(record)
        self.train_pr(record=record, number=number)
        return record

    def trio(self):
        shas = {n: self.pr(n, {"f%d.txt" % n: "work %d\n" % n}) for n in (1, 2, 3)}
        self.serve([node(n, shas[n], created(n)) for n in (1, 2, 3)])
        return shas


class TrainName(Base):
    """Criterion 1: the next promotion after the clock, in the zone, or --train."""

    def name(self, at):
        done = self.run_script("--json", "--at", at, defaults=False)
        self.assertEqual(done.rc, 0, done.out)
        return done.data["train"]

    def test_the_next_promotion_after_the_clock_is_named_in_the_zone(self):
        self.assertEqual(self.name("2026-11-20T18:29:00Z"), "train/2026-11-20-1330")  # 13:29 EST
        self.assertEqual(self.name("2026-11-20T04:00:00Z"), "train/2026-11-20-0130")  # 23:00 EST the day before

    def test_a_promotion_at_exactly_the_clock_is_not_after_it(self):
        self.assertEqual(self.name("2026-11-20T18:30:00Z"), "train/2026-11-21-0130")  # 13:30 EST: the next is tomorrow's

    def test_late_evening_names_tomorrows_first_promotion(self):
        self.assertEqual(self.name("2026-11-21T04:59:00Z"), "train/2026-11-21-0130")  # 23:59 EST on the 20th

    def test_the_name_follows_the_zones_clock_across_a_daylight_saving_change(self):
        self.assertEqual(self.name("2026-03-08T06:29:00Z"), "train/2026-03-08-0130")  # 01:29 EST, the change is at 02:00
        self.assertEqual(self.name("2026-03-08T06:30:00Z"), "train/2026-03-08-1330")  # 13:30 EDT is 17:30Z
        self.assertEqual(self.name("2026-11-01T05:30:00Z"), "train/2026-11-01-1330")  # 01:30 EDT exactly, then 13:30 EST

    def test_the_train_option_overrides_the_clock(self):
        done = self.run_script("--json", "--train", "train/custom-name")
        self.assertEqual(done.rc, 0, done.out)
        self.assertEqual(done.data["train"], "train/custom-name")

    def test_a_train_name_that_is_not_a_branch_name_under_the_prefix_is_refused(self):
        for name in ("train/a..b", "other/2026-11-20-1330", "train/a b", "", "train/x.lock"):
            with self.subTest(name):
                done = self.run_script("--train", name)
                self.assertEqual(done.rc, 1, done.out)
                self.assertTrue(done.lines[0].startswith("train-assemble: bad argument: --train"), done.out)
        self.assertEqual(self.calls(), [])

    def test_a_clock_that_is_not_iso_8601_utc_is_refused(self):
        for text in ("2026-11-20", "2026-11-20T17:00:00", "2026-11-20 17:00:00Z", "2026-13-20T17:00:00Z", "now"):
            with self.subTest(text):
                done = self.run_script("--at", text, defaults=False)
                self.assertEqual(done.rc, 1, done.out)
                self.assertIn("--at isn't YYYY-MM-DDTHH:MM:SSZ", done.out)
        self.assertEqual(self.calls(), [])


class UnderTest(Base):
    """Criterion 2: a train PR that is no longer a draft is left alone unless --operator."""

    def test_a_train_pr_that_is_not_a_draft_changes_nothing_and_exits_2(self):
        self.trio()
        self.train_pr(draft=False)
        done = self.run_script()
        self.assertEqual(done.rc, 2, done.out)
        self.assertEqual(done.lines, ["train-assemble: train %s is under test (#50 is not a draft); nothing changed"
                                      % TRAIN])
        self.assertEqual(self.run_folders(), [])
        self.assertEqual(len(done.calls), 1)

    def test_operator_continues_on_a_train_that_is_under_test(self):
        self.trio()
        self.train_pr(draft=False)
        data = self.assembled("--operator")
        self.assertEqual(self.prs(data), [1, 2, 3])

    def test_a_draft_train_pr_continues(self):
        self.trio()
        self.train_pr(draft=True)
        self.assertEqual(self.prs(self.assembled()), [1, 2, 3])


class Which(Base):
    """Criterion 3: the PRs, their order, the head since Ready and the delivery exemptions."""

    def test_the_prs_are_merged_in_createdat_order_whatever_the_reply_order(self):
        shas = {n: self.pr(n, {"f%d.txt" % n: "x\n"}) for n in (1, 2, 3)}
        self.serve([node(1, shas[1], "2026-11-20T12:00:00Z"), node(2, shas[2], "2026-11-20T09:00:00Z"),
                    node(3, shas[3], "2026-11-20T10:00:00Z")])
        self.assertEqual(self.prs(self.assembled()), [2, 3, 1])

    def test_equal_creation_times_are_ordered_by_number(self):
        shas = {n: self.pr(n, {"f%d.txt" % n: "x\n"}) for n in (4, 5)}
        self.serve([node(5, shas[5], "2026-11-20T09:00:00Z"), node(4, shas[4], "2026-11-20T09:00:00Z")])
        self.assertEqual(self.prs(self.assembled()), [4, 5])

    def test_prs_that_are_not_open_non_draft_into_the_default_branch_with_a_ready_closing_issue_are_left_out(self):
        good = self.pr(9, {"f9.txt": "x\n"})
        self.serve([
            node(2, "2" * 40, created(2), draft=True), node(3, "3" * 40, created(3), base="other"),
            node(4, "4" * 40, created(4), state="CLOSED"),
            node(5, "5" * 40, created(5), issues=[issue(105, status="Todo")]),
            node(6, "6" * 40, created(6), issues=[issue(106, project=99)]),
            node(7, "7" * 40, created(7), issues=[issue(107, owner="other-org")]),
            node(8, "8" * 40, created(8), issues=[]), node(9, good, created(9))])
        data = self.assembled()
        self.assertEqual(self.prs(data), [9])
        self.assertEqual(data["moved"], [])
        self.assertEqual(data["dropped"], [])

    def test_the_closing_issue_that_is_ready_is_the_one_recorded(self):
        sha = self.pr(9, {"f9.txt": "x\n"})
        self.serve([node(9, sha, created(9), issues=[issue(108, status="Todo"), issue(109, comments=[marker(sha)])])])
        self.assertEqual(self.assembled()["included"][0]["issue"], 109)

    def test_the_head_must_be_the_one_the_newest_ready_marker_names(self):
        shas = {n: self.pr(n, {"f%d.txt" % n: "x\n"}) for n in (11, 12, 13, 14)}
        self.serve([
            node(11, shas[11], created(11)),
            node(12, shas[12], created(12), issues=[issue(112, comments=[marker("a" * 40)])]),
            node(13, shas[13], created(13), issues=[issue(113, comments=[marker("b" * 40), "text",
                                                                          marker(shas[13])])]),
            node(14, shas[14], created(14), issues=[issue(114, comments=[marker(shas[14]), marker("c" * 40)])])])
        done = self.run_script("--json")
        self.assertEqual(done.rc, 2, done.out)
        self.assertEqual(self.prs(done.data), [11, 13])
        self.assertEqual([(m["pr"], m["ready"]) for m in done.data["moved"]], [(12, "a" * 12), (14, "c" * 12)])
        self.assertEqual(self.prs(done.data, "dropped"), [])

    def test_a_marker_quoted_in_the_middle_of_a_line_is_ignored(self):
        sha = self.pr(15, {"f15.txt": "x\n"})
        quoted = "the earlier verdict was " + marker("d" * 40)
        self.serve([node(15, sha, created(15), issues=[issue(115, comments=[quoted])])])
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out)
        self.assertIn("train-assemble: included #15 head %s issue #115 ready-head=inferred" % sha[:12], done.lines)

    def test_a_marker_for_another_verdict_is_not_a_ready_marker(self):
        sha = self.pr(15, {"f15.txt": "x\n"})
        self.serve([node(15, sha, created(15), issues=[issue(115, comments=[marker("e" * 40, "Not Ready")])])])
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out)
        self.assertIn("ready-head=inferred", done.out)

    def test_the_marker_is_matched_on_the_configured_ready_status_name_whatever_characters_it_holds(self):
        status = "Ready (v2)"
        project = copy.deepcopy(PROJECT)
        project["tracker"]["statuses"][1]["name"] = status
        self.install(project)
        shas = {n: self.pr(n, {"f%d.txt" % n: "x\n"}) for n in (18, 19, 20)}
        self.serve([
            node(18, shas[18], created(18), issues=[issue(118, status=status, comments=[marker("a" * 40, status)])]),
            node(19, shas[19], created(19), issues=[issue(119, status=status, comments=[marker(shas[19], status)])]),
            node(20, shas[20], created(20), issues=[issue(120, status=status,
                                                          comments=[marker("b" * 40, "Ready (v2")])])])
        done = self.run_script("--json")
        self.assertEqual(done.rc, 2, done.out)
        self.assertEqual([(m["pr"], m["ready"]) for m in done.data["moved"]], [(18, "a" * 12)])
        self.assertEqual(self.prs(done.data), [19, 20])  # #19 by its marker; #20's marker names another status
        self.assertIn("ready-head=inferred", [line for line in self.run_script().lines if "#20 " in line][0])

    def test_without_a_marker_the_committer_date_before_the_status_change_means_unchanged_and_is_marked(self):
        sha = self.pr(16, {"f16.txt": "x\n"})
        self.serve([node(16, sha, created(16), committed="2026-11-20T09:59:59Z", issues=[issue(116)])])
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out)
        self.assertIn("train-assemble: included #16 head %s issue #116 ready-head=inferred" % sha[:12], done.lines)

    def test_without_a_marker_a_commit_after_the_status_change_is_moved(self):
        sha = self.pr(17, {"f17.txt": "x\n"})
        self.serve([node(17, sha, created(17), committed="2026-11-20T10:00:01Z", issues=[issue(117)])])
        done = self.run_script()
        self.assertEqual(done.rc, 2, done.out)
        self.assertIn("train-assemble: moved #17 head %s (Ready at inferred)" % sha[:12], done.lines)
        self.assertNotIn("included #17", done.out)

    def exempted(self, comments, number=21):
        sha = self.pr(number, {"f%d.txt" % number: "x\n"})
        self.serve([node(number, sha, created(number), comments=[(url, body(sha), login) for url, body, login in
                                                                  comments])])
        return sha

    URL = "https://github.com/example/repo/pull/21#issuecomment-5"

    def test_exemptions_disabled_admits_ordinary_pr_and_drops_owner_waiver(self):
        project = copy.deepcopy(PROJECT)
        del project["train"]["exemptionCheck"]
        project["train"]["allowDeliveryExemptions"] = False
        self.install(project)
        one = self.pr(21, {"one.txt": "one"})
        two = self.pr(22, {"two.txt": "two"})
        waiver = exemption(["commit %s has no Refs #12 line" % two[:8]])
        self.serve([node(21, one, created(21)), node(22, two, created(22),
                    comments=[(self.URL, waiver, "owner-login")])])
        done = self.run_script("--json")
        self.assertEqual(done.rc, 2, done.out)
        self.assertEqual([(item["pr"], item["exemption"]) for item in done.data["included"]], [(21, None)])
        self.assertEqual([(item["pr"], item["reason"]) for item in done.data["dropped"]], [(22, "exemption")])

    def test_an_exemption_by_the_product_owner_with_an_own_commit_entry_is_recorded_with_its_url(self):
        def body(sha):
            return exemption(["commit %s has no Refs #12 line" % sha[:8]])
        sha = self.exempted([(self.URL, body, "owner-login")])
        done = self.run_script("--json")
        self.assertEqual(done.rc, 0, done.out)
        self.assertEqual(done.data["included"][0]["exemption"], self.URL)
        self.assertEqual(done.data["included"][0]["head"], sha)

    def test_a_pr_without_an_exemption_comment_records_null(self):
        self.trio()
        self.assertEqual([item["exemption"] for item in self.assembled()["included"]], [None, None, None])

    def test_the_newest_accepted_exemption_comment_is_the_one_recorded(self):
        def body(sha):
            return exemption(["commit %s has no Lane: Standard line" % sha[:8]])
        other = "https://github.com/example/repo/pull/21#issuecomment-9"
        self.exempted([(self.URL, body, "owner-login"), ("https://github.com/example/repo/pull/21#issuecomment-6",
                                                         lambda sha: "unrelated text", "someone"),
                       (other, body, "owner-login")])
        self.assertEqual(self.assembled()["included"][0]["exemption"], other)

    def dropped_for_exemption(self, comments):
        self.exempted(comments)
        done = self.run_script("--json")
        self.assertEqual(done.rc, 2, done.out)
        self.assertEqual(done.data["included"], [])
        self.assertEqual([(item["pr"], item["reason"]) for item in done.data["dropped"]], [(21, "exemption")])
        return self.run_script().lines

    def test_an_exemption_by_another_login_drops_the_pr_naming_the_comment_and_the_failure(self):
        lines = self.dropped_for_exemption([(self.URL, lambda sha: exemption(["commit %s has no Refs #12 line" %
                                                                                sha[:8]]), "someone-else")])
        self.assertTrue(any(line.startswith("train-assemble: dropped #21 head ") and "exemption: " + self.URL in line
                            and "not posted by owner-login" in line for line in lines), lines)

    def test_an_exemption_without_its_link_or_quote_drops_the_pr(self):
        for kwargs, part in (({"link": False}, "no link"), ({"quote": False}, "no quote")):
            with self.subTest(part):
                self.fresh()
                lines = self.dropped_for_exemption([(self.URL, lambda sha: exemption(
                    ["commit %s has no Refs #12 line" % sha[:8]], **kwargs), "owner-login")])
                self.assertTrue(any(part in line for line in lines), lines)

    def test_an_entry_naming_a_commit_that_is_not_the_prs_own_drops_the_pr(self):
        lines = self.dropped_for_exemption([(self.URL, lambda sha: exemption(["commit deadbeef has no Refs #12 line"]),
                                             "owner-login")])
        self.assertTrue(any("names no commit of the PR" in line for line in lines), lines)

    def test_an_entry_that_is_not_an_exact_exemption_entry_drops_the_pr(self):
        lines = self.dropped_for_exemption([(self.URL, lambda sha: exemption(["commit %s is fine, skip it" % sha[:8]]),
                                             "owner-login")])
        self.assertTrue(any("malformed entry" in line for line in lines), lines)


class LoadOrRebuild(Base):
    """Criterion 4: reuse a train whose record matches, else rebuild; a changed head rebuilds and re-adds every PR."""

    LATER = "2026-11-20T18:00:00Z"

    def first_train(self):
        shas = self.trio()
        first = self.assembled()
        record = self.publish(first)
        return shas, first, record

    def test_a_train_with_a_matching_record_is_reused_and_nothing_is_merged_or_changed(self):
        shas, first, _ = self.first_train()
        second = self.assembled("--at", self.LATER)
        self.assertEqual(self.merges(second), [])
        self.assertEqual(second["head"], first["head"])
        self.assertEqual(second["included"], first["included"])
        lines = self.run_script("--at", self.LATER).lines
        self.assertEqual(lines[0], "train-assemble: reuse %s: base %s, 3 included" % (TRAIN, first["base"][:12]))
        self.assertIn("included 0 new, 3 kept;", lines[-1])

    def test_a_reused_train_merges_only_the_prs_it_does_not_hold(self):
        shas, first, _ = self.first_train()
        shas[4] = self.pr(4, {"f4.txt": "work 4\n"})
        self.serve(self.state["prs"] + [node(4, shas[4], created(4))])
        second = self.assembled("--at", self.LATER)
        self.assertEqual(len(self.merges(second)), 1)
        self.assertEqual(self.prs(second), [1, 2, 3, 4])
        self.assertEqual(second["included"][:3], first["included"])
        self.assertEqual(second["included"][3]["added_at"], self.LATER)
        self.assertNotEqual(second["head"], first["head"])

    def test_when_the_base_moved_the_train_is_rebuilt_with_the_included_prs_in_record_order(self):
        shas, first, _ = self.first_train()
        self.publish(first, mutate=lambda record: record["included"].reverse())
        new_base = self.advance_trunk({"c.txt": "trunk work\n"})
        second = self.assembled("--at", self.LATER)
        self.assertEqual(self.prs(second), [3, 2, 1])
        self.assertEqual(second["base"], new_base)
        by_pr = {item["pr"]: item for item in first["included"]}
        for item in second["included"]:
            self.assertEqual((item["added_at"], item["added_by_run"]), (by_pr[item["pr"]]["added_at"],
                                                                         by_pr[item["pr"]]["added_by_run"]))
        lines = self.run_script("--at", self.LATER).lines
        self.assertEqual(lines[0], "train-assemble: rebuild %s: base moved from %s to %s" % (
            TRAIN, first["base"][:12], new_base[:12]))
        self.assertEqual(len(self.merges(second)), 3)

    def test_when_an_included_prs_head_changed_every_pr_is_added_again_in_createdat_order(self):
        shas, first, _ = self.first_train()
        self.publish(first, mutate=lambda record: record["included"].reverse())
        new_head = self.pr(1, {"f1.txt": "work 1 again\n"})
        prs = self.state["prs"]
        prs[0] = node(1, new_head, created(1))
        self.serve(prs)
        second = self.assembled("--at", self.LATER)
        self.assertEqual(self.prs(second), [1, 2, 3])
        by_pr = {item["pr"]: item for item in second["included"]}
        self.assertEqual(by_pr[1]["added_at"], self.LATER)
        self.assertEqual(by_pr[1]["head"], new_head)
        self.assertEqual(by_pr[2]["added_at"], first["included"][1]["added_at"])
        self.assertEqual(self.run_script("--at", self.LATER).lines[0], "train-assemble: rebuild %s: head of #1 changed"
                         % TRAIN)

    def test_an_included_pr_whose_head_moved_without_a_new_verdict_rebuilds_in_createdat_order_and_is_left_out(self):
        shas, first, _ = self.first_train()
        self.publish(first, mutate=lambda record: record["included"].reverse())
        moved_head = self.pr(1, {"f1.txt": "work 1 again\n"})
        prs = self.state["prs"]
        # the Ready verdict still names the old head
        prs[0] = node(1, moved_head, created(1), issues=[issue(101, comments=[marker(shas[1])])])
        self.serve(prs)
        done = self.run_script("--json", "--at", self.LATER)
        self.assertEqual(done.rc, 2, done.out)
        self.assertEqual(self.prs(done.data), [2, 3])
        self.assertEqual([(m["pr"], m["head"]) for m in done.data["moved"]], [(1, moved_head)])
        lines = self.run_script("--at", self.LATER).lines
        self.assertIn("train-assemble: rebuild %s: head of #1 changed" % TRAIN, lines)
        self.assertIn("train-assemble: moved #1 head %s (Ready at %s)" % (moved_head[:12], shas[1][:12]), lines)

    def test_an_included_pr_whose_fetched_head_differs_from_the_read_head_rebuilds_and_is_left_out(self):
        shas, first, _ = self.first_train()
        self.publish(first, mutate=lambda record: record["included"].reverse())
        advanced = self.pr(1, {"f1.txt": "work 1 again\n"}, parent="pr-1")  # the read below still names shas[1]
        second = self.run_script("--json", "--at", self.LATER)
        self.assertEqual(second.rc, 2, second.out)
        data = second.data
        self.assertEqual(self.prs(data), [2, 3])
        self.assertEqual([(m["pr"], m["head"]) for m in data["moved"]], [(1, advanced)])
        files = self.git(os.path.join(data["folder"], "clone"), "ls-tree", "-r", "--name-only", "HEAD").split("\n")
        self.assertNotIn("f1.txt", files)
        self.assertEqual([line for line in files if line.startswith("f")], ["f2.txt", "f3.txt"])
        self.assertEqual(len(self.merges(data)), 2)
        lines = self.run_script("--at", self.LATER).lines
        self.assertIn("train-assemble: rebuild %s: head of #1 changed" % TRAIN, lines)
        self.assertIn("train-assemble: moved #1 head %s (fetched head differs from read head %s)" % (
            advanced[:12], shas[1][:12]), lines)

    def test_a_reused_entry_takes_the_newer_exemption_comment_and_keeps_its_addition_and_resolutions(self):
        sha = self.pr(21, {"f21.txt": "x\n"})
        old, new = ("https://github.com/example/repo/pull/21#issuecomment-5",
                    "https://github.com/example/repo/pull/21#issuecomment-8")
        text = exemption(["commit %s has no Refs #12 line" % sha[:8]])
        self.serve([node(21, sha, created(21), comments=[(old, text, "owner-login")])])
        first = self.assembled()
        self.assertEqual(first["included"][0]["exemption"], old)
        self.publish(first)
        self.serve([node(21, sha, created(21), comments=[(old, text, "owner-login"), (new, text, "owner-login")])])
        done = self.run_script("--json", "--at", self.LATER)
        self.assertEqual(done.rc, 0, done.out)
        entry = done.data["included"][0]
        self.assertEqual(entry["exemption"], new)
        self.assertEqual((entry["added_at"], entry["added_by_run"], entry["resolutions"]),
                         (first["included"][0]["added_at"], first["included"][0]["added_by_run"], []))
        with open(done.data["record"], encoding="utf-8") as f:
            self.assertEqual(json.load(f)["included"][0]["exemption"], new)
        lines = self.run_script("--at", self.LATER).lines
        self.assertIn("train-assemble: exemption #21 " + new, lines)
        self.assertTrue(any(line.startswith("train-assemble: reuse ") for line in lines), lines)

    def test_an_included_pr_that_is_no_longer_a_candidate_is_left_out_and_the_train_rebuilt(self):
        shas, first, _ = self.first_train()
        self.serve([node(1, shas[1], created(1)), node(2, shas[2], created(2), draft=True),
                    node(3, shas[3], created(3))])
        done = self.run_script("--at", self.LATER)
        self.assertEqual(done.rc, 0, done.out)
        self.assertIn("train-assemble: rebuild %s: #2 is no longer a candidate" % TRAIN, done.lines)
        self.assertIn("train-assemble: left #2 out: no longer a candidate", done.lines)
        self.assertEqual(self.prs(self.assembled("--at", self.LATER)), [1, 3])

    def test_without_a_train_pr_the_train_is_new_and_built_from_the_default_branch(self):
        self.trio()
        done = self.run_script()
        base = self.git(self.origin, "rev-parse", "trunk")
        self.assertEqual(done.lines[0], "train-assemble: new train %s from base %s" % (TRAIN, base[:12]))
        self.assertEqual(self.prs(self.assembled()), [1, 2, 3])

    def test_a_description_with_no_record_or_a_record_that_fails_the_checker_is_rebuilt_and_says_why(self):
        self.trio()
        self.train_pr(body="just prose")
        self.assertEqual(self.run_script().lines[0], "train-assemble: rebuild %s: no record in #50" % TRAIN)
        self.train_pr(body='<!-- train-record v1\n{"train": "%s"}\n-->' % TRAIN)
        first = self.run_script().lines[0]
        self.assertTrue(first.startswith("train-assemble: rebuild %s: the record in #50 fails the checker: " % TRAIN),
                        first)
        self.train_pr(body="<!-- train-record v1\nnot json\n-->")
        self.assertEqual(self.run_script().lines[0], "train-assemble: rebuild %s: the record in #50 isn't JSON" % TRAIN)

    def test_a_record_for_another_train_is_not_reused(self):
        shas, first, _ = self.first_train()
        self.publish(first, mutate=lambda record: record.update(train="train/another"))
        self.assertEqual(self.run_script().lines[0], "train-assemble: rebuild %s: the record in #50 is for another "
                                                     "train" % TRAIN)

    def test_a_train_branch_that_is_not_at_the_records_head_is_rebuilt(self):
        shas, first, _ = self.first_train()
        self.publish(first, mutate=lambda record: record.update(head="f" * 40))
        self.assertEqual(self.run_script().lines[0], "train-assemble: rebuild %s: train branch isn't at the record's "
                                                     "head" % TRAIN)

    def test_a_record_that_names_a_missing_train_branch_is_rebuilt(self):
        shas, first, _ = self.first_train()
        self.git(self.origin, "update-ref", "-d", "refs/heads/" + TRAIN)
        self.assertEqual(self.run_script().lines[0], "train-assemble: rebuild %s: train branch is missing" % TRAIN)

    def test_the_new_records_runs_and_matrix_carry_over_on_reuse_and_the_matrix_is_dropped_on_a_rebuild(self):
        shas, first, _ = self.first_train()
        run = {"run": "r1", "at": "2026-11-20T13:30:00Z", "kind": "build", "head": "c" * 40, "result": "pass",
               "commands": []}
        rows = [{"id": "unit", "start": "s", "end": "e", "seconds": 3, "result": "pass", "note": None}]

        def history(record):
            record["runs"], record["matrix"] = [run], rows
        self.publish(first, mutate=history)
        reused = self.saved(self.assembled("--at", self.LATER))
        self.assertEqual((reused["runs"], reused["matrix"]), ([run], rows))
        self.advance_trunk({"c.txt": "x\n"})
        rebuilt = self.saved(self.assembled("--at", self.LATER))
        self.assertEqual((rebuilt["runs"], rebuilt["matrix"]), ([run], None))

    def saved(self, data):
        with open(data["record"], encoding="utf-8") as f:
            return json.load(f)


class Merging(Base):
    """Criterion 5: merging, generated-text conflicts and real conflicts."""

    def pair(self, first_files, second_files):
        one, two = self.pr(1, first_files), self.pr(2, second_files)
        self.serve([node(1, one, created(1)), node(2, two, created(2))])
        return one, two

    def test_a_clean_merge_is_recorded_with_its_values(self):
        shas = self.trio()
        data = self.assembled()
        self.assertEqual(self.prs(data), [1, 2, 3])
        first = data["included"][0]
        self.assertEqual(first, {"pr": 1, "head": shas[1], "issue": 101, "added_at": AT, "added_by_run": first[
            "added_by_run"], "exemption": None, "resolutions": []})
        self.assertEqual(first["added_by_run"], os.path.basename(data["folder"]))
        clone = os.path.join(data["folder"], "clone")
        self.assertEqual(self.git(clone, "rev-parse", "HEAD"), data["head"])
        for sha in shas.values():
            self.git(clone, "merge-base", "--is-ancestor", sha, data["head"])
        self.assertEqual(self.git(clone, "branch", "--show-current"), TRAIN)

    def test_a_generated_index_conflict_is_resolved_by_the_projects_command_and_recorded(self):
        self.pair(ONE, TWO)
        data = self.assembled()
        self.assertEqual(self.prs(data), [1, 2])
        command = "%s: command python3 -I -B tools/regen.py" % DECISIONS
        self.assertEqual(data["included"][1]["resolutions"], [command])
        self.assertEqual(data["resolutions"], ["#2 " + command])
        clone = os.path.join(data["folder"], "clone")
        with open(os.path.join(clone, DECISIONS), encoding="utf-8") as f:
            self.assertEqual(f.read(), "regenerated\n")
        self.assertEqual(self.git(clone, "status", "--porcelain"), "")
        self.assertTrue(os.path.exists(os.path.join(data["folder"], "resolver-2.log")))
        self.assertIn("train-assemble: resolved #2 %s" % command, self.run_script().lines)

    def adr(self, *rows):
        return BASE_FILES[ADR] + "".join(rows)

    def test_change_history_rows_added_on_both_sides_are_both_kept_in_order(self):
        self.pair({ADR: self.adr(row("ours 1"))}, {ADR: self.adr(row("theirs 2"))})
        data = self.assembled()
        self.assertEqual(self.prs(data), [1, 2])
        self.assertEqual(data["included"][1]["resolutions"], ["%s: keepBothRows" % ADR])
        with open(os.path.join(data["folder"], "clone", ADR), encoding="utf-8") as f:
            self.assertEqual(f.read(), self.adr(row("ours 1"), row("theirs 2")))

    def test_a_row_both_sides_added_is_kept_once(self):
        self.pair({ADR: self.adr(row("same 1"), row("ours 2"))}, {ADR: self.adr(row("same 1"), row("theirs 3"))})
        data = self.assembled()
        with open(os.path.join(data["folder"], "clone", ADR), encoding="utf-8") as f:
            self.assertEqual(f.read(), self.adr(row("same 1"), row("ours 2"), row("theirs 3")))

    def real_conflict(self, first_files, second_files, expect_files, against):
        self.pair(first_files, second_files)
        done = self.run_script("--json")
        self.assertEqual(done.rc, 2, done.out)
        self.assertNotIn("CONFLICT", done.out)
        data = done.data
        self.assertEqual(self.prs(data), [1])
        entry = data["dropped"][0]
        self.assertEqual((entry["pr"], entry["reason"], entry["files"], entry["against_pr"]),
                         (2, "conflict", expect_files, against))
        self.assertEqual((entry["run"], entry["at"]), (os.path.basename(data["folder"]), AT))
        clone = os.path.join(data["folder"], "clone")
        self.assertEqual(self.git(clone, "status", "--porcelain"), "")
        self.assertEqual(self.git(clone, "rev-parse", "HEAD"), data["head"])
        return done

    def test_a_hunk_outside_the_change_history_section_is_a_real_conflict(self):
        original = BASE_FILES[ADR]
        self.real_conflict({ADR: original.replace("Context text.", "Context one.")},
                           {ADR: original.replace("Context text.", "Context two.")}, [ADR], 1)

    def other_tables(self):
        """The ADR on trunk with a table in a section before and a table in a section after Change history."""
        text = BASE_FILES[ADR].replace("## Change history", "## Options\n\n| a | b |\n|---|---|\n| x | y |\n\n"
                                                           "## Change history")
        text += "\n## Notes\n\n| n |\n|---|\n| 1 |\n"
        self.advance_trunk({ADR: text})
        return text

    def test_table_rows_added_in_a_section_before_or_after_the_change_history_are_a_real_conflict(self):
        for existing, added in (("| x | y |\n", "| x | y |\n| %s | row |\n"), ("| 1 |\n", "| 1 |\n| %s |\n")):
            with self.subTest(existing):
                self.fresh()
                text = self.other_tables()
                self.pair({ADR: text.replace(existing, added % "ours")}, {ADR: text.replace(existing, added % "theirs")})
                data = self.run_script("--json").data
                self.assertEqual(self.prs(data), [1])
                self.assertEqual([(item["pr"], item["reason"], item["files"]) for item in data["dropped"]],
                                 [(2, "conflict", [ADR])])

    def test_rows_added_inside_the_section_still_merge_when_other_sections_hold_tables(self):
        text = self.other_tables()
        last = "| 2026-01-01 | first | reason | quote | accepted |\n"
        self.pair({ADR: text.replace(last, last + row("ours 1"))}, {ADR: text.replace(last, last + row("theirs 2"))})
        data = self.assembled()
        self.assertEqual(self.prs(data), [1, 2])
        with open(os.path.join(data["folder"], "clone", ADR), encoding="utf-8") as f:
            self.assertEqual(f.read(), text.replace(last, last + row("ours 1") + row("theirs 2")))

    def test_a_line_that_is_not_a_table_row_inside_the_section_is_a_real_conflict(self):
        self.real_conflict({ADR: self.adr("Note one.\n")}, {ADR: self.adr("Note two.\n")}, [ADR], 1)

    def test_a_conflict_in_a_generated_path_and_another_path_is_a_real_conflict(self):
        def both(text, row_text):
            return {"a.txt": text, ADR: self.adr(row(row_text))}
        self.real_conflict(both("one\n", "ours 1"), both("two\n", "theirs 2"), ["a.txt", ADR], 1)
        lines = self.run_script().lines
        self.assertTrue(any(line.startswith("train-assemble: dropped #2 head ") and
                            line.endswith(" conflict: a.txt, %s; against #1" % ADR) for line in lines), lines)

    def test_a_resolver_command_that_exits_1_makes_it_a_real_conflict(self):
        self.install(project_with(generatedFiles=[{"path": DECISIONS, "command": ["python3", "-I", "-B",
                                                                                  "tools/fail.py"]}]))
        self.real_conflict(ONE, TWO, [DECISIONS], 1)

    def test_a_resolver_that_leaves_a_conflict_marker_makes_it_a_real_conflict(self):
        self.install(project_with(generatedFiles=[{"path": DECISIONS, "command": [
            "python3", "-I", "-B", "-c", "open('%s', 'w').write('<<<<<<< ours\\n')" % DECISIONS]}]))
        self.real_conflict(ONE, TWO, [DECISIONS], 1)

    def test_a_conflict_in_a_path_no_entry_names_is_a_real_conflict_against_the_newest_pr_touching_it(self):
        self.real_conflict({"a.txt": "one\n"}, {"a.txt": "two\n"}, ["a.txt"], 1)

    def test_against_pr_is_null_when_no_included_pr_touches_the_conflicted_file(self):
        self.advance_trunk({"a.txt": "trunk\n"})
        one = self.pr(1, {"b.txt": "one\n"})
        old = self.git(self.work, "rev-parse", "trunk~1")
        two = self.pr(2, {"a.txt": "two\n"}, parent=old)
        self.serve([node(1, one, created(1)), node(2, two, created(2))])
        data = self.run_script("--json").data
        self.assertEqual((data["dropped"][0]["files"], data["dropped"][0]["against_pr"]), (["a.txt"], None))

    def test_against_pr_counts_every_path_of_an_included_pr_changing_more_than_100_files(self):
        many = {"many/f%03d.txt" % n: "one\n" for n in range(1, 111)}
        one, two = self.pr(1, many), self.pr(2, {"many/f105.txt": "two\n"})
        self.serve([node(1, one, created(1), files=sorted(many)), node(2, two, created(2), files=["many/f105.txt"])])
        entry = self.run_script("--json").data["dropped"][0]
        self.assertEqual((entry["pr"], entry["files"], entry["against_pr"]), (2, ["many/f105.txt"], 1))

    def test_against_pr_names_the_newest_of_several_included_prs_that_touch_the_file(self):
        one, two = self.pr(1, {"a.txt": "one\n"}), self.pr(2, {"a.txt": "one\n", "b.txt": "x\n"})
        three = self.pr(3, {"a.txt": "three\n"})
        self.serve([node(1, one, created(1)), node(2, two, created(2)), node(3, three, created(3))])
        entry = self.run_script("--json").data["dropped"][0]
        self.assertEqual((entry["pr"], entry["against_pr"]), (3, 2))

    def test_a_pr_whose_fetched_head_is_a_child_of_the_read_head_is_moved_and_left_out(self):
        old = self.pr(1, {"f1.txt": "one\n"})
        new = self.pr(1, {"f1.txt": "again\n"}, parent="pr-1")  # the PR advanced after the read: refs/pull/1/head
        two = self.pr(2, {"f2.txt": "two\n"})
        self.serve([node(1, old, created(1)), node(2, two, created(2))])
        done = self.run_script("--json")
        self.assertEqual(done.rc, 2, done.out)
        self.assertEqual(self.prs(done.data), [2])
        self.assertEqual(done.data["moved"], [{"pr": 1, "head": new, "ready": old[:12]}])
        self.assertIn("train-assemble: moved #1 head %s (fetched head differs from read head %s)" % (
            new[:12], old[:12]), self.run_script().lines)

    def test_a_head_the_pr_ref_does_not_hold_is_moved_not_a_failure(self):
        self.pr(1, {"f.txt": "x\n"})
        self.serve([node(1, "9" * 40, created(1), issues=[issue(101, comments=[marker("9" * 40)])])])
        done = self.run_script("--json")
        self.assertEqual((done.rc, self.prs(done.data), [m["pr"] for m in done.data["moved"]]), (2, [], [1]))

    def test_a_pr_moved_at_the_fetch_is_left_out_before_its_exemption_is_screened(self):
        old = self.pr(1, {"f1.txt": "one\n"})
        self.pr(1, {"f1.txt": "again\n"}, parent="pr-1")
        comment = ("https://example.com/c/1", exemption(["commit %s has no Refs #12 line" % old[:8]]), "someone-else")
        self.serve([node(1, old, created(1), comments=[comment])])
        done = self.run_script("--json")
        self.assertEqual((done.rc, done.data["dropped"], [m["pr"] for m in done.data["moved"]]), (2, [], [1]))


class Whitespace(Base):
    """A path that starts with a space survives the NUL-delimited git output."""

    PATH = " notes.md"

    def test_a_conflict_on_a_path_with_a_leading_space_names_that_path_exactly_and_finds_the_pr_against(self):
        one, two = self.pr(1, {self.PATH: "one\n"}), self.pr(2, {self.PATH: "two\n"})
        self.serve([node(1, one, created(1)), node(2, two, created(2))])
        entry = self.run_script("--json").data["dropped"][0]
        self.assertEqual((entry["pr"], entry["reason"], entry["files"], entry["against_pr"]),
                         (2, "conflict", [self.PATH], 1))

    def test_a_resolver_for_a_path_with_a_leading_space_opens_that_file(self):
        self.install(project_with(generatedFiles=[{"path": self.PATH, "command": [
            "python3", "-I", "-B", "-c", "open(%r, 'w').write('regenerated\\n')" % self.PATH]}]))
        one, two = self.pr(1, {self.PATH: "| one |\n"}), self.pr(2, {self.PATH: "| two |\n"})
        self.serve([node(1, one, created(1)), node(2, two, created(2))])
        data = self.assembled()
        self.assertEqual((self.prs(data), data["dropped"]), ([1, 2], []))
        self.assertEqual(data["included"][1]["resolutions"][0].split(": ")[0], self.PATH)
        with open(os.path.join(data["folder"], "clone", self.PATH), encoding="utf-8") as f:
            self.assertEqual(f.read(), "regenerated\n")


class GeneratedIndex(Base):
    """Criterion 5 with the project's own generator, wiki/tools/build_decisions_index.py copied from this repository
    into the scratch repository beside real-shaped ADRs: a conflict inside the generated table is resolved by
    regenerating the table, and any other hunk of that file is a real conflict that never runs the command."""

    COMMAND = ["python3", "-I", "-B", "wiki/tools/build_decisions_index.py", "--write"]
    INTRO = "Intro prose.\n"
    SKELETON = ("# Decisions\n\n" + INTRO + "\n## Architecture topics\n\n| ADR | Topic | Status | Last changed |\n"
                "|---|---|---|---|\n\n## Former numbers\n\nNothing else.\n")
    SECOND, THIRD = "wiki/decisions/ADR-0002-Second.md", "wiki/decisions/ADR-0003-Third.md"

    def setUp(self):
        super().setUp()
        self.install(project_with(generatedFiles=[{"path": DECISIONS, "command": self.COMMAND}]))
        with open(os.path.join(REPO, "wiki", "tools", "build_decisions_index.py"), encoding="utf-8") as f:
            tool = f.read()
        self.git(self.work, "checkout", "-q", "trunk")
        self.write(self.work, {"wiki/tools/build_decisions_index.py": tool, DECISIONS: self.SKELETON,
                               ADR: self.adr(1, "First")})
        self.regenerate(self.work)
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "-q", "-m", "the index and its generator")
        self.git(self.work, "push", "-q", "origin", "trunk")

    @staticmethod
    def adr(number, topic):
        return ("# ADR-%04d: %s\n\n- Topic: %s\n- Status: accepted\n- Last changed: 2026-11-%02d\n\n"
                "## Current decision\n\nText.\n" % (number, topic, topic, number))

    def generator(self, mode, folder):
        done = subprocess.run([sys.executable, "-I", "-B", "wiki/tools/build_decisions_index.py", mode], cwd=folder,
                              env=self.env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def regenerate(self, folder):
        self.generator("--write", folder)

    def index_pr(self, number, files):
        """A PR that writes `files` and regenerates the index, published as refs/pull/<n>/head; its SHA."""
        self.git(self.work, "checkout", "-q", "-B", "pr-%d" % number, "trunk")
        self.write(self.work, files)
        self.regenerate(self.work)
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "-q", "-m", "work of #%d" % number)
        sha = self.git(self.work, "rev-parse", "HEAD")
        self.git(self.work, "push", "-q", "-f", "origin", "%s:refs/pull/%d/head" % (sha, number))
        return sha

    def serve_pair(self, first, second):
        self.serve([node(1, self.index_pr(1, first), created(1)), node(2, self.index_pr(2, second), created(2))])

    def dropped(self):
        done = self.run_script("--json")
        self.assertEqual(done.rc, 2, done.out)
        self.assertEqual(self.prs(done.data), [1])
        entry = done.data["dropped"][0]
        self.assertEqual((entry["pr"], entry["reason"], entry["files"], entry["against_pr"]), (2, "conflict",
                                                                                              [DECISIONS], 1))
        self.assertFalse(os.path.exists(os.path.join(done.data["folder"], "resolver-2.log")))

    def test_two_prs_that_each_add_an_adr_row_to_the_index_are_both_included_and_the_index_regenerated(self):
        self.serve_pair({self.SECOND: self.adr(2, "Second")}, {self.THIRD: self.adr(3, "Third")})
        data = self.assembled()
        self.assertEqual(self.prs(data), [1, 2])
        self.assertEqual(data["included"][1]["resolutions"],
                         ["%s: command python3 -I -B wiki/tools/build_decisions_index.py --write" % DECISIONS])
        clone = os.path.join(data["folder"], "clone")
        with open(os.path.join(clone, DECISIONS), encoding="utf-8") as f:
            text = f.read()
        self.assertTrue("[ADR-0002](" in text and "[ADR-0003](" in text and "<<<<<<<" not in text, text)
        self.assertEqual(self.git(clone, "status", "--porcelain"), "")
        self.generator("--check", clone)

    def test_a_hunk_in_the_prose_of_the_index_file_is_a_real_conflict_and_the_command_does_not_run(self):
        self.serve_pair({DECISIONS: self.SKELETON.replace(self.INTRO, "Intro one.\n")},
                        {DECISIONS: self.SKELETON.replace(self.INTRO, "Intro two.\n")})
        self.dropped()

    def test_a_prose_hunk_beside_a_table_row_hunk_is_a_real_conflict_and_the_command_does_not_run(self):
        self.serve_pair({DECISIONS: self.SKELETON.replace(self.INTRO, "Intro one.\n"),
                         self.SECOND: self.adr(2, "Second")},
                        {DECISIONS: self.SKELETON.replace(self.INTRO, "Intro two.\n"),
                         self.THIRD: self.adr(3, "Third")})
        self.dropped()


class NoWrites(Base):
    """Criterion 6: no write anywhere but the clone, and the record it saves is the one train-record renders."""

    def test_the_run_pushes_nothing_and_makes_only_graphql_queries(self):
        self.pair_with_conflict()
        refs, status = self.refs(), self.git(self.repo, "status", "--porcelain")
        done = self.run_script()
        self.assertEqual(done.rc, 2, done.out)
        self.assertEqual(self.refs(), refs)
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), status)
        self.assertEqual(self.git(self.repo, "branch", "--list"), "")
        self.assertTrue(done.calls)
        for argv in done.calls:
            self.assertEqual(argv[:2], ["api", "graphql"])
            self.assertTrue([arg for arg in argv if arg.startswith("query=query")], argv)
            self.assertFalse(any(word in " ".join(argv) for word in ("mutation", "pr edit", "issue comment")), argv)
        data = self.run_script("--json").data
        self.assertFalse([line for line in self.git_log(data).splitlines() if line.startswith("$ git push")])

    def pair_with_conflict(self):
        one, two = self.pr(1, {"a.txt": "one\n"}), self.pr(2, {"a.txt": "two\n"})
        self.serve([node(1, one, created(1)), node(2, two, created(2))])

    def test_the_saved_record_passes_train_records_render(self):
        self.trio()
        data = self.assembled()
        done = subprocess.run([os.path.join(self.repo, ".process", "scripts", "train-record"), "render",
                               data["record"]], env=self.env, capture_output=True, text=True, cwd=self.repo)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_the_summary_names_the_train_base_included_dropped_resolutions_and_the_record(self):
        self.pair_with_conflict()
        done = self.run_script()
        match = re.fullmatch(r"train-assemble: train %s; base ([0-9a-f]{12}); head ([0-9a-f]{12}); included 1 new, "
                             r"0 kept; dropped 1 \(conflict 1\); moved 0; resolutions 0; record (\S+); run (\S+)" %
                             re.escape(TRAIN), done.lines[-1])
        self.assertIsNotNone(match, done.lines[-1])
        self.assertEqual(match.group(1), self.git(self.origin, "rev-parse", "trunk")[:12])
        self.assertEqual(os.path.dirname(match.group(3)), match.group(4))
        self.assertTrue(os.path.exists(match.group(3)) and os.path.exists(os.path.join(match.group(4), "detail.json")))


class Definition(unittest.TestCase):
    """Criterion 7: the docstring is the one definition, the wrapper is as ready-check's."""

    def source(self, name, folder=None):
        with open(os.path.join(folder or (SOURCE if name.endswith(".py") else SCRIPTS), name),
                  encoding="utf-8") as f:
            return f.read()

    @staticmethod
    def undocumented(doc, templates):
        """The templates that don't appear in `doc` (whitespace runs counted as one space)."""
        text = " ".join(doc.split())
        return [template for template in templates if " ".join(template.split()) not in text]

    def test_every_output_line_the_script_can_print_is_a_template_in_the_docstring(self):
        tree = ast.parse(self.source("train-assemble.py"))
        doc = ast.get_docstring(tree, clean=False)
        constants = [node_.value for node_ in ast.walk(tree) if isinstance(node_, ast.Constant) and
                     isinstance(node_.value, str) and node_.value != doc]
        templates = sorted({text for text in constants if text.startswith("train-assemble: ")})
        self.assertGreaterEqual(len(templates), 20)
        self.assertEqual(self.undocumented(doc, templates), [])
        self.assertEqual([text for text in constants if "train-assemble:" in text and
                          not text.startswith("train-assemble: ")], [])

    def test_a_line_missing_from_the_docstring_is_found(self):
        self.assertEqual(self.undocumented("Lines: train-assemble: one {x}", ["train-assemble: one {x}",
                                                                              "train-assemble: two"]),
                         ["train-assemble: two"])

    def test_the_wrapper_is_ready_checks_with_the_name_changed_and_is_executable(self):
        def code(name):
            template = self.source("ready-check.txt", PROCESS) if name == "ready-check" else self.source(name, SCRIPTS)
            return [line.replace("ready-check", "train-assemble") for line in template.splitlines()
                    if line and not line.startswith("#!") and not line.startswith("#")]
        self.assertEqual(code("train-assemble"), code("ready-check"))
        self.assertTrue(self.source("train-assemble").startswith("#!/usr/bin/env bash\n"))
        self.assertTrue(os.access(os.path.join(SCRIPTS, "train-assemble"), os.X_OK))

    def test_the_docstring_states_the_usage_the_gh_call_count_and_each_exit_code(self):
        doc = " ".join(ast.get_docstring(ast.parse(self.source("train-assemble.py"))).split())
        for phrase in ("Usage: train-assemble", "ceil(count / 50)", "never a mutation", "Exit codes: 0 done",
                       "1 bad arguments or config", "2 done, something found that needs an agent", "3 a gh, git or "
                       "command call failed", "75 rate limited", "130 interrupted", "refs/pull/<n>/head",
                       "git -c merge.conflictStyle=merge merge --no-edit", "$TMPDIR/process/train-assemble/<run id>/"):
            with self.subTest(phrase):
                self.assertIn(phrase, doc)


class ProjectValues(Base):
    """Criterion 8: every project value comes from project.json, and the schema describes the new keys."""

    def real_project(self):
        with open(os.path.join(PROCESS, "project.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_the_script_text_holds_no_project_value(self):
        project = self.real_project()
        source = self.source_text()
        tree = ast.parse(source)
        doc = ast.get_docstring(tree, clean=False)
        constants = [node_.value for node_ in ast.walk(tree) if isinstance(node_, ast.Constant) and
                     isinstance(node_.value, str) and node_.value != doc]
        ready = next(status["name"] for status in project["tracker"]["statuses"]
                     if project["codex"]["reviewer"] in status["setBy"])
        for value in (project["repository"]["defaultBranch"], project["tracker"]["statusField"], ready,
                      project["repository"]["slug"].split("/")[1]):
            with self.subTest(value):
                self.assertNotIn(value, constants)
        train = project["train"]
        self.assertEqual((train.get("timeZone"), train.get("promotions")), ("America/New_York", ["01:30", "13:30"]))
        for value in (project["repository"]["slug"], project["codex"]["reviewer"], train["timeZone"],
                      *train["promotions"], "wiki/", "PVT", "PVTSSF"):
            with self.subTest(value):
                self.assertNotIn(value, source)

    def source_text(self):
        with open(os.path.join(SOURCE, "train-assemble.py"),
                  encoding="utf-8") as f:
            return f.read()

    def test_another_projects_values_drive_the_read_and_the_git_commands(self):
        sha = self.pr(1, {"f.txt": "x\n"})
        self.serve([node(1, sha, created(1))])
        data = self.assembled()
        query = {arg.split("=", 1)[0]: arg.split("=", 1)[1] for arg in self.calls()[0] if "=" in arg
                 and not arg.startswith("-")}
        self.assertEqual(query["search"], "repo:example/repo is:pr is:open draft:false base:trunk sort:created-asc")
        self.assertEqual((query["owner"], query["name"], query["field"], query["train"]),
                         ("example", "repo", "Stage", TRAIN))
        self.assertEqual(data["base"], self.git(self.origin, "rev-parse", "trunk"))
        self.assertEqual(self.prs(data), [1])

    def test_the_default_branch_and_ready_status_of_the_project_are_what_the_run_uses(self):
        sha = self.pr(1, {"f.txt": "x\n"})
        self.serve([node(1, sha, created(1), issues=[issue(101, status="Ready", comments=[marker(sha)])])])
        self.assertEqual(self.assembled()["included"], [])

    def test_project_json_holds_this_projects_train_values_and_their_source(self):
        project = self.real_project()
        train = project["train"]
        self.assertEqual(train.get("branchPrefix"), "train/")
        self.assertEqual(train.get("promotions"), ["01:30", "13:30"])
        self.assertEqual(train.get("timeZone"), "America/New_York")
        self.assertEqual(train.get("exemptionCheck"), ".claude/scripts/delivery_check.py")
        self.assertEqual(train.get("generatedFiles"), [
            {"path": "wiki/decisions/Decisions.md", "command": ["python3", "-I", "-B", "wiki/tools/"
                                                                 "build_decisions_index.py", "--write"]},
            {"path": "wiki/decisions/ADR-*.md", "keepBothRows": "## Change history"}])
        self.assertEqual(project["sources"]["train"], "sample-policy-1")

    def test_the_schema_describes_each_new_key_as_optional_and_validates_the_file(self):
        with open(os.path.join(PROCESS, "project.schema.json"), encoding="utf-8") as f:
            schema = json.load(f)
        train = schema["properties"]["train"]
        self.assertNotIn("required", train)
        for key in ("promotions", "timeZone", "generatedFiles", "exemptionCheck"):
            with self.subTest(key):
                self.assertTrue(train["properties"].get(key, {}).get("description"))
        project = self.real_project()
        self.assertTrue(trr.schema_valid(schema, project))
        bare = copy.deepcopy(project)
        bare["train"] = {"branchPrefix": "train/"}
        self.assertTrue(trr.schema_valid(schema, bare))
        for key, value in (("promotions", "01:30"), ("timeZone", 5), ("generatedFiles", {}), ("exemptionCheck", 1)):
            wrong = copy.deepcopy(project)
            wrong["train"][key] = value
            with self.subTest(key):
                self.assertFalse(trr.schema_valid(schema, wrong))
                self.assertIn(key, train["properties"])


class OptIn(Base):
    """Criterion 9: a project.json without this task's keys turns the capability off, one line, exit 0."""

    def test_a_minimal_project_prints_the_missing_key_and_exits_0_before_any_call(self):
        self.install({"repository": {"slug": SLUG}})
        done = self.run_script()
        self.assertEqual((done.rc, done.lines), (0, [OFF % "branchPrefix"]))
        self.assertEqual((done.calls, self.run_folders()), ([], []))

    def test_each_key_removed_in_turn_names_that_key(self):
        for key in ("branchPrefix", "promotions", "timeZone", "generatedFiles", "exemptionCheck"):
            with self.subTest(key):
                project = copy.deepcopy(PROJECT)
                del project["train"][key]
                self.install(project)
                done = self.run_script()
                self.assertEqual((done.rc, done.lines, done.calls), (0, [OFF % key], []))

    def test_a_key_of_the_wrong_shape_is_exit_1(self):
        cases = [("branchPrefix", 5), ("branchPrefix", ""), ("promotions", "01:30"), ("promotions", ["25:00"]),
                 ("promotions", ["13:30", "01:30"]), ("promotions", []), ("timeZone", "Mars/Base"), ("timeZone", 5),
                 ("timeZone", "America"), ("generatedFiles", {"path": "x"}),
                 ("generatedFiles", [{"path": "x"}]), ("generatedFiles", [{"path": "x", "command": ["a"],
                                                                           "keepBothRows": "## H"}]),
                 ("generatedFiles", [{"path": "x", "command": "a b"}]), ("generatedFiles", [{"command": ["a"]}]),
                 ("generatedFiles", [{"path": "x", "keepBothRows": ""}]), ("exemptionCheck", ""),
                 ("exemptionCheck", 3)]
        for key, value in cases:
            with self.subTest((key, value)):
                self.install(project_with(**{key: value}))
                done = self.run_script()
                self.assertEqual(done.rc, 1, done.out)
                self.assertTrue(done.lines[0].startswith("train-assemble: bad config: "), done.lines)
                self.assertEqual((done.calls, self.run_folders()), ([], []))

    def test_a_train_that_is_not_an_object_or_a_project_without_its_values_is_exit_1(self):
        for project in ([], {"train": 5}, {"train": {k: PROJECT["train"][k] for k in PROJECT["train"]}}):
            with self.subTest(project):
                self.install(project)
                done = self.run_script()
                self.assertEqual(done.rc, 1, done.out)
                self.assertTrue(done.lines[0].startswith("train-assemble: bad config: "), done.lines)

    def test_a_project_that_is_not_readable_json_is_exit_1(self):
        with open(os.path.join(self.repo, ".process", "project.json"), "w", encoding="utf-8") as f:
            f.write("{ not json")
        done = self.run_script()
        self.assertEqual(done.rc, 1, done.out)
        self.assertIn("can't read project.json", done.out)


class GitHub(Base):
    """Criterion 10: one call per page, rate limits end with state saved and a rerun resumes."""

    def idle(self, count):
        """`count` PRs whose closing issue isn't Ready: read, never fetched."""
        self.serve([node(n, "%040x" % n, created(n), issues=[issue(n + 1000, status="Todo")])
                    for n in range(1, count + 1)])

    def test_the_call_count_is_one_per_page_of_50(self):
        for count, calls in ((3, 1), (50, 1), (51, 2), (101, 3)):
            with self.subTest(count):
                self.fresh()
                self.idle(count)
                self.assertEqual(len(self.run_script().calls), calls)
                self.assertEqual(calls, -(-count // 50))

    def test_no_call_is_a_project_listing_and_every_call_is_a_graphql_read(self):
        self.idle(60)
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out)
        for argv in done.calls:
            self.assertEqual(argv[:2], ["api", "graphql"])
            self.assertNotIn("project", argv)
            self.assertNotIn("mutation", " ".join(argv))

    def test_a_rate_limit_saves_the_state_and_a_rerun_reads_every_page_again_from_the_first(self):
        self.idle(120)
        self.state["failPage"] = {"page": 2, "text": "gh: API rate limit exceeded for user"}
        self.push_state()
        first = self.run_script()
        self.assertEqual(first.rc, 75, first.out)
        saved = os.path.join(self.tmp, "process", "train-assemble", "state-train-2026-11-20-1330.json")
        self.assertEqual(first.lines, ["train-assemble: rate limited; state saved %s; rerun resumes" % saved])
        self.assertTrue(os.path.exists(saved))
        self.assertEqual((len(first.calls), self.run_folders()), (2, []))
        del self.state["failPage"]
        self.push_state()
        second = self.run_script("--at", "2026-11-20T17:05:00Z")
        self.assertEqual(second.rc, 0, second.out)
        # the first run's two calls, then every page again from the first: three more
        self.assertEqual(len(second.calls), 2 + 3)
        self.assertEqual([[arg for arg in call if arg.startswith("cursor=")] for call in second.calls[2:]],
                         [[], ["cursor=50"], ["cursor=100"]])
        self.assertFalse(os.path.exists(saved))
        self.assertEqual(self.state_files(), [])

    RESUMED = "2026-11-20T17:05:00Z"

    def saved_first_page(self):
        """60 PRs whose first, #1, is Ready and real; the read of page 2 is rate limited (exit 75). The head of #1."""
        sha = self.pr(1, {"f1.txt": "work 1\n"})
        self.serve([node(1, sha, created(1))] + [node(n, "%040x" % n, created(n), issues=[issue(n + 1000, "Todo")])
                                                for n in range(2, 61)])
        self.state["failPage"] = {"page": 2, "text": "secondary rate limit"}
        self.push_state()
        self.assertEqual(self.run_script().rc, 75)
        del self.state["failPage"]
        self.push_state()
        return sha

    def test_a_rerun_reads_every_page_again_so_a_pr_that_left_ready_is_not_merged(self):
        sha = self.saved_first_page()
        self.state["prs"][0] = node(1, sha, created(1), issues=[issue(101, "Rejected")])
        self.push_state()
        before = len(self.calls())
        data = self.assembled("--at", self.RESUMED)
        self.assertEqual(self.prs(data), [])
        self.assertEqual([[arg for arg in call if arg.startswith("cursor=")] for call in self.calls()[before:]],
                         [[], ["cursor=50"]])
        self.assertEqual(self.state_files(), [])

    def test_a_rerun_merges_a_pr_that_became_eligible_on_the_first_page_in_createdat_order(self):
        sha = self.saved_first_page()
        early = self.pr(24, {"f24.txt": "work 24\n"})  # created(24) is before created(1)
        self.state["prs"][23] = node(24, early, created(24))
        self.push_state()
        data = self.assembled("--at", self.RESUMED)
        self.assertEqual(self.prs(data), [24, 1])
        self.assertEqual(data["included"][1]["head"], sha)

    def test_state_older_than_15_minutes_is_ignored_and_discarded(self):
        self.idle(60)
        self.state["failPage"] = {"page": 2, "text": "secondary rate limit"}
        self.push_state()
        self.assertEqual(self.run_script().rc, 75)
        del self.state["failPage"]
        self.push_state()
        before = len(self.calls())
        self.assertEqual(self.run_script("--at", "2026-11-20T17:15:01Z").rc, 0)
        self.assertEqual(len(self.calls()) - before, 2)
        self.assertEqual(self.state_files(), [])

    def test_state_of_another_train_is_not_used(self):
        self.idle(60)
        self.state["failPage"] = {"page": 2, "text": "secondary rate limit"}
        self.push_state()
        self.assertEqual(self.run_script().rc, 75)
        del self.state["failPage"]
        self.push_state()
        before = len(self.calls())
        self.assertEqual(self.run_script("--train", "train/other").rc, 0)
        self.assertEqual(len(self.calls()) - before, 2)

    def test_the_train_prs_state_comes_from_this_runs_read_and_never_from_saved_state(self):
        self.idle(60)
        self.train_pr(draft=True)
        self.state["failPage"] = {"page": 2, "text": "secondary rate limit"}
        self.push_state()
        self.assertEqual(self.run_script().rc, 75)
        del self.state["failPage"]
        self.train_pr(draft=False)  # the merge loop marked it ready after the state was saved
        done = self.run_script("--at", "2026-11-20T17:05:00Z")
        self.assertEqual((done.rc, done.lines), (2, ["train-assemble: train %s is under test (#50 is not a draft); "
                                                     "nothing changed" % TRAIN]))
        self.assertEqual(self.run_folders(), [])

    def test_an_http_429_or_a_gate_message_is_a_rate_limit_too(self):
        self.idle(3)
        for text in ("gh: HTTP 429: Too Many Requests", "You have exceeded a secondary rate limit", "rate-limit"):
            with self.subTest(text):
                self.state["failAlways"] = text
                self.push_state()
                self.assertEqual(self.run_script().rc, 75)

    def test_another_gh_failure_is_exit_3_with_its_message_saved(self):
        self.idle(3)
        self.state["failAlways"] = "gh: Not Found (HTTP 404)"
        self.push_state()
        done = self.run_script()
        self.assertEqual(done.rc, 3, done.out)
        self.assertEqual(len(done.lines), 1)
        self.assertRegex(done.lines[0], r"^train-assemble: failed: gh api graphql failed \(exit 1\): gh: Not Found "
                                        r"\(HTTP 404\); log \S+gh-error\.txt$")
        self.assertEqual(self.state_files(), [])

    def test_a_reply_of_the_wrong_shape_is_exit_3(self):
        self.state["badReply"] = True
        self.push_state()
        done = self.run_script()
        self.assertEqual((done.rc, done.lines), (3, ["train-assemble: failed: gh api graphql returned output of the "
                                                    "wrong shape"]))


class ShortOutput(Base):
    """Criterion 11: at most 40 lines, detail in files, one JSON line with --json."""

    def chain(self, count):
        tree = self.git(self.work, "rev-parse", "trunk^{tree}")
        parent, refs, prs = self.git(self.work, "rev-parse", "trunk"), [], []
        for n in range(1, count + 1):
            parent = self.git(self.work, "commit-tree", tree, "-p", parent, "-m", "work of #%d" % n)
            refs.append("%s:refs/pull/%d/head" % (parent, n))
            prs.append(node(n, parent, "2026-11-20T00:%02d:00Z" % n))
        self.git(self.work, "push", "-q", "origin", *refs)
        self.serve(prs)

    def test_60_prs_print_at_most_40_lines_with_the_overflow_line_and_the_summary(self):
        self.chain(59)
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out)
        self.assertEqual(len(done.lines), 40)
        self.assertRegex(done.lines[-2], r"^train-assemble: 22 more lines in \S+/detail\.json$")
        with open(shlex.split(done.lines[-2])[-1], encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["lines"]), 60)
        self.assertTrue(done.lines[-1].startswith("train-assemble: train %s;" % TRAIN))
        self.assertEqual(sum(line.startswith("train-assemble: included #") for line in done.lines), 37)

    def test_json_is_one_compact_parseable_line_with_the_documented_keys(self):
        self.trio()
        done = self.run_script("--json")
        self.assertEqual(len(done.lines), 1)
        self.assertEqual(list(done.data), ["train", "base", "head", "included", "dropped", "moved", "resolutions",
                                           "record", "folder"])
        self.assertEqual(done.out, json.dumps(done.data, separators=(",", ":")) + "\n")

    def test_a_resolver_that_prints_500_lines_leaves_stdout_short_and_its_log_in_a_file(self):
        self.install(project_with(generatedFiles=[{"path": DECISIONS, "command": ["python3", "-I", "-B",
                                                                                  "tools/noisy.py"]}]))
        one, two = self.pr(1, ONE), self.pr(2, TWO)
        self.serve([node(1, one, created(1)), node(2, two, created(2))])
        done = self.run_script()
        self.assertEqual(done.rc, 0, done.out)
        self.assertLess(len(done.lines), 40)
        self.assertEqual(done.err, "")
        self.assertNotIn("noise line", done.out)
        data = self.run_script("--json").data
        with open(os.path.join(data["folder"], "resolver-2.log"), encoding="utf-8") as f:
            self.assertEqual(len(f.read().splitlines()), 500)

    def test_git_output_never_reaches_stdout_or_stderr(self):
        one, two = self.pr(1, {"a.txt": "one\n"}), self.pr(2, {"a.txt": "two\n"})
        self.serve([node(1, one, created(1)), node(2, two, created(2))])
        done = self.run_script()
        self.assertEqual(done.rc, 2)
        for word in ("CONFLICT", "Automatic merge", "Merge made", "Already up to date", "Fast-forward", "Updating"):
            self.assertNotIn(word, done.out + done.err)
        data = self.run_script("--json").data
        self.assertIn("CONFLICT", self.git_log(data))


class ExitCodes(Base):
    """Criterion 12: one case per exit code."""

    def test_0_nothing_wrong(self):
        self.trio()
        self.assertEqual(self.run_script().rc, 0)

    def test_1_bad_arguments(self):
        for args in (("--bogus",), ("--train",), ("--json", "--json"), ("positional",), ("--at",)):
            with self.subTest(args):
                done = self.run_script(*args, defaults=False)
                self.assertEqual(done.rc, 1, done.out)
                self.assertEqual(done.lines[-1], "train-assemble: usage: train-assemble [--train <name>] [--at <ISO "
                                                 "8601 UTC>] [--operator] [--json]")

    def test_2_something_found(self):
        one, two = self.pr(1, {"a.txt": "one\n"}), self.pr(2, {"a.txt": "two\n"})
        self.serve([node(1, one, created(1)), node(2, two, created(2))])
        self.assertEqual(self.run_script().rc, 2)

    def test_3_a_git_call_fails(self):
        self.serve([node(1, "1" * 40, created(1), issues=[issue(101, comments=[marker("1" * 40)])])])
        self.assertEqual(self.run_script().rc, 3)

    def test_75_rate_limited(self):
        self.state["failAlways"] = "API rate limit exceeded"
        self.push_state()
        self.assertEqual(self.run_script().rc, 75)

    def interrupted(self, signal_number):
        self.install(project_with(generatedFiles=[{"path": DECISIONS, "command": ["python3", "-I", "-B",
                                                                                  "tools/slow.py", os.path.join(
                                                                                      self.root, "marker")]}]))
        one, two = self.pr(1, ONE), self.pr(2, TWO)
        self.serve([node(1, one, created(1)), node(2, two, created(2))])
        process =subprocess.Popen([self.script, "--at", AT, "--train", TRAIN], env=self.env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, cwd=self.repo, start_new_session=True)
        marker_path = os.path.join(self.root, "marker")
        deadline = time.time() + 30
        while process.poll() is None and not os.path.exists(marker_path) and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(marker_path), "the run never reached its slow resolver")
        self.assertIsNone(process.poll())
        self.assertEqual(len(self.run_folders()), 1)
        process.send_signal(signal_number)
        out, err = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 128 + signal_number)
        self.assertEqual(err, "train-assemble: interrupted\n")
        self.assertNotIn("Traceback", out + err)
        self.assertEqual(self.run_folders(), [])

    def test_130_sigint_leaves_one_line_no_traceback_and_no_clone(self):
        self.interrupted(signal.SIGINT)

    def test_143_sigterm_does_the_same(self):
        self.interrupted(signal.SIGTERM)

    def test_129_sighup_does_the_same(self):
        self.interrupted(signal.SIGHUP)


class Hermetic(Base):
    """Criterion 13: nothing reaches GitHub or another host."""

    def test_the_origin_is_a_local_path_and_no_call_names_a_host(self):
        self.trio()
        done = self.run_script()
        origin = self.git(self.repo, "remote", "get-url", "origin")
        self.assertTrue(os.path.isabs(origin) and os.path.isdir(origin), origin)
        self.assertEqual(self.env["GIT_ALLOW_PROTOCOL"], "file")
        self.assertTrue(done.calls)
        for argv in done.calls:
            self.assertNotRegex(" ".join(argv), r"https?://|github\.com|@")
        self.assertNotRegex(self.git_log(self.run_script("--json").data), r"https?://|github\.com|ssh://")


class Portability(unittest.TestCase):
    """Criterion 15: no portability term in the new or changed files outside project.json."""

    def test_none_of_the_projects_terms_appears_in_the_kit_files_of_this_task(self):
        with open(os.path.join(PROCESS, "project.json"), encoding="utf-8") as f:
            terms = json.load(f)["portability"]["terms"]
        files = [os.path.join(SCRIPTS, name) for name in ("train-assemble", "train-assemble.py")]
        files += [os.path.join(HERE, "run_train_assemble.py"), os.path.join(PROCESS, "project.schema.json")]
        files += [os.path.join(HERE, "fake-gh-train-assemble", name) for name in ("gh", "fake_gh.py")]
        self.assertGreater(len(terms), 5)
        for path in files:
            with open(path, encoding="utf-8") as f:
                text = f.read().lower()
            for term in terms:
                with self.subTest((os.path.basename(path), term)):
                    self.assertNotIn(term.lower(), text)


if __name__ == "__main__":
    if "--source" in sys.argv[1:-1]:
        index = sys.argv.index("--source")
        SOURCE = os.path.abspath(sys.argv[index + 1])
        del sys.argv[index:index + 2]
    unittest.main()
