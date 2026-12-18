"""The risk verdict a conformance approval carries and the confidence a QA approval carries, at settlement."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime import broker as broker_module
from kit.runtime.dispatch import Refused
from kit.runtime.metadata_assessment import CONFIDENCE_FILE, RISK_FILE
from kit.runtime.worker_receipts import Assessment, assess_conformance, assess_qa

from test_worker_grants import CRITERIA, GrantFixture


FLOOR = dict(floor="R1", domains=["business-logic"], rules=[])


def request(stage="conformance", target="approved", **extra):
    return dict(schema=1, operation="settle", project="r", issue=1, stage=stage, cause="a1", epoch=1, expires=500,
                target=target, **extra)


class ConformanceVerdictTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.area = Path(directory.name) / "area"
        (self.area / "grant").mkdir(parents=True)
        (self.area / "outbox").mkdir()
        self.cfg = dict(witness=str(Path(directory.name) / "head"))

    def submit(self, report, outcome="approved"):
        raw = report if isinstance(report, bytes) else json.dumps(report).encode()
        digest = hashlib.sha256(raw).hexdigest()
        (self.area / "outbox" / (digest + ".assessment")).write_bytes(raw)
        return self.assess(digest, outcome), digest

    def assess(self, digest, outcome="approved"):
        return assess_conformance(Assessment(self.cfg, self.area, {}, dict(stage="conformance"), digest, outcome))

    def test_an_approval_asked_for_its_risk_records_the_verdict_as_evidence(self):
        (self.area / "grant" / RISK_FILE).write_text(json.dumps(FLOOR))
        stored, digest = self.submit(dict(risk=dict(level="R2", rationale="changes who may read a team")))
        self.assertEqual(stored, digest)
        archived = Path(self.cfg["witness"]).with_suffix(".review-evidence") / digest
        self.assertEqual(json.loads(archived.read_bytes())["risk"]["level"], "R2")

    def test_an_approval_without_the_verdict_or_below_the_floor_is_refused_with_an_example(self):
        (self.area / "grant" / RISK_FILE).write_text(json.dumps(FLOOR))
        for attempt, reason in ((lambda: self.assess(None), "holding only risk"),
                                (lambda: self.submit(dict(risk=dict(level="R0", rationale="x"))), "below the matrix floor R1"),
                                (lambda: self.submit(b"not json"), "holding only risk")):
            with self.subTest(reason):
                with self.assertRaisesRegex(Refused, reason) as refused:
                    attempt()
                self.assertEqual(refused.exception.example["risk"]["level"], "R1")

    def test_a_turn_assigned_before_the_verdict_existed_approves_as_it_always_did(self):
        self.assertIsNone(self.assess(None))
        (self.area / "grant" / RISK_FILE).write_text(json.dumps(FLOOR))
        self.assertIsNone(self.assess(None, "revision-required"))


class SettlementShapeTests(unittest.TestCase):
    def broker(self, verify):
        return broker_module.Broker("r", Mock(), Mock(), {}, lambda: 100, machine="m", verify_assessment=verify)

    def test_a_conformance_approval_may_carry_its_verdict_and_other_settlements_are_unchanged(self):
        carried = broker_module.SettlementShape(request(assessment="d"), {}, None)
        bare = broker_module.SettlementShape(request(), {}, None)
        revision = broker_module.SettlementShape(request(target="revision-required", assessment="d"), {}, None)
        self.assertEqual((carried.risk_verdict, "assessment" in carried.fields, carried.assessment_required),
                         (True, True, False))
        self.assertEqual((bare.risk_verdict, "assessment" in bare.fields), (True, False))
        self.assertEqual((revision.risk_verdict, "assessment" in revision.fields), (False, False))

    def test_the_verdict_is_verified_and_recorded_on_the_action_at_settlement(self):
        verify = Mock(return_value="d")
        action = dict(status="acknowledged", issue=1, stage="conformance")
        shape = broker_module.SettlementShape(request(assessment="d"), {}, None)
        self.assertEqual(self.broker(verify)._verify_settlement({}, action, request(assessment="d"), shape), "d")
        verify.assert_called_once_with(action, "d", "approved")
        self.assertEqual(action["assessment"], "d")
        # A verdict the assessor refuses is never recorded.
        refusing = Mock(side_effect=Refused("below the matrix floor"))
        fresh = dict(status="acknowledged", issue=1, stage="conformance")
        bare = broker_module.SettlementShape(request(), {}, None)
        with self.assertRaisesRegex(Refused, "below the matrix floor"):
            self.broker(refusing)._verify_settlement({}, fresh, request(), bare)
        refusing.assert_called_once_with(fresh, None, "approved")
        self.assertNotIn("assessment", fresh)

    def test_a_broker_without_an_assessor_settles_a_bare_approval_and_a_replay_must_match(self):
        action = dict(status="acknowledged", issue=1, stage="conformance")
        bare = broker_module.SettlementShape(request(), {}, None)
        self.assertIsNone(self.broker(None)._verify_settlement({}, action, request(), bare))
        carried = broker_module.SettlementShape(request(assessment="d"), {}, None)
        with self.assertRaisesRegex(Refused, "authenticated delivery assessment required"):
            self.broker(None)._verify_settlement({}, action, request(assessment="d"), carried)
        settled = dict(action, assessment="d")
        self.assertIs(self.broker(None)._replay_settlement(settled, request(assessment="d"), carried), settled)
        with self.assertRaisesRegex(Refused, "changed after settlement"):
            self.broker(None)._replay_settlement(settled, request(assessment="e"),
                                                 broker_module.SettlementShape(request(assessment="e"), {}, None))


class QaConfidenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.area = Path(directory.name) / "area"
        (self.area / "grant").mkdir(parents=True)
        (self.area / "outbox").mkdir()
        self.cfg = dict(witness=str(Path(directory.name) / "head"))
        self.state = dict(tasks={"7": dict(artifact="art", approvedPlan="p" * 64, criteria=CRITERIA)},
                          actions=dict(art=dict(head="h" * 40)))
        self.action = dict(issue=7, stage="qa", inputHead="h" * 40, plan="p" * 64)
        self.report = dict(issue=7, head="h" * 40, plan="p" * 64, report="Verified.",
                           criteria=[dict(criterion=CRITERIA[0], evidence="Observed.")])

    def settle(self, **change):
        raw = json.dumps(dict(self.report, **change)).encode()
        digest = hashlib.sha256(raw).hexdigest()
        (self.area / "outbox" / (digest + ".assessment")).write_bytes(raw)
        return assess_qa(Assessment(self.cfg, self.area, self.state, self.action, digest, "approved")) == digest

    def test_an_approval_asked_for_its_confidence_carries_a_level(self):
        (self.area / "grant" / CONFIDENCE_FILE).write_text("{}")
        self.assertTrue(self.settle(confidence=dict(level="C3")))
        for change in ({}, dict(confidence=dict(level="sure")), dict(confidence="C3")):
            with self.subTest(change), self.assertRaisesRegex(Refused, "one of C0, C1, C2, C3, C4") as refused:
                self.settle(**change)
            self.assertEqual(refused.exception.example, dict(confidence=dict(level="C3")))

    def test_a_turn_assigned_before_the_field_existed_reports_as_it_always_did(self):
        self.assertTrue(self.settle())
        self.assertTrue(self.settle(confidence=dict(level="C1")))
        with self.assertRaisesRegex(Refused, "one of C0"):
            self.settle(confidence=dict(level="C9"))


class VerdictGrantTests(GrantFixture):
    def test_the_grant_holds_the_floor_for_the_reviewer_and_the_shape_for_the_analyst(self):
        grant, _ = self.grant("conformance", risk=FLOOR)
        analyst, _ = self.grant("qa", confidence=True)
        plain, _ = self.grant("conformance")
        self.assertEqual(json.loads((grant / RISK_FILE).read_bytes()), FLOOR)
        self.assertEqual(json.loads((analyst / CONFIDENCE_FILE).read_bytes()), dict(confidence=dict(level="C3")))
        self.assertFalse((plain / RISK_FILE).exists() or (plain / CONFIDENCE_FILE).exists())


if __name__ == "__main__":
    unittest.main()
