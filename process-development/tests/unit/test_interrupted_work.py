"""kit/runtime/interrupted_work.py: capture of scoped unfinished files, and verification of the stored archive."""
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import types
import unittest
from unittest.mock import patch

from kit.runtime import interrupted_work
from kit.runtime.dispatch import Refused
from kit.runtime.interrupted_work import capture, include_file, verify
from kit.runtime.plans import save_plan

BASE = "a" * 40


class InterruptedWorkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = dict(witness=str(self.root / "head"))
        self.area = self.root / "area"
        (self.area / "grant").mkdir(parents=True)
        (self.area / "grant/base").write_text(BASE + "\n")
        self.checkout = self.area / "checkout"
        (self.checkout / "pkg/deep").mkdir(parents=True)
        (self.checkout / "pkg/deep/code.py").write_bytes(b"partial\n")
        (self.checkout / "tool.sh").write_bytes(b"#!/bin/sh\n")
        (self.checkout / "tool.sh").chmod(0o755)
        (self.checkout / "folder").mkdir()
        self.criteria = ["Write the result."]
        self.text = "## Criterion 1\nWrite the result.\nInspect it.\n## Scope\n- `pkg/deep/code.py`\n- `tool.sh`\n- `gone/file`\n"
        self.plan, _ = save_plan(self.root / "head.plans", self.text, self.criteria)

    def action(self):
        return dict(id="receipt", plan=self.plan)

    def test_capture_stores_one_content_addressed_archive_of_only_the_planned_files(self):
        task = dict(criteria=self.criteria)
        first = capture(self.cfg, self.area, self.action(), task)
        again = capture(self.cfg, self.area, self.action(), task)
        self.assertEqual(first, again)
        stored = self.root / "head.interrupted-work"
        self.assertEqual([p.name for p in stored.iterdir()], [first])
        with tarfile.open(stored / first) as archive:
            members = {m.name: m for m in archive.getmembers()}
            manifest = json.load(archive.extractfile("manifest.json"))
        self.assertEqual(sorted(members), ["files/pkg/deep/code.py", "files/tool.sh", "manifest.json"])
        self.assertEqual((members["files/tool.sh"].mode, members["files/pkg/deep/code.py"].mode), (0o755, 0o644))
        self.assertEqual(manifest, dict(source="receipt", plan=self.plan, base=BASE, files={
            "gone/file": dict(absent=True), "pkg/deep/code.py": dict(file="files/pkg/deep/code.py"),
            "tool.sh": dict(file="files/tool.sh")}))
        verify(self.cfg, dict(digest=first, receipt="receipt"), self.plan, BASE)

    def test_a_scoped_entry_that_is_not_a_stable_file_is_refused(self):
        def attempt(name):
            return include_file(tarfile.open(fileobj=io.BytesIO(), mode="w"), self.checkout, name)
        with self.assertRaisesRegex(Refused, "non-file entry"):
            attempt("folder")
        self.assertEqual(attempt("pkg/missing/file"), dict(absent=True))
        real = os.fstat
        for name, change in (("replaced", dict(st_ino=-1)), ("rewritten", dict(st_mtime_ns=-1))):
            calls = []

            def fstat(fd, change=change):
                measured = real(fd)
                calls.append(1)
                late = len(calls) > (1 if change.get("st_ino") is None else 0) and "st_mtime_ns" in change
                if "st_ino" in change or late:
                    values = {n: getattr(measured, n) for n in ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns")}
                    values.update(change)
                    return types.SimpleNamespace(**values)
                return measured
            with self.subTest(name), patch.object(interrupted_work.os, "fstat", fstat):
                with self.assertRaisesRegex(Refused, "changed during capture"):
                    attempt("tool.sh")

    def test_a_stored_archive_is_trusted_only_for_its_digest_receipt_plan_and_base(self):
        digest = capture(self.cfg, self.area, self.action(), dict(criteria=self.criteria))
        source = dict(digest=digest, receipt="receipt")
        for name, bad_source in (("not hex", dict(source, digest="XYZ")), ("not text", dict(source, digest=None)),
                                 ("short", dict(source, digest=digest[:-1]))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "invalid interrupted work digest"):
                verify(self.cfg, bad_source, self.plan, BASE)
        for name, args in (("receipt", (dict(source, receipt="other"), self.plan, BASE)),
                           ("plan", (source, "b" * 64, BASE)), ("base", (source, self.plan, "b" * 40))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "another receipt"):
                verify(self.cfg, *args)
