import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.requirement_context import written_scope


class RequirementWrittenScopeTests(unittest.TestCase):
    def scope(self, body):
        return written_scope({"number": 7, "title": "Return the current status", "state": "open", "body": body})

    def test_reviewer_suggestions_do_not_become_acceptance_criteria(self):
        scope = self.scope("### Outcome\nShow the current status.\n### Acceptance criteria\n"
                           "- [ ] 1. Show the signed status.\n### Reviewer suggestions\n"
                           "- [ ] 2. Add an analytics dashboard.")
        self.assertEqual(scope["criteria"], ["Show the signed status."])
        self.assertEqual(scope["outcomes"], ["Show the current status."])

    def test_owner_rulings_remain_context_without_importing_the_criteria_ledger(self):
        scope = self.scope('### Decisions\nUse the signed record.\n<!-- criteria-ledger {"schema":1} -->\n'
                           '### Acceptance criteria\n- [x] 1. Display the status.')
        self.assertEqual(scope["decisionContext"], ["Use the signed record."])
        self.assertEqual(scope["criteria"], ["Display the status."])

    def test_missing_criterion_numbers_prevent_registration_of_a_partial_scope(self):
        with self.assertRaisesRegex(Refused, "nonsequential acceptance criteria on #7"):
            self.scope("### Acceptance criteria\n- [ ] 1. Display the status.\n- [ ] 3. Keep its timestamp.")
