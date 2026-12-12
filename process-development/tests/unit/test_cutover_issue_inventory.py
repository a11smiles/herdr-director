import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.scope_intake import latest_issue


class CutoverIssueInventoryTests(unittest.TestCase):
    def read(self, repository, total, numbers):
        return Mock(return_value={"data":{"repository":{"nameWithOwner":repository, "issues":{
            "totalCount":total, "nodes":[{"number":number} for number in numbers]}}}})

    def test_cutover_takes_the_newest_issue_number_of_the_same_repository_only(self):
        for repository, reply, expected in (("org/new", self.read("org/new", 0, []), 0),
                                            ("org/app", self.read("Org/App", 3, [47]), 47)):
            with self.subTest(repository=repository):
                self.assertEqual(latest_issue(repository, reply), expected)
        with self.subTest("a different repository"), self.assertRaises(Refused):
            latest_issue("org/app", self.read("org/another", 3, [47]))
