"""Tests for ../hot-files (the claim list in hot-files.py). Each test builds a throwaway git repository in a
temporary folder, with its own .process/project.json, and runs the script there as a child process with this
interpreter (-I -B), so the same file runs on every supported Python. Each TestCase class covers one rule, named in
its docstring.

Usage: python3 -I -B run_hot_files.py
"""
import contextlib
import fcntl
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
scripts = os.path.realpath(os.path.join(here, "../../../../kit/scripts"))
if os.path.basename(os.path.dirname(os.path.dirname(here))) == ".process":
    scripts = os.path.dirname(here)
SCRIPT = os.path.join(scripts, "hot-files.py")
WRAPPER = os.path.join(scripts, "hot-files")
HOT = ["shared.txt", "docs/guide.md"]
MINIMAL = {"name": "sample", "owners": {"lead": ["everything"]}, "labels": {"type": ["bug"]},
           "matrix": [{"id": "unit", "command": ["true"]}]}
STORE = "hot-files.json"
# Runs the real script after slowing one call, so a test can deliver a signal at a known moment: argv is (which call,
# the marker file made when it is reached, the script, then the script's arguments). The "replace" call waits before
# the rename, "mkstemp" waits just after the temporary file exists, "unlink" also slows the removal of the temporary
# file, "error-unlink" fails the rename and slows cleanup before the first signal, "message" and "refusal" slow the
# first line written to stderr, and "flock" only makes the marker where the lock blocks.
SLOWED = """
import fcntl, os, runpy, signal, sys, tempfile, time
which, marker = sys.argv[1], sys.argv[2]
sys.argv = sys.argv[3:]
if which.startswith("shutdown-"):
    class ShutdownSignal:
        def __del__(self, mark=os.mkdir, reached=marker + ".shutdown", send=os.kill,
                    pid=os.getpid(), number=signal.Signals[which.removeprefix("shutdown-")]):
            mark(reached)
            send(pid, number)
    sys.hot_files_shutdown_signal = ShutdownSignal()
    which = "replace"
if which in ("message", "refusal"):
    class SlowStderr:  # the first write to stderr makes marker + ".writing" and waits 1.5 s; later ones are quick
        def __init__(self, real):
            self.real = real
        def write(self, text):
            if not os.path.exists(marker + ".writing"):
                open(marker + ".writing", "w").close()
                time.sleep(1.5)
            return self.real.write(text)
        def __getattr__(self, name):
            return getattr(self.real, name)
    sys.stderr = SlowStderr(sys.stderr)
if which in ("replace", "message"):
    real_replace = os.replace
    def replace(source, target):
        open(marker, "w").close()
        time.sleep(30)
        real_replace(source, target)
    os.replace = replace
elif which in ("unlink", "error-unlink"):
    real_replace, real_unlink = os.replace, os.unlink
    def replace(source, target):
        if which == "error-unlink":
            raise OSError("synthetic rename failure")
        open(marker, "w").close()
        time.sleep(30)
        real_replace(source, target)
    def unlink(path):
        open(marker + ".unlinking", "w").close()
        time.sleep(1.5)
        real_unlink(path)
    os.replace, os.unlink = replace, unlink
elif which == "mkstemp":
    real_mkstemp = tempfile.mkstemp
    def mkstemp(*args, **kwargs):
        made = real_mkstemp(*args, **kwargs)
        open(marker, "w").close()
        time.sleep(1.5)
        return made
    tempfile.mkstemp = mkstemp
else:
    real_flock = fcntl.flock
    def flock(descriptor, operation):
        open(marker, "w").close()
        return real_flock(descriptor, operation)
    fcntl.flock = flock
    import atexit
    atexit.register(lambda: open(marker + ".descriptors", "w").write(str(len(os.listdir("/dev/fd")))))
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class Result:
    def __init__(self, completed):
        self.code = completed.returncode
        self.out = completed.stdout
        self.err = completed.stderr


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "init.defaultBranch=trunk",
                    *args], cwd=cwd, check=True, capture_output=True, text=True)


class Repository:
    """A synthetic repository: trunk with one commit, project.json listing `hot` (left out when None)."""

    def __init__(self, test, hot=HOT):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="hot-files-test-"))
        test.addCleanup(shutil.rmtree, self.root, True)
        self.main = os.path.join(self.root, "main")
        os.makedirs(os.path.join(self.main, ".process"))
        os.makedirs(os.path.join(self.main, "docs"))
        project = dict(MINIMAL)
        if hot is not None:
            project["hotFiles"] = list(hot)
        with open(os.path.join(self.main, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump(project, f)
        for name in ("shared.txt", "docs/guide.md", "cold.txt"):
            with open(os.path.join(self.main, name), "w", encoding="utf-8") as f:
                f.write("text\n")
        git(self.main, "init", "-q")
        git(self.main, "add", "-A")
        git(self.main, "commit", "-q", "-m", "start")

    def worktree(self, branch, folder=None):
        path = os.path.join(self.root, folder or branch)
        git(self.main, "worktree", "add", "-q", "-b", branch, path)
        return path

    def remove_worktree(self, branch):
        git(self.main, "worktree", "remove", "--force", os.path.join(self.root, branch))
        git(self.main, "branch", "-D", branch)

    def rename_branch(self, branch):
        """Rename `branch` in place, keeping its worktree checked out on the new name."""
        git(os.path.join(self.root, branch), "branch", "-m", branch, branch + "-renamed")

    def read_only_git(self, test):
        """Make the main repository's .git folder read-only until the test ends."""
        folder = os.path.join(self.main, ".git")
        os.chmod(folder, 0o555)
        test.addCleanup(os.chmod, folder, 0o755)

    def publish(self, name="trunk"):
        """Point origin's default branch `name` (refs/remotes/origin/HEAD, as a clone sets it) at trunk's head."""
        git(self.main, "update-ref", "refs/remotes/origin/" + name, "refs/heads/trunk")
        git(self.main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/" + name)

    def store(self):
        path = os.path.join(self.main, ".git", STORE)
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return json.load(f)


def write_or_remove(path, text):
    """Leave `text` at `path`: None removes it, "/" makes it an empty folder, "|" a named pipe, any other text is the
    file's content."""
    if os.path.isdir(path):
        os.rmdir(path)
    elif os.path.exists(path):
        os.remove(path)
    if text == "/":
        os.makedirs(path)
    elif text == "|":
        os.mkfifo(path)
    elif text is not None:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


@contextlib.contextmanager
def held_lock(path):
    """Hold the exclusive lock on the file at `path` while the with block runs."""
    with open(path, "a") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def pipe_reader(path):
    """Hold the named pipe at `path` open for reading, without blocking, while the with block runs."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb"):
        yield


def stop(child):
    """Kill a child process if it still runs, and close its pipes."""
    child.kill()
    child.communicate()


def git_answering(test, arguments, octal_text):
    """An environment whose PATH starts with a `git` that answers `git <arguments>` with `octal_text` (printf escapes,
    so a name that isn't UTF-8 can be given; a branch name can't be created on a file system that refuses one) and
    runs the real git for every other command."""
    folder = tempfile.mkdtemp(prefix="hot-files-stub-")
    test.addCleanup(shutil.rmtree, folder, True)
    with open(os.path.join(folder, "git"), "w", encoding="utf-8") as stub:
        stub.write("#!/bin/sh\nif [ \"$*\" = \"%s\" ]; then printf '%s\\n'; exit 0; fi\nexec %s \"$@\"\n"
                   % (arguments, octal_text, shutil.which("git")))
    os.chmod(os.path.join(folder, "git"), 0o755)
    return dict(os.environ, PATH=folder + os.pathsep + os.environ["PATH"])


def run(cwd, *args, command=None, timeout=60, env=None):
    argv = command or [sys.executable, "-I", "-B", SCRIPT]
    try:
        return Result(subprocess.run([*argv, *args], cwd=cwd, capture_output=True, encoding="utf-8",
                                     errors="backslashreplace", timeout=timeout, env=env))
    except subprocess.TimeoutExpired:
        raise AssertionError("hot-files %s hung for %d seconds" % (" ".join(args), timeout))


def claim(cwd, path, task, session):
    return run(cwd, "claim", path, "--task", str(task), "--session", session)


def release(cwd, path, task):
    return run(cwd, "release", path, "--task", str(task))


class ClaimTests(unittest.TestCase):
    """claim: a hot file is claimed for a task, and the claim records the file, task, branch and session in one file
    under the main repository's .git folder."""

    def test_a_claim_records_file_task_branch_and_session_in_the_common_git_folder(self):
        for task in (7, 999999999):  # the longest task number, nine digits
            with self.subTest(task=task):
                repo = Repository(self)
                tree = repo.worktree("issue-7-a")
                result = claim(tree, "shared.txt", task, "sé1")
                self.assertEqual(0, result.code, result.err)
                self.assertEqual("claimed shared.txt for task #%d (branch issue-7-a, session sé1)\n" % task,
                                 result.out)
                self.assertEqual(
                    {"claims": [{"file": "shared.txt", "task": task, "branch": "issue-7-a", "session": "sé1"}]},
                    repo.store())

    def test_list_prints_each_claim(self):
        repo = Repository(self)
        tree = repo.worktree("issue-7-a")
        self.assertEqual(0, claim(tree, "shared.txt", 7, "s1").code)
        self.assertEqual(0, claim(repo.main, "docs/guide.md", 8, "s2").code)
        result = run(tree, "list")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("docs/guide.md\ttask #8\tbranch trunk\tsession s2\n"
                         "shared.txt\ttask #7\tbranch issue-7-a\tsession s1\n", result.out)

    def test_a_claim_from_a_detached_head_is_refused_before_any_holder_check(self):
        repo = Repository(self)
        self.assertEqual(0, claim(repo.main, "shared.txt", 7, "s1").code)
        before = repo.store()
        git(repo.main, "checkout", "-q", "--detach")
        result = claim(repo.main, "shared.txt", 8, "s2")
        self.assertEqual(2, result.code, result.err)
        self.assertEqual("hot-files: claim shared.txt from the task's branch: HEAD is detached\n", result.err)
        self.assertEqual(before, repo.store())

    def test_a_claim_from_a_branch_whose_name_holds_a_control_character_is_refused_before_any_holder_check(self):
        # U+009B, U+0085 and U+0080 are C1 control characters; git accepts all three in a branch name
        for name in ("b\u009b2J", "b\u0085x", "b\u0080x"):
            for held in (False, True):
                with self.subTest(branch=name, held=held):
                    repo = Repository(self)
                    if held:
                        self.assertEqual(0, claim(repo.main, "shared.txt", 7, "s1").code)
                    tree = repo.worktree(name)
                    before = repo.store()
                    result = claim(tree, "shared.txt", 8, "s2")
                    self.assertEqual(2, result.code, result.err)
                    self.assertEqual("", result.out)
                    self.assertEqual("hot-files: claim shared.txt from a branch whose name holds a control character\n",
                                     result.err)
                    self.assertEqual(before, repo.store())


    def test_a_branch_name_or_git_answer_that_isnt_utf8_exits_2_not_a_traceback(self):
        # (git's arguments, its stubbed answer, the refusal's start); both answers hold the byte 0xff
        rows = (("symbolic-ref --quiet HEAD", "refs/heads/b\\377",
                 "hot-files: claim shared.txt from a branch whose name holds a control character\n"),
                ("rev-parse --git-common-dir", "/nowhere-\\377", "hot-files: can't lock /nowhere-"))
        for arguments, answer, refusal in rows:
            with self.subTest(git=arguments):
                repo = Repository(self)
                result = run(repo.main, "claim", "shared.txt", "--task", "7", "--session", "s1",
                             env=git_answering(self, arguments, answer))
                self.assertEqual(2, result.code, result.err)
                self.assertTrue(result.err.startswith(refusal), result.err)
                self.assertEqual("", result.out)
                self.assertIsNone(repo.store())


    def test_a_branch_name_with_a_unicode_space_at_either_end_is_stored_whole_and_stays_a_live_holder(self):
        for char in (" ", " ", " "):  # a line separator, a no-break space, an em space
            for name in ("issue-9" + char, char + "issue-9"):
                with self.subTest(branch=name):
                    repo = Repository(self)
                    result = claim(repo.worktree(name), "shared.txt", 9, "s1")
                    self.assertEqual(0, result.code, result.err)
                    held = {"claims": [{"file": "shared.txt", "task": 9, "branch": name, "session": "s1"}]}
                    self.assertEqual(held, repo.store())
                    other = claim(repo.worktree("issue-10-b"), "shared.txt", 10, "s2")
                    self.assertEqual(1, other.code, other.err)
                    self.assertEqual("hot-files: refused: shared.txt is held by task #9 (branch %s, session s1)\n" % name,
                                     other.err)
                    self.assertEqual(held, repo.store())

    def test_a_branch_name_with_a_next_line_at_either_end_is_refused_not_trimmed(self):
        for name in ("issue-9\u0085", "\u0085issue-9"):  # U+0085 is a C1 control character, which git accepts
            with self.subTest(branch=name):
                repo = Repository(self)
                result = claim(repo.worktree(name), "shared.txt", 9, "s1")
                self.assertEqual(2, result.code, result.err)
                self.assertEqual("hot-files: claim shared.txt from a branch whose name holds a control character\n",
                                 result.err)
                self.assertIsNone(repo.store())

    def test_a_worktree_folder_ending_in_a_unicode_space_is_found_whole(self):
        repo = Repository(self)
        result = claim(repo.worktree("issue-9-a", folder="issue-9-a "), "shared.txt", 9, "s1")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("issue-9-a", repo.store()["claims"][0]["branch"])


class ConflictTests(unittest.TestCase):
    """claim: a hot file another task holds is refused (exit 1), naming the holder; the holder may claim it again."""

    def test_a_branch_with_a_same_named_tag_keeps_its_live_claim(self):
        for annotated in (False, True):
            with self.subTest(annotated=annotated):
                repo = Repository(self)
                first = repo.worktree("issue-7-task")
                second = repo.worktree("issue-8-task")
                if annotated:
                    git(repo.main, "tag", "-a", "issue-7-task", "-m", "synthetic tag")
                else:
                    git(repo.main, "tag", "issue-7-task")
                env = dict(os.environ, PATH=os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"])
                result = run(first, "claim", "shared.txt", "--task", "7", "--session", "first",
                             command=["bash", WRAPPER], env=env)
                self.assertEqual(0, result.code, result.err)
                result = run(second, "claim", "shared.txt", "--task", "8", "--session", "second",
                             command=["bash", WRAPPER], env=env)
                self.assertEqual(1, result.code, result.out)
                self.assertEqual("", result.out)
                self.assertEqual("hot-files: refused: shared.txt is held by task #7 "
                                 "(branch issue-7-task, session first)\n", result.err)
                self.assertEqual({"claims": [{"file": "shared.txt", "task": 7, "branch": "issue-7-task",
                                              "session": "first"}]}, repo.store())

    def test_a_claim_on_a_file_another_task_holds_is_refused_naming_the_holder(self):
        repo = Repository(self)
        first, second = repo.worktree("issue-7-a"), repo.worktree("issue-8-b")
        self.assertEqual(0, claim(first, "shared.txt", 7, "s1").code)
        before = repo.store()
        result = claim(second, "shared.txt", 8, "s2")
        self.assertEqual(1, result.code, result.err)
        self.assertEqual("", result.out)
        self.assertEqual("hot-files: refused: shared.txt is held by task #7 (branch issue-7-a, session s1)\n",
                         result.err)
        self.assertEqual(before, repo.store())

    def test_a_claim_on_a_file_held_under_a_branch_name_with_a_lone_surrogate_is_refused_naming_it(self):
        repo = Repository(self)
        held = {"claims": [{"file": "shared.txt", "task": 1, "branch": "b\ud800", "session": "s"}]}
        write_or_remove(os.path.join(repo.main, ".git", STORE), json.dumps(held))
        result = claim(repo.main, "shared.txt", 2, "s2")
        self.assertEqual(1, result.code, result.err)
        self.assertEqual("hot-files: refused: shared.txt is held by task #1 (branch b\\ud800, session s)\n", result.err)
        self.assertEqual(held, repo.store())

    def test_a_held_branch_name_holding_a_byte_utf8_cant_encode_is_looked_up_as_that_byte(self):
        repo = Repository(self)  # the branch b<0xff> doesn't exist, so its claim is stale
        held = {"claims": [{"file": "shared.txt", "task": 1, "branch": "b\udcff", "session": "s"}]}
        write_or_remove(os.path.join(repo.main, ".git", STORE), json.dumps(held))
        result = claim(repo.main, "shared.txt", 2, "s2")
        self.assertEqual((0, "took over the stale claim of task #1 (branch b\\udcff is gone)\n"
                             "claimed shared.txt for task #2 (branch trunk, session s2)\n"),
                         (result.code, result.out), result.err)

    def test_an_origin_head_name_that_isnt_utf8_leaves_the_holders_claim_live(self):
        repo = Repository(self)
        first, second = repo.worktree("issue-7-a"), repo.worktree("issue-8-b")
        self.assertEqual(0, claim(first, "shared.txt", 7, "s1").code)
        result = run(second, "claim", "shared.txt", "--task", "8", "--session", "s2",
                     env=git_answering(self, "symbolic-ref --quiet --short refs/remotes/origin/HEAD", "origin/\\377"))
        self.assertEqual(1, result.code, result.err)
        # git's own complaint about the unknown ref comes first on stderr; the refusal is its last line
        self.assertTrue(result.err.endswith(
            "\nhot-files: refused: shared.txt is held by task #7 (branch issue-7-a, session s1)\n"), result.err)
        self.assertNotIn("Traceback", result.err)

    def test_the_holding_task_may_claim_its_file_again(self):
        repo = Repository(self)
        tree = repo.worktree("issue-7-a")
        self.assertEqual(0, claim(tree, "shared.txt", 7, "s1").code)
        result = claim(tree, "shared.txt", 7, "s3")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([{"file": "shared.txt", "task": 7, "branch": "issue-7-a", "session": "s3"}],
                         repo.store()["claims"])


class ReleaseTests(unittest.TestCase):
    """release: the holding task frees its file; another task's release is refused (exit 1), naming the holder."""

    def test_a_release_frees_the_file_for_another_task(self):
        repo = Repository(self)
        first, second = repo.worktree("issue-7-a"), repo.worktree("issue-8-b")
        self.assertEqual(0, claim(first, "shared.txt", 7, "s1").code)
        result = release(first, "shared.txt", 7)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("released shared.txt (task #7)\n", result.out)
        self.assertEqual({"claims": []}, repo.store())
        self.assertEqual(0, claim(second, "shared.txt", 8, "s2").code)

    def test_a_release_by_another_task_is_refused_naming_the_holder(self):
        repo = Repository(self)
        first, second = repo.worktree("issue-7-a"), repo.worktree("issue-8-b")
        self.assertEqual(0, claim(first, "shared.txt", 7, "s1").code)
        before = repo.store()
        result = release(second, "shared.txt", 8)
        self.assertEqual(1, result.code, result.err)
        self.assertEqual("hot-files: refused: shared.txt is held by task #7 (branch issue-7-a, session s1)\n",
                         result.err)
        self.assertEqual(before, repo.store())

    def test_the_holder_releases_a_file_no_longer_in_hot_files(self):
        repo = Repository(self)
        self.assertEqual(0, claim(repo.main, "shared.txt", 7, "s1").code)
        with open(os.path.join(repo.main, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump(dict(MINIMAL, hotFiles=["docs/guide.md"]), f)
        result = release(repo.main, "shared.txt", 7)
        self.assertEqual((0, "released shared.txt (task #7)\n"), (result.code, result.out), result.err)
        self.assertEqual({"claims": []}, repo.store())

    def test_releasing_a_file_nobody_holds_changes_nothing(self):
        repo = Repository(self)
        result = release(repo.main, "shared.txt", 7)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("shared.txt was not claimed\n", result.out)
        self.assertIsNone(repo.store())


class StaleTests(unittest.TestCase):
    """claim: a claim whose branch no longer exists, or is merged into origin's default branch, is stale; the next
    claim takes it over and names the old holder."""

    def test_a_claim_whose_branch_is_gone_is_taken_over_naming_the_old_holder(self):
        # A renamed branch counts as gone, while its worktree and task live on; the takeover names the old branch.
        for gone in (Repository.remove_worktree, Repository.rename_branch):
            with self.subTest(gone=gone.__name__):
                repo = Repository(self)
                first = repo.worktree("issue-7-a")
                self.assertEqual(0, claim(first, "shared.txt", 7, "s1").code)
                gone(repo, "issue-7-a")
                second = repo.worktree("issue-8-b")
                result = claim(second, "shared.txt", 8, "s2")
                self.assertEqual(0, result.code, result.err)
                self.assertEqual("took over the stale claim of task #7 (branch issue-7-a is gone)\n"
                                 "claimed shared.txt for task #8 (branch issue-8-b, session s2)\n", result.out)
                self.assertEqual([{"file": "shared.txt", "task": 8, "branch": "issue-8-b", "session": "s2"}],
                                 repo.store()["claims"])

    def test_a_claim_on_a_new_branch_with_no_commits_of_its_own_is_live(self):
        repo = Repository(self)
        repo.publish()
        first, second = repo.worktree("issue-7-a"), repo.worktree("issue-8-b")
        self.assertEqual(0, claim(first, "shared.txt", 7, "s1").code)
        before = repo.store()
        result = claim(second, "shared.txt", 8, "s2")
        self.assertEqual(1, result.code, result.out)
        self.assertEqual("hot-files: refused: shared.txt is held by task #7 (branch issue-7-a, session s1)\n",
                         result.err)
        self.assertEqual(before, repo.store())

    def test_a_claim_on_a_branch_with_unmerged_commits_is_live(self):
        repo = Repository(self)
        repo.publish()
        first, second = repo.worktree("issue-7-a"), repo.worktree("issue-8-b")
        self.assertEqual(0, claim(first, "shared.txt", 7, "s1").code)
        git(first, "commit", "-q", "--allow-empty", "-m", "work")
        before = repo.store()
        result = claim(second, "shared.txt", 8, "s2")
        self.assertEqual(1, result.code, result.out)
        self.assertEqual("hot-files: refused: shared.txt is held by task #7 (branch issue-7-a, session s1)\n",
                         result.err)
        self.assertEqual(before, repo.store())

    def test_a_claim_whose_kept_branch_is_merged_into_the_default_branch_is_taken_over(self):
        repo = Repository(self)
        first = repo.worktree("issue-7-a")
        self.assertEqual(0, claim(first, "shared.txt", 7, "s1").code)
        git(first, "commit", "-q", "--allow-empty", "-m", "work")
        git(repo.main, "merge", "-q", "--no-ff", "-m", "merge issue-7-a", "issue-7-a")
        repo.publish()
        second = repo.worktree("issue-8-b")
        result = claim(second, "shared.txt", 8, "s2")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("took over the stale claim of task #7 (branch issue-7-a is merged into origin/trunk)\n"
                         "claimed shared.txt for task #8 (branch issue-8-b, session s2)\n", result.out)
        self.assertEqual([{"file": "shared.txt", "task": 8, "branch": "issue-8-b", "session": "s2"}],
                         repo.store()["claims"])


class DefaultBranchNameTests(unittest.TestCase):
    """stale: the default branch's name, as origin/HEAD gives it, is used whole to find a merged holder."""

    def test_a_default_branch_name_ending_in_a_unicode_space_or_next_line_still_finds_a_merged_holder(self):
        for char in ("\u0085", " ", " ", " "):
            with self.subTest(default_branch="trunk" + char):
                repo = Repository(self)
                first = repo.worktree("issue-7-a")
                self.assertEqual(0, claim(first, "shared.txt", 7, "s1").code)
                git(first, "commit", "-q", "--allow-empty", "-m", "work")
                git(repo.main, "merge", "-q", "--no-ff", "-m", "merge issue-7-a", "issue-7-a")
                repo.publish("trunk" + char)
                result = claim(repo.worktree("issue-8-b"), "shared.txt", 8, "s2")
                self.assertEqual(0, result.code, result.err)
                self.assertEqual("took over the stale claim of task #7 (branch issue-7-a is merged into origin/trunk%s)\n"
                                 "claimed shared.txt for task #8 (branch issue-8-b, session s2)\n" % char, result.out)


class WorktreeTests(unittest.TestCase):
    """Every worktree of one repository reads and writes the same claim file."""

    def test_cr_and_crlf_repository_paths_claim_from_their_own_configuration(self):
        for suffix, normalized_suffix in (("\r", ""), ("\r\n", "\n")):
            for sibling in (False, True):
                with self.subTest(suffix=repr(suffix), sibling=sibling):
                    repo = Repository(self, hot=["hot.txt"])
                    renamed = repo.main + suffix
                    os.rename(repo.main, renamed)
                    repo.main = renamed
                    if sibling:
                        normalized = os.path.join(repo.root, "main" + normalized_suffix, ".process")
                        os.makedirs(normalized)
                        with open(os.path.join(normalized, "project.json"), "w", encoding="utf-8") as stream:
                            json.dump(MINIMAL, stream)
                    env = dict(os.environ, PATH=os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"])
                    result = run(repo.main, "claim", "hot.txt", "--task", "9", "--session", "test",
                                 command=["bash", WRAPPER], env=env)
                    self.assertEqual(0, result.code, result.err)
                    self.assertEqual("claimed hot.txt for task #9 (branch trunk, session test)\n", result.out)
                    self.assertEqual({"claims": [{"file": "hot.txt", "task": 9, "branch": "trunk",
                                                  "session": "test"}]}, repo.store())
                    if sibling:
                        with open(os.path.join(normalized, "project.json"), encoding="utf-8") as stream:
                            self.assertEqual(MINIMAL, json.load(stream))

    def test_two_worktrees_see_the_same_claim(self):
        repo = Repository(self)
        first, second = repo.worktree("issue-7-a"), repo.worktree("issue-8-b")
        self.assertEqual(0, claim(first, "shared.txt", 7, "s1").code)
        for tree in (second, repo.main):
            with self.subTest(tree=os.path.basename(tree)):
                result = run(tree, "list")
                self.assertEqual(0, result.code, result.err)
                self.assertEqual("shared.txt\ttask #7\tbranch issue-7-a\tsession s1\n", result.out)
        self.assertFalse(os.path.exists(os.path.join(first, STORE)))


class ProjectTests(unittest.TestCase):
    """The hot-file list is project.json's hotFiles; without that key every command exits 0 with no output and no
    claim or lock file; with it, a file outside the list is refused (exit 2), and a path is taken relative to the current
    folder."""

    def test_a_minimal_project_json_runs_cleanly_with_no_output(self):
        repo = Repository(self, hot=None)
        for args in (("claim", "shared.txt", "--task", "7", "--session", "s1"), ("list",),
                     ("release", "shared.txt", "--task", "7")):
            with self.subTest(command=args[0]):
                result = run(repo.main, *args)
                self.assertEqual((0, "", ""), (result.code, result.out, result.err))
        self.assertEqual([], [n for n in os.listdir(os.path.join(repo.main, ".git")) if n.startswith("hot-files")])

    def test_a_present_null_hot_files_is_refused_before_side_effects(self):
        repo = Repository(self)
        project = os.path.join(repo.main, ".process", "project.json")
        write_or_remove(project, json.dumps(dict(MINIMAL, hotFiles=None)))
        for args in (("list",), ("claim", "shared.txt", "--task", "9", "--session", "s1"),
                     ("release", "shared.txt", "--task", "9")):
            with self.subTest(command=args[0]):
                result = run(repo.main, *args)
                self.assertEqual(2, result.code, result.err)
                self.assertEqual("", result.out)
                self.assertEqual("hot-files: can't read %s: hotFiles isn't a list of paths\n" % project, result.err)
                self.assertEqual([], [name for name in os.listdir(os.path.join(repo.main, ".git"))
                                      if name.startswith("hot-files")])

    def test_a_file_not_in_hot_files_is_refused(self):
        repo = Repository(self)
        for name in ("cold.txt", "guide.md"):
            with self.subTest(file=name):
                result = claim(repo.main, name, 7, "s1")
                self.assertEqual(2, result.code, result.err)
                self.assertEqual("hot-files: %s is not in project.json's hotFiles\n" % name, result.err)
        self.assertIsNone(repo.store())

    def test_a_relative_or_linked_path_names_the_same_hot_file(self):
        repo = Repository(self)
        link = os.path.join(repo.root, "link")
        os.symlink(repo.main, link)
        for cwd, path in ((os.path.join(repo.main, "docs"), "../shared.txt"),
                          (repo.main, os.path.join(link, "shared.txt"))):
            with self.subTest(path=path):
                result = claim(cwd, path, 7, "s1")
                self.assertEqual(0, result.code, result.err)
                self.assertEqual("shared.txt", repo.store()["claims"][0]["file"])


class StoreTests(unittest.TestCase):
    """Each command holds the lock beside the claim file while it reads and writes, and an interrupted save leaves no
    temporary file."""

    def test_a_command_waits_while_another_holds_the_lock(self):
        repo = Repository(self)
        tree = repo.worktree("issue-7-a")
        with open(os.path.join(repo.main, ".git", "hot-files.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            child = subprocess.Popen([sys.executable, "-I", "-B", SCRIPT, "claim", "shared.txt", "--task", "7",
                                      "--session", "s1"], cwd=tree, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(stop, child)
            with self.assertRaises(subprocess.TimeoutExpired):
                child.wait(timeout=2)
            self.assertIsNone(repo.store())
        out, err = child.communicate(timeout=60)
        self.assertEqual(0, child.returncode, err)
        self.assertEqual(7, repo.store()["claims"][0]["task"])

    def test_a_claim_saved_while_a_command_waits_for_the_lock_is_kept(self):
        repo = Repository(self)
        tree = repo.worktree("issue-7-a")
        other = {"file": "docs/guide.md", "task": 8, "branch": "trunk", "session": "s2"}
        with open(os.path.join(repo.main, ".git", "hot-files.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            child = subprocess.Popen([sys.executable, "-I", "-B", SCRIPT, "claim", "shared.txt", "--task", "7",
                                      "--session", "s1"], cwd=tree, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(stop, child)
            with self.assertRaises(subprocess.TimeoutExpired):
                child.wait(timeout=2)
            with open(os.path.join(repo.main, ".git", STORE), "w", encoding="utf-8") as f:
                json.dump({"claims": [other]}, f)
        out, err = child.communicate(timeout=60)
        self.assertEqual(0, child.returncode, err)
        self.assertEqual([other, {"file": "shared.txt", "task": 7, "branch": "issue-7-a", "session": "s1"}],
                         repo.store()["claims"])

    def test_an_interrupted_save_leaves_no_temporary_file(self):
        folder = os.path.realpath(tempfile.mkdtemp(prefix="hot-files-save-"))
        self.addCleanup(shutil.rmtree, folder, True)
        spec = importlib.util.spec_from_file_location("hot_files_under_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with unittest.mock.patch.object(module.os, "replace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                module.save(os.path.join(folder, STORE), [])
        self.assertEqual([], os.listdir(folder))

    def test_a_save_writes_its_temporary_file_beside_the_claim_file(self):
        folder = os.path.realpath(tempfile.mkdtemp(prefix="hot-files-save-"))
        self.addCleanup(shutil.rmtree, folder, True)
        spec = importlib.util.spec_from_file_location("hot_files_under_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        real, sources = os.replace, []

        def replace(source, target):
            sources.append(os.path.dirname(os.path.realpath(source)))
            real(source, target)

        with unittest.mock.patch.object(module.os, "replace", side_effect=replace):
            module.save(os.path.join(folder, STORE), [])
        self.assertEqual([folder], sources)


class LockTests(unittest.TestCase):
    """A lock file that can't be opened, or a claim file that can't be written, exits 2 naming it on one line and
    changes no claim; a read-only .git folder refuses every command that must lock or write."""

    def test_a_lock_that_cant_be_opened_exits_2_naming_it(self):
        def mode_000(repo, lock):
            write_or_remove(lock, "")
            os.chmod(lock, 0)

        def folder(repo, lock):
            write_or_remove(lock, "/")

        def broken_link(repo, lock):
            os.symlink(os.path.join(repo.root, "missing", "hot-files.lock"), lock)

        def link_to_a_folder(repo, lock):
            os.symlink(repo.root, lock)

        def read_only_git(repo, lock):
            repo.read_only_git(self)

        def named_pipe(repo, lock):  # no reader: opening it for writing would block
            write_or_remove(lock, "|")

        def named_pipe_with_a_reader(repo, lock):  # opens, but isn't a regular file
            write_or_remove(lock, "|")
            open_files.enter_context(pipe_reader(lock))

        def link_to_a_new_file_outside_git(repo, lock):
            os.makedirs(os.path.join(repo.root, "outside"))
            os.symlink(os.path.join(repo.root, "outside", "new.lock"), lock)
            return [os.path.join(repo.root, "outside", "new.lock")]  # must stay missing

        for setup in (mode_000, folder, broken_link, link_to_a_folder, read_only_git, named_pipe,
                      named_pipe_with_a_reader, link_to_a_new_file_outside_git):
            for args in (("list",), ("claim", "shared.txt", "--task", "7", "--session", "s1"),
                         ("release", "shared.txt", "--task", "7")):
                with self.subTest(lock=setup.__name__, command=args[0]), contextlib.ExitStack() as open_files:
                    repo = Repository(self)
                    lock = os.path.join(repo.main, ".git", "hot-files.lock")
                    must_stay_missing = setup(repo, lock) or []
                    result = run(repo.main, *args, timeout=10)
                    self.assertEqual(2, result.code, result.err)
                    self.assertTrue(result.err.startswith("hot-files: can't lock %s: " % lock), result.err)
                    self.assertEqual(1, len(result.err.splitlines()), result.err)
                    self.assertIsNone(repo.store())
                    for path in must_stay_missing:
                        self.assertFalse(os.path.lexists(path), path)

    def test_a_claim_file_that_cant_be_written_exits_2_naming_it(self):
        held = {"file": "shared.txt", "task": 7, "branch": "trunk", "session": "s1"}
        # (claim file before, or None for none; the command; the hot-files names left in .git, no temporary file)
        for before, args, names in ((None, ("claim", "shared.txt", "--task", "7", "--session", "s1"),
                                     ["hot-files.lock"]),
                                    ({"claims": [held]}, ("release", "shared.txt", "--task", "7"),
                                     ["hot-files.json", "hot-files.lock"])):
            with self.subTest(command=args[0]):
                repo = Repository(self)
                git_folder = os.path.join(repo.main, ".git")
                write_or_remove(os.path.join(git_folder, "hot-files.lock"), "")
                if before is not None:
                    write_or_remove(os.path.join(git_folder, STORE), json.dumps(before))
                repo.read_only_git(self)
                result = run(repo.main, *args)
                self.assertEqual(2, result.code, result.err)
                self.assertTrue(result.err.startswith("hot-files: can't write %s: " % os.path.join(git_folder, STORE)),
                                result.err)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertEqual(before, repo.store())
                self.assertEqual(names, sorted(n for n in os.listdir(git_folder) if n.startswith("hot-files")))

    def test_a_claim_file_that_isnt_a_regular_file_exits_2_saying_so(self):
        for text in ("|", "/"):  # a named pipe, which would block the read, and a folder
            for args in (("list",), ("claim", "shared.txt", "--task", "7", "--session", "s1"),
                         ("release", "shared.txt", "--task", "7")):
                with self.subTest(claim_file=text, command=args[0]):
                    repo = Repository(self)
                    store = os.path.join(repo.main, ".git", STORE)
                    write_or_remove(store, text)
                    result = run(repo.main, *args, timeout=10)
                    self.assertEqual(2, result.code, result.err)
                    self.assertEqual("hot-files: can't read %s: not a regular file\n" % store, result.err)
                    self.assertEqual("", result.out)


class SignalTests(unittest.TestCase):
    """SIGINT, SIGTERM and SIGHUP (a closed terminal) each end the real script with one line, the exit code 128 plus
    the signal's number, no traceback, no temporary file left, the lock released and the claim file unchanged."""

    SIGNALS = ((signal.SIGINT, 130, "SIGINT"), (signal.SIGTERM, 143, "SIGTERM"), (signal.SIGHUP, 129, "SIGHUP"))

    def wait_for(self, marker):
        for _ in range(600):
            if os.path.exists(marker):
                return
            time.sleep(0.05)
        self.fail("the slowed call was never reached: " + marker)

    def interrupted(self, which, signal_number, holding_the_lock=False):
        """(repository, exit code, stdout, stderr) of a claim that gets `signal_number` once it reaches `which`."""
        repo = Repository(self)
        lock_path = os.path.join(repo.main, ".git", "hot-files.lock")
        with contextlib.ExitStack() as held:
            if holding_the_lock:
                held.enter_context(held_lock(lock_path))
            marker = os.path.join(repo.root, "reached")
            child = subprocess.Popen([sys.executable, "-I", "-B", "-c", SLOWED, which, marker, SCRIPT, "claim",
                                      "shared.txt", "--task", "7", "--session", "s1"], cwd=repo.main,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.addCleanup(stop, child)
            self.wait_for(marker)
            os.kill(child.pid, signal_number)
            out, err = child.communicate(timeout=20)
        return repo, child.returncode, out, err

    def assert_clean(self, repo, code, out, err, expected_code, name, lock_is_free):
        git_folder = os.path.join(repo.main, ".git")
        self.assertEqual([], [n for n in os.listdir(git_folder) if n.startswith("hot-files.json")])
        self.assertEqual((expected_code, "", "hot-files: interrupted by %s\n" % name), (code, out, err))
        self.assertIsNone(repo.store())
        if lock_is_free:
            with open(os.path.join(git_folder, "hot-files.lock"), "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if a dead command still holds it

    def test_a_signal_just_before_the_rename_leaves_no_temporary_file(self):
        for signal_number, expected_code, name in self.SIGNALS:
            with self.subTest(signal=name):
                repo, code, out, err = self.interrupted("replace", signal_number)
                self.assert_clean(repo, code, out, err, expected_code, name, True)

    def test_a_signal_just_after_the_temporary_file_is_made_leaves_no_temporary_file(self):
        for signal_number, expected_code, name in self.SIGNALS:
            with self.subTest(signal=name):
                repo, code, out, err = self.interrupted("mkstemp", signal_number)
                self.assert_clean(repo, code, out, err, expected_code, name, True)

    def test_a_first_signal_during_error_cleanup_removes_the_temporary_file(self):
        repo = Repository(self)
        child, marker = self.launch(repo, "error-unlink", *self.CLAIM)
        self.wait_for(marker + ".unlinking")
        os.kill(child.pid, signal.SIGINT)
        out, err = child.communicate(timeout=20)
        self.assert_clean(repo, child.returncode, out, err, 130, "SIGINT", True)

    PAIRS = ((signal.SIGINT, signal.SIGTERM), (signal.SIGINT, signal.SIGHUP), (signal.SIGTERM, signal.SIGINT),
             (signal.SIGTERM, signal.SIGHUP), (signal.SIGHUP, signal.SIGINT), (signal.SIGHUP, signal.SIGTERM))
    CLAIM = ("claim", "shared.txt", "--task", "7", "--session", "s1")

    def launch(self, repo, which, *args):
        """(child, marker): the real script slowed at `which`, running `args`, with its output piped."""
        marker = os.path.join(repo.root, "reached")
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", SLOWED, which, marker, SCRIPT, *args],
                                 cwd=repo.main, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(stop, child)
        return child, marker

    def assert_ended_once(self, repo, code, out, err, sent):
        """The command ended on exactly one line naming one of the signals `sent`, with that signal's exit code."""
        names = {name: number for _, number, name in self.SIGNALS if name in sent}
        git_folder = os.path.join(repo.main, ".git")
        self.assertEqual([], [n for n in os.listdir(git_folder) if n.startswith("hot-files.json")])
        self.assertEqual("", out)
        self.assertRegex(err, r"\Ahot-files: interrupted by SIG[A-Z]+\n\Z")
        name = err.split()[-1]
        self.assertIn(name, names)
        self.assertEqual(names[name], code)
        self.assertIsNone(repo.store())
        with open(os.path.join(git_folder, "hot-files.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_two_different_signals_while_signals_are_blocked_end_the_command_once(self):
        # (first signal, second signal, seconds between them); the temporary file was just made and both wait
        rows = [(first, second, 0.5) for first, second in self.PAIRS] + [
            (signal.SIGINT, signal.SIGTERM, 0), (signal.SIGTERM, signal.SIGHUP, 0), (signal.SIGHUP, signal.SIGINT, 0)]
        for first, second, gap in rows:
            with self.subTest(first=first.name, second=second.name, gap=gap):
                repo = Repository(self)
                child, marker = self.launch(repo, "mkstemp", *self.CLAIM)
                self.wait_for(marker)
                os.kill(child.pid, first)
                time.sleep(gap)
                os.kill(child.pid, second)
                out, err = child.communicate(timeout=20)
                self.assert_ended_once(repo, child.returncode, out, err, (first.name, second.name))

    def test_two_signals_at_once_while_signals_are_not_blocked_end_the_command_once(self):
        for first, second in ((signal.SIGINT, signal.SIGTERM), (signal.SIGTERM, signal.SIGHUP),
                              (signal.SIGHUP, signal.SIGINT)):
            with self.subTest(first=first.name, second=second.name):
                repo = Repository(self)
                child, marker = self.launch(repo, "replace", *self.CLAIM)
                self.wait_for(marker)
                os.kill(child.pid, first)
                os.kill(child.pid, second)
                out, err = child.communicate(timeout=20)
                self.assert_ended_once(repo, child.returncode, out, err, (first.name, second.name))

    def test_a_second_signal_while_the_temporary_file_is_removed_is_ignored_and_the_first_decides(self):
        for first, second in self.PAIRS:
            with self.subTest(first=first.name, second=second.name):
                repo = Repository(self)
                child, marker = self.launch(repo, "unlink", *self.CLAIM)
                self.wait_for(marker)
                os.kill(child.pid, first)
                self.wait_for(marker + ".unlinking")
                os.kill(child.pid, second)  # waits until the temporary file is gone, then is ignored
                out, err = child.communicate(timeout=20)
                self.assert_clean(repo, child.returncode, out, err, 128 + first, first.name, True)

    def test_a_second_signal_during_interpreter_shutdown_preserves_the_reported_exit(self):
        for first, second in ((signal.SIGINT, signal.SIGTERM), (signal.SIGTERM, signal.SIGHUP),
                              (signal.SIGHUP, signal.SIGINT)):
            with self.subTest(first=first.name, second=second.name):
                repo = Repository(self)
                child, marker = self.launch(repo, "shutdown-" + second.name, *self.CLAIM)
                self.wait_for(marker)
                os.kill(child.pid, first)
                out, err = child.communicate(timeout=20)
                self.assertTrue(os.path.isdir(marker + ".shutdown"))
                self.assert_clean(repo, child.returncode, out, err, 128 + first, first.name, True)

    def test_a_second_signal_while_the_interrupted_line_is_written_is_ignored_and_the_first_decides(self):
        for first, second in self.PAIRS:
            with self.subTest(first=first.name, second=second.name):
                repo = Repository(self)
                child, marker = self.launch(repo, "message", *self.CLAIM)
                self.wait_for(marker)
                os.kill(child.pid, first)
                self.wait_for(marker + ".writing")
                os.kill(child.pid, second)
                out, err = child.communicate(timeout=20)
                self.assert_clean(repo, child.returncode, out, err, 128 + first, first.name, True)

    def test_a_signal_while_a_refusal_line_is_written_ends_the_command_with_one_interrupted_line(self):
        for signal_number, expected_code, name in self.SIGNALS:
            with self.subTest(signal=name):
                repo = Repository(self)
                child, marker = self.launch(repo, "refusal", "claim", "cold.txt", "--task", "7", "--session", "s1")
                self.wait_for(marker + ".writing")
                os.kill(child.pid, signal_number)
                out, err = child.communicate(timeout=20)
                self.assertNotIn("Traceback", err)
                self.assertEqual((expected_code, "", "hot-files: interrupted by %s\n" % name),
                                 (child.returncode, out, err))

    def test_a_closed_output_pipe_ends_the_command_quietly_with_exit_0(self):
        for claims in (1, 3000):  # one line stays in the buffer until the exit flush; 3000 overflow it mid-loop
            with self.subTest(claims=claims):
                repo = Repository(self)
                held = {"claims": [{"file": "f%04d-%s" % (n, "x" * 40), "task": 7, "branch": "trunk", "session": "s1"}
                                   for n in range(claims)]}
                write_or_remove(os.path.join(repo.main, ".git", STORE), json.dumps(held))
                with held_lock(os.path.join(repo.main, ".git", "hot-files.lock")):
                    child, marker = self.launch(repo, "flock", "list")
                    self.wait_for(marker)
                    child.stdout.close()  # the reader has gone before the command writes a line
                err = child.stderr.read()
                self.assertEqual((0, ""), (child.wait(timeout=20), err))

    def test_a_closed_output_pipe_leaves_no_descriptor_open(self):
        counts = []  # open descriptors at exit: with the output read to the end, then with the reader gone
        for reader_has_gone in (False, True):
            repo = Repository(self)
            held = {"claims": [{"file": "f", "task": 7, "branch": "trunk", "session": "s1"}]}
            write_or_remove(os.path.join(repo.main, ".git", STORE), json.dumps(held))
            with held_lock(os.path.join(repo.main, ".git", "hot-files.lock")):
                child, marker = self.launch(repo, "flock", "list")
                self.wait_for(marker)
                if reader_has_gone:
                    child.stdout.close()
            child.stderr.read()
            child.wait(timeout=20)
            self.wait_for(marker + ".descriptors")
            with open(marker + ".descriptors") as f:
                counts.append(int(f.read()))
        self.assertEqual(counts[0], counts[1])

    def test_a_signal_while_waiting_for_the_lock_ends_the_command_cleanly(self):
        for signal_number, expected_code, name in self.SIGNALS:
            with self.subTest(signal=name):
                repo, code, out, err = self.interrupted("flock", signal_number, holding_the_lock=True)
                self.assert_clean(repo, code, out, err, expected_code, name, False)


class UsageTests(unittest.TestCase):
    """Bad arguments exit 2 with the usage line and write nothing; a folder outside git, a missing project.json or an
    unreadable claim file exits 2 naming it; the bash wrapper runs the script."""

    def test_bad_arguments_exit_2_with_the_usage_line(self):
        repo = Repository(self)
        for args in ((), ("claim", "shared.txt", "--task", "0", "--session", "s1"),
                     ("claim", "shared.txt", "--task", "7x", "--session", "s1"),
                     ("claim", "shared.txt", "--task", "7", "--session", "s 1"),
                     ("claim", "shared.txt", "--task", "7", "--session", ""),
                     ("claim", "shared.txt", "--tusk", "7", "--session", "s1"),
                     ("claim", "shared.txt", "--task", "7"), ("release", "shared.txt", "--task"), ("move", "shared.txt"), ("aim", "shared.txt", "--task", "7"),
                     ("list", "shared.txt"), ("claim",), ("release",),
                     ("claim", "shared.txt", "--task", "7", "--session", "s\x1b[2J"),
                     ("claim", "shared.txt", "--task", "7", "--session", "s\x9b2J"),
                     ("claim", "shared.txt", "--task", "7", "--session", "s\x7f"),
                     ("claim", "shared.txt", "--task", "7", "--session", "s\x9f"),
                     ("claim", "shared.txt", "--task", "1000000000", "--session", "s1"),  # ten digits
                     ("claim", "shared.txt", "--task", "1" + "0" * 4999, "--session", "s1"),
                     ("release", "shared.txt", "--task", "1" + "0" * 4999),
                     ("claim", "shared.txt", "--task", "7\n", "--session", "s1"),
                     ("claim", "shared.txt", "--task", "7", "--session", "s\n"),
                     # an argument byte that isn't UTF-8 arrives as a lone surrogate, which stdout can't encode
                     ("claim", "shared.txt", "--task", "7", "--session", os.fsdecode(b"s\xff")),
                     ("claim", "shared.txt", "--task", "7", "--session", os.fsdecode(b"s\x80")),
                     ("claim", "shared.txt", "--task", "7", "--session", os.fsdecode(b"\xc3(s"))):
            with self.subTest(args=args):
                result = run(repo.root, *args)
                self.assertEqual(2, result.code, result.err)
                self.assertIn("usage: hot-files", result.err)
        self.assertIsNone(repo.store())

    def test_a_project_json_that_isnt_a_regular_file_exits_2_saying_so(self):
        for text in ("|", "/"):  # a named pipe, which would block the read, and a folder
            for args in (("list",), ("claim", "shared.txt", "--task", "7", "--session", "s1"),
                         ("release", "shared.txt", "--task", "7")):
                with self.subTest(project_json=text, command=args[0]):
                    repo = Repository(self)
                    project = os.path.join(repo.main, ".process", "project.json")
                    write_or_remove(project, text)
                    result = run(repo.main, *args, timeout=10)
                    self.assertEqual(2, result.code, result.err)
                    self.assertEqual("hot-files: can't read %s: not a regular file\n" % project, result.err)
                    self.assertEqual("", result.out)

    def test_an_unusable_setup_exits_2_naming_it(self):
        repo = Repository(self)
        project = os.path.join(repo.main, ".process", "project.json")
        store = os.path.join(repo.main, ".git", STORE)
        good = json.dumps(dict(MINIMAL, hotFiles=HOT))
        outside = "hot-files: not in a git worktree: git rev-parse --show-toplevel failed: "
        # (folder, project.json text or None for none, claim file text, None for none or "/" for a folder, prefix)
        rows = ((repo.root, good, None, outside),
                (repo.main, None, None, "hot-files: can't read %s: " % project),
                (repo.main, "{", None, "hot-files: can't read %s: " % project),
                (repo.main, "[]", None, "hot-files: can't read %s: " % project),
                (repo.main, json.dumps(dict(MINIMAL, hotFiles="shared.txt")), None,
                 "hot-files: can't read %s: " % project),
                (repo.main, json.dumps(dict(MINIMAL, hotFiles=["shared.txt", 7])), None,
                 "hot-files: can't read %s: " % project))
        rows += tuple((repo.main, good, text, "hot-files: can't read %s: " % store) for text in (
            "{", "{}", "[]", "/", '{"claims": null}', '{"claims": [{}]}',
            '{"claims": [{"file": "shared.txt", "task": "7", "branch": "b", "session": "s"}]}',
            '{"claims": [{"file": "shared.txt", "task": true, "branch": "b", "session": "s"}]}',
            '{"claims": [{"file": 7, "task": 7, "branch": "b", "session": "s"}]}',
            '{"claims": [{"file": "shared.txt", "task": 7, "branch": null, "session": "s"}]}',
            '{"claims": [{"file": "shared.txt", "task": 7, "branch": "b", "session": 7}]}', '{"claims": [7]}'))
        for cwd, project_text, store_text, prefix in rows:
            with self.subTest(project=project_text, store=store_text):
                write_or_remove(project, project_text)
                write_or_remove(store, store_text)
                result = run(cwd, "list")
                self.assertEqual(2, result.code, result.err)
                self.assertTrue(result.err.startswith(prefix), result.err)
                self.assertEqual(1, len(result.err.splitlines()), result.err)

    def test_a_release_naming_a_byte_utf8_cant_encode_prints_it_escaped(self):
        repo = Repository(self)
        out = run(repo.main, "release", os.fsdecode(b"\xff"), "--task", "7")
        self.assertEqual((0, "\\udcff was not claimed\n", ""), (out.code, out.out, out.err))

    def test_a_list_of_a_claim_holding_a_lone_surrogate_prints_it_escaped(self):
        repo = Repository(self)
        write_or_remove(os.path.join(repo.main, ".git", STORE), json.dumps(  # a claim an older version saved
            {"claims": [{"file": "shared.txt", "task": 7, "branch": "trunk", "session": "s\udcff"}]}))
        out = run(repo.main, "list")
        self.assertEqual((0, "shared.txt\ttask #7\tbranch trunk\tsession s\\udcff\n", ""), (out.code, out.out, out.err))

    def test_the_wrapper_runs_the_script(self):
        repo = Repository(self)
        self.assertEqual(0, claim(repo.main, "shared.txt", 7, "s1").code)
        result = run(repo.main, "list", command=["bash", WRAPPER])
        self.assertEqual((0, "shared.txt\ttask #7\tbranch trunk\tsession s1\n"), (result.code, result.out), result.err)


if __name__ == "__main__":
    unittest.main()
