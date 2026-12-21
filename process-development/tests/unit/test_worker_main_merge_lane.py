"""Task #345 of project glory could not deliver the merge of main its brief asked for: `settle approved` refused main's own merge
commits (no Lane line) because the lane check read every commit since the grant's base. Commits of refs/process/main are main's."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

WORKER = Path(__file__).resolve().parents[3] / ".process" / "bin" / "process-worker"


@unittest.skipUnless(shutil.which("node") and shutil.which("git"), "node and git are needed")
class MainMergeLaneTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo, self.grant, self.out = (self.root / name for name in ("w", "g", "o"))
        for path in (self.repo, self.grant, self.out):
            path.mkdir()
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="n", GIT_AUTHOR_EMAIL="a@b",
                   GIT_COMMITTER_NAME="n", GIT_COMMITTER_EMAIL="a@b")
        self.env = env
        self.git("init", "-q", ".")
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "-b", "mainline")
        self.git("commit", "-q", "--allow-empty", "-m", "a commit of main with no lane line")
        self.git("update-ref", "refs/process/main", "HEAD")
        self.git("checkout", "-q", "-b", "task", self.base)
        (self.grant / "base").write_text(self.base + "\n")
        (self.grant / "commit-lane").write_text("Standard")
        (self.grant / "assignment.json").write_text('{"schema":1,"project":"p","epoch":1,"issue":1,"stage":"development","cause":"c"}')

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def settle(self):
        run = subprocess.run(["node", str(WORKER), "settle", "approved"], cwd=self.repo, capture_output=True, text=True,
                             env=dict(self.env, PROCESS_WORKER_GRANT=str(self.grant), PROCESS_WORKER_OUTBOX=str(self.out)))
        return run.stdout + run.stderr

    def test_a_merge_of_main_is_not_refused_for_the_lane_lines_main_itself_lacks(self):
        self.git("commit", "-q", "--allow-empty", "-m", "own\n\nLane: Standard\nRefs #1")
        self.git("merge", "-q", "--no-edit", "-m", "merge main\n\nLane: Standard\nRefs #1", "refs/process/main")
        self.assertNotIn("exactly one Lane", self.settle())

    def test_a_commit_of_the_task_without_its_lane_is_still_refused(self):
        self.git("commit", "-q", "--allow-empty", "-m", "own with no lane")
        self.git("merge", "-q", "--no-edit", "-m", "merge main\n\nLane: Standard", "refs/process/main")
        self.assertIn("exactly one Lane", self.settle())
