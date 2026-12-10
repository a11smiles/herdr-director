import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.scope_intake import latest_issue


class CutoverIssueInventoryTests(unittest.TestCase):
    def read(self, repository, total, numbers):
        return Mock(return_value={"data":{"repository":{"nameWithOwner":repository, "issues":{
            "totalCount":total, "nodes":[{"number":number} for number in numbers]}}}})

    def test_new_repository_starts_with_no_historical_issue_numbers(self):
        self.assertEqual(latest_issue("org/new", self.read("org/new", 0, [])), 0)

    def test_cutover_uses_the_newest_issue_number_even_if_issue_numbers_have_gaps(self):
        self.assertEqual(latest_issue("org/app", self.read("Org/App", 3, [47])), 47)

    def test_a_different_repository_cannot_establish_the_cutover(self):
        with self.assertRaises(Refused):
            latest_issue("org/app", self.read("org/another", 3, [47]))
