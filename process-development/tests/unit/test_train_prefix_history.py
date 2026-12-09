import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.train_bisect import train_prefixes


class TrainPrefixHistoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.git("init", "--bare", "-q")
        self.tree = self.git("mktree")
        self.base = self.commit("base")

    def git(self, *args):
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_AUTHOR_NAME="Train Fixture", GIT_COMMITTER_NAME="Train Fixture",
                   GIT_AUTHOR_EMAIL="train@example.org", GIT_COMMITTER_EMAIL="train@example.org")
        return subprocess.check_output(["git", "-C", self.repo, *args], input="", text=True, env=env).strip()

    def commit(self, title, *parents):
        args = [arg for parent in parents for arg in ("-p", parent)]
        return self.git("commit-tree", self.tree, *args, "-m", title)

    def record(self, head, *members):
        return dict(base=self.base, head=head, included=[{"head": member} for member in members])

    def test_an_already_integrated_member_keeps_the_same_boundary_for_bisection(self):
        first = self.commit("first", self.base)
        second = self.commit("second", first)
        self.assertEqual(train_prefixes(self.repo, self.record(second, second, first)),
                         [self.base, second, second])

    def test_an_unrecorded_commit_at_the_tip_cannot_be_attributed_to_a_member(self):
        member = self.commit("member", self.base)
        later = self.commit("unrecorded", member)
        with self.assertRaisesRegex(Refused, "do not reproduce"):
            train_prefixes(self.repo, self.record(later, member))

    def test_two_possible_merge_commits_cannot_identify_a_unique_member_boundary(self):
        left, right = self.commit("left", self.base), self.commit("right", self.base)
        first = self.commit("resolution A", left, right)
        second = self.commit("resolution B", left, right)
        published = self.commit("published", first, second)
        with self.assertRaisesRegex(Refused, "ambiguous"):
            train_prefixes(self.repo, self.record(published, left, right))
