"""Tests for ../queue-sim.py. Each test builds a fake repository in a temporary folder: a bare origin whose
refs/pull/<n>/head refs hold the pull request heads, and a local clone holding .process/project.json, from which the
script runs. The fake `gh` (fake-gh/) answers `gh pr list` from a JSON file, so no test calls a code host. Each
TestCase class covers one rule of queue-sim.py, named in its docstring.

Usage: python3 -I -B run_queue_sim.py   (runs ../queue-sim.py with this interpreter, and once through ../queue-sim)
"""
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
here = os.path.dirname(os.path.abspath(__file__))
script = os.path.join(here, "..", "queue-sim.py")
wrapper = os.path.join(here, "..", "queue-sim")
fake_gh = os.path.join(here, "fake-gh")
MINIMAL = {"name": "sample", "owners": {"owner": ["everything"]}, "labels": {"type": ["bug"]},
           "matrix": [{"id": "tests", "command": ["true"]}]}
GH_FIELDS = "number,title,headRefName,headRefOid,createdAt,mergeable,mergeStateStatus"
FIX = "merge current {base} into {branch} (merge only, no other edit) and push"


def git(cwd, *args):
    result = subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                             "-c", "init.defaultBranch=main", "-C", cwd] + list(args),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if result.returncode != 0:
        raise AssertionError("git %r failed: %s" % (args, result.stderr))
    return result.stdout.strip()


class Result(object):
    def __init__(self, code, out, err, calls):
        self.code, self.out, self.err, self.calls = code, out, err, calls
        self.lines = out.splitlines()


class Fake(object):
    """A bare origin with `base` as its default branch, a local clone, and the open PRs the fake gh lists."""

    def __init__(self, test, base="main", project=None, local_name="local", origin_name="origin.git"):
        self.root = tempfile.mkdtemp(prefix="queue-sim-test-")
        test.addCleanup(shutil.rmtree, self.root)
        self.base = base
        self.origin = os.path.join(self.root, origin_name)
        self.local = os.path.join(self.root, local_name)
        self.tmp = os.path.join(self.root, "tmp")
        os.mkdir(self.tmp)
        git(self.root, "init", "-q", "--bare", "-b", base, self.origin)
        git(self.root, "clone", "-q", self.origin, self.local)
        os.makedirs(os.path.join(self.local, ".process"))
        self.project(MINIMAL if project is None else project)
        self.write({"a.txt": "a1\na2\na3\n", "b.txt": "b1\n"})
        git(self.local, "add", "-A")
        git(self.local, "commit", "-q", "-m", "base")
        git(self.local, "push", "-q", "origin", "HEAD:refs/heads/" + base)
        self.main = git(self.local, "rev-parse", "HEAD")
        self.prs = []

    def project(self, values):
        with open(os.path.join(self.local, ".process", "project.json"), "w") as f:
            json.dump(values, f)

    def write(self, files):
        for path, text in files.items():
            with open(os.path.join(self.local, path), "wb" if isinstance(text, bytes) else "w") as f:
                f.write(text)

    def commit(self, parent, files, message="change"):
        git(self.local, "checkout", "-q", "--detach", parent)
        self.write(files)
        git(self.local, "commit", "-q", "-am", message)
        sha = git(self.local, "rev-parse", "HEAD")
        git(self.local, "checkout", "-q", self.base)
        return sha

    def gitlink(self, parent, target, message="gitlink"):
        """A commit on parent whose `sub` entry is a submodule link (gitlink) to commit target."""
        git(self.local, "checkout", "-q", "--detach", parent)
        git(self.local, "update-index", "--add", "--cacheinfo", "160000,%s,sub" % target)
        git(self.local, "commit", "-q", "-m", message)
        sha = git(self.local, "rev-parse", "HEAD")
        git(self.local, "checkout", "-q", self.base)
        return sha

    def pr(self, number, head, created, mergeable="MERGEABLE", state="CLEAN"):
        """Opens PR <number> at <head>, created on day <created> of November 2026."""
        branch = "issue-%d-work" % number
        git(self.local, "push", "-q", "origin", "%s:refs/pull/%d/head" % (head, number),
            "%s:refs/heads/%s" % (head, branch))
        self.prs.append({"number": number, "title": "PR %d" % number, "headRefName": branch, "headRefOid": head,
                         "createdAt": "2026-11-%02dT10:00:00Z" % created, "mergeable": mergeable,
                         "mergeStateStatus": state})
        return head[:7]

    def refs(self):
        return (git(self.local, "for-each-ref", "--format=%(refname) %(objectname)"),
                git(self.origin, "for-each-ref", "--format=%(refname) %(objectname)"),
                git(self.local, "symbolic-ref", "HEAD"), git(self.local, "status", "--porcelain"))

    def environment(self, fail=None, output=None, tmpdir=None, extra_env=None):
        """(environment, gh log path) for a run; `output` replaces gh's JSON listing with that text, `tmpdir` sets
        TMPDIR, `extra_env` adds environment variables."""
        prs, log = os.path.join(self.root, "prs.json"), os.path.join(self.root, "gh.log")
        with open(prs, "w") as f:
            f.write(json.dumps(self.prs) if output is None else output)
        open(log, "w").close()
        env = {"PATH": fake_gh + os.pathsep + os.environ["PATH"], "HOME": self.root,
               "TMPDIR": self.tmp if tmpdir is None else tmpdir,
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "FAKE_GH_PRS": prs, "FAKE_GH_LOG": log,
               "LANG": "C"}
        env.update(extra_env or {})
        if fail:
            env["FAKE_GH_FAIL"] = fail
        return env, log

    def start(self, extra_env=None):
        """Starts the script without waiting for it, for a test that signals it."""
        return subprocess.Popen([sys.executable, "-I", "-B", script], cwd=self.local,
                                env=self.environment(extra_env=extra_env)[0], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, universal_newlines=True)

    def run(self, command=None, fail=None, output=None, tmpdir=None, extra_env=None):
        """Runs the script; the arguments are environment's, and `command` replaces the script's command line."""
        env, log = self.environment(fail, output, tmpdir, extra_env)
        argv = command or [sys.executable, "-I", "-B", script]
        result = subprocess.run(argv, cwd=self.local, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                universal_newlines=True)
        with open(log) as f:
            calls = [json.loads(line) for line in f if line.strip()]
        return Result(result.returncode, result.stdout, result.stderr, calls)


