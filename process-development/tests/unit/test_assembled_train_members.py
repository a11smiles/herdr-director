import json
import unittest

from kit.runtime import assembly_worker
from kit.runtime.dispatch import Refused


class AssembledTrainMemberTests(unittest.TestCase):
    candidates = [{"pr": 11, "head": "a" * 40}, {"pr": 12, "head": "b" * 40}]

    def test_the_record_keeps_only_verified_members_in_selected_order_once_each(self):
        assembly_worker.verify_members(self.candidates, [self.candidates[1]])  # a rejected member may be absent
        refused = [
            [{"pr": 99, "head": "b" * 40}],  # another PR
            [{"pr": 11, "head": "c" * 40}],  # an unverified head
            [self.candidates[0], self.candidates[0]],  # a PR twice
            list(reversed(self.candidates)),  # not the selected order
        ]
        for sequence in refused:
            with self.subTest(sequence=sequence), self.assertRaises(Refused):
                assembly_worker.verify_members(self.candidates, sequence)


class PriorTrainOrderTests(unittest.TestCase):
    def setUp(self):
        self.older = {"pr": 11, "head": "a"*40}
        self.newer = {"pr": 12, "head": "b"*40}
        self.branch, self.base, self.tip = "train/slot", "c"*40, "d"*40
        member = dict(self.newer, issue=2, added_at="2026-12-09T12:00:00Z", added_by_run="build",
                      resolutions=[], exemption=None)
        record = dict(train=self.branch, base=self.base, head=self.tip, included=[member],
                      dropped=[], runs=[], matrix=None)
        self.packet = dict(branch=self.branch, prs=[self.older,self.newer],
                           prior=dict(number=13, body="<!-- train-record v1\n"+json.dumps(record)+"\n-->"),
                           pages=[dict(data=dict(prs=dict(nodes=[dict(number=12,headRefOid=self.newer["head"])])))])

    def test_older_newly_ready_pr_follows_the_member_already_on_the_train(self):
        for base in (self.base, "e"*40):
            with self.subTest(base=base):
                expected = assembly_worker.receipt_candidates(self.packet,base,self.tip)
                assembly_worker.verify_members(expected, [self.newer,self.older])
                with self.assertRaises(Refused):
                    assembly_worker.verify_members(expected, [self.older,self.newer])

    def test_changed_member_head_rebuilds_in_candidate_order(self):
        self.newer["head"] = "f"*40
        self.packet["pages"][0]["data"]["prs"]["nodes"][0]["headRefOid"] = self.newer["head"]
        expected = assembly_worker.receipt_candidates(self.packet,self.base,self.tip)
        self.assertEqual(expected, [self.older,self.newer])

    def test_an_invalid_prior_record_cannot_reorder_the_first_build(self):
        self.packet["prior"]["body"] = "No valid train record."
        expected = assembly_worker.receipt_candidates(self.packet,self.base,self.tip)
        self.assertEqual(expected, [self.older,self.newer])
