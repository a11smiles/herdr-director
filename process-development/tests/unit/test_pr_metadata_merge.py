import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.metadata_correction import merge_correction


class PullMetadataMergeTests(unittest.TestCase):
    before = '<!-- pr-metadata:\n{"assessments":{"risk":{"level":"R0"}}}\n-->'
    after = '<!-- pr-metadata:\n{"assessments":{"risk":{"level":"R1"}}}\n-->'

    def test_measured_correction_preserves_the_owners_independent_narrative(self):
        original = "Original intent\n" + self.before
        current = original + "\nOwner reviewed the deployment plan."
        corrected = original.replace(self.before, self.after)
        result = merge_correction(current, original, corrected)
        self.assertEqual(result, "Original intent\n" + self.after + "\nOwner reviewed the deployment plan.")

    def test_retry_preserves_later_notes_when_the_measured_correction_already_landed(self):
        current = self.after + "\nQA confirmed the current revision."
        self.assertEqual(merge_correction(current, self.before, self.after), current)

    def test_a_later_risk_assessment_cannot_be_overwritten_by_an_older_correction(self):
        current = self.before.replace("R0", "R2")
        with self.assertRaisesRegex(Refused, "another writer"):
            merge_correction(current, self.before, self.after)
