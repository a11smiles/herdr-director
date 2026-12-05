"""Tests for ../done-guard (done-guard.py). Each test builds a throwaway git repository in a temporary folder, with its
own .process/project.json, puts a fake `gh` first on PATH, and runs the script there as a child process with this
interpreter (-I -B), so the same file runs on every supported Python. The fake gh appends each call's arguments as one
JSON line to a log and answers every call with the stdout, stderr and exit code the test gives it. Each TestCase class
covers one rule, named in its docstring.

Usage: python3 -I -B run_done_guard.py
"""
import errno
import json
import os
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest.mock

from pathlib import Path
SCRIPTS = Path(__file__).resolve().parents[4]/"kit/scripts"
SCRIPT = str(SCRIPTS/"done-guard.py")
WRAPPER = str(SCRIPTS/"done-guard")
MINIMAL = {"name": "sample", "owners": {"lead": ["everything"]}, "labels": {"type": ["bug"]},
           "matrix": [{"id": "unit", "command": ["true"]}]}
REPOSITORY = {"host": "github", "slug": "acme/widgets", "defaultBranch": "trunk"}
TRACKER = {"kind": "github-project", "owner": "acme", "number": 7, "statusField": "Stage", "doneStatus": "Shipped",
           "statuses": [{"name": "Shipped", "setBy": ["lead"]}, {"name": "Open", "setBy": ["lead"]}]}
# The one read-only query, page by page: each Done item's status and its issue's closing pull requests, closed ones too.
QUERY = ("query=query($owner:String!,$number:Int!,$filter:String!,$field:String!,$endCursor:String){"
         "repositoryOwner(login:$owner){... on ProjectV2Owner{projectV2(number:$number){"
         "items(first:100,after:$endCursor,query:$filter){pageInfo{hasNextPage endCursor} nodes{"
         "fieldValueByName(name:$field){... on ProjectV2ItemFieldSingleSelectValue{name}} "
         "content{__typename ... on DraftIssue{title} "
         "... on PullRequest{number state repository{nameWithOwner}} "
         "... on Issue{number repository{nameWithOwner} "
         "closedByPullRequestsReferences(first:100,includeClosedPrs:true){nodes{number state}}}}}}}}}}")
FAKE_GH = """import json, os, signal, sys, time
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
with open(os.environ["FAKE_GH_PID"], "w", encoding="utf-8") as f:
    f.write(str(os.getpid()))
with open(os.environ["FAKE_GH_ANSWER"], encoding="utf-8") as f:
    answer = json.load(f)
if answer.get("ignore_term"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(answer.get("sleep", 0))
if "raw" in answer:
    sys.stdout.flush()
    sys.stdout.buffer.write(bytes.fromhex(answer["raw"]))
    sys.stdout.buffer.flush()
sys.stdout.write(answer["stdout"])
sys.stderr.write(answer["stderr"])
if "raw_err" in answer:
    sys.stderr.flush()
    sys.stderr.buffer.write(bytes.fromhex(answer["raw_err"]))
    sys.stderr.buffer.flush()
sys.exit(answer["code"])
"""


class Result:
    def __init__(self, completed):
        self.code = completed.returncode
        self.out = completed.stdout
        self.err = completed.stderr


def issue(number, *pulls, stage="Shipped", repo="acme/widgets"):
    """A project item holding an issue, with its closing pull requests as (number, state) pairs."""
    return {"fieldValueByName": None if stage is None else {"name": stage},
            "content": {"__typename": "Issue", "number": number, "repository": {"nameWithOwner": repo},
                        "closedByPullRequestsReferences": {"totalCount": len(pulls),
                                                           "nodes": [{"number": n, "state": s} for n, s in pulls]}}}


def pull(number, state):
    return {"fieldValueByName": {"name": "Shipped"},
            "content": {"__typename": "PullRequest", "number": number, "state": state,
                        "repository": {"nameWithOwner": "acme/widgets"}}}


def draft(title):
    return {"fieldValueByName": {"name": "Shipped"}, "content": {"__typename": "DraftIssue", "title": title}}


