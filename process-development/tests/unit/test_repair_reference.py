import tempfile
import unittest
from pathlib import Path

from kit.runtime.authority import canonical
from kit.runtime.plans import save_bytes
from kit.runtime import review_repair


class ConflictReferenceTests(unittest.TestCase):
    def test_worker_receives_the_published_train_tree_for_comparison(self):
        with tempfile.TemporaryDirectory() as directory:
            record = dict(train="train/night", head="a"*40, base="b"*40)
            digest = save_bytes(Path(directory), canonical(record))
            self.assertEqual(review_repair.conflict_reference(directory, dict(train="train/night",record=digest)),
                             dict(ref="refs/heads/train/night",revision="a"*40))

    def test_all_dropped_worker_compares_with_the_recorded_base(self):
        with tempfile.TemporaryDirectory() as directory:
            record = dict(train="train/night", head="b"*40, base="b"*40)
            digest = save_bytes(Path(directory), canonical(dict(record=record,result={"pushed":False})))
            self.assertEqual(review_repair.conflict_reference(directory, dict(train="train/night",record=digest))["revision"],
                             "b"*40)
