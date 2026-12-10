"""Iteration preparation: inconsistent scope inventories, open-work pinning and Task evidence changes."""
import copy
import unittest
from unittest.mock import Mock, patch

import test_preparation as base
from kit.runtime.dispatch import Refused
from kit.runtime.preparation import iteration_scope, open_work, preparation_reviews, preparation_task
from test_effects import MemoryStore


class ScopeInventoryTests(unittest.TestCase):
    setUp = base.PreparationInventoryTests.setUp
    read = base.PreparationInventoryTests.read

    def test_inconsistent_identities_types_and_parents_are_reported_or_refused(self):
        duplicate = copy.deepcopy(self.rows[2])
        duplicate["id"] = "copy"
        self.rows.append(duplicate)
        with self.assertRaisesRegex(Refused, "inconsistent issue identities"):
            iteration_scope(self.binding, "now", read=self.read)
        self.rows.pop()
        self.rows[6]["content"]["parent"] = dict(number=1, repository=dict(nameWithOwner="o/r"))
        self.rows[0]["iteration"] = dict(iterationId="now")
        gaps = iteration_scope(self.binding, "now", read=self.read)["gaps"]
        self.assertIn(dict(issue=7, parent=1, reason="Bug must be top level"), gaps)
        self.rows[6]["content"]["parent"] = None
        self.rows[8]["content"]["issueType"] = None
        self.rows[8]["iteration"] = dict(iterationId="now")
        self.assertIn(dict(issue=9, reason="selected issue has no native type"),
                      iteration_scope(self.binding, "now", read=self.read)["gaps"])
        self.rows[8]["content"]["issueType"] = dict(name="Question")
        self.rows[2]["content"]["parent"]["issueType"] = dict(name="Feature")
        with self.assertRaisesRegex(Refused, "native parent type changed"):
            iteration_scope(self.binding, "now", read=self.read)

    def test_unmeasurable_tasks_are_reported_without_hiding_the_rest_of_the_iteration(self):
        db = MemoryStore()
        db.state.update(project="o/r", owner=dict(machine="m"))
        self.binding["root"] = "checkout"
        with self.assertRaisesRegex(Refused, "outside the selected iteration"):
            preparation_reviews(dict(machine="m"), db, self.binding, "MVP1", lambda: True, Mock(), task=99, read=self.read)
        ready = Mock(side_effect=lambda _, n: dict(issue=n + 1, ready=True, gaps=[]))
        with patch("kit.runtime.preparation.open_work", return_value=("revision", [])), \
                patch("kit.runtime.preparation.preparation_task", side_effect=lambda b, s, n, **kw: dict(task=n)):
            result = preparation_reviews(dict(machine="m"), db, self.binding, "MVP1", lambda: True, Mock(), task=3,
                                         read=self.read, assess=Mock(side_effect=Refused("held")), ready=ready,
                                         review=Mock(side_effect=Refused("evidence changed")))
        stages = {(row["issue"], row["stage"]) for row in result["evidenceGaps"]}
        self.assertLessEqual({(3, "readiness"), (3, "prior-work-review"), (2, "requirement-review")}, stages)
        self.assertEqual(result["taskReadiness"], [])
        self.assertEqual(result["conflicts"], dict(ready=False, next="run-full-iteration-before-publication"))


class OpenWorkTests(unittest.TestCase):
    binding = dict(slug="o/r", branch="main")

    def page(self, nodes=None, *, total=1, more=False, cursor=None, head="a" * 40, name="main", slug="o/r"):
        nodes = [dict(number=3, headRefOid="b" * 40, baseRefOid="a" * 40)] if nodes is None else nodes
        return dict(data=dict(repository=dict(nameWithOwner=slug, defaultBranchRef=dict(name=name, target=dict(oid=head)),
                                              pullRequests=dict(totalCount=total, nodes=nodes,
                                                                pageInfo=dict(hasNextPage=more, endCursor=cursor)))))

    def test_open_work_is_pinned_to_one_default_branch_revision_and_a_complete_listing(self):
        self.assertEqual(open_work(self.binding, lambda args: self.page())[0], "a" * 40)
        cases = [
            ("cannot pin open work", [self.page(head="short")]),
            ("cannot pin open work", [self.page(name="other")]),
            ("changed during iteration preparation", [self.page(more=True, cursor="c1", total=2),
                                                      self.page(head="c" * 40, total=2)]),
            ("inconsistent open PR evidence", [self.page([dict(number=3, headRefOid="x", baseRefOid="a" * 40)])]),
            ("incomplete open PR pagination", [self.page(more=None)]),
            ("incomplete open PR pagination", [self.page(more=True, cursor="c1", total=2),
                                               self.page([dict(number=4, headRefOid="b" * 40, baseRefOid="a" * 40)],
                                                         more=True, cursor="c1", total=2)]),
            ("incomplete open PR inventory", [self.page(total=2)]),
        ]
        for message, pages in cases:
            with self.subTest(message, pages=len(pages)):
                replies = iter(pages)
                with self.assertRaisesRegex(Refused, message):
                    open_work(self.binding, lambda args: next(replies))


class TaskEvidenceTests(unittest.TestCase):
    def test_a_changed_task_state_or_linked_pr_is_refused_before_a_packet_is_built(self):
        binding = dict(slug="o/r", branch="main")
        scope = dict(tasks=[3], repository="o/r", iteration="now", items=[dict(issue=3, state="OPEN", parent=2)])
        history = dict(node="I3", state="OPEN", pulls=[dict(pr=10, state="OPEN", head="b" * 40)])
        issue = dict(node_id="I3", number=3, state="open", body="### Acceptance criteria\n\n- [ ] 1. Do it.\n")
        read = Mock(return_value=issue)
        with patch("kit.runtime.preparation.linked_pull_inventory", return_value=history):
            packet = preparation_task(binding, scope, 3, read=read, work=("a" * 40, [dict(number=10, headRefOid="b" * 40)]))
            self.assertEqual(packet["criteria"], [dict(number=1, text="Do it.")])
            with self.assertRaisesRegex(Refused, "outside the selected iteration"):
                preparation_task(binding, scope, 4, read=read, work=("a" * 40, []))
            with self.assertRaisesRegex(Refused, "linked PR changed"):
                preparation_task(binding, scope, 3, read=read, work=("a" * 40, [dict(number=10, headRefOid="c" * 40)]))
            merged = dict(history, pulls=[dict(pr=10, state="MERGED", head="b" * 40)])
        with patch("kit.runtime.preparation.linked_pull_inventory", return_value=merged), \
                self.assertRaisesRegex(Refused, "linked PR changed"):
            preparation_task(binding, scope, 3, read=read, work=("a" * 40, [dict(number=10, headRefOid="b" * 40)]))
        with patch("kit.runtime.preparation.linked_pull_inventory", return_value=dict(history, state="CLOSED")), \
                self.assertRaisesRegex(Refused, "state changed"):
            preparation_task(binding, scope, 3, read=read, work=("a" * 40, []))
