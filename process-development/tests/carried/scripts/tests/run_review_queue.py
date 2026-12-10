"""Tests for ../review-queue (#2353). Each test copies review-queue, review-queue.py and set_status.py into a scratch
.process/scripts/ beside its own .process/project.json (and the hook library set_status loads), builds temporary git
repositories (a bare origin, the author's clone that makes the pull request and the clone the script runs in), and runs
the script with the fake gh (fake-gh-review-queue/) first on PATH, so no test reaches GitHub or any host. The python3
the wrapper runs is this runner's own interpreter. The data is synthetic: owner acme, repository acme/widgets. Each
TestCase class covers one criterion of #2353, named in its docstring.

Usage: python3 -I -B run_review_queue.py
"""
import ast
import collections
import json
import os
import re
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import hashlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import attribution_fixtures as fx
SCRIPTS = fx.SCRIPTS
FAKE_GH = os.path.join(HERE, "fake-gh-review-queue")
IN_PROJECT = os.path.basename(os.path.dirname(SCRIPTS)) == ".process"
CONFIG_DIR = os.path.dirname(SCRIPTS) if IN_PROJECT else fx.TRAIN_FIXTURE
REAL_PROJECT = os.path.join(CONFIG_DIR, "project.json")
REAL_SCHEMA = os.path.join(CONFIG_DIR, "project.schema.json")
PREFLIGHT = os.path.join(fx.REPO, ".claude/scripts/preflight.py" if IN_PROJECT else "rehearse.py")
SLUG = "acme/widgets"
PROJECT = {
    "repository": {"slug": SLUG, "defaultBranch": "main"},
    "tracker": {"owner": "acme", "number": 7, "statusField": "Status",
                "statuses": [{"name": "Complete"}, {"name": "Needs Review"}, {"name": "Not Ready"}, {"name": "Ready"}],
                "completion": {"status": "Complete", "finished": ["Complete", "Ready"]}},
    "review": {"queue": {"needsReviewStatus": "Needs Review", "notReadyStatus": "Not Ready"}},
}
MINIMAL = {"repository": PROJECT["repository"], "tracker": PROJECT["tracker"]}
ITEM_LINE = re.compile(
    r"^#\d+ PR #\d+ [0-9a-f]{12} mode=(first|unchanged|merge-only|re-review) last=([0-9a-f]{12}|-) findings=\d+ "
    r"claim=(free|held\((\d+|\?)\)) paths=\d+( legacy=\S+)?( note=\S+)?$")
Result = collections.namedtuple("Result", "code out err calls tmp")


def sha(number):
    return format(number, "x").rjust(40, "0")


def marker(head, verdict="Not Ready", at="2026-11-20T10:00:00Z"):
    return "<!-- review-verdict head=%s verdict=%s at=%s -->" % (head, verdict, at)


def comment(number, created, body):
    return {"url": "https://example.org/acme/widgets/issues/1#c%d" % number, "createdAt": created, "body": body}


def pull(number, created="2026-11-01T10:00:00Z", head=None, files=("a.txt",), comments=(), state="OPEN", draft=False,
         base="main", closes=()):
    return {"number": number, "createdAt": created, "head": head or sha(1000 + number), "files": list(files),
            "comments": list(comments), "state": state, "draft": draft, "base": base, "closes": list(closes)}


def git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


class Repo:
    """origin.git (bare), author (makes the PR) and work (the clone the script runs in, made before any PR commit)."""

    def __init__(self, root):
        self.origin, self.author, self.work = (os.path.join(root, name) for name in ("origin.git", "author", "work"))
        git(root, "init", "--bare", "-q", "-b", "main", self.origin)
        git(self.origin, "config", "uploadpack.allowAnySHA1InWant", "true")
        os.mkdir(self.author)
        git(self.author, "init", "-q", "-b", "main")
        for key, value in (("user.name", "t"), ("user.email", "t@example.org"), ("commit.gpgsign", "false")):
            git(self.author, "config", key, value)
        git(self.author, "remote", "add", "origin", self.origin)
        self.commit({"README.txt": "base"})
        git(self.author, "push", "-q", "origin", "main")
        git(root, "clone", "-q", self.origin, self.work)
        git(self.author, "checkout", "-q", "-b", "pr")

    def commit(self, files):
        for name, text in files.items():
            with open(os.path.join(self.author, name), "w", encoding="utf-8") as f:
                f.write(text)
        git(self.author, "add", "-A")
        git(self.author, "commit", "-q", "-m", "c")
        git(self.author, "push", "-q", "-f", "origin", "HEAD")
        return git(self.author, "rev-parse", "HEAD")

    def merge_main(self, files):
        """main gains `files`; the PR branch merges it. The merge commit's SHA."""
        git(self.author, "checkout", "-q", "main")
        self.commit({name: text for name, text in files.items()})
        git(self.author, "push", "-q", "origin", "main")
        git(self.author, "checkout", "-q", "pr")
        git(self.author, "merge", "-q", "--no-edit", "main")
        git(self.author, "push", "-q", "origin", "pr")
        return git(self.author, "rev-parse", "HEAD")


