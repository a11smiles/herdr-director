import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest


class ApprovedMoveTests(unittest.TestCase):
    def test_scope_uses_one_unambiguous_move_in_the_committed_project(self):
        api = runpy.run_path(str(Path(__file__).resolve().parents[2] / "kit/scripts/plan_review.py"))
        old = ".process/project/check_runtime.py"
        new = "tools/check_runtime.py"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def git(*args):
                subprocess.run(["git", "-C", root, *args], check=True, capture_output=True)
            git("init", "-q", "-b", "main")
            (root / "tools").mkdir()
            (root / new).touch()
            (root / "tools/unrelated.py").touch()
            manifest = root / "tools/approved-path-moves.json"
            def commit(moves):
                manifest.write_text(json.dumps({"moves": moves}))
                git("add", ".")
                git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "Move inventory")
                git("update-ref", "refs/remotes/origin/main", "HEAD")
            commit({old: new})
            # A worker's uncommitted manifest cannot extend a previously approved scope.
            manifest.write_text(json.dumps({"moves": {old: "tools/unrelated.py"}}))
            self.assertEqual(api["relocated_scope"](root, {old}), {new})
            commit({old: new, ".process/project/other.py": new})
            with self.assertRaisesRegex(api["Refused"], "ambiguous"):
                api["relocated_scope"](root, {old})
