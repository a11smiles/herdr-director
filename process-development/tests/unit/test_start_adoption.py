import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.scope_intake import intake_start, register_selected
from kit.runtime.tracker import ready_in_checkout
from test_effects import MemoryStore


def observe(_, row):
    return dict(createdAt="2026-11-01T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0)), ["one"]


class StartAdoptionTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m")
        self.board = dict(iteration="week", issues=[dict(issue=i, status="Planned", parent=9) for i in (3, 4)])

    def select(self, project=None, ready=lambda *_: True, coverage=None):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(intake_start.__kwdefaults__, latest=lambda _: 4):
            return register_selected(dict(witness=tmp + "/head", machine="m"), self.store,
                                     dict(slug="r", root="/c", project=project or {}), self.board, [], 1, lambda: True,
                                     observe=observe, ready=ready, coverage=coverage)

    def test_the_first_start_adopts_every_existing_task_even_on_a_board_that_wants_a_requirement_review(self):
        review = Mock(side_effect=AssertionError("an adopted Task needs no analyst session"))
        result = self.select(coverage=review)
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 3))
        self.assertEqual(self.store.state["scopeIntake"], dict(issue=0, since="1970-01-01T00:00:00+00:00", adoptedBacklog=4))

    def test_a_task_that_fails_its_written_readiness_is_reported_with_the_reason(self):
        gaps = [dict(issue=3, reason="Condition 2 failed: the body has no Lane line")]
        measured = lambda root, issue, **_: dict(issue=issue, ready=issue == 4, gaps=[] if issue == 4 else gaps)
        with patch("kit.runtime.tracker.task_readiness", measured), patch("kit.runtime.scope_intake.task_readiness", measured):
            result = self.select(ready=ready_in_checkout)
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 4))
        self.store.state["tasks"].clear()
        measured = lambda root, issue, **_: dict(issue=issue, ready=False, gaps=gaps)
        with patch("kit.runtime.tracker.task_readiness", measured), patch("kit.runtime.scope_intake.task_readiness", measured):
            held = self.select(ready=ready_in_checkout)
        self.assertEqual(held["next"], "correct-task-readiness")
        self.assertEqual(held["items"][0]["gaps"], gaps)

    def test_a_project_can_hold_its_existing_backlog_instead(self):
        project = dict(director=dict(settings=dict(holdExistingBacklog=True)))
        result = self.select(project)
        self.assertEqual(result["next"], "reconcile-existing-task-history")
        self.assertEqual(self.store.state["scopeIntake"]["issue"], 4)
