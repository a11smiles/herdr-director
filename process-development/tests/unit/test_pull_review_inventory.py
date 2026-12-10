import re
import unittest
from unittest.mock import Mock, patch

from kit.runtime import pull_review
from kit.runtime.pull_review import Refused, owner_review_dependencies, verified_billing_checks

HEAD = "a" * 40


class BadInput(Exception):
    pass


def gate(proven=None, error=None):
    def billing_disabled(slug, head, runs, read, *, expected_runs):
        if error:
            raise error
        return set(runs) if proven is None else proven
    return {"SCANNING": re.compile(r"Analyze \(.+\)"), "billing_disabled": billing_disabled, "BadInput": BadInput}


def run_row(name, *, status="COMPLETED", conclusion="SUCCESS", number=1):
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion, "databaseId": number}


class VerifiedBillingTests(unittest.TestCase):
    binding = dict(slug="o/r")

    def verify(self, rows, **kw):
        with patch.object(pull_review.runpy, "run_path", return_value=gate(**kw)):
            return verified_billing_checks(self.binding, HEAD, rows, Mock())

    def test_run_ids_are_returned_only_when_billing_explains_every_hosted_failure(self):
        failed = [run_row("Analyze (python)", conclusion="FAILURE", number=9), run_row("Analyze (js)", conclusion="FAILURE", number=4),
                  run_row("lint"), run_row("docs", conclusion="SKIPPED"), run_row("docs-lint", conclusion="NEUTRAL"),
                  {"__typename": "StatusContext", "state": "SUCCESS", "context": "ci"}]
        self.assertEqual(self.verify(failed), [4, 9])
        self.assertEqual(self.verify([run_row("lint")]), [])
        refused = {
            "pending status": [{"__typename": "StatusContext", "state": "PENDING", "context": "ci"}],
            "running check": [run_row("Analyze (python)", status="IN_PROGRESS")],
            "other failure": [run_row("lint", conclusion="FAILURE")],
            "cancelled scan": [run_row("Analyze (python)", conclusion="CANCELLED")],
            "no run id": [run_row("Analyze (python)", conclusion="FAILURE", number=None)],
            "skipped scan": [run_row("Analyze (python)", conclusion="SKIPPED")],
        }
        for name, rows in refused.items():
            with self.subTest(name):
                self.assertEqual(self.verify(rows), [])
        self.assertEqual(self.verify(failed, proven=set()), [])
        with self.assertRaisesRegex(Refused, "could not verify hosted billing refusal"):
            self.verify(failed, error=BadInput("changed"))


class OwnerDependencyEdgeTests(unittest.TestCase):
    def setUp(self):
        self.binding = dict(slug="org/project", project=dict(review=dict(queue=dict(needsReviewStatus="Needs Review"))))

    def edge(self, number, kind="Task", parent="P", state="OPEN", repo="org/project", comments=()):
        return dict(id=str(number), number=number, state=state, issueType=dict(name=kind) if kind else None,
                    parent=dict(id=parent), repository=dict(nameWithOwner=repo),
                    comments=dict(nodes=[dict(body=b) for b in comments]))

    def reply(self, edges, *, total=None, more=False, cursor=None, number=8, kind="Task", slug="org/project", parent="P",
              errors=None):
        task = dict(id="T", number=number, issueType=dict(name=kind), parent=dict(id=parent) if parent else None,
                    blockedBy=dict(nodes=edges, totalCount=len(edges) if total is None else total,
                                   pageInfo=dict(hasNextPage=more, endCursor=cursor)))
        reply = dict(data=dict(repository=dict(nameWithOwner=slug, issue=task)))
        return dict(reply, errors=errors) if errors else reply

    def read(self, *replies, board=None, binding=None):
        with patch.object(pull_review, "status_queue", return_value=board or dict(items=[])):
            return owner_review_dependencies(binding or self.binding, 8, read=Mock(side_effect=list(replies)))

    def test_unanswered_questions_and_sibling_tasks_in_the_review_queue_are_owner_dependencies(self):
        board = dict(items=[dict(node=str(i)) for i in (5, 6, 7)])
        edges = [self.edge(5), self.edge(6, "Question", comments=["Needs an answer"]),
                 self.edge(7, "Question", comments=["**Answered**"]), self.edge(9, state="CLOSED"),
                 self.edge(10, repo="other/repo"), self.edge(11, "Question")]
        with patch.object(pull_review.runpy, "run_path", return_value=dict(answered_comment=lambda text: "Answered" in text)):
            self.assertEqual(self.read(self.reply(edges), board=board), [5, 6])
            self.assertEqual(self.read(self.reply(edges[:1], total=2, more=True, cursor="n"),
                                       self.reply(edges[1:2], total=2), board=board), [5, 6])
            self.assertEqual(self.read(self.reply([self.edge(9, state="CLOSED")]), board=board), [])
            self.assertEqual(owner_review_dependencies(dict(slug="o/r", project={}), 8, read=Mock()), [])
            cases = {
                "api errors": ([self.reply([], errors=[1])], "incomplete native dependency inventory"),
                "other task": ([self.reply([], number=9)], "another Task"),
                "other repo": ([self.reply([], slug="x/y")], "another Task"),
                "not a task": ([self.reply([], kind="Bug")], "another Task"),
                "duplicate edge": ([self.reply([self.edge(5), self.edge(5)])], "duplicate dependency identity"),
                "untyped edge": ([self.reply([self.edge(5, kind=None)])], "cannot verify dependency type"),
                "parentless task": ([self.reply([self.edge(5)], parent=None)], "cannot verify dependency type"),
                "short count": ([self.reply([self.edge(5)], total=2)], "incomplete native dependency count"),
                "page identity": ([self.reply([self.edge(5)], total=2, more=True, cursor="n"),
                                   self.reply([self.edge(6)], total=3)], "dependency inventory changed"),
                "no cursor": ([self.reply([self.edge(5)], total=2, more=True)], "incomplete dependency pagination"),
                "repeat cursor": ([self.reply([self.edge(5)], total=3, more=True, cursor="n"),
                                   self.reply([self.edge(6)], total=3, more=True, cursor="n")],
                                  "incomplete dependency pagination"),
            }
            for name, (replies, message) in cases.items():
                with self.subTest(name), self.assertRaisesRegex(Refused, message):
                    self.read(*replies, board=board)


if __name__ == "__main__":
    unittest.main()
