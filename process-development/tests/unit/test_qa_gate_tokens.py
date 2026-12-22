"""The QA gate check and the templates know the two fixed result tokens: PENDING-PUBLICATION passes only before the pull
request is published and fails after it, and REVIEWER is the delivery reviewer's own gate."""
from pathlib import Path
import unittest

from kit.runtime import settings
from test_qa_gate_check import HEAD,load,table

KIT = Path(settings.__file__).resolve().parents[1]


class GateTokenTests(unittest.TestCase):
    def test_pending_publication_is_allowed_only_before_publication_and_reviewer_is_not_a_finding(self):
        check = load()["check_tables"]
        lines = table(["unit","c",HEAD,"0","s","PASS"],["G17","c",HEAD,"none","hosted","PENDING-PUBLICATION"],
                      ["G27","c",HEAD,"none","reviewer","REVIEWER"])
        self.assertEqual(check(lines,HEAD,["unit","G17","G27"],published=False),[])
        self.assertEqual(check(lines,HEAD,["unit","G17","G27"]),["G13: row G17 is PENDING-PUBLICATION: measure it now the pull request is published"])

    def test_the_three_templates_name_both_tokens(self):
        for name in ("definitions/qa-matrix.md","definitions/qa-gate.md","templates/pr-body.md"):
            text = " ".join((KIT/name).read_text().split())
            with self.subTest(name):
                self.assertIn("PENDING-PUBLICATION",text)
                self.assertIn("REVIEWER",text)


class InstalledWordsTests(unittest.TestCase):
    def test_a_result_the_installed_check_accepted_is_still_accepted_and_one_it_held_still_holds(self):
        check = load()["check_tables"]
        for result in ("PASS-ok","PASS-1","**PASS**-checked","EXEMPT-ruled"):
            with self.subTest(result):
                lines = table(["unit","c",HEAD,"0",'"ruling"',result])
                self.assertEqual(check(lines,HEAD,["unit"]),[])
        self.assertEqual(check(table(["unit","c",HEAD,"0","s","FAIL-flaky"]),HEAD,["unit"]),["G13: row unit is FAIL"])
        self.assertEqual(check(table(["unit","c",HEAD,"0","s","BLOCKED-ci"]),HEAD,["unit"]),["G13: row unit is BLOCKED"])
