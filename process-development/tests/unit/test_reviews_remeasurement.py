"""Independent remeasurement of a Governor-returned conformance gap, and scope review acceptance."""
import copy
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.reviews import (ReviewStopped, accept_scope_review, apply_review_ruling, current_assignment,
                                 record_stop, register_remeasurement, spend_review_permission)
from test_effects import MemoryStore


class Racing(MemoryStore):
    def __init__(self, losses=0):
        super().__init__()
        self.losses = losses

    def append(self, base, state):
        if self.losses:
            self.losses -= 1
            raise Conflict()
        return super().append(base, state)


HEAD = "a" * 40
RECEIPT = "r" * 64


class RemeasurementTests(unittest.TestCase):
    def setUp(self):
        self.store = Racing()
        self.store.state.update(project="r", owner={"machine": "m"})
        self.store.state["actions"] = {RECEIPT: dict(finding="f"), "art": dict(head=HEAD)}
        self.store.state["tasks"] = {"7": dict(
            stage="conformance", criteria=["Keep totals."], adjudicatedCandidate=HEAD, artifact="art",
            reviewRoute="return-for-correction", reviewStop=dict(stage="conformance", receipt=RECEIPT))}
        self.request = dict(issue=7, head=HEAD, receipt=RECEIPT, observed="Totals are wrong.", check="run totals",
                            project="r", epoch=1, criterion="Keep totals.")
        self.finding = dict(kind="criterion-gap", criterion="Keep totals.", expected="Totals are right.", observed="x")
        self.archived = []

    def register(self, request=None, **changes):
        def archive(data):
            self.archived.append(data)
            return "d" * 64
        return register_remeasurement(self.store, "m", dict(request or self.request, **changes),
                                      lambda review: self.finding, archive)

    def test_a_remeasurement_is_recorded_once_for_the_exact_returned_head_and_gap(self):
        record = self.register()
        self.assertEqual(record, dict(head=HEAD, receipt=RECEIPT, digest="d" * 64))
        self.assertEqual(self.store.state["tasks"]["7"]["currentMeasurement"], record)
        self.assertIn(b'"observed":"Totals are wrong."', self.archived[0])
        tip = self.store.tip
        self.assertEqual(self.register(), record)
        self.assertEqual(self.store.tip, tip)
        with self.assertRaisesRegex(Refused, "already recorded for this return"):
            self.store.state["tasks"]["7"]["currentMeasurement"] = dict(record, digest="e" * 64)
            self.register()
        racing = Racing(1)
        racing.state = copy.deepcopy(self.store.state)
        racing.state["tasks"]["7"].pop("currentMeasurement")
        self.store = racing
        self.assertEqual(self.register(), record)
        racing.losses = 8
        racing.state["tasks"]["7"].pop("currentMeasurement")
        with self.assertRaisesRegex(Conflict, "measurement journal busy"):
            self.register()

    def test_stale_or_unrelated_measurements_are_refused_before_anything_is_archived(self):
        task = self.store.state["tasks"]["7"]
        for text in ("", "  ", "x" * 4097, 5):
            with self.subTest(text), self.assertRaisesRegex(Refused, "current-head measurement"):
                self.register(observed=text)
        with self.assertRaisesRegex(Refused, "current-head measurement"):
            self.register(check=None)
        for field, value in (("project", "other"),):
            with self.subTest(field), self.assertRaisesRegex(Refused, "current project ownership"):
                self.register(**{field: value})
        self.store.state["owner"] = {"machine": "other"}
        with self.assertRaisesRegex(Refused, "current project ownership"):
            self.register()
        self.store.state["owner"] = {"machine": "m"}
        changes = (dict(reviewStop=dict(stage="plan", receipt=RECEIPT)), dict(reviewStop=dict(stage="conformance",
                   receipt="x")), dict(stage="plan"), dict(adjudicatedCandidate="b" * 40),
                   dict(reviewRoute="owner"), dict(artifact=None))
        for change in changes:
            saved = copy.deepcopy(task)
            task.update(change)
            if change.get("artifact", 0) is None:
                self.store.state["actions"]["art"]["head"] = "c" * 40
                task["artifact"] = "art"
            with self.subTest(change), self.assertRaisesRegex(Refused, "no current Governor return"):
                self.register()
            task.clear()
            task.update(saved)
            self.store.state["actions"]["art"]["head"] = HEAD
        bad = (dict(kind="extra-step"), dict(criterion="Other."), dict(expected="Totals are wrong. "))
        for change in bad:
            finding = dict(self.finding)
            self.finding = dict(finding, **change)
            with self.subTest(change), self.assertRaisesRegex(Refused, "original criterion gap"):
                self.register(criterion=self.finding.get("criterion", "Keep totals."))
            self.finding = finding
        self.assertEqual(self.archived, [])
        self.assertNotIn("currentMeasurement", task)


