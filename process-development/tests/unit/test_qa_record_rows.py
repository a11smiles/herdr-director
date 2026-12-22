"""Which rows of a published QA record are stale: the RESULT cell of a real table row says it is blocked for this pull
request's own publication. A header row, a fenced example, a row blocked for something else, and a passing row are not."""
import unittest

from kit.runtime.qa_record import rows_of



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
