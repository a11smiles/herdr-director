"""The release helper lives in this repository (process-development/release_snapshot.py) and reproduces the committed manifest."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "process-development/release_snapshot.py"


def helper():
    spec = importlib.util.spec_from_file_location("release_snapshot", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReleaseSnapshotTests(unittest.TestCase):
    def test_committed_manifest_is_what_the_repository_helper_computes(self):
        release = helper()
        bundle = ROOT / "director/.process"
        files = release.entries(bundle)
        files.pop("release-manifest.json")
        self.assertEqual(release.manifest(files), (bundle / "release-manifest.json").read_bytes())

    def test_entries_reject_links_and_modes_follow_the_execute_bit(self):
        release = helper()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").write_text("a")
            (root / "b").write_text("b")
            os.chmod(root / "b", 0o755)
            self.assertEqual({k: v["mode"] for k, v in release.entries(root).items()}, {"a": 0o644, "b": 0o755})
            (root / "link").symlink_to(root / "a")
            with self.assertRaises(ValueError):
                release.entries(root)

    def test_vetting_reports_never_default_inside_the_harness(self):
        release = helper()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "harness"
            root.mkdir()
            saved = os.environ.pop("PROCESS_VETTING_DIR", None)
            try:
                self.assertEqual(release.vetting_dir(root), Path(tmp).resolve() / "vetting")
                (root / ".harness-origin").write_text(str(ROOT) + "\n")
                self.assertEqual(release.vetting_dir(root), ROOT / "process-development/vetting")
                os.environ["PROCESS_VETTING_DIR"] = tmp
                self.assertEqual(release.vetting_dir(root), Path(tmp).resolve())
            finally:
                os.environ.pop("PROCESS_VETTING_DIR", None)
                if saved is not None:
                    os.environ["PROCESS_VETTING_DIR"] = saved


if __name__ == "__main__":
    unittest.main()