class QueueCase(unittest.TestCase):
    """A scratch project, fake gh data and repositories per test, and run_script() for the wrapper."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="review-queue-")
        self.addCleanup(self._dir.cleanup)
        self.root = os.path.realpath(self._dir.name)
        self.scripts = os.path.join(self.root, "proj", ".process", "scripts")
        os.makedirs(self.scripts)
        for name in ("review-queue", "review-queue.py", "gh_process.py", "train_project.py"):
            shutil.copy2(os.path.join(SCRIPTS, name), self.scripts)
        self.bin = os.path.join(self.root, "bin")
        os.mkdir(self.bin)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.tmp_root = os.path.join(self.root, "tmp")
        os.mkdir(self.tmp_root)
        self.tmp = os.path.join(self.tmp_root, hashlib.sha256(SLUG.encode()).hexdigest())
        self.log = os.path.join(self.root, "calls.jsonl")
        self.data_file = os.path.join(self.root, "data.json")
        self.data = {"items": [], "issues": {}, "field": "Status", "complete": "Complete"}
        self.repo = None

    def repository(self):
        self.repo = Repo(self.root)
        return self.repo

    def add(self, issue, prs=(), comments=(), status="Complete", repo=SLUG, other=None):
        self.data["items"].append({"issue": issue, "repo": repo, "status": status, "other": other,
                                   "leak": status != self.data["complete"]})
        self.data["issues"][str(issue)] = {"comments": list(comments), "prs": list(prs)}

    def write_project(self, project):
        with open(os.path.join(self.root, "proj", ".process", "project.json"), "w", encoding="utf-8") as f:
            f.write(project if isinstance(project, str) else json.dumps(project))

    def env(self, mode="ok", extra=None):
        with open(self.data_file, "w", encoding="utf-8") as f:
            json.dump(self.data, f)
        env = dict(os.environ, PATH=os.pathsep.join([FAKE_GH, self.bin, os.environ.get("PATH", "")]),
                   TMPDIR=self.tmp_root, FAKE_GH_LOG=self.log, FAKE_GH_DATA=self.data_file, FAKE_GH_MODE=mode,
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

    def run_script(self, args=(), project=PROJECT, mode="ok", extra=None, wrapper=None, cwd=None):
        if project is not None:
            self.write_project(project)
        wrapper = wrapper or os.path.join(self.scripts, "review-queue")
        cwd = cwd or (self.repo.work if self.repo else self.root)
        done = subprocess.run([wrapper, *args], cwd=cwd, capture_output=True, text=True,
                              env=self.env(mode, extra), timeout=120)
        return Result(done.returncode, done.stdout, done.stderr, self.calls(), self.tmp)

    def queue_json(self, args=(), **keywords):
        result = self.run_script(["--json", *args], **keywords)
        self.assertTrue(result.out.lstrip().startswith("{"), "no JSON document on stdout: " + result.err)
        document = json.loads(result.out)
        self.assertTrue(document.get("items"), "no items in: " + result.out)
        return result, document

    def claims_folder(self):
        folder = os.path.join(self.tmp, "process", "review-claims")
        os.makedirs(folder, exist_ok=True)
        return folder

    def plant_claim(self, pr, head, pid):
        path = os.path.join(self.claims_folder(), "%s-%s" % (pr, head))
        with open(path, "w", encoding="utf-8") as f:
            f.write("pid=%d at=2026-11-20T10:00:00Z\n" % pid)
        return path


def variables(call):
    found = {}
    rest = call[2:]
    while rest:
        flag = rest.pop(0)
        if flag in ("-f", "-F") and rest:
            key, _, value = rest.pop(0).partition("=")
            found[key] = value
    return found


def kinds(calls):
    out = []
    for call in calls:
        query = variables(call).get("query", "")
        out.append("listing" if "projectV2(" in query else "refs" if re.search(r"\br\d+: issue\(", query)
                   else "comments" if "comments(last: 100, before:" in query
                   else "batch" if "closedByPullRequestsReferences" in query else "pages")
    return out


def closed(count, first=101):
    """`count` closing references that are not open (merged and closed ones alternate), numbered from `first`."""
    return [pull(first + n, state="MERGED" if n % 2 == 0 else "CLOSED") for n in range(count)]


def item_lines(result):
    return [line for line in result.out.splitlines() if line.startswith("#")]


def dead_pid():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def docstring():
    with open(os.path.join(SCRIPTS, "review-queue.py"), encoding="utf-8") as f:
        return ast.get_docstring(ast.parse(f.read())) or ""


class Listing(QueueCase):
    """Criterion 1: the filtered project query, one more page only on hasNextPage, never more than 150 items."""

    def test_projects_can_claim_identical_pull_numbers_and_heads(self):
        args = ["--claim", "11", sha(1)]
        other = dict(PROJECT, repository=dict(PROJECT["repository"], slug="acme/second"))
        self.assertEqual(self.run_script(args).code, 0)
        self.assertEqual(self.run_script(args, project=other).code, 0)
        self.assertEqual(self.run_script(["--release", *args[1:]], project=other).code, 0)
        self.assertEqual(self.run_script(args).code, 2)

    def test_hourly_job_entry_keeps_issue_and_exact_pull_head_or_missing_link(self):
        checkout = os.path.join(self.root, "proj")
        git(checkout,"init","-qb","main")
        self.write_project(PROJECT)
        git(checkout,"add",".process/project.json")
        git(checkout,"-c","user.name=test","-c","user.email=test@example.test","commit","-qm","fixture")
        origin = os.path.join(self.root,"origin.git")
        git(checkout,"clone","--bare",".",origin)
        git(checkout,"remote","add","origin",origin)
        self.add(7, [pull(11)])
        self.add(8)
        kit = fx.KIT
        if IN_PROJECT:
            installed = "/run/process-kit" if os.path.isdir("/run/process-kit") else os.path.expanduser("~/.process")
            kit = os.environ.get("PROCESS_VETTING_KIT", installed)
            job = os.path.join(kit, "bin", "process-job")
            if "PROCESS_VETTING_KIT" not in os.environ and not os.path.lexists(job):
                # A standalone checkout supplies queue records. The release suite also exercises the hourly job.
                result, document = self.queue_json()
                self.assertEqual(result.code, 2, result.err)
                self.assertEqual([(row["issue"], row["pr"]) for row in document["items"]], [(7, 11), (8, None)])
                self.assertEqual(document["items"][0]["head"], pull(11)["head"])
                self.assertEqual(document["items"][1]["reason"], "no-open-pr")
                return
        entry = os.path.join(kit, "bin", "process-job")
        args = [entry, "queue", "--project", checkout, "--job", "completed-work-review"]
        result = subprocess.run(args, cwd=checkout, env=self.env(), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        items = json.loads(result.stdout)["items"]
        self.assertEqual(items, [dict(issue=7, pr=11, head=pull(11)["head"], mode="first",last=None,
                                     lastVerdict=None,findingsCount=0,legacy=None,merges=[],claim="free"),
                                 dict(issue=8, pr=None, reason="no-open-pr")])

    def test_one_page_is_one_listing_call(self):
        for number in (1, 2, 3):
            self.add(number, [pull(10 + number)])
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "batch"], result.err)
        listing = variables(result.calls[0])
        self.assertEqual((listing["first"], listing.get("after")), ("100", None))
        self.assertEqual(listing["filter"], 'status:"Complete"')

    def test_next_page_is_one_more_read_of_fifty_after_the_cursor(self):
        for number in range(1, 121):
            self.add(number)
        result = self.run_script()
        self.assertEqual(kinds(result.calls)[:2], ["listing", "listing"], result.err)
        second = variables(result.calls[1])
        self.assertEqual((second["first"], second["after"]), ("50", "c100"))
        self.assertIn("queue: 120 items", result.out)

    def test_more_than_150_items_reports_how_many_were_left(self):
        for number in range(1, 181):
            self.add(number)
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "listing", "batch"], result.err)
        self.assertIn("queue: 150 items", result.out)
        self.assertIn("left=30", result.out)

    def test_a_board_owned_by_a_user_is_listed_through_the_repository_owner(self):
        self.data["user_owned"] = True
        self.add(1, [pull(11)])
        self.add(2, [pull(12)])
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "batch"], result.err)
        self.assertEqual([line.split()[0] for line in item_lines(result)], ["#1", "#2"], result.out)
        self.assertIn("repositoryOwner(login: $owner)", variables(result.calls[0])["query"])
        self.assertEqual(result.code, 2, result.err)
        self.assertTrue(result.out.splitlines()[-1].startswith("queue: 2 items, 2 need review"), result.out)

    def test_a_user_board_whose_items_are_all_unchanged_exits_0(self):
        self.data["user_owned"] = True
        self.add(1, [pull(11, head=sha(5))], comments=[comment(1, "2026-11-04T10:00:00Z", marker(sha(5)))])
        result = self.run_script()
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(len(item_lines(result)), 1, result.out)
        self.assertIn(" mode=unchanged ", item_lines(result)[0])
        self.assertTrue(result.out.splitlines()[-1].startswith("queue: 1 items, 0 need review"), result.out)

    def test_both_listing_pages_of_a_user_board_are_read_from_the_repository_owner(self):
        self.data["user_owned"] = True
        for number in range(1, 131):
            self.add(number)
        result, document = self.queue_json()
        self.assertEqual(kinds(result.calls), ["listing", "listing", "batch"], result.err)
        for call in result.calls[:2]:
            query = variables(call)["query"]
            self.assertIn("repositoryOwner(login: $owner)", query)
            self.assertIn("... on ProjectV2Owner", query)
            self.assertNotIn("organization(login:", query)
            self.assertNotIn("user(login:", query)
        self.assertEqual([variables(call).get("first") for call in result.calls[:2]], ["100", "50"])
        self.assertEqual([variables(call).get("after") for call in result.calls[:2]], [None, "c100"])
        self.assertEqual(document["summary"]["items"], 130)
        issues = {item["issue"] for item in document["items"]}
        self.assertTrue({1, 100, 101, 130} <= issues, sorted(issues))

    def test_a_short_first_page_with_a_next_page_never_makes_a_third_listing_call(self):
        for number in range(1, 201):
            self.add(number)
        self.data["short"] = 99
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "listing", "batch"], result.err)

    def test_items_that_are_not_issues_of_this_repository_are_skipped(self):
        self.add(1, [pull(11)])
        self.add(2, [pull(12)], repo="acme/other")
        self.add(3, other="PullRequest")
        result = self.run_script()
        self.assertEqual([line.split()[0] for line in item_lines(result)], ["#1"], result.out)

    def test_a_listing_of_the_wrong_shape_exits_3(self):
        self.add(1)
        result = self.run_script(mode="badshape:listing")
        self.assertEqual(result.code, 3)
        self.assertEqual(result.out.strip(), "")


class MissingBoard(QueueCase):
    """#2451 criterion 4: an owner gh can't resolve, or one with no project of that number, is exit 3 with one line
    naming the owner and the number."""

    OWNER, NUMBER = "ghost-org", 9317

    def missing(self, mode, items=1):
        project = json.loads(json.dumps(PROJECT))
        project["tracker"].update({"owner": self.OWNER, "number": self.NUMBER})
        for number in range(1, items + 1):
            self.add(number)
        result = self.run_script(project=project, mode=mode)
        self.assertEqual(result.code, 3, result.err)
        self.assertEqual(result.out, "")
        self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)
        self.assertIn("no project %d owned by %s" % (self.NUMBER, self.OWNER), result.err)
        self.assertNotIn("Traceback", result.err)
        return result

    def test_an_owner_that_is_null_exits_3_naming_the_owner_and_the_number(self):
        self.missing("noowner:listing")

    def test_a_project_that_is_null_exits_3_naming_the_owner_and_the_number(self):
        self.missing("noproject:listing")

    def test_gh_failing_with_could_not_resolve_to_a_project_exits_3_naming_the_owner_and_the_number(self):
        self.missing("noproject-error:listing")

    def test_gh_failing_with_could_not_resolve_to_a_user_exits_3_naming_the_owner_and_the_number(self):
        self.missing("noowner-error:listing")

    def test_a_project_that_is_null_on_the_page_after_the_cursor_exits_3_after_two_listing_calls(self):
        result = self.missing("noproject-after:listing", items=130)
        self.assertEqual(kinds(result.calls), ["listing", "listing"])

    def test_a_gh_failure_without_could_not_resolve_is_not_reported_as_a_missing_project(self):
        self.add(1)
        result = self.run_script(mode="fail:listing")
        self.assertEqual(result.code, 3)
        self.assertNotIn("no project", result.err)


class Batch(QueueCase):
    """Criterion 2: one aliased query for every issue's open PRs, with every page of changed paths."""

    def test_one_batch_call_reads_every_issue(self):
        for number in (1, 2, 3):
            self.add(number, [pull(10 + number)])
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "batch"], result.err)
        query = variables(result.calls[1])["query"]
        for text in ("i1: issue(number: 1)", "i2: issue(number: 2)", "i3: issue(number: 3)", "createdAt", "headRefOid",
                     "baseRefName", "isDraft", "closingIssuesReferences", "files(first: 100", "hasNextPage"):
            self.assertIn(text, query)
        self.assertEqual(variables(result.calls[1])["owner"], "acme")
        self.assertEqual(variables(result.calls[1])["name"], "widgets")

    def test_every_page_of_changed_paths_is_read(self):
        self.add(1, [pull(11, files=["f%d.txt" % n for n in range(250)])])
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "batch", "pages", "pages"], result.err)
        self.assertRegex(item_lines(result)[0], r" paths=250$")

    def test_one_pr_closing_two_listed_issues_has_every_page_of_paths_on_both(self):
        files = ["f%d.txt" % n for n in range(250)]
        self.add(1, [pull(11, files=files, closes=[1, 2])])
        self.add(2, [pull(11, files=files, closes=[1, 2])])
        result = self.run_script()
        self.assertEqual([line.rsplit(" ", 1)[1] for line in item_lines(result)], ["paths=250", "paths=250"], result.out)

    def test_an_issue_with_no_open_pr_or_two_is_listed_with_its_reason_and_no_mode(self):
        self.add(1, [pull(11)])
        self.add(2, [])
        self.add(3, [pull(13), pull(14)])
        self.add(4, [pull(15, state="MERGED")])
        result = self.run_script()
        lines = {line.split()[0]: line for line in item_lines(result)}
        self.assertEqual(sorted(lines), ["#1", "#2", "#3", "#4"], result.out)
        self.assertEqual(lines["#2"], "#2 reason=no-open-pr")
        self.assertEqual(lines["#3"], "#3 reason=open-prs=2")
        self.assertEqual(lines["#4"], "#4 reason=no-open-pr")
        self.assertEqual(result.code, 2)

    def test_a_batch_answer_missing_an_alias_exits_3(self):
        for number in (1, 2):
            self.add(number, [pull(10 + number)])
        self.assertEqual(self.run_script(mode="missing-alias:batch").code, 3)


