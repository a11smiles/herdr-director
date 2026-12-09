import unittest
from copy import deepcopy

from kit.runtime.train_report import report_confirmed


class PublishedTrainProofTests(unittest.TestCase):
    def setUp(self):
        self.packet = dict(pr=77, head="a"*40, branch="train/fixture", candidates=["#71"],
                           report=dict(exit=0, manual=[1], claims=[dict(id="source", text="CI passed")],
                                       counts=dict(VERIFIED=1, FAILED=0, UNVERIFIABLE=0)))

    def test_rechecking_the_published_train_confirms_the_same_evidence(self):
        self.assertTrue(report_confirmed(self.packet, deepcopy(self.packet)))

    def test_changed_manual_claim_requires_a_new_assessment_even_if_totals_match(self):
        published = deepcopy(self.packet)
        published["report"]["claims"][0]["text"] = "QA approved"
        self.assertFalse(report_confirmed(self.packet, published))

    def test_failed_final_checker_prevents_confirmation(self):
        published = deepcopy(self.packet)
        published["report"]["exit"] = 1
        self.assertFalse(report_confirmed(self.packet, published))
