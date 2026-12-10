"""The command-guard hook's git ask cases (force push, workspace rewrites), run against real repositories."""
import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_hook_command_guard import GuardCase

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def git(folder, *args):
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV})
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout.strip()


class GitCase(GuardCase):
    """A main checkout on issue-12-foo with origin (a bare repository whose HEAD is main) and a linked worktree."""

    def setUp(self):
        super().setUp()
        base = Path(self.temp.name).resolve()
        self.origin, self.repo, self.linked = base / "origin.git", base / "repo", base / "linked"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True, env={**os.environ, **GIT_ENV})
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True, env={**os.environ, **GIT_ENV})
        (self.repo / "f.txt").write_text("one\n")
        git(self.repo, "add", "f.txt")
        git(self.repo, "commit", "-qm", "first")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        git(self.repo, "checkout", "-qb", "issue-12-foo")
        (self.repo / "f.txt").write_text("two\n")
        git(self.repo, "commit", "-qam", "second")
        git(self.repo, "push", "-qu", "origin", "issue-12-foo")
        git(self.repo, "worktree", "add", "-qb", "issue-13-bar", str(self.linked), "main")
        (self.linked / "g.txt").write_text("g\n")
        git(self.linked, "add", "g.txt")
        git(self.linked, "commit", "-qm", "own")

    def passes(self, command, cwd=None):
        self.assertEqual(self.guard(command, cwd or self.repo), (0, "", ""), command)

    def table(self, rows, cwd=None):
        for command, reason in rows.items():
            with self.subTest(command):
                if reason is None:
                    self.passes(command, cwd)
                else:
                    self.assertAsks(command, reason, cwd or self.repo)


class ForcePushTests(GitCase):
    def test_a_force_push_of_the_task_branch_passes_and_anything_else_asks(self):
        self.table({
            "git push --force origin issue-12-foo": None, "git push -f": None, "git push --force-with-lease": None,
            "git push -fu origin issue-12-foo": None, "git push --force-with-lease=issue-12-foo origin issue-12-foo": None,
            "git push origin +issue-12-foo": None, "git push -f origin HEAD": None, "git push -f origin HEAD:refs/heads/issue-12-foo": None,
            "git -C . push -f": None, "git status && git push -f": None, "git push": None, "git push -u origin main": None,
            "git --no-pager push -f": None,
            "git push --force origin main": "refspec main names another source",
            "git push -f origin issue-12-foo:main": "pushes to another ref",
            "git push -f origin issue-12-foo:refs/heads/other": "pushes to another ref",
            "git push -f --mirror": "push option --mirror isn't listed", "git push -f --tags": "push option --tags isn't listed",
            "git push -f nowhere": "nowhere isn't a configured remote", "git push -f ../x": "../x isn't a configured remote",
            "git push --force origin": None,
            "git fetch && git push -f": "an earlier command may change",
            "git push -f; git push -f": "an earlier command may change",
            "echo $(date); git push -f": "command or process substitution",
            "sudo git push -f": "a NAME=value, env or sudo prefix on git", "env git push -f": "a NAME=value, env or sudo prefix on git",
            "git -c core.x=1 push -f": "a git global option the case doesn't list",
            "git --git-dir=/x push -f": "a git global option the case doesn't list",
            "git -C nodir push -f": "the working folder isn't a folder",
            "git checkout -b x && git push -f": "an earlier command may change",
            "git add . ; git commit -qm x; git log; git diff; git show; git rev-parse HEAD; git ls-files; echo a; printf a; true; pwd; "
            "date; ls; cat f.txt; head f.txt; tail f.txt; wc f.txt; grep a f.txt; git push -f": None,
        })

    def test_the_branch_remote_and_configuration_decide_the_force_push(self):
        def configured(key, value, reason, command="git push -f"):
            git(self.repo, "config", "--add", key, value)
            try:
                if reason is None:
                    self.passes(command)
                else:
                    self.assertAsks(command, reason, self.repo)
            finally:
                git(self.repo, "config", "--unset-all", key, "^" + re.escape(value) + "$")

        configured("remote.origin.pushurl", str(self.origin), "a pushurl or several urls")
        configured("remote.origin.url", str(self.origin) + "/", "a pushurl or several urls")
        configured("url.git@x:.insteadOf", "https://x/", "a url insteadOf rewrite")
        configured("url.git@x:.pushInsteadOf", "https://x/", "a url insteadOf rewrite")
        configured("remote.origin.mirror", "true", "the remote is a mirror")
        configured("remote.origin.mirror", "false", None)
        configured("push.default", "matching", "doesn't update only the branch's same-named upstream")
        configured("push.default", "upstream", None)
        configured("branch.issue-12-foo.merge", "refs/heads/other", "doesn't update only the branch's same-named upstream")
        configured("branch.issue-12-foo.pushRemote", "origin", None)
        configured("remote.pushDefault", "other", "isn't the branch's upstream remote")
        configured("remote.origin.push", "+refs/heads/*:refs/heads/*", None, "git push -f origin issue-12-foo")
        configured("remote.origin.push", "refs/heads/issue-12-foo:refs/heads/issue-12-foo", None)
        configured("remote.origin.push", "refs/heads/main:refs/heads/main", "selects more than the branch")
        configured("remote.origin.push", "^refs/heads/x", "remote.origin.push value ^refs/heads/x can't be read", "git push -f origin issue-12-foo")
        configured("remote.origin.push", "refs/heads/*:other/*", "pushes to another ref", "git push -f origin issue-12-foo")
        configured("remote.origin.push", "a*b*:c*", "can't be read", "git push -f origin issue-12-foo")
        configured("remote.origin.push", "main:main", None, "git push -f origin issue-12-foo")
        configured("remote.origin.push", "HEAD", "pushes to another ref", "git push -f origin issue-12-foo")
        git(self.repo, "branch", "--unset-upstream")
        self.assertAsks("git push -f", "the push remote origin isn't the branch's upstream remote", self.repo)
        git(self.repo, "branch", "-u", "origin/issue-12-foo")
        git(self.repo, "checkout", "-q", "--detach")
        self.assertAsks("git push -f", "HEAD is detached", self.repo)
        git(self.repo, "checkout", "-q", "main")
        self.assertAsks("git push -f origin main", "the checked-out branch main isn't named issue-<digits>-*", self.repo)

    def test_the_remote_head_and_follow_tags_decide_the_force_push(self):
        git(self.origin, "symbolic-ref", "HEAD", "refs/heads/issue-12-foo")
        self.assertAsks("git push -f", "the branch is the remote's default branch", self.repo)
        git(self.origin, "symbolic-ref", "HEAD", "refs/heads/nothing")
        self.assertAsks("git push -f", "the remote's HEAD can't be read", self.repo)
        git(self.origin, "symbolic-ref", "HEAD", "refs/heads/main")
        git(self.repo, "config", "push.followTags", "true")
        git(self.repo, "tag", "-a", "-m", "v", "v1")
        git(self.repo, "tag", "light")
        self.assertAsks("git push -f", "would also add tags the remote lacks", self.repo)
        git(self.repo, "push", "-q", "origin", "v1")
        self.passes("git push -f")
        broken = Path(self.temp.name) / "plain"
        broken.mkdir()
        for command, folder, reason in (("git push -f", broken, "failed (exit"),
                                        ("git push -f", None, "the input names no working folder")):
            with self.subTest(folder):
                self.assertAsks(command, reason, folder)
        self.assertAsks("git push -f", "the input names no working folder", "relative/dir")