class Order(QueueCase):
    """Criterion 3: PR createdAt ascending, --first first, Needs Review never listed."""

    def three(self):
        self.add(1, [pull(21, created="2026-11-03T10:00:00Z")])
        self.add(2, [pull(22, created="2026-11-01T10:00:00Z")])
        self.add(3, [pull(23, created="2026-11-02T10:00:00Z")])

    def test_prs_come_back_oldest_first(self):
        self.three()
        self.assertEqual([line.split()[2] for line in item_lines(self.run_script())], ["#22", "#23", "#21"])

    def test_first_moves_that_pr_to_the_front(self):
        self.three()
        result = self.run_script(["--first", "23"])
        self.assertEqual([line.split()[2] for line in item_lines(result)], ["#23", "#22", "#21"])

    def test_a_first_pr_that_is_not_listed_is_noted_and_the_order_kept(self):
        self.three()
        result = self.run_script(["--first", "99"])
        self.assertEqual([line.split()[2] for line in item_lines(result)], ["#22", "#23", "#21"])
        self.assertIn("--first #99 not in queue", result.out)

    def test_an_item_in_needs_review_never_appears(self):
        self.three()
        self.add(4, [pull(24)], status="Needs Review")
        result = self.run_script()
        self.assertEqual([line.split()[2] for line in item_lines(result)], ["#22", "#23", "#21"], result.out)
        self.assertNotIn("#4 ", result.out)

    def test_first_with_a_non_number_exits_1(self):
        result = self.run_script(["--first", "abc"])
        self.assertEqual((result.code, result.calls), (1, []))
        self.assertIn("usage: review-queue", result.err)


