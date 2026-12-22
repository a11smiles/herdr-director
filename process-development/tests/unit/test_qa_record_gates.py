"""The packet QA is handed carries every completion gate the process measured, each with its name, result and evidence and
the rows of the record it answers; a row the delivery reviewer owns is named as the reviewer's, not QA's to measure."""
import json
import re
from pathlib import Path
import tempfile
import unittest

from kit.runtime.plans import read_plan
from kit.runtime.qa_record import rows_of
from qa_record_support import HEAD,completion

REAL = (Path(__file__).resolve().parents[1]/"fixtures/qa-record/published-body.md").read_text()
RUNS = [dict(name="build",conclusion="SUCCESS"),dict(name="CodeQL",conclusion="SUCCESS")]


def blocked(body):
    """The ids of the rows whose result cell still says BLOCKED or PENDING."""
    return [name for name,result,_ in rows_of(body) if re.search("BLOCKED|PENDING",result.upper())]


def packet_for(body):
    with tempfile.TemporaryDirectory() as tmp:
        result,_,storage = completion(body,tmp,pull_extra=dict(checks=RUNS),task=dict(securityReview=dict(verdict="pass",head=HEAD)))
        return json.loads(read_plan(storage,result["digest"]))["measured"]


class MeasuredGatesTests(unittest.TestCase):
    def test_every_gate_the_process_measured_is_in_the_packet_with_its_result_and_evidence(self):
        gates = {gate["name"]:gate for gate in packet_for(REAL)["gates"]}
        for name in ("checks","head","threads","mergeable","metadata","security"):
            self.assertIn(name,gates)
            self.assertEqual(gates[name]["result"],"PASS")
            self.assertTrue(gates[name]["evidence"])
        self.assertNotIn("delivery-check",gates)
        for run in RUNS:
            self.assertIn(run["name"]+": "+run["conclusion"],gates["checks"]["evidence"])

    def test_every_stale_row_of_the_real_description_is_answered_by_a_gate_or_named_as_the_reviewers(self):
        measured = packet_for(REAL)
        answered = {row for gate in measured["gates"] for row in gate["rows"]}
        self.assertEqual(sorted(set(blocked(REAL))-answered),sorted([*measured["reviewerRows"],*measured["unmeasured"]]))
        self.assertEqual((measured["reviewerRows"],measured["unmeasured"]),(["G27"],["G17"]))

    def test_a_qa_that_records_the_packet_leaves_no_row_the_reviewer_guide_calls_a_finding(self):
        measured = packet_for(REAL)
        answered = {row for gate in measured["gates"] for row in gate["rows"]}
        lines = []
        for line in REAL.splitlines():
            name = line.split("|")[1].strip() if line.startswith("|") else None
            result = next((cell for row,cell,_ in rows_of(line_table(line)) if row==name),None) if name else None
            if result and name in measured["reviewerRows"]+sorted(answered):
                line = line.replace(result,"REVIEWER" if name in measured["reviewerRows"] else "PASS")
            lines.append(line)
        recorded = "\n".join(lines)
        self.assertEqual(blocked(recorded),measured["unmeasured"])


def line_table(line):
    """One row of the fixture, with the header of the table it stands in."""
    header = "| Gate | Result | Evidence |" if line.count("|")==4 else "| Row | Command | Head | Exit | Summary | Result |"
    return header+"\n"+"|".join(["|"+" --- |"*(header.count("|")-1)])+"\n"+line+"\n"
