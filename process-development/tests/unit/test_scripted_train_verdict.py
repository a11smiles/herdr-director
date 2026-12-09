import unittest

from kit.runtime.train_provenance import script_verdict


class ScriptedTrainVerdictTests(unittest.TestCase):
    def test_promotion_accepts_a_passing_provenance_check_with_no_unverified_claims(self):
        self.assertTrue(script_verdict({"report": {"exit": 0, "manual": []}}))

    def test_failing_check_rejects_promotion_even_when_all_claims_are_accounted_for(self):
        self.assertFalse(script_verdict({"report": {"exit": 1, "manual": []}}))

    def test_successful_exit_cannot_promote_a_train_with_a_claim_requiring_manual_verification(self):
        self.assertFalse(script_verdict({"report": {"exit": 0, "manual": [1]}}))
