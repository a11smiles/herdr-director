import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.train_bisect import search_rows


class TrainFailureSelectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        witness = Path(temp.name) / "head"
        self.record = {"head": "a" * 40, "base": "b" * 40, "train": "train/night"}
        rows = [{"id": "api", "verdict": "NEW", "tests": ["failed-api-test"]},
                {"id": "web", "verdict": "BASELINE", "tests": ["existing-failure"]},
                {"id": "empty", "verdict": "TRAIN-ONLY", "tests": []}]
        digest = save_bytes(witness.with_suffix(".matrix-evidence"), json.dumps({"rows": rows}).encode())
        self.preparation = {"baseline": {"evidence": digest}, "next": "resolve-matrix-failures"}
        self.patch_call("train_bisect.registered_project", ({}, {}, witness))
        self.patch_call("train_bisect.registered_promotion", ({}, self.record, self.preparation))
        self.current = self.patch_call("promotion.read_record", self.record)
        self.source = self.patch_call("train_source.train_source", "isolated-source")

    def patch_call(self, target, result):
        active = patch("kit.runtime." + target, return_value=result)
        self.addCleanup(active.stop)
        return active.start()

    def test_changed_published_train_is_refused_before_opening_an_executor(self):
        self.current.return_value = dict(self.record, head="c" * 40)
        with self.assertRaisesRegex(Refused, "current published record"):
            search_rows("/project", self.record, ["api"])
        self.source.assert_not_called()

    def test_baseline_and_unmeasured_rows_cannot_be_attributed_to_a_train_member(self):
        for row in ("web", "empty", "unknown"):
            with self.subTest(row=row), self.assertRaisesRegex(Refused, "measured NEW or TRAIN-ONLY"):
                search_rows("/project", self.record, [row])
        self.source.assert_not_called()

    def test_only_the_selected_failure_is_probed_against_the_registered_train(self):
        self.patch_call("promotion_matrix.matrix_image", "matrix-image")
        running = self.patch_call("build_checks.confirm_train_running", None)
        refs = self.patch_call("train_source.confirm_train_refs", None)
        probe = self.patch_call("promotion_baseline.isolate_matrix_failure",
                                {"next": "reject", "matrixDrop": {"pr": 11}})
        with patch("builtins.print") as output:
            self.assertTrue(search_rows("/project", self.record, ["api"]))
        running.assert_called_once()
        refs.assert_called_once_with({}, self.record)
        self.assertEqual(probe.call_args.args[1:4], ("isolated-source", self.record, "matrix-image"))
        self.assertEqual(probe.call_args.kwargs["selected"], "api")
        self.assertEqual(json.loads(output.call_args.args[0]), {"row": "api", "next": "reject", "culprit": {"pr": 11}})
