"""Which rows of a published QA record are unsettled: a structural rule, never a reading of the words around it. A row of
a QA table (matrix or gate) is settled when its result cell, without emphasis and in any case, starts with PASS, FAIL,
REVIEWER or EXEMPT; every other row waits for a measurement."""
import json
from pathlib import Path
import re
import unittest

from kit.runtime import qa_record

SHAPES = json.loads((Path(__file__).resolve().parents[1]/"fixtures/qa-record/real-shapes.json").read_text())
MATRIX = "| Row | Command | Head | Exit | Summary | Result |\n| --- | --- | --- | --- | --- | --- |\n"
GATES = "| Gate | Result | Evidence |\n| --- | --- | --- |\n"


def matrix(*results):
    return MATRIX+"".join(f"| r{n} | `c` | {'a'*40} | none | s | {result} |\n" for n,result in enumerate(results))


class SettledWordTests(unittest.TestCase):
    def test_only_pass_fail_reviewer_and_exempt_settle_a_row_whatever_the_case_emphasis_or_reason(self):
        for result in ("PASS","**PASS**","`pass`","Fail: flaky","FAIL","REVIEWER","**Reviewer**: run later","EXEMPT: \"ruling\"","PASS-ok"):
            with self.subTest(result):
                self.assertEqual(qa_record.unsettled_rows(matrix(result)),[])
        for result in ("BLOCKED","Blocked: no JDK in the worker","PENDING","Pending publication","PENDING-PUBLICATION","PENDING_PUBLICATION",
                       "N/A","","VERIFIED WITH LIMITS","PARTIAL","BLOCKEDish","BLOCKED: owner decision pending","TBD"):
            with self.subTest(result):
                self.assertEqual(qa_record.unsettled_rows(matrix(result)),[("r0",1)])


class QaTablesTests(unittest.TestCase):
    def test_only_the_matrix_and_the_gate_tables_are_read_with_a_result_or_a_status_column(self):
        body = ("| Row | Start | End | Minutes waited | Minutes run | Result |\n|---|---|---|---|---|---|\n| Total | a | b | 1 | 2 | Wall: unknown |\n\n"
                "| Criterion | Result | Evidence |\n|---|---|---|\n| It works | Pending | x |\n\n"
                "| Gate | Local evidence or publication dependency |\n|---|---|\n| G1 | Pending |\n\n"
                "| Gate | Status | Evidence |\n|---|---|---|\n| G2 | BLOCKED | x |\n| G3 | PASS | y |\n\n"
                "```\n"+GATES+"| G4 | BLOCKED | in a fence |\n```\n")
        self.assertEqual(qa_record.unsettled_rows(body),[("G2",1)])
        self.assertEqual(qa_record.unsettled_rows("<!--\n"+GATES+"| G4 | BLOCKED | x |\n-->\n"+MATRIX.replace("Result","BLOCKED")),[])
        # Rows that share an id are two rows by position.
        shared = GATES+"| G27 | BLOCKED | a |\n\n"+GATES+"| G27 | FAIL | real |\n| G27 | PENDING | b |\n"
        self.assertEqual(qa_record.unsettled_rows(shared),[("G27",1),("G27",3)])


def expected(body):
    """The unsettled ids of a reduced real description, read line by line with no help from the module under test."""
    found,column=[],None
    for line in body.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells[0] in ("Row","Gate"):
            column = cells.index("Result") if "Result" in cells else cells.index("Status")
        elif line.startswith("|") and not set(line)<=set("|-: ") and re.match("[a-z]*",re.sub(r"[*_`]","",cells[column]).casefold()).group() not in ("pass","fail","reviewer","exempt"):
            found.append(cells[0])
    return found


class RealDescriptionTests(unittest.TestCase):
    def test_every_unsettled_row_of_every_real_description_shape_is_found_and_no_other(self):
        published = (Path(__file__).resolve().parents[1]/"fixtures/qa-record/published-body.md").read_text()
        self.assertEqual([name for name,_ in qa_record.unsettled_rows(published)],["typecheck","test-conventions","backlog","lint","unit-all",
                                                                                  "process","build","G1","G13","G17","G18","G19","G20","G27"])
        self.assertGreaterEqual(len(SHAPES),9)
        total = 0
        for number,body in enumerate(SHAPES):
            with self.subTest(number):
                found = [name for name,_ in qa_record.unsettled_rows(body)]
                self.assertEqual(found,expected(body))
                total += len(found)
        self.assertGreater(total,60)
