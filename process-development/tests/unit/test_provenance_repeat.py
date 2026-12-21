"""Task #793's shape: a developer cites the digest of its signed choice proposal ("request 8364a526") as the Governor's ruling,
the description fails the provenance check, and the same sentence on the same head goes to the Governor and back to a
re-measure that cannot change. The proposal digest the ruling answered names that ruling, and the architect that owns the text
gets the sentence back once more instead of the unchanged head being measured again."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime.adjudication import forward_gate
from kit.runtime.choice_ruling import backfill_requests, record
from kit.runtime.dispatch import new_state
from kit.runtime.process_text import cites, ruling_ids
from test_effects import MemoryStore

HEAD, RECEIPT, REQUEST, DIGEST = "1" * 40, "1494f61f" + "0" * 56, "8364a526" + "e" * 56, "7" * 64


def live():
    """Task #793: its choice ruled on receipt 1494f61f (the proposal 8364a526 is not in the record), the provenance sentence that
    cites 8364a526 failed again after its correction, and the gate was measured again once on the head."""
    state = new_state("org/repo")
    state.update(epoch=1, owner=dict(machine="local"))
    task = dict(stage="owner-decision", criteria=["AC1"], approvedPlan="p" * 64, active=None, correction=None, resolved=[],
                planAmendments=[dict(case="implementation/" + RECEIPT, criterion="AC1", choice="no test file", statement="s",
                                     plan="p" * 64, at=1)],
                gateDecision=dict(gate="provenance", head=HEAD, digest=DIGEST, exhausted=[], attempts=["5" * 64, DIGEST],
                                  held="no route"),
                gateForward=dict(head=HEAD, step="measured", at=1), rechecks={}, gateFindings=[DIGEST])
    state["tasks"] = {"793": task}
    return state, task


class RequestCitationTests(unittest.TestCase):
    def test_a_ruling_recorded_with_its_proposal_digest_is_cited_by_either(self):
        state, task = live()
        self.assertFalse(cites("8364a526", ruling_ids(state, 793)))
        task["planAmendments"][0]["request"] = REQUEST
        ids = ruling_ids(state, 793)
        self.assertTrue(cites("8364a526", ids) and cites("1494f61f", ids))
        self.assertFalse(cites("8364a527", ids))

    def test_a_ruling_is_recorded_with_the_proposal_it_answered(self):
        store = MemoryStore()
        store.state, task = live()
        task.pop("planAmendments")
        result = dict(action="implementation/" + RECEIPT, route="implement", criterion="AC1", choice="c", closure="done")
        self.assertTrue(record(store, 1, 793, result, None, 5, request=REQUEST))
        self.assertEqual(store.state["tasks"]["793"]["planAmendments"][0]["request"], REQUEST)


class BackfillTests(unittest.TestCase):
    def outbox(self, proposals):
        root = Path(tempfile.mkdtemp(prefix="bf-"))
        self.addCleanup(__import__("shutil").rmtree, root, True)
        area = root / "area"
        (area / "outbox").mkdir(parents=True)
        return root, area, proposals

    def run_backfill(self, proposals):
        root, area, _ = self.outbox(proposals)
        for name in proposals:
            (area / "outbox" / f"choice-{name}.json").write_text("{}")
        store = MemoryStore()
        store.state, _ = live()
        seen = iter([(dict(cause=RECEIPT, issue=793, operation="choice"), name, b"") for name in proposals])
        with patch("kit.runtime.worker_receipts.action_area", return_value=area), \
                patch("kit.runtime.incidental.signed_report", side_effect=lambda *a: next(seen)):
            changed = backfill_requests(dict(), store, store.read()[1], lambda: True)
        return changed, store.state["tasks"]["793"]["planAmendments"][0].get("request")

    def test_the_one_signed_proposal_of_the_asking_turn_is_recorded_on_the_ruling(self):
        self.assertEqual(self.run_backfill([REQUEST]), (True, REQUEST))

    def test_two_proposals_of_the_turn_leave_the_ruling_unlinked(self):
        self.assertEqual(self.run_backfill([REQUEST, "9" * 64]), (False, None))


class ProvenanceForwardTests(unittest.TestCase):
    def test_the_same_sentence_failing_again_goes_back_to_the_architect_not_to_another_measure(self):
        state, task = live()
        decision = task["gateDecision"]
        said = forward_gate(task, decision, 9)
        self.assertIn("completion turn", said)
        self.assertEqual((task["stage"], "gateDecision" in task, task["rechecks"], task["ownerTurns"], task["gateForward"]["step"]),
                         ("completion", False, dict(completion=DIGEST), dict(completion=1), "returned"))

    def test_after_that_turn_the_sentence_is_held_and_never_measured_again_on_the_head(self):
        state, task = live()
        task["gateForward"] = dict(head=HEAD, step="returned", at=1)
        self.assertIsNone(forward_gate(task, task["gateDecision"], 9))
        self.assertEqual(task["stage"], "owner-decision")


class ReviewCommentForwardTests(unittest.TestCase):
    def test_an_unresolved_review_comment_at_the_stage_limit_goes_to_a_developer_not_to_a_measure_of_the_same_head(self):
        """Task #366: PR #761 has one unresolved comment of the product owner on 9b9d6b8d20b1 and every stage is spent."""
        head, digest = "9" * 40, "c" * 64
        task = dict(stage="adjudicate-delivery-gate", active=None, resolved=[], gateFindings=[], ownerTurns=dict(development=14, qa=9),
                    gateDecision=dict(gate="threads", head=head, digest=digest, exhausted=["development"], reason="stage limit"))
        said = forward_gate(task, task["gateDecision"], 9)
        self.assertIn("one correction turn carries the exact finding", said)
        self.assertEqual((task["stage"], task["correction"], task["gateCorrection"], task["ownerTurns"]["development"], task["gateFindings"]),
                         ("development", digest, dict(head=head, digest=digest), 15, [digest]))
        task["gateDecision"] = dict(gate="threads", head=head, digest=digest, exhausted=["development"], reason="stage limit")
        self.assertIsNone(forward_gate(task, task["gateDecision"], 10))