def line(number, sha, replay, onto, github="MERGEABLE/CLEAN", inherited=None):
    text = "#%d %s replay=%s onto-main=%s github=%s" % (number, sha, replay, onto, github)
    return text + (" inherited=#%d" % inherited if inherited else "")


class QueueSimCase(unittest.TestCase):
    def setUp(self):
        self.fake = Fake(self)

    def header(self, count, base="main"):
        return "queue-sim: %d open PRs onto %s at %s, in creation order" % (count, base, self.fake.main[:7])


class CleanQueueTests(QueueSimCase):
    """queue_sim: every open PR that merges cleanly is reported clean, and the run exits 0."""

    def test_two_prs_on_different_files_are_both_clean(self):
        one = self.fake.pr(1, self.fake.commit(self.fake.main, {"a.txt": "a1\na2\na3\na4\n"}), created=1)
        two = self.fake.pr(2, self.fake.commit(self.fake.main, {"b.txt": "b1\nb2\n"}), created=2)
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([self.header(2), line(1, one, "clean", "clean"), line(2, two, "clean", "clean"),
                          "2 PRs: 2 clean, 0 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)

    def test_no_open_prs_reports_an_empty_queue(self):
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([self.header(0), "0 PRs: 0 clean, 0 conflict, 0 inherited, 0 GitHub DIRTY with git clean"],
                         result.lines)

    def test_a_pr_stacked_on_a_clean_pr_merges_onto_the_replay_that_holds_it(self):
        one_head = self.fake.commit(self.fake.main, {"a.txt": "a1\none\na3\n"})
        one = self.fake.pr(1, one_head, created=1)
        two = self.fake.pr(2, self.fake.commit(self.fake.main, {"b.txt": "b1\nb2\n"}), created=2)
        three = self.fake.pr(3, self.fake.commit(one_head, {"a.txt": "a1\nthree\na3\n"}), created=3)
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([self.header(3), line(1, one, "clean", "clean"), line(2, two, "clean", "clean"),
                          line(3, three, "clean", "clean"),
                          "3 PRs: 3 clean, 0 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)


class OrderTests(QueueSimCase):
    """queue_sim: PRs merge in creation order (createdAt), not in gh's listing order or by number."""

    def test_the_older_pr_merges_first_and_the_newer_one_conflicts(self):
        newer = self.fake.pr(5, self.fake.commit(self.fake.main, {"a.txt": "a1\nfive\na3\n"}), created=3)
        older = self.fake.pr(7, self.fake.commit(self.fake.main, {"a.txt": "a1\nseven\na3\n"}), created=2)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(2), line(7, older, "clean", "clean"), line(5, newer, "conflict", "clean"),
                          "  conflict files: a.txt",
                          "2 PRs: 1 clean, 1 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)


class WhitespacePathTests(QueueSimCase):
    """main and simulate: a checkout or origin path that ends in whitespace is read whole; only git's one terminating
    newline is dropped."""

    ENDINGS = (" ", "\t", "\n", "\r\n", "　")

    def assertReplays(self, **names):
        self.fake = Fake(self, **names)
        sha = self.fake.pr(1, self.fake.commit(self.fake.main, {"b.txt": "b1\nb2\n"}), created=1)
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([self.header(1), line(1, sha, "clean", "clean"),
                          "1 PRs: 1 clean, 0 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)

    def test_a_checkout_path_ending_in_whitespace_is_read_whole(self):
        for ending in self.ENDINGS:
            with self.subTest(ending=ending):
                self.assertReplays(local_name="local" + ending)

    def test_an_origin_path_ending_in_whitespace_is_read_whole(self):
        for ending in self.ENDINGS:
            with self.subTest(ending=ending):
                self.assertReplays(origin_name="origin.git" + ending)

    def test_a_shared_git_folder_ending_in_whitespace_lends_its_objects(self):
        """The checkout's .git file points to a git folder outside it whose path ends in a space; the scratch
        repository borrows that folder's objects, so its fetch asks origin for none (GIT_TRACE_PACKET `want` lines)."""
        sha = self.fake.pr(1, self.fake.commit(self.fake.main, {"b.txt": "b1\nb2\n"}), created=1)
        shared = os.path.join(self.fake.root, "gitdir ")
        os.rename(os.path.join(self.fake.local, ".git"), shared)
        with open(os.path.join(self.fake.local, ".git"), "w") as f:
            f.write("gitdir: %s\n" % shared)
        trace = os.path.join(self.fake.root, "trace")
        result = self.fake.run(extra_env={"GIT_TRACE_PACKET": trace})
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([self.header(1), line(1, sha, "clean", "clean"),
                          "1 PRs: 1 clean, 0 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)
        with open(trace, errors="replace") as f:
            self.assertEqual([], [entry for entry in f if " want " in entry])


class RelativeOriginTests(QueueSimCase):
    """simulate: an origin URL that is a relative local path is read from the checkout, not the scratch folder; any
    other URL is passed on unchanged."""

    def test_a_relative_origin_url_replays_the_queue(self):
        sha = self.fake.pr(1, self.fake.commit(self.fake.main, {"b.txt": "b1\nb2\n"}), created=1)
        git(self.fake.local, "remote", "set-url", "origin", "../origin.git")
        result = self.fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([self.header(1), line(1, sha, "clean", "clean"),
                          "1 PRs: 1 clean, 0 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)

    def test_an_scp_style_url_is_left_alone(self):
        ssh, log = os.path.join(self.fake.root, "ssh"), os.path.join(self.fake.root, "ssh.log")
        with open(ssh, "w") as f:
            f.write('#!/bin/sh\necho "$@" >> "%s"\nexit 1\n' % log)
        os.chmod(ssh, 0o755)
        git(self.fake.local, "remote", "set-url", "origin", "git@example.invalid:owner/repo.git")
        result = self.fake.run(extra_env={"GIT_SSH": ssh})
        self.assertEqual(2, result.code)
        with open(log) as f:
            self.assertIn("git@example.invalid", f.read())


class ConflictTests(QueueSimCase):
    """queue_sim: a PR that conflicts is reported with its conflicting files, left out of the replay, and the run
    exits 1; the PRs after it still replay."""

    def test_a_pr_that_conflicts_with_main_names_its_files_and_the_next_pr_stays_clean(self):
        main = self.fake.commit(self.fake.main, {"a.txt": "a1\nmain\na3\n", "b.txt": "main\n"})
        git(self.fake.local, "push", "-q", "origin", main + ":refs/heads/main")
        self.fake.main = main
        bad = self.fake.pr(1, self.fake.commit(self.fake.main + "~1", {"a.txt": "a1\npr\na3\n", "b.txt": "pr\n"}),
                           created=1, mergeable="CONFLICTING", state="DIRTY")
        good = self.fake.pr(2, self.fake.commit(main, {"a.txt": "a0\na1\nmain\na3\n"}), created=2)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(2), line(1, bad, "conflict", "conflict", "CONFLICTING/DIRTY"),
                          "  conflict files: a.txt, b.txt", line(2, good, "clean", "clean"),
                          "2 PRs: 1 clean, 1 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)


class InheritedTests(QueueSimCase):
    """queue_sim: a PR whose head contains an earlier conflicting PR's head, and that merges cleanly once that PR's
    conflict is resolved that PR's way, only inherits the conflict: it is marked inherited=#<earlier PR>."""

    def setUp(self):
        super(InheritedTests, self).setUp()
        self.base = self.fake.pr(1, self.fake.commit(self.fake.main, {"a.txt": "a1\none\na3\n"}), created=1)
        self.bottom_head = self.fake.commit(self.fake.main, {"a.txt": "a1\ntwo\na3\n"})
        self.bottom = self.fake.pr(2, self.bottom_head, created=2)

    def test_a_pr_stacked_on_a_conflicting_pr_only_inherits_its_conflict(self):
        top = self.fake.pr(3, self.fake.commit(self.bottom_head, {"b.txt": "b1\nthree\n"}), created=3)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(3), line(1, self.base, "clean", "clean"),
                          line(2, self.bottom, "conflict", "clean"), "  conflict files: a.txt",
                          line(3, top, "conflict", "clean", inherited=2), "  conflict files: a.txt",
                          "3 PRs: 1 clean, 1 conflict, 1 inherited, 0 GitHub DIRTY with git clean"], result.lines)

    def test_a_stacked_pr_with_its_own_conflict_in_another_file_is_not_marked_inherited(self):
        main = self.fake.commit(self.fake.main, {"b.txt": "main\n"})
        git(self.fake.local, "push", "-q", "origin", main + ":refs/heads/main")
        self.fake.main = main
        top = self.fake.pr(3, self.fake.commit(self.bottom_head, {"b.txt": "three\n"}), created=3)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([line(3, top, "conflict", "conflict"), "  conflict files: a.txt, b.txt"], result.lines[4:6])

    def test_an_unstacked_pr_conflicting_in_the_same_file_is_not_marked_inherited(self):
        """Its change repeats #2's exactly, so only ancestry tells them apart."""
        other = self.fake.pr(3, self.fake.commit(self.fake.main, {"a.txt": "a1\ntwo\na3\n"}, "three"), created=3)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([line(3, other, "conflict", "clean"), "  conflict files: a.txt",
                          "3 PRs: 1 clean, 2 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines[4:])


class InheritedHunkTests(QueueSimCase):
    """inherits: a stacked PR only inherits an earlier PR's conflict when it merges cleanly onto the same replay with
    that PR's conflicts resolved that PR's way (-X theirs); a conflict of its own in the same file is its own. The
    caller's conflict style doesn't change the result, and a binary conflict resolves like any other."""

    def setUp(self):
        super(InheritedHunkTests, self).setUp()
        self.original = self.fake.commit(self.fake.main, {"a.txt": self.numbered({}), "b.txt": b"\xffbase\x00\n"})
        main = self.fake.commit(self.original, {"a.txt": self.numbered({3: "main3", 26: "main26"}),
                                                "b.txt": b"\xffmain\x00\n"})
        git(self.fake.local, "push", "-q", "origin", main + ":refs/heads/main")
        self.fake.main = main
        self.bottom_head = self.fake.commit(self.original, {"a.txt": self.numbered({3: "one3"})})
        self.bottom = self.fake.pr(1, self.bottom_head, created=1)

    @staticmethod
    def numbered(changes):
        """A 30-line a.txt, line<n> on line n, with `changes` mapping a line number to its new text."""
        return "".join("%s\n" % changes.get(n, "line%d" % n) for n in range(1, 31))

    def test_a_stacked_pr_with_its_own_hunk_in_the_same_file_is_not_marked_inherited(self):
        top = self.fake.pr(2, self.fake.commit(self.bottom_head, {"a.txt": self.numbered({3: "one3", 26: "two26"})}),
                           created=2)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(2), line(1, self.bottom, "conflict", "conflict"), "  conflict files: a.txt",
                          line(2, top, "conflict", "conflict"), "  conflict files: a.txt",
                          "2 PRs: 0 clean, 2 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)

    def test_a_stacked_pr_that_merged_main_since_only_inherits_under_a_diff3_conflict_style(self):
        """The caller's git config sets merge.conflictStyle=diff3, and #2 merged a newer main commit than #1's base,
        so the two merges' base labels differ; the hunks are still #1's."""
        newer = self.fake.commit(self.original, {"a.txt": self.numbered({10: "newer10"})}, "newer")
        main = self.fake.commit(newer, {"a.txt": self.numbered({3: "main3", 10: "newer10", 26: "main26"})})
        git(self.fake.local, "push", "-q", "origin", "+" + main + ":refs/heads/main")
        self.fake.main = main
        git(self.fake.local, "checkout", "-q", "--detach", self.bottom_head)
        git(self.fake.local, "merge", "-q", "--no-edit", newer)
        merged = git(self.fake.local, "rev-parse", "HEAD")
        git(self.fake.local, "checkout", "-q", self.fake.base)
        top = self.fake.pr(2, self.fake.commit(merged, {"a.txt": self.numbered({3: "one3", 15: "two15"})}), created=2)
        config = os.path.join(self.fake.root, "gitconfig")
        with open(config, "w") as f:
            f.write("[merge]\n\tconflictStyle = diff3\n")
        result = self.fake.run(extra_env={"GIT_CONFIG_GLOBAL": config})
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(2), line(1, self.bottom, "conflict", "conflict"), "  conflict files: a.txt",
                          line(2, top, "conflict", "conflict", inherited=1), "  conflict files: a.txt",
                          "2 PRs: 0 clean, 1 conflict, 1 inherited, 0 GitHub DIRTY with git clean"], result.lines)

    def test_a_stacked_pr_that_takes_mains_side_of_one_hunk_only_inherits_the_other(self):
        """#2 conflicts in two hunks of a.txt; #3, stacked on #2, takes main's line 26, so its one hunk is #2's."""
        two_head = self.fake.commit(self.original, {"a.txt": self.numbered({3: "one3", 26: "two26"})})
        two = self.fake.pr(2, two_head, created=2)
        three = self.fake.pr(3, self.fake.commit(two_head, {"a.txt": self.numbered({3: "one3", 26: "main26"})}),
                             created=3)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([line(2, two, "conflict", "conflict"), "  conflict files: a.txt",
                          line(3, three, "conflict", "conflict", inherited=2), "  conflict files: a.txt",
                          "3 PRs: 0 clean, 2 conflict, 1 inherited, 0 GitHub DIRTY with git clean"], result.lines[3:])

    def test_a_stacked_pr_with_its_own_hunk_in_its_second_conflicting_file_is_not_marked_inherited(self):
        """#2 conflicts in a.txt and b.txt; #3, stacked on #2, keeps #2's a.txt hunk and adds its own in b.txt."""
        texts = self.fake.commit(self.original, {"b.txt": self.numbered({})}, "texts")
        main = self.fake.commit(texts, {"a.txt": self.numbered({3: "main3"}),
                                        "b.txt": self.numbered({3: "main3", 26: "main26"})})
        git(self.fake.local, "push", "-q", "origin", "+" + main + ":refs/heads/main")
        self.fake.main = main
        two_head = self.fake.commit(texts, {"a.txt": self.numbered({3: "two3"}), "b.txt": self.numbered({3: "two3"})})
        two = self.fake.pr(2, two_head, created=2)
        three = self.fake.pr(3, self.fake.commit(two_head, {"b.txt": self.numbered({3: "two3", 26: "three26"})}),
                             created=3)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([line(2, two, "conflict", "conflict"), "  conflict files: a.txt, b.txt",
                          line(3, three, "conflict", "conflict"), "  conflict files: a.txt, b.txt",
                          "3 PRs: 0 clean, 3 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines[3:])

    def test_a_stacked_pr_editing_a_clean_line_of_the_same_file_only_inherits(self):
        """Its clean edits include a line that starts like a conflict marker but isn't one."""
        clean = {1: "<<<<<<<two1", 3: "one3", 15: "two15"}
        top = self.fake.pr(2, self.fake.commit(self.bottom_head, {"a.txt": self.numbered(clean)}), created=2)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(2), line(1, self.bottom, "conflict", "conflict"), "  conflict files: a.txt",
                          line(2, top, "conflict", "conflict", inherited=1), "  conflict files: a.txt",
                          "2 PRs: 0 clean, 1 conflict, 1 inherited, 0 GitHub DIRTY with git clean"], result.lines)

    def test_a_stacked_pr_over_a_binary_conflict_that_is_not_utf8_only_inherits_it(self):
        two_head = self.fake.commit(self.original, {"b.txt": b"\xfftwo\x00\n"})
        two = self.fake.pr(2, two_head, created=2)
        three = self.fake.pr(3, self.fake.commit(two_head, {"a.txt": self.numbered({15: "three15"})}), created=3)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(3), line(1, self.bottom, "conflict", "conflict"), "  conflict files: a.txt",
                          line(2, two, "conflict", "conflict"), "  conflict files: b.txt",
                          line(3, three, "conflict", "conflict", inherited=2), "  conflict files: b.txt",
                          "3 PRs: 0 clean, 2 conflict, 1 inherited, 0 GitHub DIRTY with git clean"], result.lines)


class InheritedSameTextTests(QueueSimCase):
    """queue_sim: a stacked PR's own conflict is its own even when its text matches the earlier PR's conflict: main
    sets lines 3 and 26 of a.txt from `base` to `main`, and #1 sets line 3 to `topic`."""

    def setUp(self):
        super(InheritedSameTextTests, self).setUp()
        numbered = InheritedHunkTests.numbered
        self.original = self.fake.commit(self.fake.main, {"a.txt": numbered({3: "base", 26: "base"})})
        main = self.fake.commit(self.original, {"a.txt": numbered({3: "main", 26: "main"})})
        git(self.fake.local, "push", "-q", "origin", main + ":refs/heads/main")
        self.fake.main = main
        self.bottom_head = self.fake.commit(self.original, {"a.txt": numbered({3: "topic", 26: "base"})})
        self.bottom = self.fake.pr(1, self.bottom_head, created=1)

    def assertOwnConflict(self, changes):
        """#2, stacked on #1, sets a.txt's lines to `changes`; it is reported with its own conflict."""
        top = self.fake.pr(2, self.fake.commit(self.bottom_head, {"a.txt": InheritedHunkTests.numbered(changes)}),
                           created=2)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(2), line(1, self.bottom, "conflict", "conflict"), "  conflict files: a.txt",
                          line(2, top, "conflict", "conflict"), "  conflict files: a.txt",
                          "2 PRs: 0 clean, 2 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)

    def test_a_second_conflict_with_the_same_text_as_the_inherited_one_is_its_own(self):
        self.assertOwnConflict({3: "topic", 26: "topic"})

    def test_the_same_conflict_text_at_another_line_after_resolving_the_inherited_one_is_its_own(self):
        self.assertOwnConflict({3: "main", 26: "topic"})


class InheritedResolutionTests(QueueSimCase):
    """inherits: the earlier PR's conflicts are resolved its own way (-X theirs), so a stacked PR's edit next to the
    inherited conflict only inherits it."""

    def test_a_stacked_pr_editing_the_line_next_to_the_inherited_conflict_only_inherits_it(self):
        main = self.fake.commit(self.fake.main, {"a.txt": "a1\nmain\na3\n"})
        git(self.fake.local, "push", "-q", "origin", main + ":refs/heads/main")
        self.fake.main = main
        one_head = self.fake.commit(main + "~1", {"a.txt": "a1\none\na3\n"})
        one = self.fake.pr(1, one_head, created=1)
        two = self.fake.pr(2, self.fake.commit(one_head, {"a.txt": "a1\none\ntwo\n"}), created=2)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(2), line(1, one, "conflict", "conflict"), "  conflict files: a.txt",
                          line(2, two, "conflict", "conflict", inherited=1), "  conflict files: a.txt",
                          "2 PRs: 0 clean, 1 conflict, 1 inherited, 0 GitHub DIRTY with git clean"], result.lines)


class ConflictPathTests(QueueSimCase):
    """inherits: a submodule link -X theirs can't resolve doesn't stop a stacked PR that leaves it alone from
    inheriting, and a stacked PR's own submodule conflict is its own."""

    def test_a_stacked_pr_over_a_submodule_conflict_only_inherits_it(self):
        original = self.fake.gitlink(self.fake.main, self.fake.main)
        main = self.fake.gitlink(original, original, "main")
        git(self.fake.local, "push", "-q", "origin", main + ":refs/heads/main")
        self.fake.main = main
        one_head = self.fake.gitlink(original, self.fake.commit(original, {"b.txt": "b1\none\n"}), "one")
        one = self.fake.pr(1, one_head, created=1)
        two = self.fake.pr(2, self.fake.commit(one_head, {"b.txt": "b1\ntwo\n"}), created=2)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(2), line(1, one, "conflict", "conflict"), "  conflict files: sub",
                          line(2, two, "conflict", "conflict", inherited=1), "  conflict files: sub",
                          "2 PRs: 0 clean, 1 conflict, 1 inherited, 0 GitHub DIRTY with git clean"], result.lines)

    def test_a_stacked_pr_with_its_own_submodule_conflict_is_not_marked_inherited(self):
        original = self.fake.gitlink(self.fake.main, self.fake.main)
        main = self.fake.gitlink(self.fake.commit(original, {"b.txt": "main\n"}), original, "main")
        git(self.fake.local, "push", "-q", "origin", main + ":refs/heads/main")
        self.fake.main = main
        one_head = self.fake.commit(original, {"b.txt": "one\n"})
        one = self.fake.pr(1, one_head, created=1)
        two = self.fake.pr(2, self.fake.gitlink(one_head, self.fake.commit(original, {"b.txt": "two\n"}), "two"),
                           created=2)
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(2), line(1, one, "conflict", "conflict"), "  conflict files: b.txt",
                          line(2, two, "conflict", "conflict"), "  conflict files: b.txt, sub",
                          "2 PRs: 0 clean, 2 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)


class GitHubDirtyTests(QueueSimCase):
    """queue_sim: when GitHub reports a PR DIRTY or CONFLICTING but git merges its head onto main cleanly, the PR is
    flagged with the fix: merge current main into its branch, merge only."""

    def test_dirty_on_github_but_clean_in_git_is_flagged_with_the_fix(self):
        rows = {"DIRTY": ("UNKNOWN", "DIRTY"), "CONFLICTING": ("CONFLICTING", "UNKNOWN")}
        for name, (mergeable, state) in rows.items():
            with self.subTest(github=name):
                self.fake = Fake(self)
                sha = self.fake.pr(4, self.fake.commit(self.fake.main, {"b.txt": "b1\nb2\n"}), created=1,
                                   mergeable=mergeable, state=state)
                result = self.fake.run()
                self.assertEqual(0, result.code, result.err)
                self.assertEqual([self.header(1), line(4, sha, "clean", "clean", "%s/%s" % (mergeable, state)),
                                  "  flag: GitHub DIRTY, git clean: " + FIX.format(base="main", branch="issue-4-work"),
                                  "1 PRs: 1 clean, 0 conflict, 0 inherited, 1 GitHub DIRTY with git clean"],
                                 result.lines)

    def test_the_flag_follows_the_merge_onto_main_alone_not_the_replay(self):
        ahead = self.fake.pr(1, self.fake.commit(self.fake.main, {"a.txt": "a1\none\na3\n"}), created=1)
        sha = self.fake.pr(4, self.fake.commit(self.fake.main, {"a.txt": "a1\nfour\na3\n"}), created=2,
                           mergeable="CONFLICTING", state="DIRTY")
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(2), line(1, ahead, "clean", "clean"),
                          line(4, sha, "conflict", "clean", "CONFLICTING/DIRTY"), "  conflict files: a.txt",
                          "  flag: GitHub DIRTY, git clean: " + FIX.format(base="main", branch="issue-4-work"),
                          "2 PRs: 1 clean, 1 conflict, 0 inherited, 1 GitHub DIRTY with git clean"], result.lines)

    def test_dirty_on_github_and_conflicting_in_git_is_not_flagged(self):
        main = self.fake.commit(self.fake.main, {"b.txt": "main\n"})
        git(self.fake.local, "push", "-q", "origin", main + ":refs/heads/main")
        self.fake.main = main
        sha = self.fake.pr(4, self.fake.commit(main + "~1", {"b.txt": "pr\n"}), created=1,
                           mergeable="CONFLICTING", state="DIRTY")
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([self.header(1), line(4, sha, "conflict", "conflict", "CONFLICTING/DIRTY"),
                          "  conflict files: b.txt",
                          "1 PRs: 0 clean, 1 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)


class NoChangeTests(QueueSimCase):
    """queue_sim: the replay runs in a scratch repository under $TMPDIR, removed afterwards; no ref, HEAD or working
    tree file of the local clone or its origin changes."""

    def test_no_branch_changes_and_the_scratch_folder_is_removed(self):
        self.fake.pr(1, self.fake.commit(self.fake.main, {"a.txt": "a1\none\na3\n"}), created=1)
        self.fake.pr(2, self.fake.commit(self.fake.main, {"a.txt": "a1\ntwo\na3\n"}), created=2)
        before = self.fake.refs()
        result = self.fake.run()
        self.assertEqual(1, result.code, result.err)
        self.assertEqual(before, self.fake.refs())
        self.assertEqual([], os.listdir(self.fake.tmp))


class InterruptTests(QueueSimCase):
    """main: a SIGINT, SIGTERM or SIGHUP during the fetch removes the scratch repository, prints one line naming the
    signal and exits 128 plus its number."""

    def test_a_signal_during_the_fetch_removes_the_scratch_repository_and_exits_with_one_line(self):
        self.fake.pr(1, self.fake.commit(self.fake.main, {"b.txt": "b1\nb2\n"}), created=1)
        wrapper, mark = os.path.join(self.fake.root, "git-wrapper"), os.path.join(self.fake.root, "fetching")
        os.mkdir(wrapper)
        with open(os.path.join(wrapper, "git"), "w") as f:
            f.write('#!/bin/sh\nfor arg; do [ "$arg" = fetch ] && : > "%s" && exec sleep 20; done\nexec "%s" "$@"\n'
                    % (mark, shutil.which("git")))
        os.chmod(os.path.join(wrapper, "git"), 0o755)
        path = wrapper + os.pathsep + os.environ["PATH"]
        for signum, name in ((signal.SIGINT, "SIGINT"), (signal.SIGTERM, "SIGTERM"), (signal.SIGHUP, "SIGHUP")):
            with self.subTest(signal=name):
                if os.path.exists(mark):
                    os.remove(mark)
                process = self.fake.start({"PATH": fake_gh + os.pathsep + path})
                self.addCleanup(process.kill)
                deadline = time.time() + 15
                while not os.path.exists(mark) and time.time() < deadline:
                    time.sleep(0.05)
                self.assertTrue(os.path.exists(mark), "the fetch never started")
                process.send_signal(signum)
                out, err = process.communicate(timeout=15)
                self.assertEqual(128 + signum, process.returncode, err)
                self.assertEqual("queue-sim: interrupted by %s\n" % name, err)
                self.assertEqual("", out)
                self.assertEqual([], os.listdir(self.fake.tmp))


class AllocationInterruptTests(QueueSimCase):
    """The actual wrapper cleans a real allocation when a signal arrives before mkdtemp returns or immediately
    after its path is assigned, at the next traced statement."""

    def assertAllocationInterrupted(self, boundary):
        for signum, name in ((signal.SIGINT, "SIGINT"), (signal.SIGTERM, "SIGTERM"), (signal.SIGHUP, "SIGHUP")):
            with self.subTest(signal=name):
                self.fake = Fake(self)
                self.fake.pr(1, self.fake.commit(self.fake.main, {"b.txt": "changed\n"}), created=1)
                launchers = os.path.join(self.fake.root, "launchers")
                os.mkdir(launchers)
                launcher = os.path.join(launchers, "python3")
                probe = os.path.join(here, "queue_sim_signal_launcher.py")
                with open(launcher, "w") as f:
                    f.write("#!/bin/sh\nif [ \"$1\" = -I ]; then\nexec %s -I -B %s \"$@\"\nfi\nexec %s \"$@\"\n" %
                            (shlex.quote(sys.executable), shlex.quote(probe), shlex.quote(sys.executable)))
                os.chmod(launcher, 0o755)
                mark = os.path.join(self.fake.root, "allocated")
                before = self.fake.refs()
                result = self.fake.run(command=["bash", wrapper], extra_env={
                    "PATH": fake_gh + os.pathsep + launchers + os.pathsep + os.environ["PATH"],
                    "QUEUE_SIM_SIGNAL": str(int(signum)), "QUEUE_SIM_BOUNDARY": boundary, "QUEUE_SIM_MARK": mark})
                self.assertEqual(128 + signum, result.code, result.err)
                self.assertEqual("queue-sim: interrupted by %s\n" % name, result.err)
                self.assertEqual("", result.out)
                with open(mark) as f:
                    allocated = f.read()
                self.assertEqual(self.fake.tmp, os.path.dirname(allocated))
                self.assertEqual(before, self.fake.refs())
                self.assertEqual([], os.listdir(self.fake.tmp))

    def test_a_signal_before_mkdtemp_returns_removes_the_created_directory(self):
        self.assertAllocationInterrupted("before-return")

    def test_a_signal_after_mkdtemp_returns_removes_the_created_directory(self):
        self.assertAllocationInterrupted("after-return")


class ProjectTests(unittest.TestCase):
    """queue_sim: the repository and default branch come from project.json's optional `repository` key; without it
    (a minimal project.json, no tracker or other opt-in keys) gh infers the repository and the default branch is
    origin's HEAD, with no extra output."""

    def test_a_minimal_project_json_lists_prs_without_a_repository_and_uses_origins_head(self):
        fake = Fake(self, base="trunk")
        sha = fake.pr(1, fake.commit(fake.main, {"b.txt": "b1\nb2\n"}), created=1)
        result = fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("", result.err)
        self.assertEqual(["queue-sim: 1 open PRs onto trunk at %s, in creation order" % fake.main[:7],
                          line(1, sha, "clean", "clean").replace("onto-main", "onto-trunk"),
                          "1 PRs: 1 clean, 0 conflict, 0 inherited, 0 GitHub DIRTY with git clean"], result.lines)
        self.assertEqual([["pr", "list", "--state", "open", "--limit", "1000", "--json", GH_FIELDS]], result.calls)

    def test_the_repository_key_names_the_repository_and_the_default_branch(self):
        project = dict(MINIMAL, repository={"host": "github", "slug": "owner/name", "defaultBranch": "trunk"})
        fake = Fake(self, project=project)
        trunk = fake.commit(fake.main, {"b.txt": "trunk\n"})
        git(fake.local, "push", "-q", "origin", trunk + ":refs/heads/trunk")
        result = fake.run()
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["pr", "list", "--repo", "owner/name", "--state", "open", "--limit", "1000",
                           "--json", GH_FIELDS]], result.calls)
        self.assertEqual("queue-sim: 0 open PRs onto trunk at %s, in creation order" % trunk[:7], result.lines[0])

    def test_a_missing_project_json_exits_2_running_nothing(self):
        fake = Fake(self)
        os.remove(os.path.join(fake.local, ".process", "project.json"))
        result = fake.run()
        self.assertEqual(2, result.code)
        self.assertEqual("", result.out)
        self.assertEqual(["queue-sim: no .process/project.json in %s" % os.path.realpath(fake.local)],
                         result.err.splitlines())
        self.assertEqual([], result.calls)


