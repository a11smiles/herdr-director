"""Tests for ../save-verdict-comment.sh. Each test runs the script with the fake `gh` (fake-gh/) first on PATH, a
temporary project (CLAUDE_PROJECT_DIR) holding STATE.md, and a temporary scratch folder (PROCESS_SCRATCH_DIR), so no test
touches the live repository or GitHub. The script's state.sh is the real one beside it. Each TestCase class covers one
criterion of #2488, named in its docstring.

Usage: python3 -I run_save_verdict_comment.py [path/to/save-verdict-comment.sh]   (default: ../save-verdict-comment.sh)
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as save-verdict-comment.sh's -B
import run_state  # noqa: E402  (document and the running table's header)

script = os.path.join(here, "..", "save-verdict-comment.sh")
fake_dir = os.path.join(here, "fake-gh")
with open(os.path.join(here, "..", "..", "..", ".process", "project.json"), encoding="utf-8") as project_file:
    REPOSITORY = json.load(project_file)["repository"]["slug"]
NUMBER = "2488"
READ = ["api", "repos/%s/issues/%s/comments" % (REPOSITORY, NUMBER), "--paginate", "--slurp"]
USAGE = "usage: save-verdict-comment.sh <n>"
OLD_HEAD, NEW_HEAD = "a" * 40, "b" * 40
RUNNING = run_state.RUNNING_HEADER + ["| t2kw | application-architect | #2488 | 01:02:03 EST |"]
# Fixture text: non-ASCII, blank lines, indentation and trailing spaces, as a reviewer's comment may hold.
TEXT = "Not Ready: café — \U0001F600 日本語\n\n1. `x.py:12` fails\n\n    indented   \n"


def marker(verdict, head, at="2026-11-30T01:02:03Z"):
    return "<!-- review-verdict head=%s verdict=%s at=%s -->" % (head, verdict, at)


def comment(identifier, body):
    return {"id": identifier, "html_url": "https://github.com/%s/issues/%s#issuecomment-%d"
            % (REPOSITORY, NUMBER, identifier), "user": {"login": "reviewer"}, "body": body}


class Result:
    def __init__(self, code, out, err):
        self.code, self.out, self.err = code, out, err


class VerdictCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="save-verdict-comment-tests-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.project = os.path.join(self.tmp, "project")
        self.scratch = os.path.join(self.tmp, "scratch")
        self.elsewhere = os.path.join(self.tmp, "elsewhere")
        bin_dir = os.path.join(self.tmp, "bin")
        for folder in (os.path.join(self.project, ".plans"), self.scratch, self.elsewhere, bin_dir):
            os.makedirs(folder)
        os.symlink(sys.executable, os.path.join(bin_dir, "python3"))
        path = os.pathsep.join([fake_dir, bin_dir, "/usr/bin", "/bin"])
        if shutil.which("gh", path=path) != os.path.join(fake_dir, "gh"):
            raise RuntimeError("refusing to run: the first gh on PATH is not the fake")
        self.gh_state = os.path.join(self.tmp, "gh-state.json")
        self.gh_log = os.path.join(self.tmp, "gh-calls.jsonl")
        open(self.gh_log, "w").close()
        self.state = os.path.join(self.project, ".plans", "STATE.md")
        self.log = os.path.join(self.project, ".plans", "state-events.log")
        with open(self.state, "w", encoding="utf-8") as f:
            f.write(run_state.document(running=RUNNING, pointers=["- Other pointer"]))
        with open(self.log, "w", encoding="utf-8") as f:
            f.write("earlier entry\n")
        self.env = {"PATH": path, "HOME": self.tmp, "CLAUDE_PROJECT_DIR": self.project,
                    "PROCESS_SCRATCH_DIR": self.scratch, "FAKE_GH_STATE": self.gh_state, "FAKE_GH_LOG": self.gh_log,
                    "GH_HOST": "fake.invalid", "GH_TOKEN": "fake-token", "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_NOSYSTEM": "1"}

    def run_script(self, comments=None, args=(NUMBER,), gh=None):
        """Run the script with the issue's comments (or the fake gh state `gh`); stdout and stderr as UTF-8."""
        with open(self.gh_state, "w", encoding="utf-8") as f:
            json.dump(gh if gh is not None else {"comments": {NUMBER: comments or []}}, f)
        done = subprocess.run([script] + list(args), capture_output=True, env=self.env, cwd=self.elsewhere,
                              timeout=60)
        return Result(done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8"))

    def calls(self):
        with open(self.gh_log, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def snapshot(self):
        """STATE.md's and the event log's bytes, and every path under the scratch folder."""
        files = []
        for name in (self.state, self.log):
            with open(name, "rb") as f:
                files.append(f.read())
        tree = sorted(os.path.join(folder, name) for folder, folders, names in os.walk(self.scratch)
                      for name in folders + names)
        return files, tree

    def assertOnlyTheRead(self):
        """Criterion 4: the one gh call is the paged GET of the issue's comments, with no write flag."""
        calls = self.calls()
        self.assertEqual([READ], calls)
        for argv in calls:
            self.assertFalse({"-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"} & set(argv), argv)

    def assertSaved(self, result, body, head):
        """Criteria 1 and 4: stdout is exactly the path, the head and the digest; the file in the scratch area holds the
        body's bytes, mode 0600; STATE.md's Pointers and the event log name the path with the digest."""
        data = body.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(0, result.code, result.err)
        path, head_line, digest_line, rest = result.out.split("\n")
        self.assertEqual(("head " + head, "sha256 " + digest, ""), (head_line, digest_line, rest))
        self.assertTrue(os.path.isabs(path), path)
        self.assertEqual(os.path.join(self.scratch, "reports"), os.path.dirname(path))
        self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
        with open(path, "rb") as f:
            self.assertEqual(data, f.read())
        with open(self.state, encoding="utf-8") as f:
            self.assertEqual(run_state.document(running=RUNNING, pointers=[
                "- Other pointer", "- Verdict comment of #%s: %s (sha256 %s)" % (NUMBER, path, digest)]), f.read())
        with open(self.log, encoding="utf-8") as f:
            logged = f.read().splitlines()
        self.assertEqual("earlier entry", logged[0])
        self.assertEqual(2, len(logged), logged)
        self.assertTrue(logged[1].endswith(" verdict #%s %s sha256 %s" % (NUMBER, path, digest)), logged[1])
        for line in body.splitlines():
            if line.strip():
                self.assertNotIn(line, result.out)
        self.assertOnlyTheRead()


class NewestNotReadyTests(VerdictCase):
    """Criteria 1 and 4: the newest marked comment, a Not Ready verdict, is saved byte for byte and recorded."""

    def test_the_newer_not_ready_comment_is_saved_with_its_marker_blank_lines_and_trailing_newline(self):
        newer = TEXT + "\n" + marker("Not Ready", NEW_HEAD) + "\n"
        result = self.run_script([comment(1, "Opening discussion"),
                                  comment(2, "Older\n" + marker("Not Ready", OLD_HEAD)),
                                  comment(3, newer),
                                  comment(4, "Still-newer discussion, no marker")])
        self.assertSaved(result, newer, NEW_HEAD)

    def test_a_body_without_a_final_newline_is_saved_without_one(self):
        body = TEXT + marker("Not Ready", NEW_HEAD)
        result = self.run_script([comment(1, body)])
        self.assertSaved(result, body, NEW_HEAD)

    def test_the_last_marker_line_of_a_body_names_the_verdict_and_head(self):
        body = marker("Ready", OLD_HEAD) + "\nreconsidered\n" + marker("Not Ready", NEW_HEAD)
        result = self.run_script([comment(1, body)])
        self.assertSaved(result, body, NEW_HEAD)


class RefusalTests(VerdictCase):
    """Criteria 2 and 4: with no marked comment, or a latest verdict that isn't Not Ready, the script exits 2 naming the
    cause, prints nothing on stdout and writes nothing."""

    NO_MARKER = "save-verdict-comment: #%s has no review-verdict comment; nothing was written\n" % NUMBER

    def test_each_cause_exits_2_on_one_line_and_writes_nothing(self):
        quoted = "the reviewer writes " + marker("Not Ready", OLD_HEAD) + " mid-line"
        rows = {
            "no comments": ([], self.NO_MARKER),
            "only unmarked comments and a quoted marker": (
                [comment(1, "plain"), comment(2, quoted)], self.NO_MARKER),
            "a newer Ready verdict": (
                [comment(1, TEXT + marker("Not Ready", OLD_HEAD)), comment(2, "Fine\n" + marker("Ready", NEW_HEAD)),
                 comment(3, "thanks")],
                "save-verdict-comment: #%s's latest verdict is Ready at %s; nothing was written\n"
                % (NUMBER, NEW_HEAD)),
        }
        for name, (comments, cause) in rows.items():
            with self.subTest(name):
                open(self.gh_log, "w").close()
                before = self.snapshot()
                result = self.run_script(comments)
                self.assertEqual(2, result.code, result.err)
                self.assertEqual(cause, result.err)
                self.assertEqual("", result.out)
                self.assertEqual(before, self.snapshot())
                self.assertFalse(os.path.lexists(os.path.join(self.scratch, "reports")))
                self.assertOnlyTheRead()


class PagedTests(VerdictCase):
    """Criterion 3: with more than 100 comments, every page is read and the newest marked comment is found."""

    def test_the_newest_marker_on_page_five_of_150_comments_is_saved(self):
        comments = [comment(n, "comment %d" % n) for n in range(1, 151)]
        comments[4] = comment(5, "old\n" + marker("Not Ready", OLD_HEAD))
        newest = "Comment 140 é\n\n" + marker("Not Ready", NEW_HEAD) + "\n"
        comments[139] = comment(140, newest)
        result = self.run_script(comments)
        self.assertSaved(result, newest, NEW_HEAD)


class FailureTests(VerdictCase):
    """Bad arguments are exit 1 with the usage line before any gh call; a gh failure or comments of another shape are
    exit 3 naming the item; neither writes anything."""

    def test_bad_arguments_print_the_usage_and_call_no_gh(self):
        for args in ([], ["0"], ["01"], ["x"], ["-1"], [NUMBER, "extra"]):
            with self.subTest(args=args):
                result = self.run_script([], args=args)
                self.assertEqual(1, result.code, result.err)
                self.assertEqual(USAGE + "\n", result.err)
                self.assertEqual("", result.out)
                self.assertEqual([], self.calls())

    def test_a_failed_or_misshapen_read_exits_3_and_writes_nothing(self):
        rows = {"gh fails": {"fail_comments": True},
                "not a list of pages": {"slurp_raw": {NUMBER: {"message": "odd"}}},
                "a comment that isn't an object": {"slurp_raw": {NUMBER: [["text"]]}},
                "a body that isn't text": {"slurp_raw": {NUMBER: [[{"body": 5}]]}}}
        for name, gh in rows.items():
            with self.subTest(name):
                open(self.gh_log, "w").close()
                before = self.snapshot()
                result = self.run_script(gh=gh)
                self.assertEqual(3, result.code, result.err)
                self.assertEqual(1, len(result.err.splitlines()), result.err)
                self.assertIn("#%s" % NUMBER, result.err)
                self.assertEqual("", result.out)
                self.assertEqual(before, self.snapshot())
                self.assertOnlyTheRead()


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
