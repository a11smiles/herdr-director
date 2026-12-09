from pathlib import Path
import tempfile
import unittest

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.task_security import prior_security_findings


class SecurityThreadHandoffTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.archive=Path(directory.name)
        self.original="a"*40
        self.repaired="b"*40
        self.finding={"path":"app.py","description":"Restore the required access check"}
        self.packet=dict(gate="security",head=self.original,issue=413,pr=440,review="review",findings=[self.finding])
        self.dev=dict(disposition="approved",inputHead=self.original)
        self.state=dict(tasks={"413":{"publication":{"pr":440,"head":self.repaired}}},
                        actions={"developer":self.dev},stages={"413/development":["developer"]})

    def findings(self):
        self.dev["gateEvidence"]=save_bytes(self.archive,canonical(self.packet))
        return prior_security_findings(self.state,413,self.archive)

    def test_verified_correction_carries_the_original_security_finding_to_the_new_revision(self):
        rows=self.findings()
        self.assertEqual(rows,[dict(id=self.dev["gateEvidence"]+"/0",review="review",
                                    head=self.original,finding=self.finding)])

    def test_current_revision_cannot_claim_its_own_findings_were_corrected(self):
        self.state["tasks"]["413"]["publication"]["head"]=self.original
        self.assertEqual(self.findings(),[])

    def test_correction_from_another_pr_cannot_resolve_this_prs_security_threads(self):
        self.packet["pr"]=441
        with self.assertRaisesRegex(Refused,"another correction"):
            self.findings()