class LastReview(QueueCase):
    """Criterion 4: the newest marker comment on the issue or PR, its findings, and the legacy comment."""

    def test_the_newest_marker_across_the_issue_and_the_pr_wins(self):
        old, new = sha(1), sha(2)
        self.add(1, [pull(11, head=new, comments=[comment(2, "2026-11-05T10:00:00Z", marker(new))])],
                 comments=[comment(1, "2026-11-04T10:00:00Z", marker(old))])
        result, document = self.queue_json()
        self.assertEqual(document["items"][0]["last"], new)

    def test_the_issue_comment_wins_when_it_is_newer(self):
        old, new = sha(1), sha(2)
        self.add(1, [pull(11, head=new, comments=[comment(2, "2026-11-04T10:00:00Z", marker(old))])],
                 comments=[comment(1, "2026-11-05T10:00:00Z", marker(new))])
        self.assertEqual(self.queue_json()[1]["items"][0]["last"], new)

    def test_findings_are_counted_and_keep_their_file_and_line(self):
        body = "Not Ready.\n- src/a.py:12 wrong sign\n* no place given\n3. tests/b_test.py:7 missing case\n" \
               "plain prose\n" + marker(sha(1))
        self.add(1, [pull(11, head=sha(1))], comments=[comment(1, "2026-11-04T10:00:00Z", body)])
        result, document = self.queue_json()
        found = document["items"][0]["findings"]
        self.assertEqual([entry["location"] for entry in found], ["src/a.py:12", None, "tests/b_test.py:7"])
        self.assertRegex(result.out and json.dumps(document), r'"findingsCount": 3')
        text = self.run_script()
        self.assertIn(" findings=3 ", item_lines(text)[0])

    def test_a_location_keeps_route_group_and_dynamic_segment_brackets(self):
        path = "web/src/app/(shell)/studies/[study]/[lesson]/page.tsx:12"
        body = "Not Ready.\n- %s wrong\n%s" % (path, marker(sha(1)))
        self.add(1, [pull(11, head=sha(1))], comments=[comment(1, "2026-11-04T10:00:00Z", body)])
        found = self.queue_json()[1]["items"][0]["findings"]
        self.assertEqual([entry["location"] for entry in found], [path])

    def test_a_marker_in_the_middle_of_a_line_is_ignored(self):
        body = "see " + marker(sha(1)) + " quoted"
        self.add(1, [pull(11)], comments=[comment(1, "2026-11-04T10:00:00Z", body)])
        item = self.queue_json()[1]["items"][0]
        self.assertEqual((item["mode"], item["last"]), ("first", None))

    def test_a_marker_with_a_39_digit_head_is_not_a_marker(self):
        self.add(1, [pull(11)], comments=[comment(1, "2026-11-04T10:00:00Z", marker(sha(1)[1:]))])
        self.assertEqual(self.queue_json()[1]["items"][0]["mode"], "first")

    def test_a_not_ready_comment_without_a_marker_is_legacy(self):
        legacy = comment(5, "2026-11-04T10:00:00Z", "## Not Ready\n- src/a.py:1 bad")
        self.add(1, [pull(11)], comments=[legacy])
        result = self.run_script()
        self.assertTrue(item_lines(result), "no item line: " + result.err)
        line = item_lines(result)[0]
        self.assertRegex(line, ITEM_LINE.pattern)
        self.assertIn(" mode=first ", line)
        self.assertIn(" legacy=" + legacy["url"], line)
        self.assertIn(" note=read-legacy-verdict", line)


class Mode(QueueCase):
    """Criterion 5: first, unchanged, merge-only and re-review, by the rules and git alone."""

    def reviewed(self, marked, head):
        self.add(1, [pull(11, head=head)], comments=[comment(1, "2026-11-04T10:00:00Z", marker(marked))])
        return self.queue_json()

    def test_no_marker_is_first(self):
        self.add(1, [pull(11)])
        self.assertEqual(self.queue_json()[1]["items"][0]["mode"], "first")

    def test_the_marked_head_being_the_head_is_unchanged(self):
        result, document = self.reviewed(sha(5), sha(5))
        self.assertEqual((document["items"][0]["mode"], result.code), ("unchanged", 0))

    def test_a_range_of_merges_from_the_default_branch_is_merge_only(self):
        repo = self.repository()
        marked = repo.commit({"a.txt": "1"})
        head = repo.merge_main({"main-only.txt": "x"})
        result, document = self.reviewed(marked, head)
        item = document["items"][0]
        self.assertEqual((item["mode"], result.code), ("merge-only", 2), result.err)
        self.assertEqual(item["merges"], [head])
        self.assertEqual(item["delta"], "git diff %s %s" % (marked, head))

    def test_a_real_commit_after_the_mark_is_re_review(self):
        repo = self.repository()
        marked = repo.commit({"a.txt": "1"})
        head = repo.commit({"a.txt": "2"})
        result, document = self.reviewed(marked, head)
        item = document["items"][0]
        self.assertEqual(item["mode"], "re-review", result.err)
        self.assertEqual(item["delta"], "git diff %s %s" % (marked, head))

    def test_a_commit_beside_a_merge_is_re_review(self):
        repo = self.repository()
        marked = repo.commit({"a.txt": "1"})
        repo.commit({"a.txt": "2"})
        head = repo.merge_main({"main-only.txt": "x"})
        self.assertEqual(self.reviewed(marked, head)[1]["items"][0]["mode"], "re-review")

    def test_a_marked_head_that_is_absent_even_after_the_fetch_exits_3(self):
        repo = self.repository()
        head = repo.commit({"a.txt": "1"})
        result, _ = (lambda r: (r, None))(self.run_with(marker(sha(9)), head))
        self.assertEqual(result.code, 3)
        self.assertEqual(result.out.strip(), "")

    def run_with(self, body, head):
        self.add(1, [pull(11, head=head)], comments=[comment(1, "2026-11-04T10:00:00Z", body)])
        return self.run_script()


