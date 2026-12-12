"""Tests for ../../../.githooks/commit-msg and pre-commit (plan R2 item 3). Each test runs a hook as git would, inside a
new temporary git repository with no global or system config, so no test reads or changes the live repository. The
pre-commit tests use recording stubs and real check scripts with synthetic mirror/ADR/index inputs. Each TestCase class
covers one rule, named in its docstring. When xcrun can't give the real git, it prints one line and exits 1 before
any test runs.

Usage: python3 -I run_githooks.py [path/to/hooks-directory]   (default: ../../../.githooks)
"""
import collections
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as preflight.sh's -B
sys.path.insert(0, os.path.join(here, ".."))
import preflight  # noqa: E402  (real_git_first; python3 -I leaves the scripts folder off sys.path)

try:
    REAL_GIT_PATH = preflight.real_git_first()
except preflight.state.Failure as error:
    sys.exit("%s, so the real git can't be put first on PATH" % error)

hooks = os.path.join(here, "..", "..", "..", ".githooks")
Result = collections.namedtuple("Result", "code out err")
SCISSORS = "# ------------------------ >8 ------------------------"
MIRRORS = ".claude/scripts/check-mirrors.sh"
INDEX = "wiki/tools/build_decisions_index.py"

MIRRORS_STUB = """# Stub: records its directory and arguments, then exits with a fixed code.
printf '%s\\n' "$PWD" "$@" > "$HOOK_TEST_LOG/mirrors"
exit {code}
"""
INDEX_STUB = """# Stub: records its directory, arguments and isolated flag, then exits with a fixed code.
import json, os, sys
with open(os.path.join(os.environ["HOOK_TEST_LOG"], "index"), "w") as f:
    json.dump({{"cwd": os.getcwd(), "args": sys.argv[1:], "isolated": sys.flags.isolated}}, f)
sys.exit({code})
"""


class Repo:
    """A temporary git repository. Its config is local only: HOME is the temporary folder and global and system config
    are off. The folder of the real git (`xcrun --find git`) is first on PATH, so the sandbox's xcrun cache isn't
    written (#554); a test can still put its own git before it."""

    def __init__(self, tmp):
        self.tmp = os.path.realpath(tmp)
        self.root = os.path.join(self.tmp, "repo")
        self.log = os.path.join(self.tmp, "log")
        os.mkdir(self.log)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=self.tmp, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, HOOK_TEST_LOG=self.log,
                   LC_ALL="C", PATH=REAL_GIT_PATH)
        self.env = env
        self.git("init", "-q", self.root, cwd=self.tmp)
        top = os.path.realpath(self.git("rev-parse", "--show-toplevel").out.strip())
        if top != self.root:
            raise RuntimeError("refusing to run: the fixture's toplevel is %r, not %r" % (top, self.root))

    def run(self, args, cwd=None):
        p = subprocess.run(args, cwd=cwd or self.root, env=self.env, capture_output=True, text=True, timeout=60)
        return Result(p.returncode, p.stdout, p.stderr)

    def git(self, *args, cwd=None):
        result = self.run(["git", "-c", "user.name=Hook Test", "-c", "user.email=hook-test@example.com"] + list(args),
                          cwd=cwd)
        return result

    def write(self, relative, text):
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def stub_checks(self, mirrors=None, index=None):
        """Writes each stub whose exit code is given. The mirror stub isn't executable, as a checkout may leave it."""
        if mirrors is not None:
            self.write(MIRRORS, MIRRORS_STUB.format(code=mirrors))
        if index is not None:
            self.write(INDEX, INDEX_STUB.format(code=index))

    def logged(self, name):
        path = os.path.join(self.log, name)
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return json.load(f) if name == "index" else f.read().splitlines()


class HookCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="githooks-tests-")
        self.addCleanup(tmp.cleanup)
        self.repo = Repo(tmp.name)

    def pre_commit(self):
        os.makedirs(os.path.join(self.repo.root, "src"), exist_ok=True)
        return self.repo.run([os.path.join(hooks, "pre-commit")], cwd=os.path.join(self.repo.root, "src"))

    def commit_msg(self, message):
        """Runs commit-msg as git does: from the toplevel, with the message in .git/COMMIT_EDITMSG."""
        self.repo.write(".git/COMMIT_EDITMSG", message)
        return self.repo.run([os.path.join(hooks, "commit-msg"), ".git/COMMIT_EDITMSG"])

    def assertRefused(self, result, *needles):
        self.assertEqual(1, result.code, result)
        for needle in needles:
            self.assertIn(needle, result.err)

    def assertAccepted(self, result):
        self.assertEqual(0, result.code, result)
        self.assertEqual("", result.err)


class ClosingKeywordTests(HookCase):
    """commit-msg: a closing keyword, an optional colon, then an issue reference (#N, owner/repo#N or a GitHub issue
    URL), in any case, is refused outside a deliberate closing line."""

    def test_each_closing_keyword_before_an_issue_reference_is_refused(self):
        keywords = ("close", "closes", "closed", "fix", "fixes", "fixed", "resolve", "resolves", "resolved")
        rows = {keyword: "[process] Tidy the hooks %s #12\n" % keyword for keyword in keywords}
        rows.update({
            "upper case": "CLOSES #12\n",
            "mixed case with a colon": "Fixes: #12\n",
            "colon and no space": "resolved:#12\n",
            "in the body": "[process] Tidy the hooks\n\nThis also fixes #12 for good.\n",
            "another repository's issue": "This closes DiscipledChurch/multipli#12 too.\n",
            "no final newline": "[process] Tidy the hooks\n\nResolves #12",
            "issue URL": "Fixes https://github.com/DiscipledChurch/multipli/issues/12\n",
            "issue URL with www and a slash": "closes: HTTPS://www.github.com/DiscipledChurch/multipli/issues/12/\n",
            "http issue URL": "Resolves http://github.com/DiscipledChurch/multipli/issues/12\n",
        })
        for name, message in rows.items():
            with self.subTest(row=name):
                line = [text for text in message.splitlines() if "12" in text][0]
                result = self.commit_msg(message)
                self.assertRefused(result, "closing keyword", line)
                self.assertNotIn("split across lines", result.err)

    def test_a_keyword_split_from_its_reference_by_a_line_break_is_refused(self):
        rows = {
            "LF": "[process] Tidy the hooks\n\nThis change fixes\n#12 for good.\n",
            "CRLF": "[process] Tidy the hooks\r\n\r\nThis change fixes\r\n#12 for good.\r\n",
            "keyword alone on its line": "[process] Tidy the hooks\n\nThis change\nfixes\n#12 for good.\n",
        }
        for name, message in rows.items():
            with self.subTest(row=name):
                result = self.commit_msg(message)
                self.assertRefused(result, "closing keyword", "split across lines", "fixes #12")
                self.assertNotIn("for good", result.err)  # It names the match, not the whole message.

    def test_text_that_does_not_close_an_issue_is_accepted(self):
        rows = {
            "plain reference": "[process] Tidy the hooks for #12\n\nRefs #12\nPart of #12\n",
            "keyword inside a word": "[web] Add a hotfix #12 and a prefix #12 and a fixture #12\n",
            "underscore before the keyword": "[web] Rename snake_fix #12\n",
            "keyword with no reference": "[web] Fix the login bug\n\nCloses the gap in #12 by resolving conflicts.\n",
            "URL that isn't a GitHub issue": ("[web] Tidy the hooks\n\n"
                                              "Fixes https://github.com/DiscipledChurch/multipli/pull/12\n"
                                              "Fixes https://example.com/DiscipledChurch/multipli/issues/12\n"),
            "git's template lines": ("[web] Tidy the hooks\n\n# Please enter the commit message for your changes.\n"
                                     "# Lines starting with '#' will be ignored.\n"),
        }
        for name, message in rows.items():
            with self.subTest(row=name):
                self.assertAccepted(self.commit_msg(message))


