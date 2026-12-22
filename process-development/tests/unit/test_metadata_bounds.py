"""A member that passes its own gates cannot stop or distort a train: every recorded time and token count is a finite
number within a stated bound (a member's wall or active time at most 366 days, a token count at most 10**13), and
an out-of-bound value is the member's refusal. Entries are the real developer entry of a real member block."""
import json
import unittest

import test_pr_metadata_train as base
from test_pr_metadata_pipeline import META, pull
import test_pr_metadata_agent_fields as fields_of

DEV = "developer-claude-code-opus"
YEAR = 366 * 24 * 3600
TOKENS = 10 ** 13


class BoundTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: base.PrMetadataTrainTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: base.PrMetadataTrainTests.tearDownClass.__func__(cls))
    invoke = base.PrMetadataTrainTests.invoke
    train = fields_of.AgentFieldTests.train
    member = fields_of.AgentFieldTests.member

    def forged(self, number, **fields):
        member = self.member(number)
        meta = json.loads(member["body"].split("<!-- pr-metadata:\n", 1)[1].rsplit("\n-->", 1)[0])
        entry = next(row for row in meta["agents"] if row["id"] == DEV)
        entry.update(fields)
        return pull(self.fixture, number=number, body="Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta, allow_nan=True))

    def refusals(self, member):
        _, out, _, _ = self.invoke({member["number"]: member}, str(member["number"]), "--notes-only", "--validate")
        return [row for row in out.splitlines() if row.startswith("- ") and DEV in row]

    def test_a_time_or_token_count_beyond_its_bound_is_the_members_refusal_and_one_at_the_bound_is_not(self):
        beyond = [dict(wallSeconds=10 ** 400), dict(wallSeconds=1e308), dict(activeSeconds=10 ** 12), dict(wallSeconds=YEAR + 1),
                  dict(activeSeconds=YEAR + 1), dict(tokens=dict(input=TOKENS + 1, cachedInput=0, cacheWrite=0, output=0, reasoning=0))]
        for fields in beyond:
            with self.subTest(fields=repr(fields)[:60]):
                self.assertTrue(self.refusals(self.forged(11, **fields)))
        # The bounds themselves are inclusive. (A credited entry's time is held far below them by its notes' span, below.)
        at = dict(input=TOKENS, cachedInput=0, cacheWrite=0, output=0, reasoning=0)
        self.assertEqual((META["seconds"](YEAR), META["seconds"](YEAR + 1), META["token_counts"](at) is not None), (YEAR, None, True))

    def test_a_train_with_members_at_the_edge_of_float_and_integer_range_stays_finite_and_names_the_member_it_clamped(self):
        clean = self.train({10: self.member(10), 11: self.member(11), 12: self.member(12)})
        self.assertEqual(clean[0], 0, clean[1])
        for first, second in ((dict(wallSeconds=10 ** 400), dict(wallSeconds=1.5)), (dict(wallSeconds=1e308), dict(wallSeconds=1e308)),
                              (dict(activeSeconds=10 ** 400), dict(activeSeconds=2.5)), (dict(activeSeconds=1e308), dict(activeSeconds=1e308))):
            with self.subTest(first=first, second=second):
                code, err, meta = self.train({10: self.member(10), 11: self.forged(11, **first), 12: self.forged(12, **second)})
                self.assertEqual(code, 0, err)
                text = json.dumps(meta, allow_nan=False)
                self.assertNotIn("Infinity", text)
                for key in ("wallSeconds", "activeSeconds"):
                    self.assertTrue(meta["totals"][key] is None or 0 <= meta["totals"][key] <= 3 * YEAR)
                self.assertIn("#11", err)

    def test_an_agent_id_that_is_not_text_is_the_members_refusal_and_never_an_exception_of_the_validator(self):
        from kit.runtime import metadata_owners
        for ident in (["a"], {"a": 1}, [["a"]], 5, None):
            for copies in (1, 2):
                with self.subTest(ident=ident, copies=copies):
                    member = self.member(11, *[dict(self.forged_entry(), id=ident) for _ in range(copies)])
                    code, out, _, _ = self.invoke({11: member}, "11", "--notes-only", "--validate")
                    said = [row[2:] for row in out.splitlines() if row.startswith("- ") and "id" in row and "text" in row]
                    self.assertEqual(code, 1)
                    self.assertTrue(said, out)
                    self.assertEqual({metadata_owners.kind(row)[1] for row in said}, {"drop"})

    def test_time_beyond_the_span_the_notes_record_for_the_sessions_is_refused_never_totalled_and_repaired_by_the_writer(self):
        # The notes carry each session's start and every commit's recordedAt: no agent was active or running longer than
        # that span plus one day for each session (the ledger's day rows), whatever else the entry says.
        for fields in (dict(wallSeconds=5_000_000), dict(activeSeconds=5_000_000)):
            with self.subTest(fields=fields):
                member = self.forged(11, **fields)
                self.assertTrue(self.refusals(member))
                code, out, err, _ = self.invoke({11: member}, "11", "--notes-only", "--check")
                self.assertNotEqual(code, 0, out + err)
                code, err, meta = self.train({10: self.member(10), 11: member, 12: self.member(12)})
                self.assertEqual(code, 0, err)
                self.assertTrue(all((meta["totals"][key] or 0) < 5_000_000 for key in ("wallSeconds", "activeSeconds")), meta["totals"])
                code, out, err, _ = self.invoke({11: member}, "11", "--notes-only", "--json")
                again = pull(self.fixture, number=11, body="Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % out.strip())
                self.assertEqual(self.refusals(again), [])
                self.assertIn(DEV, err)
                self.assertEqual(self.invoke({11: again}, "11", "--notes-only", "--check")[0], 0)

    def test_time_exactly_at_the_span_the_notes_allow_is_valid_and_one_second_beyond_is_refused_through_validate(self):
        import re
        said = self.refusals(self.forged(11, wallSeconds=5_000_000))
        ceiling = int(re.search(r"\((\d+) seconds\)", said[0]).group(1))
        for fields, refused in ((dict(wallSeconds=ceiling), False), (dict(activeSeconds=ceiling), False),
                                (dict(wallSeconds=ceiling + 1), True), (dict(activeSeconds=ceiling + 1), True)):
            with self.subTest(fields=fields):
                self.assertEqual(bool([row for row in self.refusals(self.forged(11, **fields)) if "beyond the span" in row]), refused)

    def forged_entry(self):
        return {"role": "developer", "harness": "codex", "model": "m1", "sessions": [], "commits": 0, "wallSeconds": None,
                "activeSeconds": None, "tokens": None, "lines": {"added": 0, "removed": 0}}


if __name__ == "__main__":
    unittest.main()