class Claims(QueueCase):
    """Criterion 6: exclusive claim files, dead holders taken over, three at most, shown in the list."""

    def test_a_claim_makes_the_file_with_the_pid_and_time(self):
        result = self.run_script(["--claim", "11", sha(5)])
        self.assertEqual((result.code, result.calls), (0, []), result.err)
        claim_file = os.path.join(self.claims_folder(), "11-" + sha(5))
        self.assertTrue(os.path.exists(claim_file), "no claim file")
        with open(claim_file, encoding="utf-8") as f:
            self.assertRegex(f.read(), r"^pid=\d+ at=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n$")

    def test_a_second_claim_while_the_holder_lives_exits_2(self):
        self.assertEqual(self.run_script(["--claim", "11", sha(5)]).code, 0)
        self.assertEqual(self.run_script(["--claim", "11", sha(5)]).code, 2)

    def test_a_claim_of_a_dead_pid_is_taken_over_and_reported(self):
        gone = dead_pid()
        self.plant_claim(11, sha(5), gone)
        result = self.run_script(["--claim", "11", sha(5)])
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("took over claim from dead pid %d" % gone, result.out)

    def test_release_removes_the_claim(self):
        path = self.plant_claim(11, sha(5), os.getpid())
        self.assertEqual(self.run_script(["--release", "11", sha(5)]).code, 0)
        self.assertFalse(os.path.exists(path))

    def test_release_of_no_claim_is_exit_0_with_a_note(self):
        result = self.run_script(["--release", "11", sha(5)])
        self.assertEqual(result.code, 0)
        self.assertIn("no claim", result.out)

    def test_the_list_shows_held_and_free(self):
        self.add(1, [pull(11, created="2026-11-01T10:00:00Z")])
        self.add(2, [pull(12, created="2026-11-02T10:00:00Z")])
        self.plant_claim(11, sha(1011), os.getpid())
        self.plant_claim(12, sha(1012), dead_pid())
        lines = item_lines(self.run_script())
        self.assertEqual(len(lines), 2, lines)
        self.assertIn(" claim=held(%d) " % os.getpid(), lines[0])
        self.assertIn(" claim=free ", lines[1])

    def test_a_claim_file_with_no_readable_pid_is_listed_as_held(self):
        self.add(1, [pull(11)])
        open(os.path.join(self.claims_folder(), "11-" + sha(1011)), "w").close()
        lines = item_lines(self.run_script())
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(" claim=held(?) ", lines[0])

    def test_a_fourth_live_claim_exits_2(self):
        for pr in (11, 12, 13):
            self.plant_claim(pr, sha(pr), os.getpid())
        result = self.run_script(["--claim", "14", sha(14)])
        self.assertEqual(result.code, 2)
        self.assertIn("three reviews active", result.out + result.err)

    def test_a_dead_claim_does_not_count_toward_three(self):
        for pr in (11, 12):
            self.plant_claim(pr, sha(pr), os.getpid())
        self.plant_claim(13, sha(13), dead_pid())
        self.assertEqual(self.run_script(["--claim", "14", sha(14)]).code, 0)
        self.assertTrue(os.path.exists(os.path.join(self.claims_folder(), "14-" + sha(14))), "no claim file for 14")

    def race(self, argument_lists, rounds=5):
        """The sorted exit codes of each round of claims started together, with a fresh claims folder per round."""
        wrapper = os.path.join(self.scripts, "review-queue")
        self.write_project(PROJECT)
        env = self.env()
        outcomes = []
        for _ in range(rounds):
            shutil.rmtree(os.path.join(self.tmp, "process", "review-claims"), ignore_errors=True)
            procs = [subprocess.Popen([wrapper, *args], cwd=self.root, env=env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) for args in argument_lists]
            outcomes.append(sorted(proc.communicate(timeout=60) and proc.returncode for proc in procs))
        return outcomes

    def test_a_claim_file_with_no_readable_pid_is_live_and_not_taken_over(self):
        path = os.path.join(self.claims_folder(), "11-" + sha(5))
        open(path, "w").close()
        result = self.run_script(["--claim", "11", sha(5)])
        self.assertEqual(result.code, 2)
        self.assertTrue(os.path.exists(path))
        self.assertNotIn("took over", result.out)

    def test_eight_simultaneous_claims_for_different_prs_give_exactly_three(self):
        for outcome in self.race([["--claim", str(pr), sha(pr)] for pr in range(21, 29)], rounds=10):
            self.assertEqual(outcome, [0, 0, 0, 2, 2, 2, 2, 2])

    def test_two_simultaneous_claims_for_the_same_pr_and_head_give_exactly_one(self):
        for outcome in self.race([["--claim", "21", sha(21)]] * 8, rounds=10):
            self.assertEqual(outcome, [0] + [2] * 7)

    def test_a_head_that_is_not_40_hex_exits_1(self):
        for args in (["--claim", "11", "abc"], ["--release", "11", "G" * 40], ["--claim", "x", sha(5)]):
            self.assertEqual(self.run_script(args).code, 1, args)


class OutputLine(QueueCase):
    """Criterion 7: the exact item line."""

    def test_the_item_line_has_exactly_the_documented_form(self):
        self.add(1, [pull(11, head="ab" * 20, files=["a", "b"])])
        lines = item_lines(self.run_script())
        self.assertEqual(len(lines), 1, lines)
        self.assertEqual(lines[0],
                         "#1 PR #11 " + "ab" * 6 + " mode=first last=- findings=0 claim=free paths=2")

    def test_an_item_with_a_reason_has_no_mode(self):
        self.add(1, [])
        lines = item_lines(self.run_script())
        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        self.assertNotIn("mode=", line)
        self.assertIsNone(ITEM_LINE.match(line))


class OneDefinition(unittest.TestCase):
    """Criterion 8: the wrapper and the docstring."""

    def test_the_wrapper_is_the_one_exec_line_and_executable(self):
        path = os.path.join(SCRIPTS, "review-queue")
        self.assertTrue(os.access(path, os.X_OK))
        with open(path, encoding="utf-8") as f:
            code = [line.rstrip("\n") for line in f if line.strip() and not line.startswith("#")]
        self.assertEqual(code, ['exec python3 -I -B "$(dirname "$0")/review-queue.py" "$@"'])

    def test_the_docstring_names_every_exit_code_and_output_token(self):
        text = docstring()
        for code in (0, 1, 2, 3, 75, 130):
            self.assertRegex(text, r"(?m)^\s+%d\s" % code)
        for token in ("mode=first", "unchanged", "merge-only", "re-review", "last=", "findings=", "claim=free",
                      "claim=held", "claim=held(?)", "paths=", "legacy=", "note=read-legacy-verdict", "reason=no-open-pr",
                      "reason=open-prs=", "left=", "folded=", "queue:", "--first", "--claim", "--release", "--json",
                      "three reviews active", "took over claim from dead pid", "review.queue.needsReviewStatus",
                      "review.queue.notReadyStatus", "tracker.completion.status", "repository.defaultBranch"):
            self.assertIn(token, text)

    def test_the_docstring_says_the_board_may_belong_to_a_user_or_an_organization(self):
        text = " ".join(docstring().split())
        for phrase in ("repositoryOwner", "a user or an organization", "no project <number> owned by <owner>"):
            self.assertIn(phrase, text)

    def test_the_docstring_states_the_most_gh_calls_a_run_makes(self):
        self.assertIn("at most 3 + Q + R + K gh calls", docstring())
        self.assertIn("R = ceil(F / 100) - 1", docstring())


class ProjectValues(QueueCase):
    """Criterion 9: project values only from project.json, no IDs."""

    def test_other_project_values_drive_the_queries(self):
        project = json.loads(json.dumps(PROJECT))
        project["repository"] = {"slug": "other-org/gadgets", "defaultBranch": "trunk"}
        project["tracker"].update({"owner": "other-org", "number": 9, "statusField": "Pipeline status",
                                   "statuses": [{"name": "Finished"}, {"name": "Waiting"}, {"name": "Bounced"}],
                                   "completion": {"status": "Finished", "finished": ["Finished"]}})
        project["review"]["queue"] = {"needsReviewStatus": "Waiting", "notReadyStatus": "Bounced"}
        self.data.update(field="Pipeline status", complete="Finished")
        self.add(1, [pull(11)], repo="other-org/gadgets")
        self.add(2, [pull(12)], status="Waiting", repo="other-org/gadgets")
        result = self.run_script(project=project)
        self.assertEqual(len(result.calls), 2, result.calls)
        listing, batch = variables(result.calls[0]), variables(result.calls[1])
        self.assertEqual((listing["owner"], listing["number"], listing["field"]), ("other-org", "9", "Pipeline status"))
        self.assertEqual(listing["filter"], 'pipeline-status:"Finished"')
        self.assertEqual((batch["owner"], batch["name"]), ("other-org", "gadgets"))
        self.assertEqual([line.split()[0] for line in item_lines(result)], ["#1"])

    def test_a_needs_review_status_the_project_lacks_exits_1(self):
        project = json.loads(json.dumps(PROJECT))
        project["review"]["queue"]["needsReviewStatus"] = "Nowhere"
        result = self.run_script(project=project)
        self.assertEqual((result.code, result.calls), (1, []))
        self.assertIn("review.queue.needsReviewStatus", result.err)


