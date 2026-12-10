import hashlib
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
        # A scheduled promotion rebuild reads its own branch and must find the observed train as the prior PR.
        slot = self.binding["slug"] + "/train-promotion/2026-11-20T18:30:00+00:00"
        branch = "train/2026-11-20-1330"
        body = "observed body"
        prior = dict(number=50, isDraft=True, body=body, headRefOid="c"*40)
        reply = dict(data=dict(prs=page["data"]["prs"], train=dict(pullRequests=dict(nodes=[prior]))))
        promotion = dict(branch=branch, train=dict(pr=50, head="c"*40, body=hashlib.sha256(body.encode()).hexdigest()))
        packet = assembly_inputs(self.binding, slot, selected, read=Mock(return_value=reply), promotion=promotion)
        self.assertEqual((packet["branch"], packet["promotion"], packet["prior"]["number"]), (branch, promotion["train"], 50))
        for name, changed in (("body", dict(promotion, train=dict(promotion["train"], body="0"*64))),
                              ("head", dict(promotion, train=dict(promotion["train"], head="d"*40)))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "input changed since its hosted readback"):
                assembly_inputs(self.binding, slot, selected, read=Mock(return_value=reply), promotion=changed)
        twice = dict(data=dict(prs=dict(nodes=nodes[:1]*2, pageInfo=dict(hasNextPage=False)), train=reply["data"]["train"]))
        with self.assertRaisesRegex(Refused, "duplicate PR"):
            assembly_inputs(self.binding, self.slot, selected, read=Mock(return_value=twice))

    def test_partial_hosted_inventory_cannot_publish_a_train(self):
        read = Mock(return_value=dict(errors=[dict(message="partial result")], data={}))
        with self.assertRaisesRegex(Refused, "partial GitHub"):
            assembly_inputs(self.binding, self.slot, [], read=read)
        more = lambda cursor: dict(data=dict(prs=dict(nodes=[], pageInfo=dict(hasNextPage=True, endCursor=cursor)), train={}))
        with self.assertRaisesRegex(Refused, "duplicate train read cursor"):
            assembly_inputs(self.binding, self.slot, [], read=Mock(return_value=more("same")))
        counter = iter(range(100))
        with self.assertRaisesRegex(Refused, "exceeds its configured page bound"):
            assembly_inputs(self.binding, self.slot, [], read=Mock(side_effect=lambda args: more(str(next(counter)))))

    def test_cross_project_or_unzoned_slot_never_queries_the_tracker(self):
        read = Mock()
        for slot in ("other/project/train-build/2026-11-20T17:17:00+00:00", self.slot[:-6]):
            with self.subTest(slot=slot), self.assertRaises(Refused):
                assembly_inputs(self.binding, slot, [], read=read)
        read.assert_not_called()
        promoted = self.binding["slug"] + "/train-promotion/"
        for slot, branch in ((promoted + "2026-11-20T18:31:00+00:00", "train/2026-11-20-1331"),
                             (promoted + "2026-11-20T18:30:00+00:00", "train/2026-11-20-1430")):
            with self.subTest(slot=slot), self.assertRaisesRegex(Refused, "its own scheduled train"):
                assembly_inputs(self.binding, slot, [], read=read, promotion=dict(branch=branch))
        read.assert_not_called()
