"""promotion_baseline.isolate_matrix_failure: measuring one prefix of the train for a failing row's test."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import promotion_baseline as pb
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes

BASE, MID, HEAD = "a" * 40, "b" * 40, "c" * 40
FAILURE = b'<testsuite><testcase classname="Queue" name="drains"><failure/></testcase></testsuite>'


class MatrixProbeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.storage = Path(folder.name)
        self.train = dict(pr=17, base=BASE, head=HEAD)
        self.first, self.last = dict(issue=1, pr=21, head="1" * 40), dict(issue=2, pr=22, head="2" * 40)
        self.record = dict(self.train, included=[self.first, self.last, dict(issue=3, pr=23, head="3" * 40)])
        row = dict(id="unit", failures=dict(parser="junit", path="reports/unit.xml"))
        project = dict(repository=dict(slug="o/r", defaultBranch="main"), matrix=[row],
                       baselineCompare=dict(qaMatrix="tools/matrix", bugLabel="bug"), labels=dict(type=["bug"]))
        for target in ("check_output",):
            patcher = patch.object(pb.subprocess, target, return_value=json.dumps(project).encode())
            patcher.start()
            self.addCleanup(patcher.stop)
        prefixes = patch.object(pb, "train_prefixes", return_value=[BASE, MID, "d" * 40, HEAD])
        prefixes.start()
        self.addCleanup(prefixes.stop)
        self.measure = Mock()

    def observed(self, outcome, head=MID, **changes):
        files = {"evidence.md": save_bytes(self.storage, b"evidence")}
        if outcome == "FAIL":
            files["reports/unit.xml"] = save_bytes(self.storage, FAILURE)
        return dict(dict(base=BASE, head=head, pr=17, image="img", rows={"unit": outcome}, files=files), **changes)

    def isolate(self, observed, tests=("Queue.drains",), **prepared):
        self.measure.return_value = observed
        report = save_bytes(self.storage, json.dumps(dict(defaultEvidence="default-pass",
                            rows=[dict(id="unit", verdict="NEW", tests=list(tests))])).encode())
        job = dict(baseline=dict(evidence=report), matrix=dict(evidence="train-failure"), matrixBisectEstimate="est", **prepared)
        return pb.isolate_matrix_failure(dict(slug="o/r"), "source", self.train, "img", job, lambda *_: self.record,
                                         self.storage, self.measure, announce=False)

    def test_a_passing_prefix_moves_the_search_up_and_a_failing_one_names_the_first_member(self):
        result = self.isolate(self.observed("PASS"))
        self.assertEqual(result["next"], "resolve-matrix-failures")
        self.assertEqual(result["matrixProbes"]["1"]["passed"], True)
        self.assertEqual(self.measure.call_args.args[4], ["unit"])
        self.assertEqual(self.measure.call_args.kwargs["prefix"], MID)
        failing = self.isolate(self.observed("FAIL"))
        self.assertEqual(failing["next"], "drop-matrix-failure")
        self.assertEqual(failing["matrixDrop"]["pr"], 21)
        self.assertEqual((failing["matrixDrop"]["row"], failing["matrixDrop"]["test"]), ("unit", "Queue.drains"))
        elsewhere = self.isolate(self.observed("FAIL"), tests=("Other.test",))
        self.assertEqual(elsewhere["matrixProbes"]["1"]["passed"], True)

    def test_a_probe_for_another_prefix_or_with_unreadable_failures_cannot_settle_the_search(self):
        for name, change in (("head", dict(head="9" * 40)), ("image", dict(image="other")), ("pr", dict(pr=18)),
                             ("rows", dict(rows={"other": "PASS"}))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "does not match its selected row and prefix"):
                self.isolate(self.observed("PASS", **change))
        unreadable = self.observed("FAIL")
        unreadable["files"] = {"evidence.md": unreadable["files"]["evidence.md"]}
        result = self.isolate(unreadable)
        self.assertEqual(result["next"], "reconcile-matrix-evidence")
        self.assertEqual(result["unsettled"][0]["verdict"], "UNSETTLED")
        self.assertIn("probeEvidence", result)
        self.assertEqual(self.isolate(self.observed("PASS"), selected=None)["next"], "resolve-matrix-failures")