def slurp(*pages):
    """gh api graphql --paginate --slurp's output: one response per page of items."""
    return json.dumps([{"data": {"repositoryOwner": {"projectV2": {"items": {
        "pageInfo": {"hasNextPage": i + 1 < len(pages), "endCursor": "c%d" % i}, "nodes": nodes}}}}}
        for i, nodes in enumerate(pages)])


class Repository:
    """A synthetic repository with project.json (MINIMAL plus `extra`, or `text` as given) and a fake gh."""

    def __init__(self, test, extra=None, text=None, suffix=""):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="done-guard-test-"))
        test.addCleanup(shutil.rmtree, self.root, True)
        self.main = os.path.join(self.root, "main" + suffix)
        self.bin = os.path.join(self.root, "bin")
        self.log = os.path.join(self.root, "gh.log")
        self.answer_file = os.path.join(self.root, "gh.json")
        os.makedirs(os.path.join(self.main, ".process"))
        os.makedirs(self.bin)
        self.project = os.path.join(self.main, ".process", "project.json")
        with open(self.project, "w", encoding="utf-8") as f:
            f.write(json.dumps(dict(MINIMAL, **(extra or {}))) if text is None else text)
        with open(os.path.join(self.bin, "gh"), "w", encoding="utf-8") as f:
            f.write("#!%s -IB\n%s" % (sys.executable, FAKE_GH))
        os.chmod(os.path.join(self.bin, "gh"), 0o755)
        subprocess.run(["git", "init", "-q"], cwd=self.main, check=True, capture_output=True)
        self.answer(slurp([]))

    def answer(self, stdout, stderr="", code=0, sleep=0, raw=None, ignore_term=False, raw_err=None):
        """What the fake gh prints (`raw` is hex for bytes written before `stdout`) after sleeping `sleep` seconds,
        and whether it ignores SIGTERM meanwhile."""
        answer = {"stdout": stdout, "stderr": stderr, "code": code, "sleep": sleep, "ignore_term": ignore_term}
        if raw is not None:
            answer["raw"] = raw
        if raw_err is not None:
            answer["raw_err"] = raw_err
        with open(self.answer_file, "w", encoding="utf-8") as f:
            json.dump(answer, f)

    def environment(self, extra_env=None):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], FAKE_GH_LOG=self.log,
                   FAKE_GH_ANSWER=self.answer_file, FAKE_GH_PID=os.path.join(self.root, "gh.pid"))
        env.update(extra_env or {})
        return env

    def start(self, extra_env=None):
        """The script as a running child, for the tests that signal it or read its output slowly."""
        return subprocess.Popen([sys.executable, "-I", "-B", SCRIPT], cwd=self.main, env=self.environment(extra_env),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def gh_pid(self, timeout=30):
        """The pid the fake gh wrote when it started, waiting for it."""
        pid_file = os.path.join(self.root, "gh.pid")
        deadline = time.time() + timeout
        while time.time() < deadline:
            if os.path.exists(pid_file):
                with open(pid_file, encoding="utf-8") as f:
                    text = f.read()
                if text:
                    return int(text)
            time.sleep(0.05)
        raise AssertionError("the fake gh never started")

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def run(self, *args, cwd=None, command=None, extra_env=None):
        env = self.environment(extra_env)
        argv = command or [sys.executable, "-I", "-B", SCRIPT]
        return Result(subprocess.run([*argv, *args], cwd=cwd or self.main, env=env, capture_output=True, text=True,
                                     timeout=60))


def tracked(test, suffix="", **extra):
    return Repository(test, dict({"repository": REPOSITORY, "tracker": TRACKER}, **extra), suffix=suffix)


class ListTests(unittest.TestCase):
    """Each Done item whose closing PR isn't merged, or that has no PR, is listed with each PR's number and state, and
    the script exits 1; with nothing to list it exits 0 with no output."""

    def test_each_issue_without_a_merged_closing_pr_is_listed_with_each_pr_number_and_state(self):
        repo = tracked(self)
        repo.answer(slurp([issue(1, (10, "MERGED")), issue(2, (11, "OPEN")), issue(3)],
                          [issue(4, (12, "CLOSED"), (13, "MERGED")), issue(5, (14, "CLOSED"), (15, "OPEN")),
                           issue(8, repo="acme/other")]))
        result = repo.run()
        self.assertEqual((1, ""), (result.code, result.err))
        self.assertEqual("acme/widgets#2: PR #11 OPEN\n"
                         "acme/widgets#3: no PR\n"
                         "acme/widgets#5: PR #14 CLOSED, PR #15 OPEN\n"
                         "acme/other#8: no PR\n", result.out)

    def test_a_pull_request_item_is_listed_unless_merged_and_a_draft_has_no_pr(self):
        repo = tracked(self)
        repo.answer(slurp([pull(20, "OPEN"), pull(21, "MERGED"), draft("\nPlan é  ")]))
        result = repo.run()
        self.assertEqual((1, ""), (result.code, result.err))
        self.assertEqual("acme/widgets#20: PR #20 OPEN\n"
                         "draft \"\\nPlan é  \": no PR\n", result.out)

    def test_a_title_that_stdout_cannot_encode_is_printed_with_a_backslash_escape(self):
        repo = tracked(self)
        repo.answer(slurp([draft("a\ud800b")]))
        result = repo.run()
        self.assertEqual((1, "", "draft \"a\\ud800b\": no PR\n"), (result.code, result.err, result.out))

    def test_nothing_to_list_exits_0_with_no_output(self):
        repo = tracked(self)
        repo.answer(slurp([issue(1, (10, "MERGED")), pull(21, "MERGED")]))
        result = repo.run()
        self.assertEqual((0, "", ""), (result.code, result.out, result.err))


class StatusTests(unittest.TestCase):
    """Only items whose status field holds project.json's tracker doneStatus (default "Done") exactly are listed."""

    def test_an_item_in_another_status_or_none_is_not_listed(self):
        repo = tracked(self)
        repo.answer(slurp([issue(6, (16, "OPEN"), stage="Open"), issue(7, stage=None), issue(9, stage="shipped"),
                           issue(3)]))
        result = repo.run()
        self.assertEqual((1, "acme/widgets#3: no PR\n", ""), (result.code, result.out, result.err))

    def test_a_status_that_only_contains_the_done_name_is_not_listed(self):
        """Mutation-red: the project filter is looser than an exact match, so only the exact name may keep an item
        (a prefix, a trailing space, a suffix or a part of the name each pass a startswith, `in` or reversed `in`)."""
        repo = tracked(self)
        repo.answer(slurp([issue(6, stage="Shipped (blocked)"), issue(7, stage="Shipped "),
                           issue(8, stage="Not Shipped"), issue(9, stage="Ship"), issue(3)]))
        result = repo.run()
        self.assertEqual((1, "acme/widgets#3: no PR\n", ""), (result.code, result.out, result.err))


class ReadTests(unittest.TestCase):
    """The script makes one batched, read-only gh call (a paginated GraphQL query, never a mutation or a project item
    listing), with the tracker's owner, number, status field and doneStatus (default "Done", never the last of its
    statuses) and the repository from project.json."""

    def assert_one_query(self, repo, variables):
        calls = repo.calls()
        self.assertEqual(1, len(calls), calls)
        argv = calls[0]
        self.assertEqual(["api", "graphql", "--paginate", "--slurp"], argv[:4])
        flags, values = argv[4::2], argv[5::2]
        self.assertEqual(len(flags), len(values), argv)
        query = [v for f, v in zip(flags, values) if v.startswith("query=")]
        self.assertEqual(1, len(query), argv)
        self.assertEqual(QUERY, query[0])
        self.assertEqual(variables, sorted((f, v) for f, v in zip(flags, values) if not v.startswith("query=")))

    def test_one_query_reads_the_done_items_with_values_from_project_json(self):
        repo = tracked(self)
        repo.answer(slurp([issue(1, (10, "MERGED"))]))
        self.assertEqual(0, repo.run().code)
        self.assert_one_query(repo, [("-F", "number=7"), ("-f", "field=Stage"),
                                     ("-f", "filter=repo:acme/widgets \"Stage\":\"Shipped\""), ("-f", "owner=acme")])

    def test_without_repository_or_done_status_keys_the_filter_names_only_the_literal_done(self):
        tracker = {"kind": "github-project", "owner": "Some-Org", "number": 12, "statusField": "Status",
                   "statuses": [{"name": "Done", "setBy": ["lead"]}, {"name": "Resolved", "setBy": ["lead"]}]}
        repo = Repository(self, {"tracker": tracker})
        result = repo.run()
        self.assertEqual((0, "", ""), (result.code, result.out, result.err))
        self.assert_one_query(repo, [("-F", "number=12"), ("-f", "field=Status"), ("-f", "filter=\"Status\":\"Done\""),
                                     ("-f", "owner=Some-Org")])

    def test_the_lowest_board_number_the_schema_allows_is_read(self):
        """Mutation-red for the number's lower bound: a bound of 2 would refuse board 1."""
        repo = tracked(self, tracker=dict(TRACKER, number=1))
        repo.answer(slurp([]))
        self.assertEqual(0, repo.run().code)
        self.assert_one_query(repo, [("-F", "number=1"), ("-f", "field=Stage"),
                                     ("-f", "filter=repo:acme/widgets \"Stage\":\"Shipped\""), ("-f", "owner=acme")])

    def test_a_nested_group_slug_the_schema_allows_is_read(self):
        """Mutation-red for the slug pattern: a pattern that only accepts owner/name would refuse it."""
        repo = tracked(self, repository=dict(REPOSITORY, slug="group/sub.group/name_1"))
        repo.answer(slurp([]))
        self.assertEqual(0, repo.run().code)
        self.assert_one_query(repo, [("-F", "number=7"), ("-f", "field=Stage"),
                                     ("-f", "filter=repo:group/sub.group/name_1 \"Stage\":\"Shipped\""),
                                     ("-f", "owner=acme")])


class ProjectTests(unittest.TestCase):
    """A project.json without a tracker key runs cleanly: exit 0, no output and no gh call. A folder outside git, or a
    project.json that can't be read or whose tracker lacks a key the script needs, exits 2 naming it."""

    def test_a_minimal_project_json_runs_cleanly_with_no_output_and_no_gh_call(self):
        repo = Repository(self)
        result = repo.run()
        self.assertEqual((0, "", ""), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())

    def test_an_unusable_setup_exits_2_naming_it(self):
        broken = dict(TRACKER)
        del broken["statusField"]
        for text, cwd, prefix in (
                (json.dumps(MINIMAL), "root", "done-guard: not in a git worktree: "),
                (None, "main", "done-guard: can't read "),
                ("{", "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=broken)), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, number="seven"))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker="x")), "main", "done-guard: can't read "),
                ("[]", "main", "done-guard: can't read "),
                # Nesting deeper than the parser's limit: Python 3.9 raises RecursionError (a RuntimeError), 3.14
                # reports bad JSON; both must exit 2 with one line.
                ("[" * 100000, "main", "done-guard: can't read "),
                ('{"tracker":' + "[" * 100000, "main", "done-guard: can't read "),
                # project.schema.json types tracker as an object, so a null one is refused; an absent one is not.
                (json.dumps(dict(MINIMAL, tracker=None)), "main", "done-guard: can't read "),
                # An empty tracker is not a missing one (mutation-red: `if not tracker` would skip it with exit 0).
                (json.dumps(dict(MINIMAL, tracker={})), "main", "done-guard: can't read "),
                # A value of the wrong type is refused, never coerced or crashed on.
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, owner=5))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, statusField=5))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, doneStatus=None))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, doneStatus=5))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, number=7.9))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, number=True))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, number="7"))), "main", "done-guard: can't read "),
                # The schema's minLength 1 and minimum 1: an empty or zero value would match nothing (a vacuous pass).
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, owner=""))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, statusField=""))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, doneStatus=""))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, number=0))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, number=-3))), "main", "done-guard: can't read "),
                # A string with a NUL or another control character, or longer than 512 characters, is refused before
                # gh is called (a NUL or a 5 MB argument would make the call itself fail).
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, owner="a\u0000b"))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, statusField="a\u0000b"))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, doneStatus="a\u0000b"))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug="acme/wid\u0000gets"))),
                 "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, owner="a\u0085b"))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, owner="x" * 5000000))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug="acme/" + "x" * 5000000))),
                 "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, owner="x" * 513))), "main", "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, statusField="x" * 513))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=dict(TRACKER, doneStatus="x" * 513))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug="a/" + "x" * 511))), "main",
                 "done-guard: can't read "),
                # Likewise a null repository (the schema types it as an object): it would drop the repo filter.
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=None)), "main", "done-guard: can't read "),
                # An empty repository is not a missing one (mutation-red: `if not repository` would skip it).
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository={})), "main", "done-guard: can't read "),
                # The slug is the schema's owner/name path: a string with no empty or blank segment.
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug=5))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug=None))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug=["a"]))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug=""))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug="acme"))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug="/widgets"))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug="acme/"))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug="acme/wid gets"))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug="ac me/widgets"))), "main",
                 "done-guard: can't read "),
                (json.dumps(dict(MINIMAL, tracker=TRACKER, repository=dict(REPOSITORY, slug="acme/widgets\n"))), "main",
                 "done-guard: can't read ")):
            with self.subTest(text=text, cwd=cwd):
                repo = Repository(self, text=text or "")
                if text is None:
                    os.remove(repo.project)
                result = repo.run(cwd=repo.root if cwd == "root" else repo.main)
                self.assertEqual(2, result.code, result.err)
                self.assertTrue(result.err.startswith(prefix), result.err)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertEqual(("", []), (result.out, repo.calls()))


