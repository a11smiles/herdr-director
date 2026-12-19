import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime.broker_cli import RELEASE_RELOAD_EXIT, ReleaseWatch, SnapshotWatch


class ReleaseWatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.manifest = Path(folder.name) / "release-manifest.json"
        self.now = [0.0]

    def watch(self):
        return ReleaseWatch(self.manifest, clock=lambda: self.now[0], interval=5)

    def test_a_newly_installed_release_ends_the_broker_so_its_launch_agent_restarts_it(self):
        self.manifest.write_text('{"format":1,"files":{}}')
        watch = self.watch()
        self.now[0] = 6
        watch.poll()  # unchanged release: keep serving
        self.manifest.write_text('{"format":1,"files":{"runtime/x.py":{}}}')
        self.now[0] = 8
        watch.poll()  # checked only once per interval
        self.now[0] = 12
        with patch("sys.stderr"), self.assertRaises(SystemExit) as stopped:
            watch.poll()
        self.assertEqual(stopped.exception.code, RELEASE_RELOAD_EXIT)
        self.assertNotEqual(RELEASE_RELOAD_EXIT, 0)

    def test_a_checkout_without_an_installed_manifest_never_restarts(self):
        watch = self.watch()
        self.manifest.write_text("{}")
        self.now[0] = 60
        watch.poll()

    def test_a_manifest_missing_mid_install_is_not_mistaken_for_a_new_release(self):
        self.manifest.write_text("{}")
        watch = self.watch()
        self.manifest.unlink()
        self.now[0] = 60
        watch.poll()


    def test_a_broker_running_from_its_startup_snapshot_watches_the_installed_release(self):
        from kit.runtime import broker_cli
        home = Path(self.manifest.parent)
        (home / ".process").mkdir()
        installed = home / ".process" / "release-manifest.json"
        loaded = home / "loaded.json"
        loaded.write_text("one")
        installed.write_text("one")
        with patch.object(broker_cli.Path, "home", return_value=home), patch("kit.runtime._snapshot", object()):
            self.assertEqual(broker_cli.installed_manifest(loaded), installed)
        with patch("kit.runtime._snapshot", None):
            self.assertEqual(broker_cli.installed_manifest(loaded), loaded)
        with patch.object(broker_cli, "installed_manifest", return_value=installed), \
                patch.object(broker_cli, "__file__", str(home / "runtime" / "broker_cli.py")):
            (home / "release-manifest.json").write_text("one")
            watch = ReleaseWatch(clock=lambda: self.now[0], interval=5)
        self.now[0] = 6
        watch.poll()
        installed.write_text("two")
        self.now[0] = 12
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            watch.poll()



class SnapshotWatchTests(unittest.TestCase):
    """A broker that ran for nine days served on with a snapshot the system's temporary-folder cleanup had emptied:
    the folders were there, the files were gone, and every step it had not loaded yet failed."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.kit = Path(folder.name) / "0123456789abcdef-p7-00000000" / "kit"
        self.names = ["bin/process-broker", "policy/event.json", *(f"runtime/m{n}.py" for n in range(20))]
        files = {}
        for name in self.names:
            (self.kit / name).parent.mkdir(parents=True, exist_ok=True)
            (self.kit / name).write_text("the release's " + name)
            files[name] = dict(mode=0o644, sha256=hashlib.sha256((self.kit / name).read_bytes()).hexdigest())
        (self.kit / "release-manifest.json").write_text(json.dumps(dict(format=1, files=files)))
        self.now = [0.0]

    def watch(self, **options):
        return SnapshotWatch(self.kit, clock=lambda: self.now[0], interval=5, **options)

    def restart(self, watch):
        self.now[0] += 6
        with patch("sys.stderr") as err, self.assertRaises(SystemExit) as stopped:
            watch.poll()
        self.assertEqual(stopped.exception.code, RELEASE_RELOAD_EXIT)
        return "".join(str(call.args[0]) for call in err.write.call_args_list)

    def test_a_snapshot_that_lost_files_restarts_the_broker_with_one_worded_line(self):
        watch = self.watch()
        for _ in range(4):
            self.now[0] += 6
            watch.poll()  # a complete snapshot: keep serving, whichever files this check hashed
        for name in self.names[5:]:
            (self.kit / name).unlink()  # what the cleanup does: files go, their folders stay
        (self.kit / self.names[5]).parent.mkdir(exist_ok=True)
        self.now[0] += 2
        watch.poll()  # looked at once an interval
        said = self.restart(watch)
        self.assertEqual(said.count("\n"), 1)
        self.assertRegex(said, r"^Process snapshot 0123456789abcdef-p7-00000000 no longer verifies: 17 of its 22 files are "
                               r"gone, runtime/m10\.py among them; restarting the broker on a fresh snapshot\n$")

    def test_a_file_that_is_no_longer_the_releases_is_found_within_one_round_of_hashes(self):
        watch = self.watch(hashed=8)
        (self.kit / "runtime/m9.py").write_text("something else")
        for _ in range(2):
            self.now[0] += 6
            watch.poll()  # 16 of 22 files hashed: the changed one is the last by name
        self.assertIn("runtime/m9.py is no longer the file the release names", self.restart(watch))

    def test_a_checkout_or_a_snapshot_without_a_manifest_is_never_restarted(self):
        (self.kit / "release-manifest.json").unlink()
        for watch in (self.watch(), SnapshotWatch(clock=lambda: self.now[0])):
            self.now[0] += 60
            watch.poll()

if __name__ == "__main__":
    unittest.main()
