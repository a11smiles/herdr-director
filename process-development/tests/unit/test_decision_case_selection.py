import unittest
from unittest.mock import patch

from kit.runtime.case_evidence import decision_cases


class DecisionCaseSelectionTests(unittest.TestCase):
    def setUp(self):
        self.contract = dict(id="checkpoint", criterion="The neighboring checkpoint survives.",
                             caseCheck=dict(expected={"checkpoint": "present"}, verification="Read the neighboring checkpoint.",
                                            decisions=["completion"]))
        self.state = {"tasks": {"41": {"probeContracts": [self.contract]}}}

    def test_an_unrelated_stage_does_not_run_a_completion_probe(self):
        with patch("kit.runtime.worker_receipts.source_for") as source:
            self.assertEqual(decision_cases({}, self.state, 41, "approve"), {})
        source.assert_not_called()

    def test_the_decision_measures_its_contract_against_the_assigned_issue_source(self):
        config = {"project": "org/project"}
        source = {"revision": "a" * 40}
        measured = {"checkpoint": {"status": "matched"}}
        with patch("kit.runtime.worker_receipts.source_for", return_value=source) as lookup, \
             patch("kit.runtime.case_evidence.measure_cases", return_value=measured) as probe:
            self.assertEqual(decision_cases(config, self.state, 41, "completion"), measured)
        lookup.assert_called_once_with(config, self.state, 41)
        probe.assert_called_once_with(config, source, {"id": "41/completion"}, [self.contract])

    def test_unavailable_evidence_reports_the_exact_check_the_director_still_owes(self):
        with patch("kit.runtime.worker_receipts.source_for", side_effect=OSError("source unavailable")):
            result = decision_cases({"project": "org/project"}, self.state, 41, "completion")
        self.assertEqual(result, {"checkpoint": {
            "status": "unknown", "owner": "director", "criterion": self.contract["criterion"],
            "predicate": {"checkpoint": "present"}, "observed": None,
            "verification": "Read the neighboring checkpoint."}})
