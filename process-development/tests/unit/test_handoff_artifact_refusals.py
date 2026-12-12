"""Refusals when a developer artifact or task source is exported or restored on another host."""
from pathlib import Path
import shutil
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.handoff_artifact import (export_artifact, initialize_pack, pack_command, restore_artifact,
                                          restore_source, verify_metadata, write_pack)
from kit.runtime.train_source import git
from kit.runtime.worker_receipts import action_area


def _area_of(cfg, action):
    return action_area(cfg, action)


class ArtifactFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "source"
        self.source.mkdir()
        git(self.source, "init", "--quiet", "--template=", "-b", "main")
        (self.source / "work").write_text("change")
        git(self.source, "add", "work")
        git(self.source, "-c", "user.name=T", "-c", "user.email=t@localhost", "commit", "-qm", "change")
        self.head = git(self.source, "rev-parse", "HEAD")
        self.cfg = dict(project="o/r", checkoutRoot=str(self.root / "a/workers"), witness=str(self.root / "witness"))
        self.action = dict(id="a" * 64, head=self.head)
        self.area = _area_of(self.cfg, self.action["id"])
        self.area.mkdir(parents=True)
        self.artifact = self.area / ("verified-" + self.head + ".git")
        git(self.root, "clone", "--bare", "--quiet", self.source.as_uri(), self.artifact)
        git(self.artifact, "update-ref", "refs/heads/result", self.head)
        self.pack = self.root / "history.pack"

    def meta(self, **changes):
        return dict(dict(head=self.head, action=self.action["id"], attribution=None, notes=None, shallow=[]), **changes)


class ArtifactExportTests(ArtifactFixture):
    def test_export_requires_the_approved_head_and_the_signed_attribution(self):
        self.assertEqual(export_artifact(self.cfg, self.action, self.pack), self.meta())
        self.assertGreater(self.pack.stat().st_size, 0)
        with self.assertRaisesRegex(Refused, "attribution differs"):
            export_artifact(self.cfg, dict(self.action, attribution="d" * 64), self.root / "x.pack")
        (self.artifact / "process-attribution").write_text("d" * 64)
        with self.assertRaisesRegex(Refused, "attribution differs"):
            export_artifact(self.cfg, self.action, self.root / "y.pack")
        self.assertEqual(export_artifact(self.cfg, dict(self.action, attribution="d" * 64),
                                         self.root / "z.pack")["attribution"], "d" * 64)
        other = self.area / ("verified-" + "1" * 40 + ".git")
        shutil.copytree(self.artifact, other)
        with self.assertRaisesRegex(Refused, "differs from the approved developer head"):
            export_artifact(self.cfg, dict(self.action, head="1" * 40), self.root / "w.pack")
        moved = self.area / ("verified-" + "0" * 40 + ".git")
        moved.symlink_to(self.artifact)
        with self.assertRaisesRegex(Refused, "differs from the approved developer head"):
            export_artifact(self.cfg, dict(self.action, head="0" * 40), self.root / "v.pack")

    def test_git_object_failures_and_malformed_boundaries_are_refused(self):
        with self.assertRaisesRegex(Refused, "object verification failed"):
            pack_command(str(self.artifact), ["cat-file", "-e", "0" * 40], stdin=None, stdout=None)
        with self.assertRaisesRegex(Refused, "invalid shallow boundary"):
            initialize_pack(self.root / "bare.git", self.head, ["nothex"], self.pack)
        broken = (
            ("invalid handoff commit", self.meta(head="XYZ")),
            ("invalid handoff commit", self.meta(head=5)),
            ("invalid handoff Git boundary", self.meta(shallow=["abc"])),
            ("invalid handoff Git boundary", self.meta(notes="f" * 64)),
            ("invalid handoff attribution", self.meta(attribution="short")),
            ("invalid handoff action", self.meta(action="short")),
        )
        for message, meta in broken:
            with self.subTest(message=message, meta=meta), self.assertRaisesRegex(Refused, message):
                verify_metadata(meta)
        verify_metadata(self.meta(attribution="d" * 64, notes="e" * 40, shallow=[self.head]))


