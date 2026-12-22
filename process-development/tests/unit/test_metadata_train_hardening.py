"""A member's block can neither put a non-number where text belongs nor carry time beyond its notes into a train's JSON,
and a member validated before the bound existed still rides the train with the notes' value, named."""
import json
import re
import unittest

import test_metadata_bounds as bounds
import test_pr_metadata_train as base
from test_pr_metadata_pipeline import META, pull

DEV = bounds.DEV


class TrainHardeningTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: base.PrMetadataTrainTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: base.PrMetadataTrainTests.tearDownClass.__func__(cls))
    invoke, train, member, forged = (bounds.BoundTests.invoke, bounds.BoundTests.train, bounds.BoundTests.member,
                                     bounds.BoundTests.forged)

    def raw_train(self, members):
        record = {"train": "train/t", "head": self.fixture.head, "base": self.fixture.base,
                  "included": [{"pr": number, "head": self.fixture.head, "issue": number - 2} for number in members]}
        records = dict(members)
        records[20] = pull(self.fixture, number=20, headRefName="train/t", body="Train\n\n<!-- train-record v1\n%s\n-->" % json.dumps(record))
        code, out, err, _ = self.invoke(records, "--train", "20", "--notes-only", "--json")
        return code, out, err

    def test_a_role_model_or_harness_that_is_not_text_is_the_authors_refusal_and_never_reaches_a_trains_json(self):
        from kit.runtime import metadata_owners
        for field in ("role", "model", "harness"):
            for value in (float("nan"), float("inf"), float("-inf"), 5, ["a"], {"a": 1}, True):
                with self.subTest(field=field, value=repr(value)):
                    member = self.forged(11, **{field: value})
                    code, out, _, _ = self.invoke({11: member}, "11", "--notes-only", "--validate")
                    said = [row[2:] for row in out.splitlines() if row.startswith("- ") and DEV in row]
                    self.assertEqual(code, 1, out)
                    self.assertEqual({metadata_owners.kind(row)[1] for row in said}, {"drop"}, said)
                    code, text, err = self.raw_train({10: self.member(10), 11: member, 12: self.member(12)})
                    self.assertEqual(code, 0, err)
                    self.assertIsNone(re.search(r"NaN|Infinity", text), text[:300])
                    self.assertIn("#11", err)

    def test_a_member_whose_time_is_beyond_its_notes_rides_the_train_with_the_notes_value_and_is_named(self):
        clean = self.train({10: self.member(10), 11: self.member(11), 12: self.member(12)})
        self.assertEqual(clean[0], 0, clean[1])
        for fields in (dict(wallSeconds=5_000_000), dict(activeSeconds=5_000_000)):
            with self.subTest(fields=fields):
                code, err, meta = self.train({10: self.member(10), 11: self.forged(11, **fields), 12: self.member(12)})
                self.assertEqual(code, 0, err)
                self.assertEqual(meta["totals"], clean[2]["totals"])
                self.assertIn("#11", err)
                self.assertIn(DEV, err)


class FiniteTests(unittest.TestCase):
    def test_a_number_that_is_not_finite_is_published_as_null_and_named_wherever_it_sits(self):
        value = {"a": [1, float("nan"), {"b": float("inf")}], "c": "x", "d": 2.5}
        self.assertEqual(META["finite"](value), {"a": [1, None, {"b": None}], "c": "x", "d": 2.5})
        json.dumps(META["finite"](value), allow_nan=False)
