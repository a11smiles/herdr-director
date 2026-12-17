import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime.broker_cli import RELEASE_RELOAD_EXIT, ReleaseWatch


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


if __name__ == "__main__":
    unittest.main()
