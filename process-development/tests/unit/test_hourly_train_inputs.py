from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock

from kit.runtime.assembly_source import assembly_inputs
from kit.runtime.dispatch import Refused


class HourlyTrainInputsTests(unittest.TestCase):
    def setUp(self):
        fixture = Path(__file__).resolve().parents[1] / "carried/scripts/tests/run_train_assemble.py"
        self.fx = runpy.run_path(str(fixture))
        policy = self.fx["project_with"]()
        self.binding = dict(slug=policy["repository"]["slug"], project=policy)
        self.slot = self.binding["slug"] + "/train-build/2026-11-20T17:17:00+00:00"

    def test_hourly_inventory_includes_only_selected_issue_and_revision(self):
        head = "a"*40
        newer = "b"*40
        def node(pr, revision, issues):
            return self.fx["node"](pr, revision, self.fx["created"](pr), issues=[
                self.fx["issue"](issue, comments=[self.fx["marker"](revision)]) for issue in issues])
        nodes = [node(7, head, [19,20]), node(8, newer, [21]), node(9, head, [22])]
        page = dict(data=dict(prs=dict(nodes=nodes, pageInfo=dict(hasNextPage=False)),
                              train=dict(pullRequests=dict(nodes=[]))))
        selected = [dict(pr=7, head=head, issues=[19]), dict(pr=8, head=head, issues=[21])]
        packet = assembly_inputs(self.binding, self.slot, selected, read=Mock(return_value=page))
        self.assertEqual(packet["prs"], [dict(pr=7, head=head)])
        accepted = packet["pages"][0]["data"]["prs"]["nodes"]
        self.assertEqual([[issue["number"] for issue in pr["closingIssuesReferences"]["nodes"]] for pr in accepted], [[19]])

    def test_partial_hosted_inventory_cannot_publish_a_train(self):
        read = Mock(return_value=dict(errors=[dict(message="partial result")], data={}))
        with self.assertRaisesRegex(Refused, "partial GitHub"):
            assembly_inputs(self.binding, self.slot, [], read=read)

    def test_cross_project_or_unzoned_slot_never_queries_the_tracker(self):
        read = Mock()
        for slot in ("other/project/train-build/2026-11-20T17:17:00+00:00", self.slot[:-6]):
            with self.subTest(slot=slot), self.assertRaises(Refused):
                assembly_inputs(self.binding, slot, [], read=read)
        read.assert_not_called()