class FailureTests(unittest.TestCase):
    """A failing gh call, or output that isn't the expected pages, exits 2 naming it and lists nothing."""

    def test_a_failing_gh_call_exits_2_with_its_error(self):
        repo = tracked(self)
        repo.answer("", "gh: Could not resolve to a ProjectV2 with the number 7.\n", 1)
        result = repo.run()
        self.assertEqual((2, ""), (result.code, result.out))
        self.assertEqual("done-guard: gh api graphql failed: gh: Could not resolve to a ProjectV2 with the number 7.\n",
                         result.err)
        self.assertEqual(1, len(repo.calls()))

    def test_unexpected_output_exits_2(self):
        for stdout in ("nope", "[{}]", "[" * 100000, "[{\"data\":{\"repositoryOwner\":null}}]",
                       "[{\"data\":{\"repositoryOwner\":{\"projectV2\":null}}}]",
                       slurp([{"fieldValueByName": {"name": "Shipped"}, "content": None}]), slurp([{}]),
                       slurp([dict(issue(3), fieldValueByName="Shipped")])):
            with self.subTest(stdout=stdout):
                repo = tracked(self)
                repo.answer(stdout)
                result = repo.run()
                self.assertEqual((2, ""), (result.code, result.out))
                self.assertTrue(result.err.startswith("done-guard: gh api graphql returned unexpected output: "),
                                result.err)
                self.assertEqual((1, 1), (len(result.err.splitlines()), len(repo.calls())))