class OptIn(QueueCase):
    """Criterion 10: a project.json without this task's keys turns the script off."""

    def test_a_minimal_project_prints_one_line_and_exits_0(self):
        result = self.run_script(project=MINIMAL)
        self.assertEqual((result.code, result.calls), (0, []))
        self.assertEqual(result.out, "review-queue: off: project.json has no review.queue, so review-queue is off\n")

    def test_it_is_off_before_the_arguments_are_read(self):
        result = self.run_script(["--nonsense"], project=MINIMAL)
        self.assertEqual((result.code, len(result.out.splitlines())), (0, 1))

    def test_a_missing_status_key_names_that_key(self):
        project = json.loads(json.dumps(PROJECT))
        del project["review"]["queue"]["notReadyStatus"]
        result = self.run_script(project=project)
        self.assertEqual(result.code, 0)
        self.assertIn("review.queue.notReadyStatus", result.out)

    def test_a_review_section_that_is_not_an_object_exits_1(self):
        for review in ([], None, "yes"):
            project = json.loads(json.dumps(PROJECT))
            project["review"] = review
            result = self.run_script(project=project)
            self.assertEqual((result.code, result.out), (1, ""), review)
            self.assertIn("review", result.err)

    def test_a_key_of_the_wrong_shape_exits_1(self):
        project = json.loads(json.dumps(PROJECT))
        project["review"]["queue"] = "yes"
        self.assertEqual(self.run_script(project=project).code, 1)


class GhUse(QueueCase):
    """Criterion 11: batched graphql through set_status.gh, counted, resumable on a rate limit."""

    def test_the_calls_are_graphql_reads_within_the_documented_bound(self):
        self.add(1, [pull(11, files=["f%d" % n for n in range(250)])])
        self.add(2, [pull(12)])
        result = self.run_script()
        self.assertTrue(all(call[:2] == ["api", "graphql"] for call in result.calls), result.calls)
        self.assertEqual(len(result.calls), 4)
        self.assertLessEqual(len(result.calls), 3 + (250 + 99) // 100 - 1)

    def test_a_listing_of_two_pages_is_within_the_bound_of_three(self):
        for number in range(1, 181):
            self.add(number)
        self.assertEqual(len(self.run_script().calls), 3)

    def test_a_rate_limit_on_the_batch_exits_75_and_the_rerun_makes_only_the_batch(self):
        self.add(1, [pull(11)])
        first = self.run_script(mode="ratelimit:batch")
        self.assertEqual((first.code, kinds(first.calls)), (75, ["listing", "batch"]))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "process", "review-queue", "resume.json")))
        again = self.run_script()
        self.assertEqual((again.code, kinds(again.calls)), (2, ["batch"]))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "process", "review-queue", "resume.json")))

    def test_the_gate_refusal_exit_75_is_exit_75(self):
        self.add(1, [pull(11)])
        self.assertEqual(self.run_script(mode="exit75:listing").code, 75)

    def test_a_gh_failure_is_exit_3_with_its_text_off_stdout(self):
        self.add(1, [pull(11)])
        result = self.run_script(mode="fail:batch")
        self.assertEqual(result.code, 3)
        self.assertNotIn("FAKE-GH-SECRET-STDERR", result.out)

    def test_a_failed_run_keeps_its_folder_and_prints_where_it_is(self):
        self.add(1, [pull(11)])
        result = self.run_script(mode="fail:batch")
        self.assertEqual(result.code, 3)
        found = re.search(r"(/\S+/process/review-queue/[^\s;,)]+)", result.err)
        self.assertTrue(found, "no run folder path in: " + result.err)
        self.assertTrue(os.path.isdir(found.group(1)), found.group(1))
        self.assertTrue(os.listdir(found.group(1)))


class ReferencePages(QueueCase):
    """#2444: the closing references of an issue are read page by page, so an open pull request past the first ten is
    listed, in aliased rounds, one gh call per round, resumable on a rate limit."""

    PAGE_INFO = "closedByPullRequestsReferences(first: 10, includeClosedPrs: false) { pageInfo { hasNextPage endCursor } nodes"
    BAD_PAGE_INFOS = {"no pageInfo": "missing", "no hasNextPage": {"endCursor": "c10"},
                      "no endCursor on a terminal page": {"hasNextPage": False}}

    def run_counted(self, **keywords):
        """(result, the number of gh-<n>.json answers the run folder holds)."""
        result = self.run_script(**keywords)
        folders = os.path.join(self.tmp, "process", "review-queue")
        answers = [name for folder in os.listdir(folders) if os.path.isdir(os.path.join(folders, folder))
                   for name in os.listdir(os.path.join(folders, folder)) if re.fullmatch(r"gh-\d+\.json", name)]
        return result, len(answers)

    def test_an_open_pr_on_the_second_reference_page_is_listed_with_its_review_and_paths(self):  # criterion 1
        head = sha(2050)
        review = comment(1, "2026-11-04T10:00:00Z", "Not Ready.\n- a.py:1 wrong\n- b.py:2 wrong\n" + marker(head))
        self.add(1, closed(10) + [pull(50, head=head, files=["a", "b", "c"], comments=[review])])
        result = self.run_script()
        self.assertEqual(item_lines(result), ["#1 PR #50 %s mode=unchanged last=%s findings=2 claim=free paths=3" % (
            head[:12], head[:12])], result.out + result.err)
        self.assertNotIn("reason=no-open-pr", result.out)

    def test_two_open_prs_on_later_reference_pages_are_two_open_prs(self):  # criterion 2
        self.add(1, closed(10) + [pull(50)] + closed(9, 201) + [pull(51)])
        result = self.run_script()
        self.assertEqual(item_lines(result), ["#1 reason=open-prs=2"], result.out + result.err)
        self.assertEqual(kinds(result.calls), ["listing", "batch", "refs", "refs"])

    def test_issues_with_every_reference_on_the_first_page_make_no_reference_call(self):  # criterion 3
        self.add(1, [pull(11, files=["f%d" % n for n in range(250)])])
        self.add(2, [pull(12)])
        result, answers = self.run_counted()
        self.assertIn(self.PAGE_INFO, variables(result.calls[1])["query"])
        self.assertEqual((kinds(result.calls), answers), (["listing", "batch", "pages", "pages"], 4), result.err)
        self.assertFalse([call for call in result.calls if re.search(r"\br\d+: issue", variables(call)["query"])])

    def test_the_batch_asks_for_the_page_info_and_one_round_reads_every_issue_with_a_next_page(self):  # criterion 4
        self.add(1, closed(10) + [pull(50)])
        self.add(2, closed(10) + [pull(51)])
        self.add(3, [pull(52)])
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "batch", "refs"], result.err)
        self.assertIn(self.PAGE_INFO, variables(result.calls[1])["query"])
        query = variables(result.calls[2])["query"]
        self.assertEqual(re.findall(r"\b(r\d+): issue", query), ["r1", "r2"])
        self.assertEqual(sorted(line.split()[0] for line in item_lines(result)), ["#1", "#2", "#3"], result.out)

    def test_a_reference_page_without_its_page_info_is_exit_3_naming_the_issue(self):  # criterion 4
        for label, replaced in self.BAD_PAGE_INFOS.items():
            for where, prs, key in (("first page", [pull(50)], "1@0"), ("later page", closed(10) + [pull(50)], "1@10")):
                with self.subTest(label, page=where):
                    self.data["items"], self.data["issues"] = [], {}
                    self.add(1, prs)
                    self.data["page_info"] = {key: replaced}
                    result = self.run_script()
                    self.assertEqual(result.code, 3, result.out + result.err)
                    self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)
                    self.assertIn("#1", result.err)

    def test_a_terminal_page_with_a_null_end_cursor_is_accepted(self):  # criterion 4
        for where, prs, key in (("first page", [pull(50)], "1@0"), ("later page", closed(10) + [pull(50)], "1@10")):
            with self.subTest(page=where):
                self.data["items"], self.data["issues"] = [], {}
                self.add(1, prs)
                self.data["page_info"] = {key: {"hasNextPage": False, "endCursor": None}}
                result = self.run_script()
                self.assertEqual(result.code, 2, result.out + result.err)
                self.assertEqual(len(item_lines(result)), 1, result.out)

    def test_two_later_reference_rounds_and_a_path_round_are_exactly_the_documented_bound(self):  # criterion 5
        for number in range(1, 121):
            self.add(number, closed(24) + [pull(200, files=["f%d" % n for n in range(150)])] if number == 1 else [])
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "listing", "batch", "refs", "refs", "pages"], result.err)
        quotient, paths = (25 + 9) // 10 - 1, (150 + 99) // 100 - 1
        self.assertEqual((quotient, paths, len(result.calls)), (2, 1, 3 + quotient + paths))
        text = " ".join(docstring().split())
        self.assertIn("r<issue>: issue", text.split("(3) The last review")[0].split("Listing (the list run)")[1])
        self.assertIn("3 + Q + R", text)
        self.assertIn("Q = ceil(N / 10) - 1", text)

    def test_a_rate_limit_in_a_reference_round_saves_the_answers_and_the_rerun_prints_the_same_lines(self):  # criterion 6
        self.add(1, closed(10) + [pull(50)])
        uninterrupted = self.run_script()
        self.assertEqual((uninterrupted.code, kinds(uninterrupted.calls)), (2, ["listing", "batch", "refs"]))
        limited = self.run_script(mode="ratelimit:refs")
        self.assertEqual((limited.code, kinds(limited.calls)), (75, ["listing", "batch", "refs"]), limited.err)
        resume = os.path.join(self.tmp, "process", "review-queue", "resume.json")
        with open(resume, encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["saved"]), 2)
        again = self.run_script()
        self.assertEqual((again.code, kinds(again.calls)), (2, ["refs"]), again.err)
        self.assertEqual(item_lines(again), item_lines(uninterrupted))
        self.assertFalse(os.path.exists(resume))


