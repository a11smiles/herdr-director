from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


class TrainMemberVerificationTests(unittest.TestCase):
    def setUp(self):
        script = Path(__file__).resolve().parents[2] / "kit/scripts/train-promote.py"
        self.native = runpy.run_path(str(script))
        self.head = "a"*40
        self.merge = "b"*40
        self.record = dict(included=[dict(pr=44, head=self.head)])
        self.hosted = dict(t=dict(merged=True, mergeCommit=dict(oid=self.merge)),
                           p0=dict(merged=True, headRefOid=self.head))
        self.run_data = Mock(number=50, config=SimpleNamespace(branch="main"))
        self.run_data.tools.set_status.Failure = RuntimeError
        self.run_data.graphql.return_value = dict(repository=self.hosted)
        self.run_data.git.side_effect = lambda *args: self.merge if args[0]=="rev-parse" else ""

    def test_verified_member_records_the_observed_train_merge_commit(self):
        reasons, commit = self.native["verify"](self.run_data,self.record)
        self.assertEqual((reasons, commit, self.run_data.verified_merge), ({44:None},self.merge,self.merge))
        self.run_data.git.assert_any_call("merge-base","--is-ancestor",self.head,"origin/main")
        self.run_data.finished.assert_called_once_with("verify #44 on main")

    def test_unmerged_train_cannot_mark_any_member_verified(self):
        self.hosted["t"].update(merged=False, mergeCommit=None)
        with self.assertRaisesRegex(RuntimeError, "isn't merged on GitHub"):
            self.native["verify"](self.run_data,self.record)
        self.run_data.finished.assert_not_called()

    def test_member_head_must_be_on_main_and_match_the_hosted_merge(self):
        self.hosted["p0"]["headRefOid"] = "c"*40
        reasons, _ = self.native["verify"](self.run_data,self.record)
        self.assertEqual(reasons,{44:"github"})
        self.hosted["p0"]["headRefOid"] = self.head
        def git(*args):
            if args[0]=="merge-base":
                raise self.native["GitFailure"]("git merge-base (exit 1)")
            return self.merge
        self.run_data.git.side_effect = git
        reasons, _ = self.native["verify"](self.run_data,self.record)
        self.assertEqual(reasons,{44:"branch"})
        self.run_data.finished.assert_not_called()