class ArtifactRestoreTests(ArtifactFixture):
    def restore_cfg(self):
        return dict(self.cfg, checkoutRoot=str(self.root / "b/workers"))

    def test_restored_artifacts_must_carry_the_same_heads_notes_and_attribution(self):
        write_pack(self.artifact, self.pack, [self.head])
        cfg = self.restore_cfg()
        restore_artifact(cfg, self.action, self.meta(), self.pack)
        restored = _area_of(cfg, self.action["id"]) / self.artifact.name
        self.assertEqual(git(restored, "show", self.head + ":work"), "change")
        git(restored, "update-ref", "-d", "refs/heads/result")
        git(restored, "update-ref", "refs/heads/result", git(restored, "rev-parse", self.head + "~0"))
        (restored / "process-attribution").write_text("d" * 64)
        with self.assertRaisesRegex(Refused, "attribution differs"):
            restore_artifact(cfg, self.action, self.meta(), self.pack)
        git(restored, "-c", "user.name=T", "-c", "user.email=t@localhost", "notes", "--ref=agent", "add", "-m", "n",
            self.head)
        with self.assertRaisesRegex(Refused, "developer heads differ"):
            restore_artifact(cfg, self.action, self.meta(), self.pack)
        stale = self.restore_cfg()
        stale["checkoutRoot"] = str(self.root / "c/workers")
        area = _area_of(stale, self.action["id"])
        area.parent.mkdir(parents=True)
        area.symlink_to(self.root)
        with self.assertRaisesRegex(Refused, "invalid handoff artifact directory"):
            restore_artifact(stale, self.action, self.meta(), self.pack)

    def test_notes_and_attribution_are_recreated_beside_the_restored_result(self):
        git(self.artifact, "-c", "user.name=T", "-c", "user.email=t@localhost", "notes", "--ref=agent", "add",
            "-m", "note", self.head)
        notes = git(self.artifact, "for-each-ref", "--format=%(objectname)", "refs/notes/agent")
        (self.artifact / "process-attribution").write_text("d" * 64)
        action = dict(self.action, attribution="d" * 64)
        meta = export_artifact(self.cfg, action, self.pack)
        self.assertEqual((meta["notes"], meta["attribution"]), (notes, "d" * 64))
        cfg = self.restore_cfg()
        restore_artifact(cfg, action, meta, self.pack)
        restored = _area_of(cfg, action["id"]) / self.artifact.name
        self.assertEqual(git(restored, "notes", "--ref=agent", "show", self.head), "note")
        self.assertEqual((restored / "process-attribution").read_text(), "d" * 64)


class TaskSourceRestoreTests(ArtifactFixture):
    def test_a_task_source_is_restored_once_and_never_over_a_different_cache(self):
        write_pack(self.source / ".git", self.pack, [self.head])
        source = dict(revision=self.head)
        with self.assertRaisesRegex(Refused, "differs from the registered task revision"):
            restore_source(self.cfg, source, dict(revision="0" * 40, shallow=[]), self.pack)
        restore_source(self.cfg, source, dict(revision=self.head, shallow=[]), self.pack)
        target = Path(self.cfg["witness"]).with_suffix(".source-cache") / (self.head + ".git")
        self.assertEqual(git(target, "rev-parse", "refs/process/task-sources/" + self.head + "^{commit}"), self.head)
        restore_source(self.cfg, source, dict(revision=self.head, shallow=[]), self.pack)
        git(target, "update-ref", "-d", "refs/process/task-sources/" + self.head)
        with self.assertRaisesRegex(Refused, "unable to verify|conflicting restored task source"):
            restore_source(self.cfg, source, dict(revision=self.head, shallow=[]), self.pack)
        target.rename(target.with_name("moved.git"))
        target.symlink_to(target.with_name("moved.git"))
        with self.assertRaisesRegex(Refused, "conflicting restored task source"):
            restore_source(self.cfg, source, dict(revision=self.head, shallow=[]), self.pack)