class DeliberateClosingLineTests(HookCase):
    """commit-msg: a line of its own that matches, case-sensitively, ^Closes #N(, #N)*( and #N)?\\.?$ (each #N may be
    owner/repo#N) is allowed, and the joined-message check leaves it out; any other closing reference is refused."""

    BODY = "[studies] Serve the study progress summary for #148\n\nThe endpoint is grant-bound.\n\n%s\n"

    def test_a_deliberate_closing_line_is_accepted(self):
        rows = {line: line for line in ("Closes #148.", "Closes #147.", "Closes #136.", "Closes #189.")}
        rows.update({
            "a list": "Closes #1, #2 and #3.",
            "no final period": "Closes #148",
            "another repository's issue": "Closes DiscipledChurch/multipli#12.",
            "after a line that ends with a keyword": "Part of the fix\nCloses #148.",
        })
        for name, line in rows.items():
            with self.subTest(row=name):
                self.assertAccepted(self.commit_msg(self.BODY % line))

    def test_any_other_closing_line_is_refused(self):
        rows = {
            "c9dbf10's accidental line": "Shared fixes: #263 (the chunking check now applies to chunks of at",
            "lower case": "closes #1",
            "another keyword on its own line": "Fixes #1",
            "more text after the reference": "Closes #1 and fixes the build",
            "inside a sentence": "This change Closes #1.",
            "a trailing space": "Closes #1. ",
            "two periods": "Closes #1..",
            "two spaces": "Closes  #1.",
            "a tab": "Closes\t#1.",
            "an issue URL": "Closes https://github.com/DiscipledChurch/multipli/issues/1",
        }
        for name, line in rows.items():
            with self.subTest(row=name):
                self.assertRefused(self.commit_msg(self.BODY % line), "closing keyword", line)

    def test_text_around_a_deliberate_closing_line_is_still_joined(self):
        message = self.BODY % "This change fixes\nCloses #148.\n#12 for good."
        self.assertRefused(self.commit_msg(message), "split across lines", "fixes #12")


class CoAuthorLineTests(HookCase):
    """commit-msg: any line that starts with Co-Authored-By, optional space, then a colon, in any case, is refused."""

    def test_a_co_author_line_is_refused(self):
        rows = {
            "trailer": "[process] Tidy the hooks\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n",
            "lower case, no space": "[process] Tidy the hooks\n\nco-authored-by:Someone <s@example.com>\n",
            "indented": "[process] Tidy the hooks\n\n  CO-AUTHORED-BY: Someone <s@example.com>\n",
            "subject line": "Co-Authored-By: Someone <s@example.com>\n",
            # A later paragraph puts these lines outside the trailer block, so only the line check sees them.
            "space before the colon": "[process] Tidy the hooks\n\nCo-authored-by : Someone <s@example.com>\n\nMore.\n",
            "tab before the colon": "[process] Tidy the hooks\n\nCo-authored-by\t: Someone <s@example.com>\n\nMore.\n",
        }
        for name, message in rows.items():
            with self.subTest(row=name):
                self.assertRefused(self.commit_msg(message), "Co-Authored-By")

    def test_co_author_wording_that_is_not_such_a_line_is_accepted(self):
        message = ("[process] Explain why Co-Authored-By: lines are refused\n\n"
                   "Co-Authored-By trailers break the attribution rule.\n")
        self.assertAccepted(self.commit_msg(message))