class WorktreePathTests(unittest.TestCase):
    """The worktree path git prints keeps every character but the one newline git adds, so project.json and its
    tracker come from the actual repository, never from a sibling folder whose name is the path trimmed."""

    SUFFIXES = (" ", "\t", "\n", " ", " ", "　", "\r")

    def test_a_worktree_path_ending_in_a_legal_character_reads_its_own_project_json(self):
        for suffix in self.SUFFIXES:
            with self.subTest(suffix=suffix):
                repo = tracked(self, suffix=suffix)
                # The trimmed sibling holds a minimal, tracker-free configuration: reading it exits 0 with no call.
                sibling = os.path.join(repo.root, "main", ".process")
                os.makedirs(sibling)
                with open(os.path.join(sibling, "project.json"), "w", encoding="utf-8") as f:
                    json.dump(MINIMAL, f)
                repo.answer(slurp([issue(3, (19, "OPEN"))]))
                result = repo.run()
                self.assertEqual((1, "acme/widgets#3: PR #19 OPEN\n", ""), (result.code, result.out, result.err))
                self.assertEqual(1, len(repo.calls()))

    def test_a_worktree_path_ending_in_a_legal_character_without_a_sibling_reads_its_own_project_json(self):
        for suffix in self.SUFFIXES:
            with self.subTest(suffix=suffix):
                repo = tracked(self, suffix=suffix)
                repo.answer(slurp([issue(3, (19, "OPEN"))]))
                result = repo.run()
                self.assertEqual((1, "acme/widgets#3: PR #19 OPEN\n", ""), (result.code, result.out, result.err))


