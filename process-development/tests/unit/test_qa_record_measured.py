"""What QA is handed when a published record comes back to it: only results a real measurement produced. The process runs
the QA gate check without the project's delivery check, so it measured nothing about that check and says so; a row waiting
for it stays unmapped and QA is told to leave it and name it."""
import json
from pathlib import Path
import tempfile
import unittest

from kit.runtime.plans import read_plan
from qa_record_support import HEAD,STALE,completion,finding_of,honest_refresh

REAL = (Path(__file__).resolve().parents[1]/"fixtures/qa-record/published-body.md").read_text()


class OnlyMeasuredTests(unittest.TestCase):
    def test_the_delivery_check_is_not_in_the_packet_and_the_qa_gate_check_is_reported_as_the_script_ran(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,finding,_ = finding_of(REAL,tmp)
        measured = finding["measured"]
        gates = {gate["name"]:gate for gate in measured["gates"]}
        self.assertNotIn("delivery-check",gates)
        self.assertEqual([entry["name"] for entry in measured["notMeasured"]],["delivery-check"])
        self.assertEqual(gates["qa"]["result"],"FAIL")
        self.assertIn("without the project's delivery check",gates["qa"]["evidence"])
        self.assertNotIn("passed",gates["qa"]["evidence"])
        self.assertNotIn("trunk",gates)

    def test_a_gate_that_was_not_required_or_did_not_run_is_not_reported_as_a_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,finding,_ = finding_of(STALE,tmp,task=dict(securityReview=dict(verdict="pass",head=HEAD)))
            names = {gate["name"] for gate in finding["measured"]["gates"]}
            self.assertEqual(names&{"trunk"},set())
            self.assertIn("security",names)
        with tempfile.TemporaryDirectory() as tmp:
            _,finding,_ = finding_of(STALE,tmp)
            self.assertNotIn("security",{gate["name"] for gate in finding["measured"]["gates"]})

    def test_a_row_that_waits_for_the_delivery_check_is_unmapped_and_the_brief_says_to_leave_it_and_name_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,finding,_ = finding_of(REAL,tmp)
        self.assertEqual(finding["measured"]["unmeasured"],["G17"])
        self.assertIn("not measured by the process: leave this row's result as it is and name it in your receipt",finding["qaInstruction"])
        self.assertIn("G17",finding["qaInstruction"])
        self.assertIn("unmeasured",finding["qaInstruction"])


class HonestRefreshTests(unittest.TestCase):
    def test_an_analyst_who_follows_the_packet_leaves_only_the_rows_the_packet_cannot_measure(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,finding,_ = finding_of(REAL,tmp)
        recorded,left = honest_refresh(REAL,finding["measured"])
        self.assertEqual(left,["G17"])
        self.assertEqual([name for name,_ in __import__("kit.runtime.qa_record",fromlist=["x"]).unsettled_rows(recorded)],["G17"])
