"""An agent entry of a member's block is checked in every field the writer fills, and a train never stops for one."""
import json
import unittest

import test_pr_metadata_train as base
from test_pr_metadata_pipeline import META, PROJECT, pull

ZERO = {"added": 0, "removed": 0}
BAD = (-1, -100000, 2.5, True, "7", None, [1], {"x": 1}, 10 ** 40, float("inf"), float("nan"))


class AgentFieldTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: base.PrMetadataTrainTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: base.PrMetadataTrainTests.tearDownClass.__func__(cls))
    invoke = base.PrMetadataTrainTests.invoke

    def ghost(self, **fields):
        entry = {"id": "ghost", "role": "developer", "harness": "codex", "model": "m1", "sessions": [], "commits": 0,
                 "wallSeconds": None, "activeSeconds": None, "tokens": None, "lines": dict(ZERO)}
        entry.update(fields)
        return entry

    def member(self, number, *extra):
        code, out, _, _ = self.invoke({9: pull(self.fixture)}, "9", "--notes-only", "--json")
        meta = json.loads(out)
        meta["assessments"]["confidence"]["level"] = "C2"
        meta["agents"] += list(extra)
        return pull(self.fixture, number=number, body="Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta, allow_nan=True))

    def train(self, members):
        record = {"train": "train/t", "head": self.fixture.head, "base": self.fixture.base,
                  "included": [{"pr": number, "head": self.fixture.head, "issue": number - 2} for number in members]}
        records = dict(members)
        records[20] = pull(self.fixture, number=20, headRefName="train/t",
                           body="Train\n\n<!-- train-record v1\n%s\n-->" % json.dumps(record))
        code, out, err, _ = self.invoke(records, "--train", "20", "--notes-only", "--json")
        return code, err, (json.loads(out) if code == 0 else None)

    def refused(self, member):
        code, out, _, _ = self.invoke({9: member}, "9", "--notes-only", "--validate")
        return code, [row[2:] for row in out.splitlines() if row.startswith("- ")]

    def test_a_train_of_three_members_one_with_forged_time_tokens_or_sessions_adds_nothing_of_the_forgery(self):
        from kit.runtime import metadata_owners
        forgeries = (dict(wallSeconds=-100000, activeSeconds=-100000), dict(tokens={"input": -10 ** 9, "output": -10 ** 9}),
                     dict(tokens=[1]), dict(sessions=["forged-session"], wallSeconds=5000), dict(commits=1.5))
        clean = self.train({10: self.member(10), 11: self.member(11, self.ghost()), 12: self.member(12)})
        self.assertEqual(clean[0], 0, clean[1])
        for forged in forgeries:
            with self.subTest(forged=forged):
                code, said = self.refused(self.member(11, self.ghost(**forged)))
                self.assertEqual(code, 1)
                named = [row for row in said if "ghost" in row]
                self.assertTrue(named)
                # Time the notes do not back on an entry that is otherwise well formed is the process's to clear; any value
                # the writer never makes (a negative or fractional count, a list for tokens) is the author's.
                self.assertEqual(metadata_owners.owner(named), "process" if forged == forgeries[3] else "drop")
                held = self.train({10: self.member(10), 11: self.member(11, self.ghost(**forged)), 12: self.member(12)})
                # A value beyond what the writer makes is counted as zero and the member is named on the train's stderr.
                self.assertEqual(held[0], 0)
                said = {0: "wallSeconds, activeSeconds", 1: "tokens", 2: "tokens"}.get(forgeries.index(forged))
                self.assertEqual(held[1], "" if said is None else
                                 'pr-metadata: #11\'s agent "ghost" records %s beyond its bound; the train counts it as zero\n' % said)
                self.assertEqual(held[2]["totals"], clean[2]["totals"])
                self.assertEqual(held[2]["agents"], clean[2]["agents"])

    def test_no_value_of_any_type_in_any_field_of_an_unmeasured_entry_stops_a_train_or_goes_unrefused(self):
        # The matrix runs in one process on one block: the member's checks and the train's reading of the entry. One
        # end to end cases through the real train entry point are the other tests of this class.
        meta = json.loads(self.member(9).get("body").split("<!-- pr-metadata:\n", 1)[1].rsplit("\n-->", 1)[0])
        meta["attribution"]["retained"] = dict.fromkeys(meta["attribution"]["retained"], 0)
        meta["agents"] = []
        settings = META["settings_of"](PROJECT)
        for field in ("wallSeconds", "activeSeconds", "tokens", "sessions", "commits", "lines"):
            for value in BAD + (-100000, float("inf"), 10 ** 40, {"added": -1}, {"added": 1.5, "removed": 0}, [], {}):
                if value is None and field != "sessions":
                    continue
                with self.subTest(field=field, value=repr(value)):
                    entry = self.ghost(**{field: value})
                    refused = bool(META["unwhole"](entry) or META["odd_fields"](entry) or META["unearned"](entry) or META["attributed"](entry))
                    fine = value is None or (field, value) in (("sessions", []), ("lines", {}))
                    self.assertEqual(refused, not fine)
                    body = "Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % json.dumps(dict(meta, agents=[entry]), allow_nan=True)
                    agents, _ = META["recorded_contribution"](pull(self.fixture, number=11, body=body), {self.fixture.head: "x"}, {},
                                                              settings, self.fixture.head, {})
                    row = agents["ghost"]
                    self.assertEqual((row["commits"], row["lines"], row["sessions"], row["wallSeconds"], row["activeSeconds"], row["tokens"]),
                                     (0, ZERO, [], None, None, None))

    def test_an_unmeasured_entry_of_one_member_adds_no_time_tokens_or_sessions_to_the_verified_row_of_another(self):
        zero = {"agentLines": 0, "humanLines": 0, "unattributedLines": 0, "totalLines": 0}
        ag = lambda commits, **more: dict(self.ghost(id="X", commits=commits, lines={"added": commits * 10, "removed": 0}), **more)  # noqa: E731
        forged = ag(0, wallSeconds=-5000, sessions=["forged"], tokens={"input": -7}, role="reviewer")
        verified = ag(4, wallSeconds=600, sessions=["s1"], tokens={"input": 5, "cachedInput": 0, "cacheWrite": 0, "output": 1, "reasoning": 0})
        for order in ((forged, verified), (verified, forged)):
            given = iter([({"X": json.loads(json.dumps(entry))}, zero) for entry in order])
            record = {"train": "train/t", "head": self.fixture.head, "base": self.fixture.base,
                      "included": [{"pr": 9 + n, "head": self.fixture.head, "issue": 7 + n} for n in range(2)]}
            records = {9 + n: pull(self.fixture, number=9 + n) for n in range(2)}
            records[20] = pull(self.fixture, number=20, headRefName="train/t", body="Train\n\n<!-- train-record v1\n%s\n-->" % json.dumps(record))
            code, out, err, _ = self.invoke(records, "--train", "20", "--notes-only", "--json", recorded=lambda *a: next(given))
            self.assertEqual((code, err), (0, ""))
            row = next(row for row in json.loads(out)["agents"] if row["id"] == "X")
            self.assertEqual((row["commits"], row["wallSeconds"], row["sessions"], row["tokens"]["input"], row["role"]),
                             (4, 600, ["s1"], 5, "developer"))

    def test_a_fractional_count_on_an_unmeasured_entry_is_the_members_refusal_and_never_the_trains(self):
        for fields in (dict(commits=0.5), dict(lines={"added": 1.5, "removed": 0})):
            member = self.member(11, self.ghost(**fields))
            code, said = self.refused(member)
            self.assertEqual(code, 1)
            self.assertNotIn("obsolete agent ghost", " ".join(said))
            self.assertEqual(self.train({10: self.member(10), 11: member})[:2], (0, ""))

    def test_an_entry_the_notes_no_longer_credit_loses_its_time_and_tokens_so_the_block_it_is_rewritten_into_validates(self):
        old = self.ghost(id="gone", commits=3, lines={"added": 4, "removed": 0}, sessions=["x"], wallSeconds=50, activeSeconds=40,
                         tokens={"input": 1, "cachedInput": 0, "cacheWrite": 0, "output": 2, "reasoning": 0})
        entry = META["merge_agents"]([old], {}, keep_recorded=True)[0]
        self.assertEqual((entry["commits"], entry["sessions"], entry["wallSeconds"], entry["activeSeconds"], entry["tokens"]),
                         (0, [], None, None, None))
        self.assertEqual(META["unearned"](entry), [])

    def test_credit_the_notes_do_not_show_is_the_members_refusal_and_the_train_validates_without_counting_it(self):
        from kit.runtime import metadata_owners
        clean = self.train({10: self.member(10), 11: self.member(11, self.ghost()), 12: self.member(12)})
        for fields in (dict(commits=3), dict(lines={"added": 4, "removed": 0}), dict(commits=2, lines={"added": 9, "removed": 1}, wallSeconds=50)):
            with self.subTest(fields=fields):
                member = self.member(11, self.ghost(**fields))
                code, said = self.refused(member)
                named = [row for row in said if "ghost" in row]
                self.assertEqual((code, [metadata_owners.kind(row) for row in named]),
                                 (1, [("notes-do-not-credit", "process")] * len(named)))
                self.assertTrue(named)
                held = self.train({10: self.member(10), 11: member, 12: self.member(12)})
                self.assertEqual(held[:2], (0, ""))
                self.assertEqual((held[2]["totals"], held[2]["agents"]), (clean[2]["totals"], clean[2]["agents"]))

    def test_a_block_whose_agents_are_not_a_list_is_the_members_refusal_and_never_an_exception_of_the_train_or_the_validator(self):
        meta = json.loads(self.member(9)["body"].split("<!-- pr-metadata:\n", 1)[1].rsplit("\n-->", 1)[0])
        meta["attribution"]["retained"] = dict.fromkeys(meta["attribution"]["retained"], 0)
        for value in (5, True, -1.5, "x", {"a": 1}):
            with self.subTest(agents=value):
                body = "Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % json.dumps(dict(meta, agents=value))
                try:
                    META["recorded_contribution"](pull(self.fixture, number=11, body=body), {self.fixture.head: "x"}, {},
                                                  META["settings_of"](PROJECT), self.fixture.head, {})
                except Exception as error:
                    self.assertEqual(type(error).__name__, "Stale")
                code, _, _, _ = self.invoke({11: pull(self.fixture, number=11, body=body)}, "11", "--notes-only", "--validate")
                self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
