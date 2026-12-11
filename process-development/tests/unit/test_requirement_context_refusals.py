"""A Requirement's measured hierarchy is refused whenever its native inventory is incomplete or contradictory."""
import unittest

import test_requirement_context as base
from kit.runtime.dispatch import Refused
from kit.runtime.requirement_context import requirement_context


class HierarchyRefusalTests(unittest.TestCase):
    setUp = base.RequirementContextTests.setUp
    read = base.RequirementContextTests.read
    observe = base.RequirementContextTests.observe

    def test_each_inconsistent_native_inventory_is_refused_with_its_reason(self):
        def wrong_type(number, kind):
            return lambda self: self.issues[number].update(type=dict(name=kind))
        table = [
            ("positive Requirement number", lambda self: None, 0),
            ("is not the requested Requirement", wrong_type(2, "Task"), 2),
            ("needs its native Feature parent", wrong_type(1, "Requirement"), 2),
            ("conflicting parents", lambda self: self.children.update({1: [2, 6, 4]}), 2),
            ("Question inventory changed", lambda self: self.size.return_value.update(questions=0), 2),
        ]
        for message, change, number in table:
            with self.subTest(message):
                self.setUp()
                change(self)
                with self.assertRaisesRegex(Refused, message):
                    requirement_context(self.binding, number, read=self.read, size=self.size)

    def test_incomplete_repeated_or_foreign_record_pages_are_refused(self):
        original = self.read
        def incomplete(args):
            return [] if args[-1].endswith("/sub_issues?per_page=100") and "/issues/2/" in args[-1] else original(args)
        def repeated(args):
            result = original(args)
            return result + result if "/comments?" in args[-1] and "/issues/4/" in args[-1] and result[0] else result
        def foreign(args):
            result = original(args)
            if "/comments?" in args[-1] and "/issues/4/" in args[-1]:
                for row in result[0]:
                    row["issue_url"] = row["issue_url"].replace("/issues/4", "/issues/9")
            return result
        for message, reader in (("incomplete sub_issues inventory", incomplete), ("repeated comments record", repeated),
                                ("comment belongs to another issue", foreign)):
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                requirement_context(self.binding, 2, read=reader, size=self.size)
        self.binding["project"]["baselineBugs"] = dict(taskTemplate=".github/ISSUE_TEMPLATE/task.yml")
        self.assertEqual(self.observe()["filing"]["taskTemplate"], ".github/ISSUE_TEMPLATE/task.yml")