class CoAuthorTrailerTests(HookCase):
    """commit-msg: a co-authored-by trailer, as git interpret-trailers parses it with the repository's config, is
    refused; a message git can't parse is refused."""

    def test_a_trailer_that_git_parses_as_co_authored_by_is_refused(self):
        rows = {
            "another separator": ("trailer.separators", ":=", "Co-authored-by= Someone <s@example.com>"),
            "a key alias": ("trailer.cab.key", "Co-authored-by", "cab: Someone <s@example.com>"),
        }
        for name, (key, value, trailer) in rows.items():
            with self.subTest(row=name):
                self.setUp()
                self.repo.git("config", key, value)
                message = "[process] Tidy the hooks\n\nBody.\n\nSigned-off-by: A <a@example.com>\n%s\n" % trailer
                self.assertRefused(self.commit_msg(message), "Co-Authored-By trailer", "Co-authored-by: Someone")

    def test_a_message_git_cannot_parse_is_refused(self):
        bin_dir = os.path.join(self.repo.tmp, "bin")
        os.mkdir(bin_dir)
        with open(os.path.join(bin_dir, "git"), "w") as f:
            f.write("#!/bin/sh\nexit 3\n")
        os.chmod(os.path.join(bin_dir, "git"), 0o755)
        self.repo.env["PATH"] = bin_dir + os.pathsep + self.repo.env["PATH"]
        self.assertRefused(self.commit_msg("[process] Tidy the hooks\n"), "git interpret-trailers")


class ScissorsTests(HookCase):
    """commit-msg: every line above the scissors line is checked, comment lines included, since git keeps them with
    -m, -F or --cleanup=verbatim; git always drops the text below the scissors line, so it is ignored."""

    def test_comment_lines_are_checked(self):
        rows = {
            "comment closing": ("[process] Tidy the hooks\n\n# Closes #12\n", "# Closes #12"),
            "comment co-author": ("[process] Tidy the hooks\n\n#Co-Authored-By: Someone <s@example.com>\n",
                                  "#Co-Authored-By: Someone"),
            "indented comment": ("[process] Tidy the hooks\n\n  # Closes #12\n", "  # Closes #12"),
            "tab-indented comment": ("[process] Tidy the hooks\n\n\t# Fixes #12\n", "\t# Fixes #12"),
        }
        for name, (message, line) in rows.items():
            with self.subTest(row=name):
                self.assertRefused(self.commit_msg(message), line)

    def test_text_below_the_scissors_line_is_ignored(self):
        below = "\n".join([SCISSORS, "# Do not modify or remove the line above.", "diff --git a/x b/x",
                           "+Fixes #12", "+Co-Authored-By: Someone <s@example.com>", "",
                           "Co-authored-by: Someone <s@example.com>", ""])
        self.assertAccepted(self.commit_msg("[process] Tidy the hooks\n\n" + below))
        self.assertRefused(self.commit_msg("[process] Tidy the hooks\n\nFixes #13\n" + below), "Fixes #13")

    def test_a_line_that_only_resembles_the_scissors_line_is_not_a_stop(self):
        message = "[process] Tidy the hooks\n\n%s \nFixes #12\n" % SCISSORS
        self.assertRefused(self.commit_msg(message), "Fixes #12")


class PreCommitTests(HookCase):
    """pre-commit: each check that exists runs from the toplevel and must pass; a missing one is skipped with a note."""

    def test_present_checks_run_from_the_toplevel_and_pass(self):
        self.repo.stub_checks(mirrors=0, index=0)
        result = self.pre_commit()
        self.assertEqual(0, result.code, result)
        self.assertEqual([self.repo.root, self.repo.root], self.repo.logged("mirrors"))
        self.assertIsNone(self.repo.logged("index"))

    def test_a_failing_mirror_check_sets_the_accumulated_failure_result(self):
        for code in (1, 2, 7):
            with self.subTest(code=code):
                self.setUp()
                self.repo.stub_checks(mirrors=code, index=0)
                result = self.pre_commit()
                self.assertEqual(1, result.code, result)
                self.assertIn("pre-commit: %s failed" % MIRRORS, result.err)
                self.assertEqual([self.repo.root, self.repo.root], self.repo.logged("mirrors"))
                self.assertIsNone(self.repo.logged("index"))

    def test_an_absent_check_is_skipped_with_a_one_line_note(self):
        rows = {"neither": (None, [MIRRORS]), "only the mirror check": (0, [])}
        for name, (mirrors, skipped) in rows.items():
            with self.subTest(row=name):
                self.setUp()
                self.repo.stub_checks(mirrors=mirrors)
                result = self.pre_commit()
                self.assertEqual(0, result.code, result)
                self.assertEqual(["pre-commit: skipped %s (not found)" % path for path in skipped],
                                 result.err.splitlines())


