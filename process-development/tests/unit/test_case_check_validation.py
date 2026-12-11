import json
import unittest

from kit.runtime.case_evidence import require_cases, require_decision, validate_case
from kit.runtime.dispatch import Refused


def check(**changes):
    value = dict(command=["verify"], expected=dict(key="value"), verification="Read the value.")
    value.update(changes)
    return value


class CaseCheckValidationTests(unittest.TestCase):
    def test_a_complete_check_is_accepted_and_malformed_shapes_name_the_missing_part(self):
        validate_case(check(decisions=["approve", "completion"]))
        for bad in (None, {"command": ["x"]}, check(extra=1)):
            with self.subTest(bad=bad), self.assertRaisesRegex(Refused, "requires its command"):
                validate_case(bad)
        for decisions in ([], "approve", ["unknown"], ["approve", "approve"], [3]):
            with self.subTest(decisions=decisions), self.assertRaisesRegex(Refused, "name the decisions"):
                validate_case(check(decisions=decisions))

    def test_command_expected_values_and_verification_are_bounded(self):
        for bad in ([], "run", ["x"] * 33, [""], ["a\0b"], ["x" * 1025], [1]):
            with self.subTest(command=bad), self.assertRaisesRegex(Refused, "invalid case check command"):
                validate_case(check(command=bad))
        too_large = {f"k{n}": "v" * 300 for n in range(15)}
        for bad in ({}, [], {"k": " "}, {"": "v"}, {"k": 1}, {f"k{n}": "v" for n in range(17)}, too_large):
            with self.subTest(expected=bad), self.assertRaisesRegex(Refused, "named observable values"):
                validate_case(check(expected=bad))
        for bad in (3, "  ", "x" * 2049):
            with self.subTest(verification=bad), self.assertRaisesRegex(Refused, "named observable values"):
                validate_case(check(verification=bad))


class CaseRequirementTests(unittest.TestCase):
    row = dict(status="verified", owner="qa", criterion="c", verification="v", predicate={"k": "v"}, observed={"k": "v"})

    def test_qa_must_cite_exactly_the_measured_cases_and_unverified_rows_report_their_owner(self):
        for reported in (None, [], {}, {"other": self.row}, {"case": self.row, "extra": self.row}):
            with self.subTest(reported=reported), self.assertRaisesRegex(Refused, "cite every measured case"):
                require_cases({"case": self.row}, reported)
        unknown = dict(self.row, status="unknown", observed=None)
        with self.assertRaises(Refused) as raised:
            require_cases({"case": unknown}, {"case": unknown})
        detail = json.loads(str(raised.exception))
        self.assertEqual((detail["status"], detail["case"], detail["owner"], detail["observed"]), ("unknown", "case", "qa", None))

    def test_a_decision_without_dependent_probes_passes_and_one_without_a_source_is_refused(self):
        self.assertEqual(require_decision({}, {"tasks": {}}, 5, "approve"), {})
        state = {"tasks": {"5": {"probeContracts": [dict(id="p", criterion="c", caseCheck=check(decisions=["approve"]))]}}}
        with self.assertRaises(Refused) as raised:
            require_decision({}, state, 5, "approve")
        detail = json.loads(str(raised.exception))
        self.assertEqual((detail["owner"], detail["case"], detail["status"]), ("director", "p", "unknown"))


if __name__ == "__main__":
    unittest.main()