class LimitTests(unittest.TestCase):
    """The values at the length limit are read: 512 characters for each tracker string and for the slug."""

    def test_values_of_512_characters_are_read(self):
        repo = tracked(self, tracker=dict(TRACKER, owner="o" * 512, statusField="f" * 512, doneStatus="d" * 512),
                       repository=dict(REPOSITORY, slug="a/" + "b" * 510))
        repo.answer(slurp([]))
        result = repo.run()
        self.assertEqual((0, "", ""), (result.code, result.out, result.err))
        self.assertEqual(1, len(repo.calls()))


def many_items(count=6000):
    """Enough draft items that the script's output (about 130 KB) is more than a pipe holds."""
    return slurp([draft("t%05d" % i) for i in range(count)])


class OutputDescriptorTests(unittest.TestCase):
    """Redirecting output releases the temporary descriptor even when shutdown redirection fails."""

    def test_discard_output_closes_its_temporary_descriptor_on_success_and_failure(self):
        discard_output = runpy.run_path(SCRIPT)["discard_output"]
        for failure in (None, "dup2", "fileno"):
            with self.subTest(failure=failure), tempfile.TemporaryFile() as output:
                opened = []
                real_open = os.open

                def open_descriptor(*args, **kwargs):
                    descriptor = real_open(*args, **kwargs)
                    opened.append(descriptor)
                    return descriptor

                stdout = unittest.mock.Mock(wraps=output)
                if failure == "fileno":
                    stdout.fileno.side_effect = ValueError("closed output")
                try:
                    with unittest.mock.patch.object(sys, "stdout", stdout), \
                            unittest.mock.patch.object(os, "open", side_effect=open_descriptor), \
                            unittest.mock.patch.object(os, "dup2", wraps=os.dup2) as duplicate:
                        if failure == "dup2":
                            duplicate.side_effect = OSError(errno.EBADF, "closed output")
                        discard_output()
                    self.assertEqual(1, len(opened))
                    with self.assertRaises(OSError) as closed:
                        os.fstat(opened[0])
                    self.assertEqual(errno.EBADF, closed.exception.errno)
                finally:
                    for descriptor in opened:
                        try:
                            os.close(descriptor)
                        except OSError:
                            pass  # The production cleanup already closed it on a passing run.