class ActualPreCommitTests(HookCase):
    """Task commits preserve train-owned index/ADR bytes while real mirror disagreement still refuses them."""

    def prepare_checks(self, topic="Train-owned topic", mirror="Same rules."):
        source = os.path.abspath(os.path.join(here, "..", "..", ".."))
        for relative in (MIRRORS, INDEX, ".process/scripts/check-mirrors.sh", ".process/scripts/check_mirrors.py",
                         ".process/scripts/train_project.py"):
            destination = self.repo.write(relative, "")
            shutil.copyfile(os.path.join(source, relative), destination)
        self.repo.write(".process/project.json", json.dumps({"mirrors": {"pairs": [
            {"source": "CLAUDE.md", "mirror": "AGENTS.md", "compare": "title"}
        ]}}))
        self.repo.write("CLAUDE.md", "# Instructions\n\nSame rules.\n")
        self.repo.write("AGENTS.md", "# Instructions\n\n" + mirror + "\n")
        self.repo.write("wiki/decisions/ADR-0001-test.md",
                        "# Synthetic decision\n\n- Topic: Train-owned topic\n- Status: Accepted\n"
                        "- Last changed: 2026-11-16\n\nPreserve café text.  \n")
        self.repo.write("wiki/decisions/Decisions.md",
                        "\n# Decisions\n\n## Architecture topics\n\n"
                        "| ADR | Topic | Status | Last changed |\n|---|---|---|---|\n"
                        "| [ADR-0001](ADR-0001-test) | " + topic + " | Accepted | 2026-11-16 |\n\n"
                        "Preserve café text.  ")

    def decision_bytes(self):
        folder = os.path.join(self.repo.root, "wiki", "decisions")
        result = {}
        for name in sorted(os.listdir(folder)):
            with open(os.path.join(folder, name), "rb") as stream:
                result[name] = stream.read()
        return result

    def test_task_hook_accepts_stale_index_without_mutating_decisions(self):
        self.prepare_checks(topic="Old index topic")
        before = self.decision_bytes()
        result = self.pre_commit()
        self.assertEqual(before, self.decision_bytes())
        self.assertIn("check-mirrors: 1 pairs, all equivalent", result.out)
        self.assertAccepted(result)

    def test_task_hook_accepts_consistent_inputs_without_mutating_decisions(self):
        self.prepare_checks()
        before = self.decision_bytes()
        result = self.pre_commit()
        self.assertEqual(before, self.decision_bytes())
        self.assertIn("check-mirrors: 1 pairs, all equivalent", result.out)
        self.assertAccepted(result)

    def test_real_mirror_disagreement_refuses_commit_without_mutating_decisions(self):
        self.prepare_checks(topic="Old index topic", mirror="Different rules.")
        shutil.copyfile(os.path.join(hooks, "pre-commit"), os.path.join(self.repo.root, ".git/hooks/pre-commit"))
        os.chmod(os.path.join(self.repo.root, ".git/hooks/pre-commit"), 0o755)
        before = self.decision_bytes()
        result = self.repo.git("commit", "--allow-empty", "-m", "[tooling] Check mirror refusal")
        self.assertEqual(before, self.decision_bytes())
        self.assertRefused(result, "pre-commit: %s failed" % MIRRORS)
        self.assertIn("check-mirrors: 1 pairs, 1 not equivalent", result.err)  # Git routes hook output to stderr.
        self.assertNotEqual(0, self.repo.git("rev-parse", "--verify", "HEAD").code)