class RefusalCase(QueueSimCase):
    def assertRefused(self, result, message, prefix=False):
        """Exit 2, no output, exactly one stderr line (the message, or starting with it), no scratch folder left."""
        self.assertEqual(2, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertNotIn("Traceback", result.err)
        lines = result.err.splitlines()
        self.assertEqual(1, len(lines), result.err)
        if prefix:
            self.assertTrue(lines[0].startswith(message), lines[0])
        else:
            self.assertEqual(message, lines[0])
        self.assertEqual([], os.listdir(self.fake.tmp))


class ProjectErrorTests(RefusalCase):
    """load_project: a project.json that can't be read or decoded, isn't an object, or has a `repository`, `slug` or
    `defaultBranch` of the wrong type exits 2 with one stderr line, before gh runs."""

    def write_project(self, data):
        path = os.path.join(self.fake.local, ".process", "project.json")
        os.chmod(path, 0o644)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_an_unreadable_or_undecodable_project_json_exits_2_with_one_line(self):
        rows = {"mode 000": b"{}", "malformed JSON": b"{", "non-UTF-8 bytes": b'{"name": "\xff"}'}
        for name, data in rows.items():
            with self.subTest(project=name):
                path = self.write_project(data)
                if name == "mode 000":
                    os.chmod(path, 0)
                    self.addCleanup(os.chmod, path, 0o644)
                result = self.fake.run()
                self.assertRefused(result, "queue-sim: cannot read .process/project.json: ", prefix=True)
                self.assertEqual([], result.calls)

    def test_a_project_json_value_of_the_wrong_type_exits_2_naming_it(self):
        rows = [([], "queue-sim: .process/project.json is not a JSON object"),
                ({"repository": "owner/name"}, "queue-sim: .process/project.json: repository is not an object"),
                ({"repository": None}, "queue-sim: .process/project.json: repository is not an object"),
                ({"repository": {"slug": 5}},
                 "queue-sim: .process/project.json: repository.slug is not a non-empty string"),
                ({"repository": {"slug": ""}},
                 "queue-sim: .process/project.json: repository.slug is not a non-empty string"),
                ({"repository": {"defaultBranch": 5}},
                 "queue-sim: .process/project.json: repository.defaultBranch is not a non-empty string"),
                ({"repository": {"defaultBranch": ""}},
                 "queue-sim: .process/project.json: repository.defaultBranch is not a non-empty string")]
        for project, message in rows:
            with self.subTest(project=project):
                self.write_project(json.dumps(project).encode("utf-8"))
                result = self.fake.run()
                self.assertRefused(result, message)
                self.assertEqual([], result.calls)


class GhOutputTests(RefusalCase):
    """open_prs: gh output that isn't a JSON list of PRs, each an object with an integer number and a string
    createdAt, exits 2 with one stderr line and no scratch folder."""

    def test_gh_output_that_is_not_a_list_of_valid_prs_exits_2_with_one_line(self):
        pr = {"number": 1, "title": "PR 1", "headRefName": "issue-1-work", "headRefOid": self.fake.main,
              "createdAt": "2026-11-01T10:00:00Z", "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}
        bad_pr = "queue-sim: gh pr list output has a PR without an integer number and a string createdAt"
        missing = dict(pr)
        del missing["createdAt"]
        rows = [("not json", "queue-sim: gh pr list output is not JSON: Expecting value: line 1 column 1 (char 0)"),
                ("{}", "queue-sim: gh pr list output is not a JSON list"),
                ("[5]", bad_pr),
                (json.dumps([missing]), bad_pr),
                (json.dumps([dict(pr, createdAt=5)]), bad_pr),
                (json.dumps([dict(pr, number="1")]), bad_pr),
                (json.dumps([dict(pr, number=True)]), bad_pr)]
        for output, message in rows:
            with self.subTest(output=output):
                self.assertRefused(self.fake.run(output=output), message)


class TmpdirTests(RefusalCase):
    """simulate: a TMPDIR that is set but isn't an existing folder, or can't hold the scratch repository, exits 2
    with one stderr line instead of using another location."""

    def test_a_tmpdir_that_is_not_an_existing_folder_exits_2_before_gh_runs(self):
        a_file = os.path.join(self.fake.root, "a-file")
        open(a_file, "w").close()
        rows = [os.path.join(self.fake.root, "missing"), a_file, ""]
        for tmpdir in rows:
            with self.subTest(tmpdir=tmpdir):
                result = self.fake.run(tmpdir=tmpdir)
                self.assertRefused(result, "queue-sim: TMPDIR is not an existing folder: " + tmpdir)
                self.assertEqual([], result.calls)
                self.assertFalse(os.path.exists(os.path.join(self.fake.root, "missing")))

    def test_an_unwritable_tmpdir_exits_2_without_falling_back_to_another_folder(self):
        os.chmod(self.fake.tmp, 0o500)
        self.addCleanup(os.chmod, self.fake.tmp, 0o700)
        before = set(os.listdir(self.fake.local))
        result = self.fake.run()
        self.assertRefused(result, "queue-sim: cannot make a scratch repository in TMPDIR: ", prefix=True)
        self.assertEqual(before, set(os.listdir(self.fake.local)))


class GitEnvironmentTests(QueueSimCase):
    """simulate: the scratch git calls ignore git's local environment variables (git sets GIT_DIR in hooks), so an
    exported GIT_DIR never sends them into the caller's repository."""

    def test_an_exported_git_dir_leaves_the_callers_repository_untouched(self):
        self.fake.pr(1, self.fake.commit(self.fake.main, {"b.txt": "b1\nb2\n"}), created=1)
        git_dir = os.path.join(self.fake.local, ".git")
        with open(os.path.join(git_dir, "config")) as f:
            config = f.read()
        before = self.fake.refs()
        result = self.fake.run(extra_env={"GIT_DIR": git_dir})
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("", result.err)
        self.assertEqual(self.header(1), result.lines[0])
        with open(os.path.join(git_dir, "config")) as f:
            self.assertEqual(config, f.read())
        self.assertEqual(before, self.fake.refs())
        self.assertEqual([], os.listdir(self.fake.tmp))

    def test_an_exported_object_directory_gets_no_scratch_objects(self):
        self.fake.pr(1, self.fake.commit(self.fake.main, {"b.txt": "b1\nb2\n"}), created=1)
        objects = os.path.join(self.fake.root, "objects")
        os.makedirs(objects)
        result = self.fake.run(extra_env={"GIT_OBJECT_DIRECTORY": objects})
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("", result.err)
        self.assertEqual(self.header(1), result.lines[0])
        self.assertEqual([], os.listdir(objects))

    def test_an_alternates_file_that_cannot_be_written_exits_2_with_one_line(self):
        template = os.path.join(self.fake.root, "template")
        os.makedirs(os.path.join(template, "objects", "info", "alternates"))
        result = self.fake.run(extra_env={"GIT_TEMPLATE_DIR": template})
        self.assertEqual(2, result.code)
        self.assertEqual("", result.out)
        lines = result.err.splitlines()
        self.assertEqual(1, len(lines), result.err)
        self.assertTrue(lines[0].startswith("queue-sim: cannot link the scratch repository to the objects: "),
                        result.err)
        self.assertEqual([], os.listdir(self.fake.tmp))


class FailureTests(QueueSimCase):
    """queue_sim: a gh failure exits 2 with gh's message, leaving no scratch folder."""

    def test_a_gh_failure_exits_2_with_its_message(self):
        result = self.fake.run(fail="gh: authentication required")
        self.assertEqual(2, result.code)
        self.assertEqual("", result.out)
        self.assertEqual(["queue-sim: gh pr list failed: gh: authentication required"], result.err.splitlines())
        self.assertEqual([], os.listdir(self.fake.tmp))


class WrapperTests(QueueSimCase):
    """queue-sim: the bash wrapper runs queue-sim.py with its arguments."""

    def test_the_wrapper_runs_the_replay(self):
        result = self.fake.run(command=["bash", wrapper])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(self.header(0), result.lines[0])


if __name__ == "__main__":
    unittest.main(verbosity=1)
