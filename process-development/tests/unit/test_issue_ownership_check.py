"""Existing issue owners block filing an equivalent issue and are named in the refusal."""
import unittest
from unittest.mock import patch

from kit.runtime import issue_ownership
from kit.runtime.dispatch import Refused


class OwnershipCheckTests(unittest.TestCase):
    def test_other_owners_are_named_and_no_owner_allows_filing(self):
        row = dict(title="t", body="b")
        with patch.object(issue_ownership, "other_owners", return_value=[]) as search:
            self.assertIsNone(issue_ownership.check_ownership(dict(slug="o/r"), "Task", 3, row))
        search.assert_called_once_with(dict(slug="o/r"), "Task", 3, row)
        found = [dict(issue=17, parent=7, state="closed"), dict(issue=18, parent=8, state="open")]
        with patch.object(issue_ownership, "other_owners", return_value=found), \
                self.assertRaisesRegex(Refused, r"existing Task ownership needs reconciliation.*#17 under #7, #18 under #8"):
            issue_ownership.check_ownership(dict(slug="o/r"), "Task", 3, row)

    def test_search_phrases_use_the_first_words_and_comparisons_ignore_case_and_spacing(self):
        self.assertEqual(issue_ownership.normalized("  Return\n THE   Reason "), "return the reason")
        self.assertEqual(issue_ownership.phrase("Given_a stored-reason, then: 1 2 3 4 5 6 7 8 9 10 11 12 13"),
                         "Given a stored reason then 1 2 3 4 5 6 7")
        self.assertEqual(issue_ownership.phrase("!!! ---"), "")
        self.assertEqual(len(issue_ownership.phrase("x" * 300)), 100)


if __name__ == "__main__":
    unittest.main()
