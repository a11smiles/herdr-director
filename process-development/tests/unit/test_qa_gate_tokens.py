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


class ReviewerRowTests(unittest.TestCase):
    def test_reviewer_passes_only_on_a_row_whose_own_text_names_the_delivery_reviewer(self):
        check = load()["check_tables"]
        owned = table(["G27","`gates`",HEAD,"none","The delivery reviewer runs the pushed-head gates","REVIEWER"])
        self.assertEqual(check(owned,HEAD,["G27"]),[])
        for row in (["unit","`pnpm test`",HEAD,"0","unit tests passed","REVIEWER"],
                    ["unit","`pnpm test`",HEAD,"none","not measured","**REVIEWER**: run by the delivery reviewer"]):
            with self.subTest(row):
                self.assertEqual(check(table(row),HEAD,["unit"]),["G13: row unit is REVIEWER but its own text does not say the delivery reviewer runs it"])


class GateDefinitionTests(unittest.TestCase):
    def test_the_binding_gate_text_does_not_contradict_its_own_token_sentence(self):
        text = " ".join((KIT/"definitions/qa-gate.md").read_text().split())
        self.assertIn("Each row is PASS, FAIL, BLOCKED, `PENDING-PUBLICATION` or `REVIEWER`, with its evidence;",text)
        self.assertIn("every non-exempt row is PASS (or `REVIEWER`) at the PR's exact head",text)
        self.assertIn("a row whose own text says the delivery reviewer runs it at review time is `REVIEWER`, and on any other row "
                      "`REVIEWER` fails like an unexecuted row.",text)
        self.assertNotIn("Each row is PASS, FAIL or BLOCKED",text)
