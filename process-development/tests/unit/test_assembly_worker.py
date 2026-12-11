"""assembly_worker.assemble_snapshot: the isolated assembly hand-off."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import assembly_worker as aw
from kit.runtime.dispatch import Refused

BASE, HEAD, A, B = "b" * 40, "h" * 40, "1" * 40, "2" * 40


class AssembleSnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "bundle.out"
        self.binding = dict(branch="main")
        self.packet = dict(branch="train/x", prs=[dict(pr=1, head=A)], prior=None, pages=[])
        self.record = dict(base=BASE, train="train/x", head=HEAD, included=[dict(pr=1, head=A)])
        self.code, self.exit, self.tip = 0, 0, HEAD

    def assemble(self, record=None, refs=None):
        refs = refs or {"refs/heads/main": BASE}

        def source_bundle(binding, packet, folder):
            (Path(folder) / "source.git").mkdir()
            source = Path(folder) / "input.bundle"
            source.write_bytes(b"bundle")
            return refs, source

        def container(argv, image, command):
            self.argv = argv
            folder = Path(next(a for a in argv if "receipt.json" in a).split("source=")[1].split(",")[0]).parent
            (folder / "receipt.json").write_text(json.dumps(dict(record=record or self.record, exit=self.exit)))
            (folder / "output.bundle").write_bytes(b"assembled")
            return self.code, b"log tail"
        git_calls = []

        def git(repo, *args):
            git_calls.append(args)
            return self.tip if args[0] == "rev-parse" else ""
        with patch.object(aw, "source_bundle", source_bundle), patch.object(aw, "run_container", container), \
                patch.object(aw, "git", git), patch.object(aw, "worker_argv", lambda image, cmd: ["run", image, *cmd]), \
                patch.object(aw, "export_worker_payload", lambda src, dest: (Path(dest).mkdir(), Path(dest))[1]):
            result = aw.assemble_snapshot(self.binding, self.packet, "2026-01-01T00:00:00", "img", self.out)
        self.git_calls = git_calls
        return result

    def test_an_isolated_assembly_is_copied_out_only_when_its_record_and_bundle_agree(self):
        result = self.assemble()
        self.assertEqual((result["exit"], result["refs"]), (0, {"refs/heads/main": BASE}))
        self.assertEqual(self.out.read_bytes(), b"assembled")
        mounted = [a for a in self.argv if a.startswith("type=bind")]
        self.assertEqual(sum(",readonly" in m for m in mounted), 3)
        self.assertIn("--tmpfs=/work:rw,exec,nosuid,nodev,mode=1777", self.argv)
        ancestors = [c[-2:] for c in self.git_calls if c[:2] == ("merge-base", "--is-ancestor")]
        self.assertEqual(ancestors, [(BASE, HEAD), (A, HEAD)])

    def test_failed_or_inconsistent_assemblies_are_refused_before_publishing_the_bundle(self):
        self.code = 3
        with self.assertRaisesRegex(Refused, r"isolated assembly failed \(exit 3\).*log tail"):
            self.assemble()
        self.code = 0
        cases = (("base moved", dict(record=dict(self.record, base="0" * 40)), "captured branch or base"),
                 ("other train", dict(record=dict(self.record, train="other")), "captured branch or base"),
                 ("members", dict(record=dict(self.record, included=[dict(pr=1, head=B)])), "membership differs"))
        for name, kw, text in cases:
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                self.assemble(**kw)
        self.exit = 1
        with self.assertRaisesRegex(Refused, "captured branch or base"):
            self.assemble()
        self.exit, self.tip = 0, "0" * 40
        with self.assertRaisesRegex(Refused, "differs from its record"):
            self.assemble()
        self.assertFalse(self.out.exists())
