"""kit/runtime/__init__.py: an installed entry point pins one complete release for its lifetime."""
import hashlib
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[2] / "kit"
INIT = KIT / "runtime/__init__.py"


class RuntimeSnapshotTests(unittest.TestCase):
    def load(self, home, init=INIT):
        with patch.object(Path, "home", return_value=home), patch.object(sys, "path", list(sys.path)):
            result = runpy.run_path(str(init))
            result["path_after"] = list(sys.path)
        return result

    def test_a_checkout_runtime_pins_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.load(Path(tmp))
        self.assertIsNone(result["_snapshot"])
        self.assertNotIn("__path__", result)

    def test_the_installed_runtime_without_an_update_lock_pins_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".process").symlink_to(KIT)
            self.assertFalse((KIT / ".update.lock").exists())
            self.assertIsNone(self.load(home)["_snapshot"])

    def installed(self, tmp):
        """A home whose .process holds the package initializer and the update lock, as an installed kit does."""
        home = Path(tmp).resolve()
        (home / ".process/runtime").mkdir(parents=True)
        (home / ".process/runtime/__init__.py").write_bytes(INIT.read_bytes())
        (home / ".process/.update.lock").write_bytes(b"")
        return home, home / ".process"

    def stub_export(self, kit, export):
        real_run = runpy.run_path

        def run_path(path, *args, **kwargs):
            if path == str(kit / "runtime/__init__.py"):
                return real_run(path, *args, **kwargs)
            self.assertEqual(path, str(kit / "runtime/update.py"))
            return {"_export_worker_payload": export}

        return patch("runpy.run_path", run_path)

    def test_the_installed_runtime_is_exported_under_its_own_state_folder_and_prepended_to_the_import_path(self):
        exported_roots = []

        def export(root, destination, **options):
            exported_roots.append(root)
            (destination / "runtime").mkdir(parents=True)
            (destination / "runtime/marker.py").write_text("")

        with tempfile.TemporaryDirectory() as tmp:
            home, kit = self.installed(tmp)
            (kit / "release-manifest.json").write_text('{"format":1,"files":{}}')
            with self.stub_export(kit, export):
                result = self.load(home, kit / "runtime/__init__.py")
            snapshot = result["_snapshot"]
            try:
                exported = Path(snapshot.name) / "kit"
                self.assertEqual(exported_roots, [kit])
                self.assertEqual(result["__path__"], [str(exported / "runtime")])
                self.assertEqual(result["path_after"][0], str(exported))
                self.assertTrue((exported / "runtime/marker.py").is_file())
                # Outside every temporary folder: the system's cleanup there removes files nobody read for three
                # days, and a broker loads most of its code only when a step first needs it.
                self.assertEqual(Path(snapshot.name).parent, kit / "state/snapshots")
                release = hashlib.sha256((kit / "release-manifest.json").read_bytes()).hexdigest()[:16]
                self.assertRegex(Path(snapshot.name).name, rf"^{release}-p{os.getpid()}-[0-9a-f]{{8}}$")
                self.assertEqual(Path(snapshot.name).stat().st_mode & 0o777, 0o700)
            finally:
                snapshot.cleanup()
            self.assertFalse(Path(snapshot.name).exists())

    @staticmethod
    def fail_export(root, destination, **options):
        raise RuntimeError("export failed")

    def test_a_failed_export_removes_its_snapshot_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, kit = self.installed(tmp)
            with self.stub_export(kit, self.fail_export):
                with self.assertRaisesRegex(RuntimeError, "export failed"):
                    self.load(home, kit / "runtime/__init__.py")
            self.assertEqual(list((kit / "state/snapshots").iterdir()), [])