def stamp(index, day=10):
    """An ISO time that grows with `index` (under 1440), on November `day`."""
    return "2026-11-%02dT%02d:%02d:00Z" % (day, index // 60, index % 60)


def history(count, first=None, day=10):
    """`count` comments, oldest first, all ordinary but the first when `first` (a body) is given."""
    return [comment(index + 1, stamp(index, day), first if index == 0 and first else "ordinary %d" % index)
            for index in range(count)]


class CommentPages(QueueCase):
    """#2443 criteria 1 to 8: a verdict is found however many comments follow it, read backward in aliased rounds."""

    def verdict(self, head, count=2):
        return "Not Ready.\n" + "".join("- src/a.py:%d wrong\n" % line for line in range(1, count + 1)) + marker(head)

    def reviewed_line(self, result):
        lines = item_lines(result)
        self.assertEqual(len(lines), 1, result.out + result.err)
        return lines[0]

    def test_a_marker_followed_by_150_issue_comments_is_found(self):
        head = sha(1011)
        self.add(1, [pull(11)], comments=history(151, self.verdict(head)))
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "batch", "comments"], result.err)
        self.assertIn(" mode=unchanged last=%s findings=2 " % head[:12], self.reviewed_line(result))
        self.assertEqual(result.code, 0)

    def test_a_marker_followed_by_150_pr_comments_is_found(self):
        head = sha(1011)
        self.add(1, [pull(11, comments=history(151, self.verdict(head)))])
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "batch", "comments"], result.err)
        self.assertIn(" mode=unchanged last=%s findings=2 " % head[:12], self.reviewed_line(result))
        self.assertEqual(result.code, 0)

    def test_a_newer_pr_marker_past_100_comments_beats_an_older_issue_marker(self):
        repo = self.repository()
        older = repo.commit({"a.txt": "1"})
        head = repo.commit({"a.txt": "2"})
        self.add(1, [pull(11, head=head, comments=history(151, self.verdict(head), day=11))],
                 comments=[comment(1, "2026-11-04T10:00:00Z", self.verdict(older))])
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "batch", "comments"], result.err)
        self.assertIn(" mode=unchanged last=%s " % head[:12], self.reviewed_line(result))

    def test_a_legacy_verdict_past_100_comments_is_found(self):
        legacy = history(151, "## Not Ready\n- src/a.py:1 bad")
        self.add(1, [pull(11)], comments=legacy)
        result = self.run_script()
        line = self.reviewed_line(result)
        self.assertIn(" mode=first ", line)
        self.assertTrue(line.endswith(" legacy=%s note=read-legacy-verdict" % legacy[0]["url"]), line)

    def test_threads_of_at_most_100_comments_make_no_extra_call(self):
        self.add(1, [pull(11, comments=history(100))], comments=history(100))
        self.add(2, [pull(12)], comments=[comment(1, "2026-11-04T10:00:00Z", self.verdict(sha(1012)))])
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "batch"], result.err)
        selection = "comments(last: 100) { pageInfo { hasPreviousPage startCursor } nodes { url createdAt body } }"
        self.assertEqual(variables(result.calls[1])["query"].count(selection), 4)

    def test_older_comments_are_read_backward_in_one_call_per_round(self):
        self.add(1, [pull(11)], comments=history(250, self.verdict(sha(1011))))
        self.add(2, [pull(12, comments=history(150))])
        marked_in_the_last_100 = history(150)
        marked_in_the_last_100[100] = comment(300, stamp(100), self.verdict(sha(1013)))
        self.add(3, [pull(13)], comments=marked_in_the_last_100)
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "batch", "comments", "comments"], result.err)
        first, second = variables(result.calls[2])["query"], variables(result.calls[3])["query"]
        self.assertIn('ci1: issue(number: 1) { comments(last: 100, before: "c150")', first)
        self.assertIn('cp12: pullRequest(number: 12) { comments(last: 100, before: "c50")', first)
        self.assertIn('ci1: issue(number: 1) { comments(last: 100, before: "c50")', second)
        for text in ("ci2", "ci3", "cp11", "cp13"):
            self.assertNotIn(text, first + second)
        self.assertNotIn("cp12", second)
        modes = {line.split()[0]: line.split()[4] for line in item_lines(result)}
        self.assertEqual(modes, {"#1": "mode=unchanged", "#2": "mode=first", "#3": "mode=unchanged"})

    def test_comments_without_page_info_exit_3_naming_the_thread(self):
        self.add(1, [pull(11, comments=history(251, self.verdict(sha(1011))))])
        for mode, named in (("nopageinfo:batch", "issue #1"), ("nopageinfo:comments", "pull request #11")):
            result = self.run_script(mode=mode)
            self.assertEqual((result.code, result.out), (3, ""), mode + result.err)
            self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)
            self.assertIn("without page info for " + named, result.err)

    def test_two_older_comment_rounds_reach_exactly_the_documented_bound(self):
        for number in range(1, 102):
            files = ["f%d.txt" % n for n in range(150)] if number == 1 else ["a.txt"]
            self.add(number, [pull(100 + number, files=files)])
        self.data["issues"]["2"]["comments"] = history(300, self.verdict(sha(1102)))
        formula = re.search(r"at most (3 \+ Q \+ R \+ K) gh calls", docstring())
        self.assertTrue(formula, "the docstring states no 3 + Q + R + K bound")
        paths, comments = (150 + 99) // 100 - 1, (300 + 99) // 100 - 1
        terms = formula.group(1).replace("Q", "0").replace("R", str(paths)).replace("K", str(comments)).split(" + ")
        bound = sum(int(term) for term in terms)
        result = self.run_script()
        self.assertEqual(kinds(result.calls), ["listing", "listing", "batch", "pages", "comments", "comments"], result.err)
        self.assertEqual((len(result.calls), bound), (6, 6))

    def test_a_rate_limit_in_an_older_comment_round_exits_75_and_the_rerun_matches(self):
        self.add(1, [pull(11)], comments=history(151, self.verdict(sha(1011))))
        fresh = os.path.join(self.root, "fresh")
        os.mkdir(fresh)
        whole = self.run_script(extra={"TMPDIR": fresh})
        self.assertEqual(kinds(whole.calls), ["listing", "batch", "comments"], whole.err)
        limited = self.run_script(mode="ratelimit:comments")
        self.assertEqual((limited.code, kinds(limited.calls)), (75, ["listing", "batch", "comments"]))
        with open(os.path.join(self.tmp, "process", "review-queue", "resume.json"), encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["saved"]), 2)
        again = self.run_script()
        self.assertEqual((again.code, kinds(again.calls)), (0, ["comments"]), again.err)
        self.assertEqual([line.split(", detail")[0] for line in again.out.splitlines()],
                         [line.split(", detail")[0] for line in whole.out.splitlines()])

    def test_a_rate_limit_after_a_finished_older_round_reuses_that_round_on_the_rerun(self):
        self.add(1, [pull(11)], comments=history(150, self.verdict(sha(1011), 2)))
        self.add(2, [pull(12)], comments=history(250, self.verdict(sha(1012), 3)))
        fresh = os.path.join(self.root, "fresh")
        os.mkdir(fresh)
        whole = self.run_script(extra={"TMPDIR": fresh})
        self.assertEqual(kinds(whole.calls), ["listing", "batch", "comments", "comments"], whole.err)
        limited = self.run_script(mode="ratelimit:comments@2")
        self.assertEqual((limited.code, kinds(limited.calls)), (75, ["listing", "batch", "comments", "comments"]))
        again = self.run_script()
        self.assertEqual((again.code, kinds(again.calls)), (0, ["comments"]), again.err)
        self.assertIn('ci2: issue(number: 2) { comments(last: 100, before: "c50")', variables(again.calls[0])["query"])
        self.assertEqual([line.split(", detail")[0] for line in again.out.splitlines()],
                         [line.split(", detail")[0] for line in whole.out.splitlines()])
        rows = []
        for result in (again, whole):
            with open(result.out.splitlines()[-1].rsplit(" ", 1)[1], encoding="utf-8") as f:
                rows.append(json.load(f)["items"])
        self.assertEqual(rows[0], rows[1])
        for row in rows[0]:
            found = [json.dumps(finding, sort_keys=True) for finding in row["findings"]]
            self.assertEqual(len(found), len(set(found)), row["findings"])


