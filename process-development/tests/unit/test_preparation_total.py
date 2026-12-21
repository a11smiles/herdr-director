"""One Requirement or Task whose measurement raises anything (a TypeError or JSON error from a malformed record, a
timed-out subprocess) is reported as an evidence gap; it never aborts the preparation of the rest of the iteration."""
import runtime_loaded  # noqa: F401
import subprocess
import unittest
from unittest.mock import Mock, patch

import test_preparation as base
from kit.runtime.preparation import preparation_reviews
from test_effects import MemoryStore


class TotalTests(unittest.TestCase):
    setUp = base.PreparationInventoryTests.setUp
    read = base.PreparationInventoryTests.read

    def run_with(self, error):
        db = MemoryStore()
        db.state.update(project="o/r", owner=dict(machine="m", terminal="t1"))
        self.binding["root"] = "checkout"
        ready = Mock(side_effect=lambda _, n: dict(issue=n, ready=True, gaps=[]))
        with patch("kit.runtime.preparation.open_work", return_value=("revision", [])), \
                patch("kit.runtime.feature_review.feature_packet", return_value=dict(feature=1)), \
                patch("kit.runtime.preparation.preparation_task", side_effect=lambda b, s, n, **kw: dict(task=n)):
            return preparation_reviews(dict(machine="m"), db, self.binding, "MVP1", lambda: True, Mock(), read=self.read,
                                       assess=Mock(side_effect=error), review=Mock(side_effect=error), ready=ready,
                                       feature_review=Mock(return_value=dict(feature=1, next="x")),
                                       ownership=Mock(side_effect=error))

    def test_a_malformed_record_is_an_evidence_gap_not_an_abort(self):
        for error in (TypeError("record"), subprocess.TimeoutExpired("gh", 1), KeyError("k")):
            with self.subTest(error=type(error).__name__):
                result = self.run_with(error)
                self.assertTrue(result["evidenceGaps"])


if __name__ == "__main__":
    unittest.main()
