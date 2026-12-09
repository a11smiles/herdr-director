import unittest

from kit.runtime.task_completion import failed_completion_gates


class CompletionGateTests(unittest.TestCase):
    def setUp(self):
        self.packet = dict(task={"criterionProblems": []}, pull={"unresolved": [], "mergeable": "MERGEABLE",
                           "reviewedHead": True}, metadata={"current": True, "valid": True},
                           qaGate={"required": False}, trunk={"required": False},
                           exemptions={"required": False}, provenance={"required": False})

    def test_failed_delivery_conditions_each_name_their_own_gate(self):
        self.packet.update(task={"criterionProblems": ["missing QA"]},
                           pull={"unresolved": ["thread"], "mergeable": "CONFLICTING", "reviewedHead": False},
                           metadata={"current": False, "valid": True}, qaGate={"required": True, "passed": False},
                           trunk={"required": True, "passed": False}, exemptions={"required": True, "eligible": False},
                           provenance={"required": True, "exit": 2})
        self.assertEqual(failed_completion_gates(self.packet),
                         ["criteria", "threads", "mergeable", "reviewed", "metadata", "qa", "trunk", "exemptions", "provenance"])

    def test_required_provenance_needs_an_observed_successful_exit(self):
        for receipt, failures in (({"required": False}, []), ({"required": True}, ["provenance"]),
                                  ({"required": True, "exit": 0}, []), ({"exit": 2}, ["provenance"])):
            with self.subTest(receipt=receipt):
                self.packet["provenance"] = receipt
                self.assertEqual(failed_completion_gates(self.packet), failures)
