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
        self.export("def _export_worker_payload(root, destination, **options):\n    raise AssertionError('not installed')\n")
        for label, namespace in (("another install location", self.load()), ("another home", self.load(home=self.home / "elsewhere"))):
            with self.subTest(label):
                self.assertIsNone(namespace["_snapshot"])
                self.assertNotIn("__path__", namespace)

    def test_an_installed_release_is_exported_once_and_imported_from_that_private_snapshot(self):
        (self.installed / ".update.lock").write_bytes(b"")
        self.export("def _export_worker_payload(root, destination, **options):\n"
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
                    "def _export_worker_payload(root, destination, **options):\n"
                    f"    Path({str(record)!r}).write_text(str(destination))\n"
                    "    raise OSError('export failed')\n")
        before = sys.path[:]
        with self.assertRaisesRegex(OSError, "export failed"):
            self.load()
        destination = Path(record.read_text())
        self.assertFalse(destination.parent.exists())
        self.assertEqual(sys.path, before)


class RunningOnASnapshotThatLosesFiles(unittest.TestCase):
    """The whole route in one real process: an installed kit, the snapshot its entry point makes, and the watch the
    serving broker polls, with the snapshot's files deleted under it the way the system's cleanup deletes them."""

    def test_a_process_whose_snapshot_files_are_deleted_under_it_leaves_for_a_restart(self):
        import hashlib, json, shutil, subprocess
        kit = SOURCE.parents[1]
        public = ("adapters", "bin", "definitions", "guide", "policy", "roles", "runtime", "scripts", "skills", "templates",
                  "workflows", "pr-metadata-rubric.md", "security-review.md", "config.json")
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch).resolve() / "home"
            installed = home / ".process"
            installed.mkdir(parents=True)
            files = {}
            for name in public:
                if (kit / name).is_dir():
                    shutil.copytree(kit / name, installed / name, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
                elif (kit / name).is_file():
                    shutil.copy2(kit / name, installed / name)
            for path in sorted(installed.rglob("*")):
                if path.is_file():
                    path.chmod(0o755 if os.access(path, os.X_OK) else 0o644)
                    files[path.relative_to(installed).as_posix()] = dict(mode=path.stat().st_mode & 0o777,
                                                                         sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            (installed / "release-manifest.json").write_text(json.dumps(dict(format=1, files=files)))
            (installed / ".update.lock").write_bytes(b"")
            driver = (
                "import sys, os\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, str(Path.home() / '.process'))\n"
                "import runtime\n"
                "from runtime.broker_cli import SnapshotWatch\n"
                "made = Path(runtime._snapshot.name)\n"
                "print(made, flush=True)\n"
                "now = [0.0]\n"
                "watch = SnapshotWatch(clock=lambda: now[0])\n"
                "now[0] = 10; watch.poll()\n"
                "from runtime import referral\n"
                "print('loaded-from-snapshot', str(made) in referral.__file__, flush=True)\n"
                "for path in sorted((made / 'kit').rglob('*')):\n"
                "    if path.is_file() and path.name not in ('process-broker', 'release-manifest.json'):\n"
                "        path.unlink()\n"
                "now[0] = 20; watch.poll()\n"
                "print('still serving', flush=True)\n")
            done = subprocess.run([sys.executable, "-B", "-c", driver], capture_output=True, text=True, timeout=300, cwd=scratch,
                                  env=dict(PATH=os.environ["PATH"], HOME=str(home), TMPDIR=scratch, PYTHONDONTWRITEBYTECODE="1"))
            lines = done.stdout.splitlines()
            self.assertEqual(done.returncode, 75, done.stderr[-2000:])
            made = Path(lines[0])
            self.assertEqual(made.parent, installed / "state/snapshots")
            self.assertEqual(lines[1:], ["loaded-from-snapshot True"])
            self.assertRegex(done.stderr, rf"Process snapshot {made.name} no longer verifies: {len(files) - 1} of its {len(files)} "
                                          r"files are gone, \S+ among them; restarting the broker on a fresh snapshot\n$")
            # Nothing of it was made in a temporary folder, and the process took its snapshot with it on the way out.
            self.assertEqual([entry.name for entry in Path(scratch).iterdir() if entry.name.startswith("herdr-runtime-")], [])
            self.assertFalse(made.exists())
