from pathlib import Path
import tempfile
import unittest

from kit.runtime.assembly_source import source_bundle
from kit.runtime.dispatch import Refused
from kit.runtime.train_source import git


class TrainSourceBundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "origin"
        git(self.base, "init", "--quiet", "--template=", "-b", "main", self.root)
        git(self.root, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "source")
        git(self.root, "remote", "add", "origin", self.root.as_uri())
        self.head = git(self.root, "rev-parse", "HEAD")
        git(self.root, "update-ref", "refs/pull/7/head", self.head)
        self.binding = dict(root=str(self.root), branch="main")
        self.packet = dict(branch="train/next", prs=[dict(pr=7, head=self.head)], prior=None)

    def test_first_scheduled_train_captures_sources_without_a_preexisting_train_branch(self):
        refs, bundle = source_bundle(self.binding, self.packet, self.base)
        expected = {"refs/heads/main":self.head, "refs/pull/7/head":self.head}
        self.assertEqual(refs, expected)
        actual = {ref:sha for sha,ref in (line.split() for line in git(self.root, "bundle", "list-heads", bundle).splitlines())}
        self.assertEqual(actual, expected)

    def test_updated_member_blocks_snapshot_before_any_bundle_is_created(self):
        self.packet["prs"][0]["head"] = "a"*40
        with self.assertRaisesRegex(Refused, "assembly source changed"):
            source_bundle(self.binding, self.packet, self.base)
        self.assertFalse((self.base / "source.git").exists())

    def test_missing_previous_train_head_invalidates_hosted_snapshot(self):
        self.packet["prior"] = dict(head=self.head)
        with self.assertRaisesRegex(Refused, "assembly source changed"):
            source_bundle(self.binding, self.packet, self.base)
        self.assertFalse((self.base / "input.bundle").exists())
