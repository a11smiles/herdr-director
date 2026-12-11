import hashlib
import unittest
from unittest.mock import patch

from kit.runtime.case_evidence import measure_cases


class QaCaseMeasurement(unittest.TestCase):
    head = "b" * 40
    check = {"command": ["verify-checkpoint"], "expected": {"checkpoint": "present"},
             "verification": "Read the neighboring checkpoint."}

    def measure(self, execute):
        with patch("kit.runtime.case_evidence.checkout", return_value="tree") as checkout, \
             patch("kit.runtime.case_evidence.worker_argv", return_value=["worker"]), \
             patch("kit.runtime.case_evidence.mount_checkout", return_value=["isolated"]):
            result = measure_cases({"project": "org/project", "workerImage": "worker-image"},
                                   {"revision": self.head, "repository": "repo"}, {"id": "qa-action"},
                                   [{"id": "case", "criterion": "A neighboring checkpoint survives.",
                                     "caseCheck": self.check}], execute=execute)
        self.assertEqual(checkout.call_args.args[-1], self.head)
        self.assertFalse(checkout.call_args.kwargs["writable"])
        return result["case"]

    def test_qa_verifies_the_named_observation_on_the_assigned_revision(self):
        evidence = b'{"checkpoint":"present"}'
        def execute(argv, image, command, wait_timeout):
            self.assertEqual((argv, image, command, wait_timeout),
                             (["isolated"], "worker-image", self.check["command"], 60))
            return 0, evidence
        result = self.measure(execute)
        self.assertEqual((result["status"], result["observed"], result["head"], result["outputSha256"]),
                         ("verified", self.check["expected"], self.head, hashlib.sha256(evidence).hexdigest()))

    def test_qa_keeps_inconclusive_output_and_failed_commands_open(self):
        for code, output in [(1, b'{"checkpoint":"present"}'), (0, b'{"other":"present"}'),
                             (0, b"invalid"), (0, b" " * 8200)]:
            with self.subTest(code=code, size=len(output)):
                result = self.measure(lambda *_, **kwargs: (code, output))
                self.assertEqual((result["status"], result["exit"], result["verification"]),
                                 ("unknown", code, self.check["verification"]))

    def test_worker_unavailability_returns_a_qa_owned_unverified_case(self):
        def unavailable(*_, **kwargs):
            raise OSError("worker unavailable")
        result = self.measure(unavailable)
        self.assertEqual((result["status"], result["owner"], result["observed"], result["exit"]),
                         ("unknown", "qa", None, None))
