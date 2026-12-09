"""A manual request or scheduled tick must not duplicate a live automation."""
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


START = runpy.run_path(str(Path(__file__).resolve().parents[2]/"director/bin/director-automation"))["start"]


class AutomationOverlapTests(unittest.TestCase):
    def test_repeated_requests_share_one_skip_record_while_the_same_run_remains_live(self):
        runs = [{"id": "earlier", "state": "live"}]
        launch = Mock(side_effect=AssertionError("overlapping run launched a terminal"))
        save = Mock()
        with patch.dict(START.__globals__, load_runs=lambda _: runs, archive_one=Mock(),
                        now_ms=Mock(side_effect=[100, 101, 130]), save_runs=save, hc=launch):
            self.assertIsNone(START({"id":"weekly"}, {"terminal":"t1"}, manual=True))
            self.assertIsNone(START({"id":"weekly"}, {"terminal":"t1"}))
        self.assertEqual(runs, [{"id":"skip-100","state":"skipped","at":130,"count":2,"manual":True},
                                {"id":"earlier","state":"live"}])
        self.assertEqual(save.call_count, 2)
        launch.assert_not_called()


class AutomationCheckoutRetentionTests(unittest.TestCase):
    def test_archive_preserves_uncommitted_and_committed_work_and_releases_an_untouched_checkout(self):
        changed = START.__globals__["worktree_changed"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(["git","-C",tmp,"-c","user.name=Fixture",
                    "-c","user.email=fixture@example.invalid","-c","commit.gpgSign=false",*args],text=True).strip()
            git("init","--quiet")
            git("commit","--allow-empty","-qm","base")
            run = {"worktree":tmp,"base":git("rev-parse","HEAD")}
            self.assertFalse(changed(run))
            (root/"worker-result").write_text("result")
            self.assertTrue(changed(run))
            git("add","worker-result")
            git("commit","-qm","work")
            self.assertTrue(changed(run))


if __name__ == "__main__":
    unittest.main()
