import copy
import io
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime.job_cli import train_queue
from kit.runtime.promotion import PromotionService, promotion_screen
from kit.runtime.promotion_finish import finish
from kit.runtime.train_candidates import train_inventory


class TrainDeliveredTests(unittest.TestCase):
    """A pull request of a registered Task rides a train only while the journal says that Task is delivered."""
    binding = dict(slug="o/r", branch="main", project=dict(train=dict(readyStatus="Ready")))
    head = "c" * 40

    def pull(self, number):
        return dict(id=f"P{number}", number=number, headRefOid=self.head, createdAt="2026-11-25T11:00:00Z", state="OPEN",
                    isDraft=False, baseRefName="main", repository=dict(nameWithOwner="o/r"))

    def node(self, issue, pr):
        return dict(id=f"I{issue}", number=issue, repository=dict(nameWithOwner="o/r"), issueType=dict(name="Task"),
                    comments=dict(nodes=[dict(id="C0", body="Ready at " + self.head)],
                                  pageInfo=dict(hasPreviousPage=False, startCursor="before")),
                    closedByPullRequestsReferences=dict(nodes=[pr], totalCount=1,
                                                        pageInfo=dict(hasNextPage=False, endCursor=None)))

    def inventory(self, issue=1, number=12):
        node = self.node(issue, self.pull(number))
        board = dict(items=[dict(issue=issue, node=node["id"])], project="P", status="Ready")
        def read_queue(binding, ready):
            with patch("kit.runtime.train_candidates.status_queue", return_value=board):
                return train_inventory(binding, ready, read=Mock(side_effect=[dict(data=dict(nodes=[node]))]),
                                       comments=lambda binding, pr, read: 0, on_trains=lambda binding, prs, read: {},
                                       metadata=lambda binding, rows: {}, hosted=lambda binding, rows: {})
        return read_queue

    def task(self, **fields):
        stage = fields.pop("stage", "complete")
        return dict(dict(stage=stage, completionCheck=dict(head=self.head, next="complete", pr=12, status="Ready"),
                         publication=dict(head=self.head, pr=12, merged=False)), **fields)

    def queue(self, state, issue=1):
        return train_queue(state, self.binding, self.inventory(issue))

    def test_a_task_that_owes_a_correction_at_its_ready_head_joins_no_train(self):
        owed = self.task(stage="development", correction="d" * 64, gateCorrection=dict(digest="d" * 64, head=self.head))
        said = io.StringIO()
        with patch("sys.stderr", said):
            result = self.queue(dict(tasks={"1": owed}, actions={}))
            self.queue(dict(tasks={"1": owed}, actions={}))
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["excluded"], [dict(issue=1, pr=12, head=self.head, reason="correction-owed")])
        # said once for this pull request, head and reason
        self.assertEqual(said.getvalue().count("PR #12"), 1)
        self.assertIn("correction-owed", said.getvalue())

    def test_a_delivered_task_with_nothing_owed_joins_the_train(self):
        result = self.queue(dict(tasks={"1": self.task()}, actions={}))
        self.assertEqual([row["pr"] for row in result["candidates"]], [12])
        self.assertEqual(result["excluded"], [])

    def test_a_pull_request_with_no_registered_task_keeps_the_rule_it_had(self):
        result = self.queue(dict(tasks={"7": self.task(stage="development", correction="d" * 64)}, actions={}))
        self.assertEqual([row["pr"] for row in result["candidates"]], [12])
        self.assertEqual(result["excluded"], [])

    def test_a_task_stopped_or_held_or_not_delivered_in_the_journal_joins_no_train(self):
        for name, fields, reason in (
                ("owner decision", dict(ownerDecision=dict(stage="development")), "task-held"),
                ("review stop", dict(reviewStop=dict(stage="conformance", receipt="r")), "task-held"),
                ("process defect hold", dict(processStep=dict(step="x", head=self.head)), "task-held"),
                ("back at development", dict(stage="development"), "not-delivered-in-journal"),
                ("delivered at another head", dict(completionCheck=dict(head="e" * 40, next="complete", pr=12, status="Ready")),
                 "not-delivered-in-journal")):
            with self.subTest(name), patch("sys.stderr", io.StringIO()):
                result = self.queue(dict(tasks={"1": self.task(**fields)}, actions={}))
                self.assertEqual(result["candidates"], [])
                self.assertEqual(result["excluded"], [dict(issue=1, pr=12, head=self.head, reason=reason)])

    def test_a_journal_that_cannot_be_read_carries_nothing_and_says_so(self):
        said = io.StringIO()
        with patch("sys.stderr", said):
            result = self.queue(None)
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["excluded"], [dict(issue=1, pr=12, head=self.head, reason="journal-unreadable")])
        self.assertIn("journal", said.getvalue())

    def test_a_built_train_whose_member_task_owes_a_correction_is_rebuilt_without_it(self):
        included = [dict(pr=12, head=self.head)]
        inventory = dict(candidates=[dict(included[0], issues=[1], created="2026-11-25T11:00:00Z")], excluded=[])
        owed = self.task(stage="development", gateCorrection=dict(digest="d" * 64, head=self.head), correction="d" * 64)
        run = SimpleNamespace(seam=SimpleNamespace(screen=promotion_screen), state=dict(tasks={"1": owed}, actions={}))
        service = PromotionService.__new__(PromotionService)
        with tempfile.TemporaryDirectory() as tmp, patch("kit.runtime.promotion.review_checkout", return_value=nullcontext(self.binding)), \
                patch("kit.runtime.promotion.train_inventory", return_value=inventory), patch("sys.stderr", io.StringIO()):
            returned = service.screen_for(run)(self.binding, "train/x", included, 9, Path(tmp))
        # the screen finds no candidate left, so the train that carries it no longer matches and is rebuilt without it
        self.assertFalse(returned["matched"])

    def test_a_train_does_not_merge_with_a_member_whose_task_returned_to_development_after_the_screen(self):
        train = dict(pr=17, head="a" * 40, base="b" * 40, body="1" * 64, merge=None)
        hosted = dict(branch="train/x", train=train)
        record = Mock(return_value=dict(included=[dict(pr=12, head=self.head, issue=1)]))
        merge = Mock(return_value=None)
        owed = self.task(stage="development", correction="d" * 64, gateCorrection=dict(digest="d" * 64, head=self.head))
        with tempfile.TemporaryDirectory() as tmp:
            def step(state):
                return finish({}, copy.deepcopy(hosted), "slot", dict(next="merge-verified-train", publication={}, metadata="m",
                                                                      provenance="p" * 64, descriptionIntent=dict(publication={}, metadata="m")),
                              state, Path(tmp), 3, record, Mock(return_value=copy.deepcopy(hosted)), Mock(), Mock(),
                              member_checks=Mock(return_value={}), merge=merge)
            _, dropped, _ = step(dict(tasks={"1": owed}, actions={}))
        merge.assert_not_called()
        self.assertEqual(dropped["next"], "drop-failed-member-checks")
        self.assertEqual({k: dropped["failedMembers"]["12"][k] for k in ("pr", "issue", "head")},
                         dict(pr=12, issue=1, head=self.head))
        self.assertIn("correction", dropped["failedMembers"]["12"]["message"])


if __name__ == "__main__":
    unittest.main()
