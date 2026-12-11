from pathlib import Path
import subprocess
import tempfile
import unittest

from kit.runtime.assembly_service import stored_assembly
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes


class TrainAssemblyRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.storage = Path(temp.name)
        self.checkout = self.storage / "origin"
        self.checkout.mkdir()
        self.git(self.checkout, "init", "-q", "--template=")
        self.commits = []
        for message in ("base", "assembled"):
            self.git(self.checkout, "commit", "-q", "--allow-empty", "-m", message)
            self.commits.append(self.git(self.checkout, "rev-parse", "HEAD"))
        self.git(self.checkout, "update-ref", "refs/process/assembled", self.commits[1])
        bundle = self.storage / "test.bundle"
        self.git(self.checkout, "bundle", "create", str(bundle), "refs/process/assembled")
        self.bundle = save_bytes(self.storage, bundle.read_bytes())

    @staticmethod
    def git(cwd, *args):
        return subprocess.check_output(["git", "-C", cwd, "-c", "user.name=Fixture",
                                        "-c", "user.email=fixture@example.test", "-c", "commit.gpgSign=false",
                                        "-c", "core.hooksPath=/dev/null", *args], text=True).strip()

    def recover(self, head):
        record = dict(base=self.commits[0], head=head)
        return stored_assembly({"branch": "main"}, self.storage,
                               dict(assembly=save_bytes(self.storage, canonical(dict(record=record))), bundle=self.bundle))

    def test_recovered_build_uses_the_archived_head_and_original_base(self):
        with self.recover(self.commits[1]) as (source, receipt):
            root = source["root"]
            self.assertEqual(self.git(root, "rev-parse", "refs/process/assembled"), receipt["record"]["head"])
            self.assertEqual(self.git(root, "rev-parse", "refs/remotes/origin/main"), self.commits[0])
        self.assertFalse(Path(root).exists())

    def test_changed_bundle_bytes_cannot_start_a_recovered_build(self):
        with (self.storage / self.bundle).open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(Refused, "bundle differs"), self.recover(self.commits[1]):
            self.fail("altered bundle supplied a build source")

    def test_valid_bundle_pointing_at_a_different_head_cannot_start_the_build(self):
        with self.assertRaisesRegex(Refused, "differs from assembled head"), self.recover(self.commits[0]):
            self.fail("different head supplied a build source")