class GitIntegrationTests(HookCase):
    """git commit, with core.hooksPath set for one command, runs both hooks and keeps no refused commit."""

    def commit(self, message):
        self.repo.write("file.txt", message)
        self.repo.git("add", "file.txt")
        return self.repo.git("-c", "core.hooksPath=" + os.path.abspath(hooks), "commit", "-q", "-m", message)

    def commits(self):
        return self.repo.git("log", "--format=%s").out.splitlines()

    def test_git_keeps_a_clean_commit_and_refuses_a_closing_one(self):
        self.repo.stub_checks(mirrors=0, index=0)
        self.assertRefused(self.commit("[process] Tidy the hooks, closes #12"), "closing keyword")
        self.assertEqual([], self.commits())
        self.assertEqual(0, self.commit("[process] Tidy the hooks").code)
        self.assertEqual(["[process] Tidy the hooks"], self.commits())

    def test_git_refuses_a_commit_whose_check_fails(self):
        self.repo.stub_checks(mirrors=1, index=0)
        self.assertRefused(self.commit("[process] Tidy the hooks"), "pre-commit: %s failed" % MIRRORS)
        self.assertEqual([], self.commits())


class RealGitTests(unittest.TestCase):
    """The runner looks up the real git once, before any test; when xcrun can't give it, the runner stops with one
    line on stderr and exit 1. A plain run, without -B, writes no __pycache__ beside the scripts it imports."""

    # Two cheap tests by name, so a runner that doesn't stop runs only these, and each makes a Repo.
    TESTS = ("ScissorsTests.test_a_line_that_only_resembles_the_scissors_line_is_not_a_stop",
             "CoAuthorLineTests.test_co_author_wording_that_is_not_such_a_line_is_accepted")

    def run_with_xcrun(self, script):
        """(the runner's result, the lines the fake xcrun logged) for the TESTS run with the fake xcrun `script`
        first on PATH; the script can append to "$XCRUN_LOG"."""
        with tempfile.TemporaryDirectory(prefix="githooks-tests-") as tmp:
            with open(os.path.join(tmp, "xcrun"), "w") as f:
                f.write("#!/bin/sh\n" + script)
            os.chmod(os.path.join(tmp, "xcrun"), 0o755)
            log = os.path.join(tmp, "xcrun.log")
            open(log, "w").close()
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], XCRUN_LOG=log)
            p = subprocess.run([sys.executable, "-I", "-B", os.path.abspath(__file__), hooks, *self.TESTS],
                               env=env, capture_output=True, text=True, timeout=60)
            with open(log) as f:
                return Result(p.returncode, p.stdout, p.stderr), f.read().splitlines()

    def test_an_xcrun_that_fails_stops_the_runner_with_one_line(self):
        result, _ = self.run_with_xcrun("exit 72\n")
        self.assertEqual((1, "", "xcrun --find exited 72, so the real git can't be put first on PATH\n"), result)

    def test_the_real_git_is_looked_up_once(self):
        result, calls = self.run_with_xcrun('echo "$*" >> "$XCRUN_LOG"\nexec /usr/bin/xcrun "$@"\n')
        self.assertEqual(0, result.code, result)
        self.assertEqual(["--find git"], calls)

    def test_a_plain_run_writes_no_bytecode(self):
        with tempfile.TemporaryDirectory(prefix="githooks-tests-") as tmp:
            tests = os.path.join(tmp, "scripts", "tests")
            os.makedirs(tests)
            for name in ("preflight.py", "state.py"):
                shutil.copy(os.path.join(here, "..", name), os.path.join(tmp, "scripts"))
            # state.py loads ../hooks/lib/ beside its real path (#485).
            shutil.copytree(os.path.join(here, "..", "..", "hooks", "lib"), os.path.join(tmp, "hooks", "lib"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy(os.path.abspath(__file__), tests)
            p = subprocess.run([sys.executable, "-I", os.path.join(tests, os.path.basename(__file__)), hooks,
                                *self.TESTS], capture_output=True, text=True, timeout=60)
            self.assertEqual(0, p.returncode, p.stderr)
            self.assertEqual([], [root for root, dirs, _ in os.walk(tmp) if "__pycache__" in dirs])


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        hooks = sys.argv.pop(1)
    hooks = os.path.abspath(hooks)
    print("hooks " + hooks, file=sys.stderr)
    unittest.main(verbosity=2)
