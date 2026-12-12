import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest


class ApprovedMoveTests(unittest.TestCase):
    def test_own_record_migration_keeps_the_implementation_hash_and_other_records_in_scope(self):
        diff = runpy.run_path(str(Path(__file__).resolve().parents[2] / "kit/scripts/plan_review.py"))["task_diff"]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def git(*args):
                subprocess.run(["git", "-C", root, *args], check=True, capture_output=True)
            git("init", "-qb", "main")
            legacy = root / ".process/plans/issue-1-a.json"
            current = root / ".process-records/plans/issue-1-a.json"
            legacy.parent.mkdir(parents=True)
            legacy.write_text("original record")
            implementation = root / "app.py"
            implementation.write_text("old")
            git("add", ".")
            git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "Baseline")
            git("update-ref", "refs/remotes/origin/main", "HEAD")
            implementation.write_text("in-scope edit")
            expected = diff(root, str(legacy.relative_to(root))).digest
            current.parent.mkdir(parents=True)
            legacy.rename(current)
            current.write_text("original record plus conformance")
            result = diff(root, str(current.relative_to(root)))
            self.assertEqual(result.digest, expected)
            self.assertEqual(result.paths, {"app.py"})
            implementation.write_text("different edit")
            self.assertNotEqual(diff(root, str(current.relative_to(root))).digest, expected)
            other = legacy.with_name("issue-2-b.json")
            other.touch()
            self.assertIn(str(other.relative_to(root)), diff(root, str(current.relative_to(root))).paths)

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
                (root / ".process").mkdir(exist_ok=True)
                (root / ".process/project.json").write_text(json.dumps({"review": {"approvedMovesFile": "tools/approved-path-moves.json"}}))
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