class ReviewAdjudicationTests(unittest.TestCase):
    def setUp(self):
        self.store = Racing()
        self.owner = {"machine": "m", "terminal": "t"}
        self.store.state.update(project="r", owner=dict(self.owner))
        self.plan = "p" * 64
        self.store.state["actions"] = {RECEIPT: dict(id=RECEIPT, issue=7, stage="plan", finding="f" * 64, plan=self.plan,
                                                    status="settled", disposition="revision-required", inputHead=HEAD)}
        self.store.state["stages"] = {"7/plan": [RECEIPT]}
        self.store.state["tasks"] = {"7": dict(stage="plan", criteria=["Keep totals."], candidatePlan="n" * 64,
                                               reviewStop=dict(stage="plan", receipt=RECEIPT, finding="f" * 64))}

    def test_assignments_are_current_only_for_the_stopped_receipt_and_accepted_by_its_director_once(self):
        state = self.store.state
        state["reviewAssignments"] = {RECEIPT: dict(issue=7, stage="plan", receipt=RECEIPT)}
        self.assertTrue(current_assignment(state, RECEIPT))
        self.assertFalse(current_assignment(state, "other"))
        task = state["tasks"]["7"]
        for change in (dict(active="w"), dict(reviewPermit={"x": 1}), dict(stage="implement")):
            with self.subTest(change):
                saved = dict(task)
                task.update(change)
                self.assertFalse(current_assignment(state, RECEIPT))
                task.clear()
                task.update(saved)
        state["stages"]["7/plan"] = ["x", RECEIPT]
        self.assertTrue(current_assignment(state, RECEIPT))
        state["stages"]["7/plan"] = [RECEIPT, "x"]
        self.assertFalse(current_assignment(state, RECEIPT))
        state["stages"]["7/plan"] = [RECEIPT]
        state["landedTasks"] = {"7": {}}
        self.assertFalse(current_assignment(state, RECEIPT))
        state["landedTasks"] = {}
        task["stage"] = "owner-decision"
        self.assertTrue(current_assignment(state, RECEIPT))
        task["stage"] = "plan"
        accepted = accept_scope_review(self.store, self.owner, 1, RECEIPT)
        self.assertEqual(accepted["acceptedBy"], dict(self.owner, epoch=1))
        tip = self.store.tip
        self.assertEqual(accept_scope_review(self.store, self.owner, 1, RECEIPT), accepted)
        self.assertEqual(self.store.tip, tip)
        with self.assertRaisesRegex(Refused, "another review or Director"):
            accept_scope_review(self.store, {"machine": "other"}, 1, RECEIPT)
        with self.assertRaisesRegex(Refused, "another review or Director"):
            accept_scope_review(self.store, self.owner, 1, "unknown")
        self.store.state["reviewAssignments"][RECEIPT].pop("acceptedBy")
        self.store.losses = 1
        self.assertEqual(accept_scope_review(self.store, self.owner, 1, RECEIPT)["acceptedBy"]["epoch"], 1)
        self.store.state["reviewAssignments"][RECEIPT].pop("acceptedBy")
        self.store.losses = 8
        with self.assertRaisesRegex(Conflict, "acknowledgment needs reconciliation"):
            accept_scope_review(self.store, self.owner, 1, RECEIPT)

    def test_a_stop_is_recorded_only_for_final_rejections_and_a_permit_is_spent_only_on_its_candidate(self):
        state = self.store.state
        task = state["tasks"]["7"]
        task.pop("reviewStop")
        action = state["actions"][RECEIPT]
        record_stop(state, task, dict(action, stage="qa"))
        record_stop(state, task, dict(action, finding=None))
        self.assertNotIn("reviewStop", task)
        record_stop(state, task, dict(action, disposition="exhausted"))
        self.assertEqual(task["reviewStop"]["receipt"], RECEIPT)
        task.pop("reviewStop")
        record_stop(state, task, action)
        self.assertNotIn("reviewStop", task)
        task["historyBaseline"] = dict(lastRejected=["plan"])
        record_stop(state, task, action)
        self.assertEqual(task["reviewStop"]["stage"], "plan")
        task.pop("reviewStop")
        task.pop("historyBaseline")
        authorized = dict(action, reviewAuthorization=dict(stop=dict(receipt="old")), disposition="approved")
        record_stop(state, task, authorized)
        self.assertNotIn("reviewStop", task)
        record_stop(state, task, dict(authorized, disposition="revision-required"))
        self.assertEqual((task["stage"], task["scopeReview"]["predecessor"], task["scopeReview"]["candidate"]),
                         ("adjudicate-review-scope", "old", self.plan))
        task.update(stage="plan", reviewStop=dict(stage="plan", receipt=RECEIPT, sourceIssue=3))
        spend_review_permission(state, 7, "conformance")
        with self.assertRaises(ReviewStopped):
            spend_review_permission(state, 7, "plan")
        task["reviewPermit"] = dict(receipt=RECEIPT, candidate="n" * 64)
        spend_review_permission(state, 7, "plan")
        self.assertEqual((task.get("reviewStop"), task.get("reviewPermit"), task["handledSplitReview"]), (None, None, RECEIPT))

    def task(self):
        return self.store.state["tasks"]["7"]

    def packet(self, **changes):
        digest = "n" * 64
        return dict(dict(project="r", issue=7, action=f"review/plan/{RECEIPT}/{digest}", measurement="m" * 64,
                         evidence="{}", options=["review-corrected-candidate"]), **changes)

    def result(self, **changes):
        return dict(dict(route="implement", choice="review-corrected-candidate",
                         action=f"review/plan/{RECEIPT}/{'n' * 64}", criterion="Keep totals."), **changes)

    def test_a_ruling_permits_one_review_of_exactly_the_candidate_and_evidence_it_names(self):
        apply_review_ruling(self.store, "m", 1, self.packet(), dict(route="owner"))
        self.assertNotIn("reviewPermit", self.store.state["tasks"]["7"])
        apply_review_ruling(self.store, "m", 1, self.packet(), self.result())
        self.assertEqual(self.task()["reviewPermit"], dict(receipt=RECEIPT, candidate="n" * 64))
        tip = self.store.tip
        apply_review_ruling(self.store, "m", 1, self.packet(), self.result())
        self.assertEqual(self.store.tip, tip)
        apply_review_ruling(self.store, "m", 1, self.packet(), self.result(), direction_ids=["unmatched"])
        self.assertEqual(self.store.tip, tip)
        self.task().pop("reviewPermit")
        self.task()["reviewRulings"] = []
        refusals = (
            ("another broker", self.packet(project="x"), self.result(), "m"),
            ("another broker", self.packet(), self.result(), "other"),
            ("does not authorize", self.packet(action="review/plan/x/y"), self.result(), "m"),
            ("does not authorize", self.packet(), self.result(criterion="Other."), "m"),
        )
        for message, packet, result, machine in refusals:
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                apply_review_ruling(self.store, machine, 1, packet, result)
        self.task()["reviewStop"]["sourceIssue"] = 3
        with self.assertRaisesRegex(Refused, "changed evidence for the original named finding"):
            apply_review_ruling(self.store, "m", 1, self.packet(evidence='{"sourceReceipt": "%s", "priorWork": {}}'
                                                               % RECEIPT), self.result())
        self.task()["reviewStop"].pop("sourceIssue")
        self.store.state["tasks"]["7"].pop("reviewStop")
        with self.assertRaisesRegex(Refused, "no matching stopped review"):
            apply_review_ruling(self.store, "m", 1, self.packet(), self.result())
        self.store.state["tasks"]["7"]["reviewStop"] = dict(stage="plan", receipt=RECEIPT, finding="f" * 64)
        self.store.losses = 1
        apply_review_ruling(self.store, "m", 1, self.packet(), self.result())
        self.task().pop("reviewPermit")
        self.task()["reviewRulings"] = []
        self.store.losses = 8
        with self.assertRaisesRegex(Conflict, "adjudication journal busy"):
            apply_review_ruling(self.store, "m", 1, self.packet(), self.result())
        conformance = dict(stage="conformance", receipt=RECEIPT, finding="f" * 64)
        self.task().update(stage="conformance", reviewStop=conformance, artifact="art", reviewRulings=[])
        self.store.state["actions"]["art"] = dict(head=HEAD)
        self.store.losses = 0
        action = f"review/conformance/{RECEIPT}/{HEAD}"
        with self.assertRaisesRegex(Refused, "measured correction at this head"):
            apply_review_ruling(self.store, "m", 1, self.packet(action=action), self.result(action=action))
