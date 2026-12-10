from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


class TrainDropNoticeTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[2] / "kit/scripts/train-publish.py"
        publisher = runpy.run_path(str(path))["Run"]
        cfg = SimpleNamespace(slug="org/project",owner="org",number=4,drop="Not Ready",
                              messages={"conflict":"Conflict in {files} against PR #{against_pr}."})
        self.run = publisher(cfg, None)
        self.run.record = {"train":"train/test"}
        self.run.promotion_drops = {}
        self.run.gh = Mock()
        self.run.put = Mock(return_value="comment.md")
        self.run.step = Mock()
        self.run.status_write = Mock()
        self.item = dict(id="item-413", project=dict(number=4,owner={"login":"org"}),fieldValueByName=dict(name="Ready"))
        self.issue = dict(number=413,repository=dict(nameWithOwner="org/project"),
                          projectItems={"nodes":[self.item]},comments={"nodes":[]})
        self.closing = {440:dict(total=1,issues=[self.issue])}
        self.drop = dict(pr=440,head="c"*40,files=["model.md"],reason="conflict",against_pr=439)

    def test_conflicting_pr_comments_on_its_issue_then_marks_it_not_ready(self):
        self.run.drop_one(self.drop,self.closing,"board","status",{})
        self.assertIn("Conflict in model.md against PR #439.",self.run.put.call_args.args[1])
        self.run.gh.assert_called_once_with("issue","comment","413","-R","org/project","--body-file","comment.md",parse=False)
        self.run.status_write.write_status.assert_called_once_with(self.run.gh,"board","item-413","status","Not Ready")
        self.assertEqual(self.run.details[0]["result"],"commented")

    def test_acknowledged_drop_is_idempotent_and_preserves_a_later_owner_status(self):
        marker = f'<!-- train-drop train=train/test pr=440 head={self.drop["head"]} -->'
        self.issue["comments"]["nodes"] = [dict(body=marker)]
        for status,outcome in (("Not Ready","already done"),("Done","marker, other status")):
            self.item["fieldValueByName"]["name"] = status
            self.run.drop_one(self.drop,self.closing,"board","status",{})
            self.assertEqual(self.run.details[-1]["result"],outcome)
        self.run.gh.assert_not_called()
        self.run.status_write.write_status.assert_not_called()

    def test_build_drop_without_check_evidence_never_changes_the_tracker(self):
        self.drop.update(reason="build",files=[])
        self.run.drop_one(self.drop,self.closing,"board","status",{})
        self.assertEqual(self.run.details[0]["result"],"no evidence")
        self.run.gh.assert_not_called()
        self.run.status_write.write_status.assert_not_called()
