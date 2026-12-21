import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from kit.runtime import update

KIT = Path(update.__file__).resolve().parents[1]
BUNDLE = KIT.parent / "packaging" / "bundle-files.json"


def row(path):
    return {"mode": 0o644, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


class ReleasePublicSetTests(unittest.TestCase):
    def test_every_file_the_bundle_lists_is_a_public_path(self):
        if not BUNDLE.is_file():
            self.skipTest("no packaging beside the kit")
        outside = [name for name in json.loads(BUNDLE.read_text()) if not update.public_name(name)]
        self.assertEqual(outside, [], "a release file outside the public set stops every program at its start")

    def test_a_snapshot_leaves_out_a_file_outside_the_public_set_and_says_so(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve() / "root"
            (root / "runtime").mkdir(parents=True)
            (root / "runtime" / "a.py").write_text("x")
            (root / "project.json").write_text("{}")
            files = {"runtime/a.py": row(root / "runtime" / "a.py"), "project.json": row(root / "project.json")}
            (root / "release-manifest.json").write_text(json.dumps(dict(format=1, files=files)))
            said, out = [], Path(scratch).resolve() / "out"
            update._export_worker_payload(root, out, soft=True, say=said.append)
            self.assertTrue((out / "runtime" / "a.py").is_file())
            self.assertFalse((out / "project.json").exists())
            self.assertEqual(len(said), 1)
            self.assertIn("project.json", said[0])
            with self.assertRaisesRegex(ValueError, "unexpected worker payload path: project.json"):
                update._export_worker_payload(root, Path(scratch).resolve() / "out2")


if __name__ == "__main__":
    unittest.main()