class InterruptionTests(unittest.TestCase):
    """SIGINT, SIGTERM and SIGHUP end the script with one line and the code 128 plus the signal, and its gh child
    with it; a closed output pipe ends it with one line and exit 2, never a traceback."""

    def finish(self, proc, timeout=30):
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            self.fail("the script did not end")

    def test_a_signal_while_gh_runs_ends_the_script_and_its_gh_child_with_one_line(self):
        for name, code in (("SIGINT", 130), ("SIGTERM", 143), ("SIGHUP", 129)):
            with self.subTest(signal=name):
                repo = tracked(self)
                repo.answer(slurp([]), sleep=30)  # the script must end long before gh would
                proc = repo.start()
                self.addCleanup(proc.stdout.close)
                self.addCleanup(proc.stderr.close)
                pid = repo.gh_pid()
                os.kill(proc.pid, getattr(signal, name))
                self.finish(proc, timeout=4)  # terminating gh takes milliseconds; waiting out its 5 s grace is too slow
                self.assertEqual((code, "", "done-guard: interrupted by %s\n" % name),
                                 (proc.returncode, proc.stdout.read(), proc.stderr.read()))
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    def test_a_signal_while_the_output_pipe_is_full_ends_the_script_with_one_line(self):
        repo = tracked(self)
        repo.answer(many_items())
        proc = repo.start()
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stderr.close)
        repo.gh_pid()
        time.sleep(3)  # the script is now blocked writing; a signal that comes earlier gives the same result
        os.kill(proc.pid, signal.SIGINT)
        self.finish(proc)
        self.assertEqual((130, "done-guard: interrupted by SIGINT\n"), (proc.returncode, proc.stderr.read()))

    def test_a_second_signal_while_the_gh_child_is_ending_does_not_leave_it_running(self):
        """Retrospective red: the mutant that leaves the signals active during clean-up kills it."""
        repo = tracked(self)
        repo.answer(slurp([]), sleep=30, ignore_term=True)
        proc = repo.start()
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stderr.close)
        pid = repo.gh_pid()
        time.sleep(0.5)  # gh has set its SIGTERM to ignored
        os.kill(proc.pid, signal.SIGINT)
        time.sleep(1)
        os.kill(proc.pid, signal.SIGINT)
        self.finish(proc, timeout=20)
        self.assertEqual((130, "done-guard: interrupted by SIGINT\n"), (proc.returncode, proc.stderr.read()))
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_a_pipe_closed_before_the_script_writes_ends_it_with_one_line_and_exit_2(self):
        """Retrospective red: the mutant without the final flush in the try kills it (the exit flush would fail)."""
        repo = tracked(self)
        repo.answer(slurp([draft("x")]), sleep=2)
        proc = repo.start()
        self.addCleanup(proc.stderr.close)
        repo.gh_pid()
        proc.stdout.close()
        self.finish(proc)
        self.assertEqual((2, "done-guard: output closed\n"), (proc.returncode, proc.stderr.read()))

    def test_a_closed_output_pipe_ends_the_script_with_one_line_and_exit_2(self):
        repo = tracked(self)
        repo.answer(many_items())
        proc = repo.start()
        self.addCleanup(proc.stderr.close)
        self.assertEqual("draft \"t00000\": no PR\n", proc.stdout.readline())
        proc.stdout.close()
        self.finish(proc)
        self.assertEqual((2, "done-guard: output closed\n"), (proc.returncode, proc.stderr.read()))


