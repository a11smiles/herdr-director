"""The rows QA may change when a stale record comes back to it: every unsettled row, and the rows the delivery review's
findings name by their id as written in the id cell; a row with a result of FAIL only when a finding names it."""
import unittest

from kit.runtime import qa_record

GATES = "| Gate | Result | Evidence |\n| --- | --- | --- |\n"
MATRIX = "| Row | Command | Head | Exit | Summary | Result |\n| --- | --- | --- | --- | --- | --- |\n"
REPORT = (MATRIX+"| build | `b` | h | 0 | built | PASS |\n| check:tests | `t` | h | 1 | broke | FAIL |\n| lint | `l` | h | none | none | BLOCKED |\n\n"
          +GATES+"| G1 | PENDING | x |\n| G13 | FAIL | y |\n| G27 | PASS | z |\n")


def named(*findings):
    return [key for key in qa_record.changeable_rows(REPORT,findings)]


class ChangeableRowsTests(unittest.TestCase):
    def test_a_row_that_failed_is_changeable_only_when_a_finding_names_it_and_a_common_word_is_not_an_id(self):
        self.assertEqual(named(),[("lint",1),("G1",1)])
        self.assertEqual(named("The build is slow and the tests are flaky."),[("lint",1),("G1",1)])
        self.assertEqual(named("G13 reports a failure.","Row `build` is wrong, as is row lint."),
                         [("lint",1),("G1",1),("build",1),("G13",1)])
        self.assertEqual(named("check:tests did not run on the head."),[("lint",1),("G1",1),("check:tests",1)])

    def test_an_id_is_named_whole_never_as_a_part_of_another_id_or_word(self):
        self.assertEqual(named("G1 is stale and G2 is fine.","See G130 and G13-x and xG27."),[("lint",1),("G1",1)])
        self.assertEqual(qa_record.mentioned_rows(REPORT,["the gate G27, or “build”"]),["build","G27"])

    def test_of_rows_sharing_an_id_only_the_unsettled_one_and_a_named_id_s_rows_are_changeable(self):
        report = GATES+"| G27 | BLOCKED | a |\n\n"+GATES+"| G27 | FAIL | real |\n| G27 | PENDING | b |\n"
        self.assertEqual(qa_record.changeable_rows(report,[]),[("G27",1),("G27",3)])
        self.assertEqual(qa_record.changeable_rows(report,["G27 is wrong"]),[("G27",1),("G27",3),("G27",2)])
        flipped = report.replace("| G27 | FAIL | real |","| G27 | PASS | flipped |")
        self.assertEqual(qa_record.changed_rows(report,flipped,[("G27",1),("G27",3)]),["G27"])
