"""A landed Task's worktree is removed, and nothing else is, in a real temporary git repository."""
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

from kit.runtime import landed_worktrees


def run(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class LandedWorktreeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.checkout = self.top / "proj"
        self.checkout.mkdir()
        run("init", "-q", "-b", "main", cwd=self.checkout)
        (self.checkout / "a.txt").write_text("a")
        run("add", "a.txt", cwd=self.checkout)
        run("commit", "-q", "-m", "first", cwd=self.checkout)
        self.root = self.top / "proj-worktrees"
        self.root.mkdir()
        self.heads = {}
        landed_worktrees.SAID.clear()

    def tree(self, number, *, place=None, commit=True):
        path = (place or self.root) / f"issue-{number}"
        run("worktree", "add", "-q", "-b", f"issue-{number}-work", str(path), cwd=self.checkout)
        if commit:
            (path / f"f{number}.txt").write_text("x")
            run("add", ".", cwd=path)
            run("commit", "-q", "-m", f"work {number}", cwd=path)
        self.heads[number] = run("rev-parse", "HEAD", cwd=path)
        return path

    def state(self, *landed, working=()):
        return dict(landedTasks={str(n): dict(head=self.heads[n], tip=self.heads[n], status="Done") for n in landed},
                    tasks={str(n): dict(stage="development", active=None) for n in working})

    def sweep(self, state, **options):
        lines = []
        removed = landed_worktrees.sweep(self.checkout, state, out=lines.append, **options)
        return removed, lines

    def test_a_landed_clean_merged_worktree_is_removed_with_one_line_and_the_others_stay(self):
        landed, dirty, unmerged, working = self.tree(1), self.tree(2), self.tree(3), self.tree(4)
        (dirty / "scratch.txt").write_text("unsaved")
        (unmerged / "more.txt").write_text("y")
        run("add", ".", cwd=unmerged)
        run("commit", "-q", "-m", "after the merge", cwd=unmerged)
        state = self.state(1, 2, 3, working=[4])
        state["landedTasks"]["3"]["head"] = state["landedTasks"]["3"]["tip"] = "0" * 40
        removed, lines = self.sweep(state)
        self.assertEqual(removed, [1])
        self.assertFalse(landed.exists())
        self.assertTrue(all(path.exists() for path in (dirty, unmerged, working)))
        self.assertEqual(len([line for line in lines if line.startswith("Removed")]), 1)
        self.assertTrue(any("uncommitted work" in line for line in lines) and any("not what was merged" in line for line in lines))
        again, more = self.sweep(state)
        self.assertEqual((again, more), ([], []), "what was left is said once, and the next pass is quiet")

    def test_nothing_outside_the_worktree_root_and_no_task_still_in_progress_is_touched(self):
        elsewhere = self.top / "elsewhere"
        elsewhere.mkdir()
        outside, working = self.tree(5, place=elsewhere), self.tree(6)
        state = self.state(5, 6, working=[6])
        state["tasks"]["6"]["active"] = "turn"
        self.assertEqual(self.sweep(state)[0], [])
        self.assertTrue(outside.exists() and working.exists())

    def test_the_pass_is_bounded(self):
        for number in range(10, 16):
            self.tree(number)
        removed, lines = self.sweep(self.state(*range(10, 16)), limit=2)
        self.assertEqual(len(removed), 2)
        self.assertEqual(len(lines), 2)


class SchedulerTests(LandedWorktreeTests):
    def test_the_channel_sweeps_every_ten_minutes_off_its_own_thread(self):
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        from kit.runtime.director_channel import DirectorChannel
        path = self.tree(7)
        state = self.state(7)
        channel = SimpleNamespace(cfg=dict(worktree=str(self.checkout)), store=SimpleNamespace(read=lambda: (0, state)),
                                  pool=ThreadPoolExecutor(1))
        self.addCleanup(channel.pool.shutdown)
        DirectorChannel.sweep_worktrees(channel, 1000)
        channel.worktree_future.result()
        self.assertFalse(path.exists())
        again = self.tree(8)
        state["landedTasks"]["8"] = dict(head=self.heads[8], tip=self.heads[8])
        DirectorChannel.sweep_worktrees(channel, 1100)
        self.assertTrue(again.exists(), "not before ten minutes have passed")
        DirectorChannel.sweep_worktrees(channel, 1000 + 601)
        channel.worktree_future.result()
        self.assertFalse(again.exists())