class CallFailureTests(unittest.TestCase):
    """A gh that can't be started, or whose output isn't UTF-8, exits 2 with one line and no traceback."""

    def test_gh_missing_from_path_exits_2_with_one_line(self):
        repo = tracked(self)
        only_git = os.path.join(repo.root, "only-git")
        os.makedirs(only_git)
        os.symlink(shutil.which("git"), os.path.join(only_git, "git"))
        result = repo.run(extra_env={"PATH": only_git})
        self.assertEqual((2, ""), (result.code, result.out))
        self.assertTrue(result.err.startswith("done-guard: can't run gh: "), result.err)
        self.assertEqual(1, len(result.err.splitlines()), result.err)

    def test_gh_output_that_is_not_utf8_exits_2_with_one_line(self):
        repo = tracked(self)
        repo.answer("", raw="5b22c3")  # ["<first byte of a two-byte character>
        result = repo.run()
        self.assertEqual((2, ""), (result.code, result.out))
        self.assertTrue(result.err.startswith("done-guard: gh api graphql returned unexpected output: "), result.err)
        self.assertEqual(1, len(result.err.splitlines()), result.err)


class Utf8Tests(unittest.TestCase):
    """Output that is valid JSON except for a byte that isn't UTF-8 is refused, not read with a replacement."""

    def test_invalid_utf8_inside_otherwise_valid_json_exits_2_with_one_line(self):
        """Mutation-red: decoding with errors="replace" would list the item."""
        repo = tracked(self)
        repo.answer("", raw=slurp([draft("a")]).encode("utf-8").replace(b'"a"', b'"a\xff"').hex())
        result = repo.run()
        self.assertEqual((2, ""), (result.code, result.out))
        self.assertTrue(result.err.startswith("done-guard: gh api graphql returned unexpected output: "), result.err)
        self.assertEqual(1, len(result.err.splitlines()), result.err)