class RewriteTests(GitCase):
    def test_workspace_rewrites_pass_only_in_a_linked_task_worktree(self):
        linked = self.linked
        rows = {
            "git reset --hard": None, "git reset --hard HEAD~0": None, "git checkout -- g.txt": None, "git restore --worktree g.txt": None,
            "git stash pop": None, "git branch -D issue-13-bar": None, "git branch -d -f issue-13-bar": None,
            "git branch --delete --force issue-13-bar": None, "git branch -df issue-13-bar issue-14-x": None,
            "git reset --soft HEAD~1": None, "git stash list": None, "git restore g.txt": None, "git checkout main": None,
            "git branch -d issue-13-bar": None, "git branch -D": "the delete has an unlisted option or names a branch",
            "git branch -D main": "names a branch other than issue-<digits>-*",
            "git branch -D issue-13-bar --bogus": "unlisted option",
            "git filter-branch --tree-filter true main..HEAD": None,
            "git filter-branch -f --prune-empty --msg-filter cat main..issue-13-bar": None,
            "git filter-branch --setup x -- main..HEAD": None, "git filter-branch --env-filter 'true' main~0..HEAD": None,
            "git filter-branch": "the revisions aren't one range", "git filter-branch main..HEAD other..HEAD": "the revisions aren't one range",
            "git filter-branch HEAD": "the revisions aren't one range", "git filter-branch main..issue-12-foo": "the revisions aren't one range",
            "git filter-branch --bogus main..HEAD": "filter-branch option --bogus isn't listed",
            "git filter-branch issue-12-foo..HEAD": "the range base names the branch issue-12-foo",
            "git filter-branch origin/issue-12-foo..HEAD": "the range base names the branch issue-12-foo",
            "git filter-branch v0..HEAD": "failed (exit",
            "echo $(date); git reset --hard": "command or process substitution",
            "git remote add x y; git reset --hard": "an earlier command may change",
        }
        self.table(rows, linked)
        self.table({"git reset --hard": "the main checkout, not a linked task worktree",
                    "git branch -D issue-13-bar": "the main checkout, not a linked task worktree",
                    "git stash pop": "the main checkout", "git reset --soft HEAD": None}, self.repo)
        git(linked, "checkout", "-qb", "topic")
        self.table({"git reset --hard": "the checked-out branch topic isn't named issue-<digits>-*", "git stash show": None}, linked)
        git(linked, "checkout", "-q", "--detach")
        self.table({"git reset --hard": "HEAD is detached"}, linked)

    def test_a_filter_branch_range_must_hold_only_the_branchs_own_commits(self):
        git(self.linked, "branch", "other-ref", "HEAD")
        self.table({"git filter-branch main..HEAD": "another ref holds, or none"}, self.linked)
        git(self.linked, "branch", "-D", "other-ref")
        git(self.linked, "tag", "marker")
        self.table({"git filter-branch main..HEAD": "another ref holds, or none"}, self.linked)
        git(self.linked, "tag", "-d", "marker")
        self.table({"git filter-branch HEAD..HEAD": "another ref holds, or none", "git filter-branch main..HEAD": None}, self.linked)
        git(self.repo, "remote", "set-head", "origin", "-d")
        self.table({"git filter-branch main..HEAD": "the range base names the branch main"}, self.linked)


if __name__ == "__main__":
    unittest.main()
