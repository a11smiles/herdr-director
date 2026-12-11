import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.promotion_baseline import isolate_matrix_failure


class TrainPrefixRecoveryTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.storage = Path(scratch.name)
        self.train = {"base": "a"*40, "head": "c"*40, "pr": 91}
        self.first = {"issue": 412, "pr": 442, "head": "e"*40}
        self.last = {"issue": 413, "pr": 440, "head": "f"*40}
        self.record = dict(self.train, included=[self.first, self.last])
        self.measure = Mock(side_effect=AssertionError("an additional build was dispatched"))

    def isolate(self, rows, **changes):
        baseline = {"rows": rows, "defaultEvidence": "default-pass"}
        saved = save_bytes(self.storage, json.dumps(baseline).encode())
        prepared = dict(baseline={"evidence": saved}, matrix={"evidence": "published-failure"},
                        matrixBisectEstimate="recorded", **changes)
        return isolate_matrix_failure({}, "checkout", self.train, "image", prepared,
                                      lambda *_: self.record, self.storage, self.measure)

    def test_resuming_a_bisection_reuses_the_passing_prefix_and_identifies_only_the_next_member(self):
        with patch("kit.runtime.promotion_baseline.train_prefixes",
                   return_value=[self.train["base"], "b"*40, self.train["head"]]):
            result = self.isolate([{"id": "schema", "verdict": "NEW", "tests": ["schema.test"]}],
                                  matrixProbes={"1": {"passed": True, "evidence": "first-pass"}})
        self.assertEqual(result["next"], "drop-matrix-failure")
        self.assertEqual(result["matrixDrop"], dict(self.last, row="schema", test="schema.test",
                                                   passing="first-pass", failing="published-failure"))
        self.measure.assert_not_called()

    def test_a_failure_shared_with_the_default_or_a_changed_train_head_has_no_member_to_drop(self):
        rows = [{"id": "schema", "verdict": "BASELINE", "tests": ["schema.test"]}]
        result = self.isolate(rows)
        self.assertEqual(result["next"], "reconcile-matrix-evidence")
        self.assertEqual(result["unsettled"], rows)
        self.assertNotIn("matrixDrop", result)
        # a changed train head refuses to attribute the previous build to a member
        self.record["head"] = "d"*40
        with self.assertRaisesRegex(Refused, "differs from the published train"):
            self.isolate([{"id": "schema", "verdict": "TRAIN-ONLY", "tests": ["schema.test"]}])
