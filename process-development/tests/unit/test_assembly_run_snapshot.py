"""assembly_worker.run_snapshot: the disconnected container entry that runs the canonical assembler."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import assembly_worker as aw
from kit.runtime.dispatch import Refused

HEAD = "a" * 40


class RunSnapshotTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.calls = []
        (self.root / "work").mkdir()
        packet = dict(refs={"refs/heads/main": "1" * 40}, default="main", branch="train/x", at="2026-12-01T10:00:00+00:00",
                      pages=[dict(page=1)], promotion=None)
        self.packet = packet

    def run_entry(self, code, promotion=None):
        self.packet["promotion"] = promotion
        root, calls = self.root, self.calls
        (root / "input.json").write_text(json.dumps(self.packet))

        def remap(*parts):
            first = str(parts[0])
            return Path(str(root) + first) if first in {"/input.json", "/work", "/receipt.json"} else Path(*parts)

        def git(repository, *args):
            calls.append((Path(repository).name, args))
            if args[0] == "bundle":
                Path(args[2]).write_bytes(b"assembled")
            return ""

        def run(args, cfg, captured_pages):
            calls.append(("run", args, cfg, captured_pages))
            clone = root / "work" / "run-1" / "clone"
            clone.mkdir(parents=True)
            record = root / "work" / "record.json"
            record.write_text(json.dumps(dict(head=HEAD, train="train/x")))
            print(json.dumps(dict(record=str(record), folder=str(clone.parent), moved=["x"])))
            return code
        kit = dict(read_config=lambda project: ("cfg", project), read_project=lambda: "project", run=run)
        output = root / "output.bundle"
        with patch.object(aw, "Path", remap), patch.object(aw, "git", git), patch.object(aw, "assembly_script", lambda: kit), \
                patch.dict(aw.os.environ, {}), patch.object(aw.tempfile, "tempdir", None), \
                patch.object(shutil, "copyfile", lambda src, dst: output.write_bytes(Path(src).read_bytes())):
            aw.run_snapshot()
        return output

    def test_the_captured_refs_are_fetched_assembled_and_returned_as_one_bundle_and_receipt(self):
        output = self.run_entry(2, promotion=dict(pr=3))
        self.assertEqual(output.read_bytes(), b"assembled")
        receipt = json.loads((self.root / "receipt.json").read_bytes())
        self.assertEqual((receipt["exit"], receipt["moved"], receipt["run"]), (2, ["x"], "run-1"))
        self.assertEqual(receipt["record"]["head"], HEAD)
        names = [name for name, *_ in self.calls]
        self.assertEqual(names, ["work", "origin.git", "work", "run", "clone", "clone"])
        fetch = self.calls[1][1]
        self.assertEqual(fetch[:4], ("fetch", "--quiet", "--no-tags", "/input.bundle"))
        self.assertEqual(fetch[4:], ("refs/heads/main:refs/heads/main",))
        args = self.calls[3][1]
        self.assertEqual((args.train, args.operator, args.as_json), ("train/x", True, True))
        self.assertEqual(self.calls[3][3], [dict(page=1)])
        self.assertEqual(self.calls[4][1][:3], ("update-ref", "refs/process/assembled", HEAD))

    def test_an_assembler_failure_never_produces_a_receipt(self):
        with self.assertRaisesRegex(Refused, "disconnected train assembly failed"):
            self.run_entry(3)
        self.assertFalse((self.root / "receipt.json").exists())
        self.assertFalse((self.root / "output.bundle").exists())
