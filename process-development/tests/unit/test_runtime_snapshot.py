"""kit/runtime/__init__.py: an installed entry point pins one complete release for its lifetime."""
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
    def load(self, home):
        with patch.object(Path, "home", return_value=home), patch.object(sys, "path", list(sys.path)):
            result = runpy.run_path(str(INIT))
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

    def stub_export(self, export):
        real_run = runpy.run_path

        def run_path(path, *args, **kwargs):
            if path == str(INIT):
                return real_run(path, *args, **kwargs)
            self.assertEqual(path, str(KIT / "runtime/update.py"))
            return {"_export_worker_payload": export}

        return patch("runpy.run_path", run_path)

    def test_the_installed_runtime_is_exported_and_prepended_to_the_import_path(self):
        exported_roots = []

        def export(root, destination):
            exported_roots.append(root)
            (destination / "runtime").mkdir(parents=True)
            (destination / "runtime/marker.py").write_text("")

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".process").symlink_to(KIT)
            lock = KIT / ".update.lock"
            lock.write_bytes(b"")
            try:
                with self.stub_export(export):
                    result = self.load(home)
            finally:
                lock.unlink()
            snapshot = result["_snapshot"]
            try:
                exported = Path(snapshot.name) / "kit"
                self.assertEqual(exported_roots, [KIT])
                self.assertEqual(result["__path__"], [str(exported / "runtime")])
                self.assertEqual(result["path_after"][0], str(exported))
                self.assertTrue((exported / "runtime/marker.py").is_file())
            finally:
                snapshot.cleanup()
            self.assertFalse(Path(snapshot.name).exists())

    @staticmethod
    def fail_export(root, destination):
        raise RuntimeError("export failed")

    def test_a_failed_export_removes_its_temporary_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".process").symlink_to(KIT)
            lock = KIT / ".update.lock"
            lock.write_bytes(b"")
            created = []
            real = tempfile.TemporaryDirectory

            def spy(*args, **kwargs):
                made = real(*args, **kwargs)
                created.append(made.name)
                return made

            try:
                with patch("tempfile.TemporaryDirectory", spy), self.stub_export(self.fail_export):
                    with self.assertRaisesRegex(RuntimeError, "export failed"):
                        self.load(home)
            finally:
                lock.unlink()
            self.assertEqual(len(created), 1)
            self.assertFalse(Path(created[0]).exists())