class ControlCharacterTests(unittest.TestCase):
    """Everything printed from gh data has its control characters (C0, DEL, C1, U+2028 and U+2029) escaped as
    \\uXXXX, so one item is one line and nothing reaches the terminal as a control sequence."""

    def test_control_characters_in_a_draft_title_print_as_escapes(self):
        for title, shown in (("a\u0085b", "a\\u0085b"), ("a b", "a\\u2028b"), ("a b", "a\\u2029b"),
                             ("a\x9bb", "a\\u009bb"), ("a\x7fb", "a\\u007fb"), ("a\x1bb", "a\\u001bb"),
                             ("a\x00b", "a\\u0000b"), ("a\rb", "a\\rb"),
                             # The edges of the escaped ranges (mutation-red: each side must stay as it is).
                             ("a\x1fb", "a\\u001fb"), ("a b", "a b"), ("a~b", "a~b"), ("a\x80b", "a\\u0080b"),
                             ("a\x9fb", "a\\u009fb"), ("a\xa0b", "a\xa0b"), ("a‧b", "a‧b"),
                             ("a‪b", "a‪b")):
            with self.subTest(title=title):
                repo = tracked(self)
                repo.answer(slurp([draft(title)]))
                result = repo.run()
                self.assertEqual((1, "draft \"%s\": no PR\n" % shown, ""), (result.code, result.out, result.err))
                self.assertEqual(1, len(result.out.splitlines()))

    def test_control_characters_in_a_repository_name_print_as_escapes(self):
        for name, shown in (("acme/wid gets", "acme/wid\\u2028gets"), ("acme/a\x1fb", "acme/a\\u001fb"),
                            ("acme/a\x00b", "acme/a\\u0000b")):  # the C0 range matters here: no JSON escaping first
            with self.subTest(name=name):
                repo = tracked(self)
                repo.answer(slurp([issue(3, repo=name)]))
                result = repo.run()
                self.assertEqual((1, "%s#3: no PR\n" % shown, ""), (result.code, result.out, result.err))

    def test_gh_stderr_that_is_not_utf8_prints_with_a_replacement_character(self):
        """Mutation-red: a strict decode of gh's stderr would end in a traceback."""
        repo = tracked(self)
        repo.answer("", "", 1, raw_err="67683a20ff")  # "gh: " and the byte 0xff
        result = repo.run()
        self.assertEqual((2, "done-guard: gh api graphql failed: gh: �\n"), (result.code, result.err))

    def test_gh_stderr_prints_as_one_escaped_line(self):
        repo = tracked(self)
        repo.answer("", "gh: bad\nsecond\x1b[31m line\n", 1)
        result = repo.run()
        self.assertEqual((2, "done-guard: gh api graphql failed: gh: bad second\\u001b[31m line\n"),
                         (result.code, result.err))


class WrapperTests(unittest.TestCase):
    """The bash wrapper runs the script isolated (-I: PYTHONPATH is ignored) with its arguments; any argument is
    refused (exit 2) with the usage line."""

    def test_the_wrapper_runs_the_script_ignoring_pythonpath(self):
        repo = tracked(self)
        planted = os.path.join(repo.root, "planted")
        os.makedirs(planted)
        with open(os.path.join(planted, "json.py"), "w", encoding="utf-8") as f:
            f.write("raise SystemExit('planted json')\n")
        subfolder = os.path.join(repo.main, "docs")
        os.makedirs(subfolder)
        repo.answer(slurp([issue(3)]))
        result = repo.run(cwd=subfolder, command=["bash", WRAPPER], extra_env={"PYTHONPATH": planted})
        self.assertEqual((1, "acme/widgets#3: no PR\n", ""), (result.code, result.out, result.err))

    def test_an_argument_exits_2_with_the_usage_line(self):
        repo = tracked(self)
        result = repo.run("--fix", command=["bash", WRAPPER])
        self.assertEqual((2, "", "usage: done-guard\n"), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())


if __name__ == "__main__":
    unittest.main()
