"""A candidate whose Requirement review cannot be sent because the journal is busy never keeps the queue head from its seat."""
import io
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import new_state
from kit.runtime.journal import Conflict
from kit.runtime.scope_intake import register_selected
from test_effects import MemoryStore


class BusyJournalTests(unittest.TestCase):
    def test_a_lent_blocker_whose_review_hits_a_busy_journal_is_passed_over_and_the_queue_head_is_seated(self):
        store = MemoryStore()
        state = new_state("r")
        state.update(epoch=1, owner=dict(machine="host", terminal="t1"), scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
        state["tasks"] = {"789": dict(stage="owner-decision", active=None, slotEpoch=1, scope_evidence="e",
                                      ownerDecision=dict(waitsOnTasks=[123], ask=False))}
        state["migrationInventory"] = {"456": dict(next="resume-existing-pr", slotWait=5, pr=9, head="h")}
        state["slotLent"] = {"123": dict(reason="await-requirement-review (its review 111 is out)", at=1)}
        store.state.update(state)
        rows = [dict(issue=123, parent=9, status="Todo")]
        def coverage(issue):
            raise Conflict("delivery send claim needs reconciliation")
        def observe(binding, row):
            return dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0)), ["One result"]
        def select(root):
            return register_selected(dict(machine="host", witness=root + "/head"), store, dict(slug="r", root=root),
                                       dict(issues=rows, iteration="week"), [789], 1, lambda: True, observe=observe,
                                       ready=lambda *_: True, coverage=coverage, blockers=lambda *_: [])
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()):
            result = select(root)
        self.assertEqual((result["next"], result["issue"]), ("resume-existing-pr", 456))
        # the stale lent reason is replaced in the same pass: lent slots are re-evaluated on every pass that completes
        self.assertIn("Requirement review could not be sent", store.state["slotLent"]["123"]["reason"])