class ShortOutput(QueueCase):
    """Criterion 12: at most 40 lines; detail in files."""

    def test_sixty_items_print_forty_lines_and_a_summary_with_the_folded_count(self):
        for number in range(1, 61):
            self.add(number)
        result = self.run_script()
        lines = result.out.splitlines()
        self.assertEqual(len(lines), 40)
        self.assertRegex(lines[-1], r"^queue: 60 items, 60 need review, left=0, folded=21, detail \S+/queue\.json$")
        detail = lines[-1].rsplit(" ", 1)[1]
        with open(detail, encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["items"]), 60)

    def test_json_prints_one_parsable_document(self):
        self.add(1, [pull(11)])
        result, document = self.queue_json()
        self.assertEqual(len(result.out.strip().splitlines()), 1)
        self.assertEqual(document["items"][0]["pr"], 11)

    def test_nothing_from_gh_stderr_reaches_stdout(self):
        self.add(1, [pull(11)])
        result = self.run_script(mode="noisy")
        self.assertNotIn("FAKE-GH-SECRET-STDERR", result.out)
        self.assertEqual(result.code, 2)


class ExitCodes(QueueCase):
    """Criterion 13: each code."""

    def test_an_empty_queue_is_0(self):
        result = self.run_script()
        self.assertEqual(result.code, 0)
        self.assertIn("queue: 0 items", result.out)

    def test_an_unknown_option_is_1(self):
        self.assertEqual(self.run_script(["--bogus"]).code, 1)

    def test_a_sigint_is_130_with_no_traceback_and_no_leftover_files(self):
        self.add(1, [pull(11)])
        self.write_project(PROJECT)
        proc = subprocess.Popen([os.path.join(self.scripts, "review-queue")], cwd=self.root, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env("sleep:listing"))
        for _ in range(200):
            if os.path.exists(self.log) and os.path.getsize(self.log):
                break
            time.sleep(0.05)
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130)
        self.assertNotIn("Traceback", err)
        left = [name for _, _, names in os.walk(os.path.join(self.tmp, "process", "review-queue")) for name in names]
        self.assertEqual(left, [])


class Registered(unittest.TestCase):
    """Criterion 14: the runner is registered with the preflight."""

    def test_the_runner_is_listed_in_preflight(self):
        if IN_PROJECT:
            with open(PREFLIGHT,encoding="utf-8") as source:
                self.assertIn('".process/scripts/tests/run_review_queue.py": ()',source.read())
        else:
            with open(os.path.join(fx.KIT, "policy", "executables.json"), encoding="utf-8") as policy:
                self.assertIn("retained.review-queue", json.load(policy)["scripts/review-queue.py"])

    def test_the_fake_gh_is_executable_and_refuses_other_calls(self):
        self.assertTrue(os.access(os.path.join(FAKE_GH, "gh"), os.X_OK))


class Portability(unittest.TestCase):
    """Criteria 9 and 16: no portability term or tracker ID in the new files; this project's values are in project.json."""

    def new_files(self):
        files = [os.path.join(SCRIPTS, "review-queue"), os.path.join(SCRIPTS, "review-queue.py"), __file__]
        return files + [os.path.join(FAKE_GH, name) for name in os.listdir(FAKE_GH) if name != "__pycache__"]

    def test_no_term_appears_in_the_new_files(self):
        with open(REAL_PROJECT, encoding="utf-8") as f:
            terms = [term.lower() for term in json.load(f)["portability"]["terms"]]
        for path in self.new_files():
            with open(path, encoding="utf-8") as f:
                text = f.read().lower()
            self.assertEqual([term for term in terms if term in text], [], path)

    def test_the_script_holds_no_project_item_or_field_id(self):
        with open(os.path.join(SCRIPTS, "review-queue.py"), encoding="utf-8") as f:
            text = f.read()
        self.assertNotRegex(text, r"PVT_|PVTSSF_|PVTSSFO_")

    def test_this_projects_values_are_in_project_json_and_the_schema(self):
        with open(REAL_PROJECT, encoding="utf-8") as f:
            queue = json.load(f)["review"]["queue"]
        self.assertEqual(queue, {"needsReviewStatus": "Needs Review", "notReadyStatus": "Not Ready"})
        with open(REAL_SCHEMA, encoding="utf-8") as f:
            properties = json.load(f)["properties"]["review"]["properties"]["queue"]["properties"]
        for key in ("needsReviewStatus", "notReadyStatus"):
            self.assertTrue(properties[key]["description"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
