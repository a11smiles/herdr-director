"""The session ledger is the writer's source and nothing else's: every block the writer makes validates and is current
under every command, a ledger row the writer cannot add is named and skipped, and `--notes-only` never opens the ledger."""
import builtins
import json
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import test_pr_metadata_pipeline as pipeline
import test_pr_metadata_train as base
from test_pr_metadata_pipeline import META, pull

DEV = "developer-claude-code-opus"
T = {"input": 10, "output": 5}
GOOD = dict(harness="claude-code", session="s1", wallSeconds=600, activeSeconds=300, tokens=T)
VARIANTS = {
    "three rows of one session": [dict(GOOD, wallSeconds=2_000_000, activeSeconds=1_000_000)] * 3,
    "active beyond wall": [dict(GOOD, wallSeconds=100, activeSeconds=6_000_000)],
    "float seconds": [dict(GOOD, wallSeconds=5_000_000.75, activeSeconds=1.5)],
    "five million seconds": [dict(GOOD, wallSeconds=5_000_000, activeSeconds=2_500_000)],
}
UNADDABLE = {"string seconds": dict(GOOD, wallSeconds="5000000", activeSeconds="7"),
             "list seconds": dict(GOOD, wallSeconds=[1], activeSeconds={"a": 1})}


def write_ledger(state, rows):
    path = Path(state) / "ledger" / "2026-12-01.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


@contextmanager
def ledger_unreadable():
    """Any open of a ledger day file, and any ledger read function, fails the test."""
    real = builtins.open

    def guard(path, *args, **kwargs):
        if "ledger" in str(path):
            raise AssertionError("the ledger was opened: %s" % path)
        return real(path, *args, **kwargs)

    def refuse(*args, **kwargs):
        raise AssertionError("the ledger was read")
    with patch.object(builtins, "open", guard), patch.dict(META["main"].__globals__, {"ledger_rows": refuse}):
        yield


class WriterBlockTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: pipeline.PrMetadataPipelineTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: pipeline.PrMetadataPipelineTests.tearDownClass.__func__(cls))
    invoke = pipeline.PrMetadataPipelineTests.invoke
    github = pipeline.PrMetadataPipelineTests.github

    def body_of(self, *flags):
        code, out, err = self.invoke(self.github(), "9", *flags, "--json")
        self.assertEqual(code, 0, err)
        meta = json.loads(out)
        meta["assessments"]["risk"].update(level="R1", assessor="human:@owner", rationale="r")
        meta["assessments"]["confidence"].update(level="C0", assessor="human:@owner")
        return "Lane: Standard\n\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta)

    def test_the_block_the_writer_makes_for_every_ledger_shape_passes_every_validator_and_check(self):
        for name, rows in VARIANTS.items():
            write_ledger(self.state, rows)
            for mode in ((), ("--notes-only",)):
                body = self.body_of(*mode)
                for flags in (("--validate",), ("--notes-only", "--validate"), ("--notes-only", "--check")):
                    with self.subTest(ledger=name, writer=mode, flags=flags):
                        code, out, err = self.invoke(self.github(body=body), "9", *flags)
                        self.assertEqual(code, 0, out + err)

    def test_a_ledger_row_the_writer_cannot_add_is_named_and_skipped_and_the_block_still_validates(self):
        for name, row in UNADDABLE.items():
            write_ledger(self.state, [row, GOOD])
            with self.subTest(ledger=name):
                code, out, err = self.invoke(self.github(), "9", "--json")
                self.assertEqual(code, 0, err)
                self.assertIn("ledger", err)
                self.assertIn("s1", err)
                entry = next(a for a in json.loads(out)["agents"] if a["id"] == DEV)
                self.assertEqual((entry["wallSeconds"], entry["activeSeconds"]), (600, 300))
        write_ledger(self.state, [GOOD])

    def test_notes_only_never_opens_the_ledger_for_a_block_a_check_a_validation_or_a_write(self):
        body = self.body_of("--notes-only")
        with ledger_unreadable():
            for flags in (("--notes-only", "--json"), ("--notes-only", "--check"), ("--notes-only", "--validate")):
                with self.subTest(flags=flags):
                    code, out, err = self.invoke(self.github(body=body), "9", *flags)
                    self.assertEqual(code, 0, out + err)


class TrainLedgerTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: base.PrMetadataTrainTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: base.PrMetadataTrainTests.tearDownClass.__func__(cls))
    invoke = base.PrMetadataTrainTests.invoke

    def member(self, number):
        code, out, err, _ = self.invoke({number: pull(self.fixture, number=number)}, str(number), "--notes-only", "--json")
        meta = json.loads(out)
        meta["assessments"]["confidence"].update(level="C0", assessor=DEV)
        meta["assessments"]["risk"]["assessor"] = DEV
        return pull(self.fixture, number=number, body="Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % json.dumps(meta))

    def train_records(self):
        members = {10: self.member(10), 11: self.member(11)}
        record = {"train": "train/t", "head": self.fixture.head, "base": self.fixture.base,
                  "included": [{"pr": k, "head": self.fixture.head, "issue": k - 2} for k in members]}
        members[20] = pull(self.fixture, number=20, headRefName="train/t",
                           body="Train\n\n<!-- train-record v1\n%s\n-->" % json.dumps(record))
        return members

    def results(self):
        members = self.train_records()
        check = self.invoke({11: members[11]}, "11", "--notes-only", "--check")[:3]
        train = self.invoke(members, "--train", "20", "--notes-only", "--json")[:3]
        return check, train

    def test_a_ledger_row_with_text_or_list_seconds_changes_nothing_for_a_notes_only_check_or_train(self):
        state = self.root / "state"
        clean = self.results()
        self.assertEqual((clean[0][0], clean[1][0]), (0, 0), clean)
        for name, row in UNADDABLE.items():
            write_ledger(state, [row])
            with self.subTest(ledger=name):
                self.assertEqual(self.results(), clean)
        (state / "ledger" / "2026-12-01.jsonl").unlink()

    def test_a_train_under_notes_only_never_opens_the_ledger(self):
        write_ledger(self.root / "state", [GOOD])
        members = self.train_records()
        with ledger_unreadable():
            code, out, err, _ = self.invoke(members, "--train", "20", "--notes-only", "--json")
        self.assertEqual(code, 0, err)
        (self.root / "state" / "ledger" / "2026-12-01.jsonl").unlink()


if __name__ == "__main__":
    unittest.main()
