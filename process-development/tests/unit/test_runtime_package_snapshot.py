import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kit.runtime as runtime_package

SOURCE = Path(runtime_package.__file__)


class RuntimeSnapshotTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.installed = self.home / ".process"
        (self.installed / "runtime").mkdir(parents=True)
        self.addCleanup(lambda: setattr(sys, "path", saved_path))
        saved_path = list(sys.path)

    def load(self, *, home=None):
        """Execute the package initializer as if it were installed at <home>/.process/runtime/__init__.py."""
        namespace = {"__file__": str(self.installed / "runtime/__init__.py"), "__name__": "installed_runtime"}
        with patch.dict(os.environ, {"HOME": str(home or self.home)}):
            exec(compile(SOURCE.read_text(), str(SOURCE), "exec"), namespace)
        return namespace

    def export(self, body):
        (self.installed / "runtime/update.py").write_text(body)

    def test_a_runtime_outside_the_home_install_keeps_importing_its_own_files(self):
        self.export("def _export_worker_payload(root, destination):\n    raise AssertionError('not installed')\n")
        for label, namespace in (("another install location", self.load()), ("another home", self.load(home=self.home / "elsewhere"))):
            with self.subTest(label):
                self.assertIsNone(namespace["_snapshot"])
                self.assertNotIn("__path__", namespace)

    def test_an_installed_release_is_exported_once_and_imported_from_that_private_snapshot(self):
        (self.installed / ".update.lock").write_bytes(b"")
        self.export("def _export_worker_payload(root, destination):\n"
                    "    (destination / 'runtime').mkdir(parents=True)\n"
                    "    (destination / 'runtime/marker.py').write_text(str(root))\n")
        namespace = self.load()
        snapshot = namespace["_snapshot"]
        self.addCleanup(snapshot.cleanup)
        kit = Path(snapshot.name) / "kit"
        self.assertEqual(namespace["__path__"], [str(kit / "runtime")])
        self.assertEqual(sys.path[0], str(kit))
        self.assertEqual((kit / "runtime/marker.py").read_text(), str(self.installed))

    def test_a_failed_export_removes_its_temporary_snapshot_and_stops_the_import(self):
        (self.installed / ".update.lock").write_bytes(b"")
        record = self.home / "destination"
        self.export("from pathlib import Path\n"
                    "def _export_worker_payload(root, destination):\n"
                    f"    Path({str(record)!r}).write_text(str(destination))\n"
                    "    raise OSError('export failed')\n")
        before = sys.path[:]
        with self.assertRaisesRegex(OSError, "export failed"):
            self.load()
        destination = Path(record.read_text())
        self.assertFalse(destination.parent.exists())
        self.assertEqual(sys.path, before)
