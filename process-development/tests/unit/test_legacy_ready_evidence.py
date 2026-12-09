import unittest

from kit.runtime.train_candidates import legacy_ready


class LegacyReadyEvidenceTests(unittest.TestCase):
    head = "a" * 40
    updated = "2026-12-09T13:00:00-05:00"

    def pull(self, **commit):
        return {"headRefOid": self.head, "commits": {"nodes": [{"commit": commit}]}}

    def test_previous_head_timestamp_cannot_authorize_the_current_head(self):
        pull = self.pull(oid="b" * 40, committedDate="2026-12-09T17:59:59Z")
        self.assertFalse(legacy_ready(pull, self.updated))

    def test_unverifiable_commit_timestamp_cannot_authorize_train_entry(self):
        for stamp in (None, "unknown", "2026-12-09T17:59:59"):
            with self.subTest(stamp=stamp):
                self.assertFalse(legacy_ready(self.pull(oid=self.head, committedDate=stamp), self.updated))

    def test_missing_commit_date_has_the_same_ineligible_result_as_a_null_date(self):
        self.assertFalse(legacy_ready(self.pull(oid=self.head), self.updated))
