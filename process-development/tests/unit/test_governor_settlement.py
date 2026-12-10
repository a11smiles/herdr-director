"""Reservation, evidence custody and settlement of a durable Governor case."""
import fcntl
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.governor import decide_case
from kit.runtime.journal import Conflict
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class RacingStore(MemoryStore):
    """Loses `losses` appends after the first `skip` ones, as a concurrent writer would cause."""
    def __init__(self, skip=0, losses=0):
        super().__init__()
        self.skip, self.losses = skip, losses

    def append(self, base, state):
        if self.skip:
            self.skip -= 1
        elif self.losses:
            self.losses -= 1
            raise Conflict()
        return super().append(base, state)


class GovernorSettlementTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.evidence = Path(directory.name) / "evidence"
        self.trust = Mock()
        self.packet = dict(project="r", issue=1, action="act", category="implementation", risk="medium",
                           criteria=["AC1"], options=["left", "right"], nextActors=["developer"],
                           evidence="facts", measurement=hashlib.sha256(b"facts").hexdigest())
        self.store = self.prepare(MemoryStore())

    def prepare(self, store):
        store.state["owner"] = {"machine": "m", "terminal": "t"}
        begin_task(store.state, 1, ["AC1"])
        return store

    def evaluate(self, case):
        ruling = dict(case, actor="codex-governor", model="gpt-6.2-astra", indeterminate=False, choice="left",
                      criterion="AC1", nextActor="developer", closure="passes")
        return dict(ruling=ruling, signature="sig")

    def decide(self, store=None, evaluate=None, **changes):
        return decide_case(store or self.store, "m", 1, dict(self.packet, **changes), self.trust, self.evidence,
                           evaluate or self.evaluate)

    def test_the_evidence_folder_must_be_private_and_a_held_case_lock_reports_awaiting_evidence(self):
        self.evidence.mkdir(mode=0o755)
        self.evidence.chmod(0o755)
        with self.assertRaisesRegex(Refused, "private governor evidence directory"):
            self.decide()
        self.evidence.chmod(0o700)
        digest = hashlib.sha256(canonical(self.packet)).hexdigest()
        with (self.evidence / (digest + ".lock")).open("a+b") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.decide(), dict(route="await-evidence", receipt=None))
            self.store.state["owner"] = {"machine": "other"}
            with self.assertRaisesRegex(Refused, "belongs to another broker"):
                self.decide()
            self.store.state.update(owner={"machine": "m"}, project="x")
            with self.assertRaisesRegex(Refused, "belongs to another broker"):
                self.decide()
        self.assertEqual(os.listdir(self.evidence), [digest + ".lock"])

    def test_unregistered_cases_are_refused_or_routed_before_any_governor_turn_is_spent(self):
        refusals = (("exceeds registered criteria", dict(criteria=["AC9"])),
                    ("no longer belongs to the assigned worker", dict(action="implementation/" + "9" * 64)))
        for message, change in refusals:
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                self.decide(**change)
        self.assertEqual(self.decide(category="product"), dict(route="backlog-question", action="act"))
        self.assertEqual(self.decide(risk="severe")["route"], "owner")
        self.assertEqual(self.store.state.get("governorCases", {}), {})
        self.store.state["owner"] = {"machine": "other"}
        with self.assertRaisesRegex(Refused, "belongs to another broker"):
            self.decide()

    def test_lost_journal_races_are_retried_but_exhausted_retries_leave_the_case_for_reconciliation(self):
        racing = self.prepare(RacingStore(losses=1))
        self.assertEqual(self.decide(store=racing)["route"], "implement")
        self.assertEqual(len(racing.state["governorCases"]), 1)
        with self.assertRaisesRegex(Conflict, "reservation busy"):
            self.decide(store=self.prepare(RacingStore(losses=8)), evidence="facts")
        late = self.prepare(RacingStore(skip=1, losses=1))
        self.assertEqual(self.decide(store=late)["route"], "implement")
        with self.assertRaisesRegex(Conflict, "awaits journal reconciliation"):
            self.decide(store=self.prepare(RacingStore(skip=1, losses=8)), evidence="facts")

    def test_a_receipt_settled_by_another_writer_must_match_the_recorded_evidence(self):
        def settle_elsewhere(case):
            tip, state = self.store.read()
            action, = state["actions"].values()
            action.update(status="settled", evidence="f" * 64)
            self.store.append(tip, state)
            return self.evaluate(case)
        with self.assertRaisesRegex(Refused, "receipt differs from recorded evidence"):
            self.decide(evaluate=settle_elsewhere)

    def test_a_successor_cannot_claim_a_case_it_does_not_hold_or_settle_one_it_never_reserved(self):
        with self.assertRaisesRegex(Refused, "successor must own the active grant"):
            decide_case(self.store, "m", 1, self.packet, self.trust, self.evidence, self.evaluate,
                        successor="d" * 64)
        self.assertEqual(self.store.state.get("governorCases", {}), {})
