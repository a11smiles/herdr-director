"""Which rows of a published QA record are stale: the RESULT cell of a real table row says it is blocked for this pull
request's own publication. A header row, a fenced example, a row blocked for something else, and a passing row are not."""
from pathlib import Path
import unittest

from kit.runtime.qa_record import rows_of,stale_rows

BODY = (Path(__file__).resolve().parents[1]/"fixtures/qa-record/published-body.md").read_text()


def table(*rows,head="| Row | Command | Head | Exit | Summary | Result |"):
    return "\n".join([head,"| --- | --- | --- | --- | --- | --- |",*rows])+"\n"


class StaleRowsTests(unittest.TestCase):
    def test_the_real_description_names_its_seven_matrix_rows_and_every_blocked_gate(self):
        self.assertEqual(stale_rows(BODY),["typecheck","test-conventions","backlog","lint","unit-all","process","build",
                                           "G1","G13","G17","G18","G19","G20","G27"])

    def test_a_header_a_fence_a_passing_row_and_a_row_blocked_for_something_else_are_not_stale(self):
        cases = {
            "header": "| Result | Command | Head | Exit | Summary | BLOCKED: pending publication |\n| --- | --- | --- | --- | --- | --- |\n",
            "fence": "```\n"+table("| lint | `x` | h | none | none | BLOCKED: hosted CI pending publication |")+"```\n",
            "passed": table("| lint | `x` | h | 0 | ok, pending publication of nothing | PASS |"),
            "other task": table("| lint | `x` | h | none | none | BLOCKED: pending the delivery of Task #12 |"),
            "environment": table("| deploy | `x` | h | none | none | BLOCKED: no subscription is available; awaiting hosted access |"),
            "owner": table("| lint | `x` | h | none | none | BLOCKED: awaiting the owner's decision on publication policy |"),
            "tilde fence": "~~~\n"+table("| lint | `x` | h | none | none | BLOCKED: pending publication |")+"~~~\n",
            "html comment": "<!--\n"+table("| lint | `x` | h | none | none | BLOCKED: pending publication |")+"-->\n",
            "indented code": "".join("    "+line+"\n" for line in table("| lint | `x` | h | none | none | BLOCKED: pending publication |").splitlines()),
            "evidence column": "| Gate | Result | Evidence |\n| --- | --- | --- |\n| G1 | PASS | pending publication was fine |\n",
        }
        for name,text in cases.items():
            with self.subTest(name):
                self.assertEqual(stale_rows(text),[])

    def test_the_result_cell_may_be_bold_or_lower_case_and_the_fixed_token_is_matched_exactly(self):
        cases = {
            "bold": (table("| lint | `x` | h | none | none | **BLOCKED**: hosted CI pending publication |"),["lint"]),
            "lower": (table("| lint | `x` | h | none | none | blocked: awaits hosted CI |"),["lint"]),
            "token": (table("| lint | `x` | h | none | none | PENDING-PUBLICATION |"),["lint"]),
            "token with reason": (table("| lint | `x` | h | none | none | PENDING-PUBLICATION: needs the hosted run |"),["lint"]),
            "gate after publication": ("| Gate | Result | Evidence |\n| --- | --- | --- |\n| G27 | BLOCKED | The reviewer runs the gates after publication. |\n",["G27"]),
            "reviewer token": (table("| G27 | `x` | h | none | none | REVIEWER |"),[]),
            "near token": (table("| lint | `x` | h | none | none | PENDING |"),[]),
        }
        for name,(text,found) in cases.items():
            with self.subTest(name):
                self.assertEqual(stale_rows(text),found)


TABLE = "| Row | Result | Evidence |\n| --- | --- | --- |\n"


class ParsingTests(unittest.TestCase):
    """Only what Markdown reads as a table counts: not a fence of any length, a comment wherever it opens, nor a cell
    split by an escaped pipe."""
    def ids(self,text):
        return [name for name,_,_ in rows_of(text)]

    def test_a_fence_of_four_backticks_or_tildes_hides_the_fences_and_tables_inside_it(self):
        row = "| a | BLOCKED | x |\n"
        self.assertEqual(self.ids("````\n```\n"+TABLE+row+"```\n````\n"),[])
        self.assertEqual(self.ids("~~~~\n~~~\n"+TABLE+row+"~~~\n~~~~\n"),[])
        self.assertEqual(self.ids("```md\nx\n```\n\n"+TABLE+row),["a"])
        self.assertEqual(self.ids("````\n"+TABLE+row+"````\n\n"+TABLE+row.replace("a","b")),["b"])

    def test_a_comment_hides_what_it_covers_wherever_it_opens_and_closes(self):
        row = "| a | BLOCKED | x |\n"
        self.assertEqual(self.ids("text <!-- start\n"+TABLE+row+"-->\n"),[])
        self.assertEqual(self.ids("<!-- one -->\n"+TABLE+row),["a"])
        self.assertEqual(self.ids(TABLE+"| a | BLOCKED <!-- note --> | x |\n| b | PASS | y |\n"),["a","b"])
        self.assertEqual(self.ids("<!-- c1 --> text <!-- c2\n"+TABLE+row+"--> after\n"+TABLE+row.replace("a","b")),["b"])

    def test_an_escaped_pipe_stays_in_its_cell_and_the_header_may_be_emphasised_or_say_status(self):
        found = rows_of("| Row | Command | Result |\n|---|---|---|\n| a | `x \\| y` | BLOCKED: waits |\n")
        self.assertEqual([(name,result) for name,result,_ in found],[("a","BLOCKED: waits")])
        for header in ("| Row | **Result** |","| Row | `Result` |","| Gate | Status |"):
            with self.subTest(header):
                self.assertEqual(len(rows_of(header+"\n|---|---|\n| a | PASS |\n")),1)
