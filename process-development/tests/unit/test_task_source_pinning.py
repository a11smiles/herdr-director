import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.migration import history_baseline
from kit.runtime.task_source import materialize_source, prepare_source, validate_source
from kit.runtime.train_source import git


class SourceIdentityTests(unittest.TestCase):
    def test_a_source_is_exactly_a_branch_or_pull_ref_with_a_full_revision(self):
        sha = "a" * 40
        for ref in ("refs/heads/main", "refs/heads/feature/x-1.2", "refs/pull/17/head"):
            self.assertEqual(validate_source(dict(ref=ref, revision=sha)), dict(ref=ref, revision=sha))
        for bad in (None, [], dict(ref="refs/heads/x"), dict(ref="refs/heads/x", revision=sha, extra=1)):
            with self.subTest(bad=bad), self.assertRaisesRegex(Refused, "ref and immutable revision"):
                validate_source(bad)
        for ref, revision in (("refs/tags/v1", sha), ("refs/pull/0/head", sha), ("refs/heads/", sha),
                              ("refs/heads/x", "abc"), ("refs/heads/x", 5), (7, sha)):
            with self.subTest(ref=ref, revision=revision), self.assertRaisesRegex(Refused, "invalid task source identity"):
                validate_source(dict(ref=ref, revision=revision))


class SourcePreparationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        git(self.root, "init", "--quiet", "--template=", "-b", "trunk")
        git(self.root, "config", "user.name", "test")
        git(self.root, "config", "user.email", "test@localhost")
        git(self.root, "commit", "-qm", "initial", "--allow-empty")
        self.revision = git(self.root, "rev-parse", "HEAD")
        git(self.root, "update-ref", "refs/pull/5/head", self.revision)
        self.cfg = dict(witness=str(self.root / "first"), remote=str(self.root), worktree=str(self.root))
        self.binding = {"branch": "trunk"}

    def prepare(self, **task):
        state = dict(tasks={"2": dict(historyBaseline=history_baseline({"newTask": True}), **task)})
        return prepare_source(self.cfg, state, 2, self.binding)

    def test_registered_sources_must_be_the_default_branch_or_a_measured_pull_and_must_exist_unmoved(self):
        with self.assertRaisesRegex(Refused, "default branch or measured PR ref"):
            self.prepare(source=dict(ref="refs/heads/other", revision=self.revision))
        with self.assertRaisesRegex(Refused, "unable to verify promotion Git source"):
            self.prepare(source=dict(ref="refs/pull/9/head", revision=self.revision))
        with patch("kit.runtime.pull_review.task_evidence") as evidence:
            source = self.prepare(source=dict(ref="refs/pull/5/head", revision=self.revision))
        self.assertEqual(source, dict(ref="refs/pull/5/head", revision=self.revision))
        evidence.assert_called_once_with(self.binding, 2, 5, self.revision)
        with self.assertRaisesRegex(Refused, "moved since scope registration"):
            self.prepare(source=dict(ref="refs/heads/trunk", revision="b" * 40))

    def test_materialized_cache_is_reused_and_a_restored_commit_must_match_its_registered_revision(self):
        source = dict(ref="refs/heads/trunk", revision=self.revision)
        first = materialize_source(self.cfg, source)
        self.assertEqual(materialize_source(self.cfg, source), first)
        self.assertEqual(git(first["repository"], "cat-file", "-t", self.revision), "commit")
        restored = Path(self.cfg["witness"]).with_suffix(".source-cache") / (self.revision + ".git")
        restored.symlink_to(first["repository"])
        with self.assertRaisesRegex(Refused, "restored task source differs"):
            materialize_source(self.cfg, source)
        restored.unlink()
        restored.mkdir()
        git(restored, "init", "--quiet", "--bare", "--template=")
        with self.assertRaises(Refused):
            materialize_source(self.cfg, source)


if __name__ == "__main__":
    unittest.main()
