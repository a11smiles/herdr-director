import json
from pathlib import Path
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.task_security import prior_security_findings


class SecurityRecheckHistoryTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.storage = Path(area.name)
        self.head = "a" * 40
        self.old = "b" * 40
        self.state = dict(tasks={"7": dict(publication=dict(pr=77, head=self.head))},
                          stages={"7/development": []}, actions={})

    def correction(self, name, *, disposition="approved", **overrides):
        finding = dict(path="src/handler.py", line=12, level="R2", body="Check the assigned tenant.")
        packet = dict(issue=7, pr=77, gate="security", head=self.old, review=123, findings=[finding])
        packet.update(overrides)
        receipt = save_bytes(self.storage, json.dumps(packet).encode())
        self.state["actions"][name] = dict(disposition=disposition, gateEvidence=receipt, inputHead=self.old)
        self.state["stages"]["7/development"].append(name)
        return dict(id=receipt + "/0", review=123, head=self.old, finding=finding)

    def test_corrected_head_rechecks_only_prior_approved_security_corrections(self):
        previous = self.correction("fixed")
        self.correction("abandoned", disposition="interrupted")
        self.correction("metadata", gate="metadata")
        self.correction("current-head", head=self.head)
        self.assertEqual(prior_security_findings(self.state, 7, self.storage), [previous])

    def test_review_threads_from_another_task_pr_or_development_head_cannot_be_resolved(self):
        for wrong in (dict(issue=8), dict(pr=78), dict(head="c" * 40)):
            with self.subTest(wrong=wrong):
                self.state["stages"]["7/development"].clear()
                self.correction("wrong", **wrong)
                with self.assertRaisesRegex(Refused, "another correction"):
                    prior_security_findings(self.state, 7, self.storage)
