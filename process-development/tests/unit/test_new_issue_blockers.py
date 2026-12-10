import unittest
from unittest.mock import patch

from test_new_issue_options import load_new_issue
from test_new_issue_remote import issue, item, iteration


class NewIssueBlockerTests(unittest.TestCase):
    def setUp(self):
        self.n = load_new_issue(self)
        self.status = self.n["set_status"]
        self.P = self.n["Parent"]
        self.ordered = [iteration(k) for k in range(1, 6)]

    def read(self, records):
        def read_back(number, repository=None, **kwargs):
            return records[number]
        return patch.dict(self.n["read_issue"].__globals__, {"read_back": read_back})

    def fields(self, kind, iteration_title=None, parent=None, blocked=(), labels=(), body=None):
        return {"Type": kind, "Labels": list(labels), "Parent": parent, "Blocked-by": list(blocked),
                "Iteration": iteration_title, "Body": body, "Project": "7", "Milestone": "M", "Status": "Todo"}

    def test_an_issue_is_read_as_its_own_kind_and_a_question_names_the_issues_it_blocks(self):
        records = {1: self.fields("Task", "MVP2", 9, [4, 3]), 2: self.fields(None, labels=["question"]),
                   3: self.fields("Bug", labels=["question"]),
                   4: self.fields("Question", body="### What it blocks\n\n#7, #8\n"),
                   5: self.fields("Question", body="### What it blocks\n\n- #7\n"),
                   6: self.fields("Question", body="### What it blocks\n\nit does not block #5\n"),
                   7: self.fields("Question", body="### Other\n#3")}
        with self.read(records):
            read = self.n["read_issue"]
            self.assertEqual(read(1), self.P(1, "Task", "MVP2", 9, (4, 3), ()))
            self.assertEqual(read(2).kind, "Question")
            self.assertEqual(read(3).kind, "Bug")
            self.assertEqual(read(3, as_blocker=True).kind, "Question")
            self.assertEqual(read(4).question_targets, (7, 8))
            self.assertEqual(read(5).question_targets, (7,))
            self.assertEqual(read(6).question_targets, ())
            self.assertEqual(read(7).question_targets, ())
            self.assertIsNone(self.n["read_parent"](None))
            self.assertEqual(self.n["read_parent"](1).number, 1)
            blockers, parents = self.n["read_blockers"]([1, 3], self.P(9, "Requirement", None))
            self.assertEqual([b.number for b in blockers], [1, 3])
            self.assertEqual(sorted(parents), [9])
            records[9] = self.fields("Requirement")
            blockers, parents = self.n["read_blockers"]([1], None)
            self.assertEqual(sorted(parents), [9])

    def test_a_blocker_is_refused_with_the_blocker_to_remove_unless_the_dependency_boundary_allows_it(self):
        refusal = self.n["refusal_for"]
        feature, requirement = self.P(8, "Feature", "MVP1"), self.P(20, "Requirement", "MVP1", 8)
        under = lambda number, kind, parent: self.P(number, kind, "MVP1", parent)
        parents = {8: feature, 20: requirement, 9: self.P(9, "Feature", "MVP2")}
        self.assertIsNone(refusal("Task", requirement, under(30, "Task", 20), parents))
        self.assertIsNone(refusal("Requirement", feature, under(21, "Requirement", 8), parents))
        self.assertIsNone(refusal("Requirement", feature, under(22, "Requirement", 9), parents))
        self.assertIsNone(refusal("Bug", None, self.P(5, "Bug", None), parents))
        self.assertIsNone(refusal("Task", requirement, self.P(100, "Question", None, 20, (), (31,)), parents, 31))
        cases = [
            (("Task", requirement, under(31, "Task", 21), parents), "--blocked-by 31 is a Task under no parent; a Task is blocked only by a Task under the same Requirement (#20): remove --blocked-by 31"),
            (("Task", requirement, under(31, "Bug", 20), parents), "a Task is blocked only by a Task under the same Requirement (#20)"),
            (("Task", feature, under(31, "Task", 8), parents), "the Task's parent #8 is a Feature, not a Requirement, so it takes no blocker: remove --blocked-by 31"),
            (("Task", None, under(31, "Task", 20), parents), "is outside the Task dependency boundary: remove --blocked-by 31"),
            (("Feature", None, self.P(5, "Bug", None), parents), "--blocked-by 5 (Bug) is outside the Feature dependency boundary"),
            (("Bug", None, self.P(5, None, None), parents), "(no-type issue) is outside the Bug dependency boundary"),
            (("Requirement", feature, under(22, "Task", 9), parents), "is a Task under #9 (Feature); a Requirement is blocked only by a Requirement under the same Feature (#8)"),
        ]
        for args, message in cases:
            with self.subTest(message=message):
                self.assertIn(message, refusal(*args))

    def test_cross_feature_blockers_are_removed_with_one_line_each_and_the_needed_moves_are_listed(self):
        own, other = self.P(8, "Feature", "MVP1", None, (9,)), self.P(9, "Feature", "MVP4")
        same = self.P(21, "Requirement", "MVP1", 8)
        away = self.P(22, "Requirement", "MVP4", 9)
        lines = self.n["removal_lines"](own, [same, away], [(8, 9, False)])
        self.assertEqual(lines, ["Blocker #21 is a Requirement of Feature #8: --blocked-by 21 is removed, because a Requirement that depends on another Feature has no blockers",
                                 "Blocker #22 is a Requirement of Feature #9, not of Feature #8: --blocked-by 22 is removed; Feature #8 is to be blocked by Feature #9",
                                 "The new Requirement is created with no blockers"])
        self.assertEqual(self.n["removal_lines"](own, [same], []), [])
        later = self.n["later"]
        self.assertEqual([later(self.ordered, "MVP1", "MVP2"), later(self.ordered, "MVP2", "MVP1"), later(self.ordered, "MVP1", None),
                          later(self.ordered, None, "MVP3"), later(self.ordered, "MVP2", "MVP2")], [True, False, True, False, False])
        with self.assertRaisesRegex(self.status.Failure, "a blocker's"):
            later(self.ordered, "MVP1", "Nope")
        move = self.n["move_line"]
        self.assertEqual(move((5, "Requirement", "MVP1"), (6, "Requirement", "MVP3")),
                         "Needed move (product owner, by hand on the project): #5 (Requirement, MVP1) is blocked by #6 (Requirement, MVP3): "
                         "move #5 to MVP3 or later, or #6 to MVP1 or earlier")
        self.assertIn("move #6 to MVP1 or earlier, or #5 to the backlog", move((5, "Requirement", "MVP1"), (6, "Requirement", None)))
        moves = self.n["iteration_moves"]
        kept = [self.P(6, "Requirement", "MVP3")]
        got = moves(5, "Requirement", "MVP1", kept, own, [(8, 9, False)], {9: other}, self.ordered)
        self.assertEqual(len(got), 2)
        self.assertIn("#8 (Feature, MVP1) is blocked by #9 (Feature, MVP4)", got[1])
        self.assertEqual(moves(5, "Task", "MVP1", kept, own, [], {}, self.ordered), [])
        self.assertEqual(moves(5, "Requirement", None, kept, own, [], {}, self.ordered), [])

    def test_the_sub_issues_of_a_feature_are_read_page_by_page_by_repository_and_number(self):
        children = self.n["feature_children"]
        def sub(number, kind, labels=(), iteration_title=None, repository="example/project", on_project=True):
            node = issue(kind, labels, items=[item(iteration=iteration_title)] if on_project else [])
            return {"number": number, "repository": {"nameWithOwner": repository}, "issueType": {"name": kind} if kind else None,
                    "labels": node["labels"], "projectItems": node["projectItems"]}
        def page(nodes, more=False, cursor=None, own=True):
            return {"data": {"repository": {"issue": {"projectItems": {"nodes": [item(iteration="MVP2")] if own else []},
                                                      "subIssues": {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}}}}
        answers = [page([sub(1, "Requirement", iteration_title="MVP3"), sub(2, "Task"), sub(3, "Question", iteration_title="MVP1")], True, "c1"),
                   page([sub(4, "Requirement", on_project=False), sub(5, None, ["question"], repository="other/repo")], own=False)]
        seen = []
        def gh(*args):
            seen.append(args)
            return answers.pop(0)
        with patch.object(self.status, "gh", gh):
            found = children(9)
        self.assertEqual((found.iteration, found.item), ("MVP2", "ITEM"))
        self.assertEqual([(c.repository, c.number, c.iteration, c.item) for c in found.requirements],
                         [("example/project", 1, "MVP3", "ITEM"), ("example/project", 4, None, None)])
        self.assertEqual([(c.repository, c.number) for c in found.questions], [("example/project", 3), ("other/repo", 5)])
        self.assertIn("after=c1", seen[1])
        answers[:] = [page([], True, ""), ]
        with patch.object(self.status, "gh", gh), self.assertRaisesRegex(self.status.Failure, "no cursor"):
            children(9)
        answers[:] = [page([], own=False)]
        with patch.object(self.status, "gh", gh):
            off = children(9)
        self.assertEqual((off.iteration, off.item), (None, None))
