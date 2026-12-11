from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest


class TaskDiffDigestTests(unittest.TestCase):
    """Criteria 2996/4 and 2996/5: the digest a permit or Director decision names covers every byte plan-review submits."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.diff = runpy.run_path(str(Path(__file__).resolve().parents[2] / "kit/scripts/plan_review.py"))["task_diff"]
        self.git("init", "-qb", "main")
        (self.root / "a.py").write_text("base\n")
        (self.root / ".process/plans").mkdir(parents=True)
        (self.root / ".process/plans/issue-1-a.json").write_text("{}")
        self.git("add", ".")
        self.git("-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "Baseline")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.baseline = self.digest()

    def git(self, *args):
        subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True)

    def digest(self):
        return self.diff(self.root, ".process/plans/issue-1-a.json").digest

    def test_unstaged_staged_and_untracked_changes_each_change_the_digest(self):
        (self.root / "a.py").write_text("edit\n")
        unstaged = self.digest()
        self.git("add", "a.py")
        staged = self.digest()
        (self.root / "new.txt").write_text("untracked\n")
        untracked = self.digest()
        self.assertEqual(staged, unstaged)  # one diff of the work, however it is staged
        self.assertEqual(len({self.baseline, unstaged, untracked}), 3)

    def test_same_material_gives_the_same_digest_and_the_plan_record_is_excluded(self):
        (self.root / "a.py").write_text("edit\n")
        first = self.digest()
        (self.root / ".process/plans/issue-1-a.json").write_text('{"conformance":[]}')
        self.assertEqual(self.digest(), first)
