"""What the process accepts back from QA for a stale record, and when the once-per-head memory is spent: QA settled at least one
row, or named for every row it left why the packet could not measure it. A row the packet measured that stays unsettled is
QA's fault and is refused, as is a row left without a reason; a refused answer spends nothing."""
import json
from pathlib import Path
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from qa_record_support import HEAD,completion,finding_of,honest_refresh,refresh_answer,unsettled_ids

SHAPES = json.loads((Path(__file__).resolve().parents[1]/"fixtures/qa-record/real-shapes.json").read_text())
REAL = (Path(__file__).resolve().parents[1]/"fixtures/qa-record/published-body.md").read_text()
WHY = [dict(row="G17",reason="the project's delivery check is not in the packet")]


class AnswerTests(unittest.TestCase):
    def answer(self,mutate=None,unmeasured=WHY,**extra):
        with tempfile.TemporaryDirectory() as tmp:
            _,finding,_ = finding_of(REAL,tmp)
            report,_ = honest_refresh(REAL,finding["measured"])
            if mutate:
                report = mutate(report)
            return refresh_answer(tmp,finding,report,unmeasured,**extra)

    def test_a_refresh_that_settled_rows_and_named_the_one_the_packet_could_not_measure_spends_the_head(self):
        self.assertEqual(self.answer()["qaRecordRaised"],HEAD)

    def test_a_row_left_without_a_reason_or_one_the_packet_measured_is_refused_and_spends_nothing(self):
        with self.assertRaisesRegex(Refused,"G17"):
            self.answer(unmeasured=None)
        with self.assertRaisesRegex(Refused,"typecheck.*packet measured"):
            self.answer(lambda report:report.replace("| typecheck | `pnpm typecheck` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | none | no local result reported | PASS |",
                                                    "| typecheck | `pnpm typecheck` | aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa | none | no local result reported | BLOCKED |"),
                        unmeasured=[*WHY,dict(row="typecheck",reason="waiting")])
        with self.assertRaisesRegex(Refused,"G1.*not left unsettled"):
            self.answer(unmeasured=[*WHY,dict(row="G1",reason="none")])

    def test_a_record_that_settles_nothing_is_accepted_only_when_every_row_it_left_is_named(self):
        only = REAL.split("## Independent QA report")[0].split("## QA matrix")[0]+"| Gate | Result | Evidence |\n| --- | --- | --- |\n| G17 | BLOCKED | Hosted delivery check pending publication. |\n"
        with tempfile.TemporaryDirectory() as tmp:
            _,finding,_ = finding_of(only,tmp)
            self.assertEqual(finding["rows"],["G17"])
            self.assertEqual(refresh_answer(tmp,finding,only,WHY)["qaRecordRaised"],HEAD)
        with tempfile.TemporaryDirectory() as tmp:
            _,finding,_ = finding_of(only,tmp)
            task = {}
            for notes in ([],[dict(row="G17",reason="")]):
                with self.assertRaises(Refused):
                    refresh_answer(tmp,finding,only,notes,task=task)
            self.assertNotIn("qaRecordRaised",task)


class RealShapesTests(unittest.TestCase):
    def test_after_an_honest_refresh_from_the_packet_only_rows_the_packet_could_not_measure_stay_and_each_is_named(self):
        raised = 0
        for number,body in enumerate(SHAPES):
            with self.subTest(number), tempfile.TemporaryDirectory() as tmp:
                if not unsettled_ids(body):
                    continue
                raised += 1
                _,finding,_ = finding_of(body,tmp)
                recorded,left = honest_refresh(body,finding["measured"])
                # Every row still unsettled is one the packet lists as unmeasured, and none is a row it measured.
                self.assertEqual(sorted(set(unsettled_ids(recorded))),sorted(set(finding["measured"]["unmeasured"])))
                self.assertEqual(sorted(set(left)),sorted(set(finding["measured"]["unmeasured"])))
                notes = [dict(row=row,reason="the process measured nothing for it") for row in dict.fromkeys(left)]
                self.assertEqual(refresh_answer(tmp,finding,recorded,notes)["qaRecordRaised"],HEAD)
        self.assertGreaterEqual(raised,7)
