"""Requirement and Task sizing refuses every incomplete, ambiguous or foreign project observation."""
import copy
import unittest

import test_requirement_size as base
from kit.runtime.dispatch import Refused
from kit.runtime.requirement_size import collection, requirement_size, task_sizing


class SizingRefusalTests(unittest.TestCase):
    setUp = base.RequirementSizeTests.setUp
    page = base.RequirementSizeTests.page
    issue = base.RequirementSizeTests.issue
    read = base.RequirementSizeTests.read

    def altered(self, change):
        def read(args):
            result = copy.deepcopy(self.read(args))
            if args[0] != "project":
                change(args, result["data"] if "data" in result else result)
            return result
        return read

    def test_pagination_and_inventory_defects_in_a_collection_are_refused(self):
        rows = [dict(id="a"), dict(id="b")]
        full = dict(nodes=rows, totalCount=2, pageInfo=dict(hasNextPage=False, endCursor=None))
        self.assertEqual(collection(full, None), rows)
        cases = [
            ("inventory changed", dict(full, totalCount=-1)),
            ("incomplete requirement sizing inventory", dict(full, nodes=[dict(id="a"), None], totalCount=2)),
            ("incomplete requirement sizing inventory", dict(full, nodes=[dict(id="a"), dict(id="a")])),
            ("incomplete requirement sizing pagination", dict(full, pageInfo=dict(hasNextPage=True, endCursor=None))),
            ("incomplete requirement sizing pagination", dict(full, pageInfo=dict(hasNextPage="maybe", endCursor="c"))),
            ("missing requirement sizing records", dict(full, totalCount=3)),
        ]
        for message, page in cases:
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                collection(page, lambda cursor: self.fail("no further page expected"))
        first = dict(nodes=[dict(id="a")], totalCount=2, pageInfo=dict(hasNextPage=True, endCursor="c1"))
        with self.assertRaisesRegex(Refused, "inventory changed"):
            collection(first, lambda cursor: dict(nodes=[dict(id="b")], totalCount=3, pageInfo=dict(hasNextPage=False)))
        with self.assertRaisesRegex(Refused, "pagination"):
            collection(first, lambda cursor: dict(nodes=[dict(id="b")], totalCount=2, pageInfo=dict(hasNextPage=True, endCursor="c1")))

    def test_requirement_observations_that_changed_or_belong_elsewhere_are_refused(self):
        self.children = [self.issue(n, "Task") for n in (2, 3)]
        self.proposed = self.issue(9, "Task")
        def size(read=None, **kwargs):
            return requirement_size(self.binding, 1, read=read or self.read, **kwargs)
        for number, adding in ((0, None), (1, 0), (1, "old")):
            with self.subTest(number=number, adding=adding), self.assertRaisesRegex(Refused, "invalid Requirement or proposed Task"):
                requirement_size(self.binding, number, adding=adding, read=self.read)
        errors = lambda args: dict(errors=[1]) if args[0] != "project" else dict(id="P")
        with self.assertRaisesRegex(Refused, "incomplete requirement sizing observation"):
            size(errors)
        def other_issue(args, data):
            if "subIssues(first:" in args[3]:
                data["repository"]["issue"]["number"] = 99
        with self.assertRaisesRegex(Refused, "belongs to a different issue"):
            size(self.altered(other_issue))
        def not_requirement(args, data):
            if "subIssues(first:" in args[3]:
                data["repository"]["issue"]["issueType"] = dict(name="Task")
        with self.assertRaisesRegex(Refused, "require a Requirement"):
            size(self.altered(not_requirement))
        def two_placements(args, data):
            if "subIssues(first:" in args[3]:
                issue = data["repository"]["issue"]
                issue["projectItems"]["nodes"].append(copy.deepcopy(issue["projectItems"]["nodes"][0]))
                issue["projectItems"]["totalCount"] = 2
                issue["projectItems"]["nodes"][1]["id"] = "other"
        with self.assertRaisesRegex(Refused, "ambiguous project iteration"):
            size(self.altered(two_placements))
        def foreign_task(args, data):
            if "subIssues(first:" in args[3]:
                data["repository"]["issue"]["subIssues"]["nodes"][0]["repository"] = dict(nameWithOwner="x/y")
        with self.assertRaisesRegex(Refused, "another repository"):
            size(self.altered(foreign_task))
        def untyped(args, data):
            if "subIssues(first:" in args[3]:
                data["repository"]["issue"]["subIssues"]["nodes"][0]["issueType"] = None
        with self.assertRaisesRegex(Refused, "child issue type unavailable"):
            size(self.altered(untyped))
        def repeated(args, data):
            if "subIssues(first:" in args[3]:
                nodes = data["repository"]["issue"]["subIssues"]["nodes"]
                nodes[1] = dict(nodes[0], id="copy")
        with self.assertRaisesRegex(Refused, "duplicate direct Task"):
            size(self.altered(repeated))
        for bad in (dict(startDate="bad", duration=14), dict(startDate="2020-01-01", duration=0), dict()):
            def undated(args, data, bad=bad):
                if "subIssues(first:" in args[3]:
                    issue = data["repository"]["issue"]
                    issue["projectItems"]["nodes"][0]["iteration"] = dict(iterationId="current", **bad)
            with self.subTest(bad), self.assertRaisesRegex(Refused, "missing native Requirement iteration dates"):
                size(self.altered(undated), adding="new")
        self.proposed = self.issue(9, "Requirement")
        with self.assertRaisesRegex(Refused, "existing project Task"):
            size(adding=9)

    def test_a_task_needs_a_project_parent_that_is_a_requirement_listing_it(self):
        self.children = [self.issue(2, "Task")]
        def sizing(change):
            def read(args):
                result = self.read(args)
                if args[0] != "project" and "parent{number" in args[3]:
                    change(result["data"]["repository"])
                return result
            return task_sizing(self.binding, 2, read=read)
        self.assertEqual(sizing(lambda repository: None)["requirement"], 1)
        def parent(**changes):
            return lambda repository: repository["issue"]["parent"].update(changes)
        cases = [
            ("could not confirm the Task", lambda repository: repository.update(nameWithOwner="x/y")),
            ("could not confirm the Task", lambda repository: repository["issue"].update(number=7)),
            ("requires the Task's project parent", lambda repository: repository["issue"]["parent"].update(
                repository=dict(nameWithOwner="x/y"))),
            ("must belong to a Requirement or Bug", parent(issueType=dict(name="Feature"))),
            ("disagree on parentage", lambda repository: repository["issue"].update(number=2) or self.children.clear()),
        ]
        for message, change in cases:
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                self.children = [self.issue(2, "Task")]
                sizing(change)
        self.children = [self.issue(2, "Task")]
        self.assertIsNone(sizing(parent(issueType=dict(name="Bug"))))
