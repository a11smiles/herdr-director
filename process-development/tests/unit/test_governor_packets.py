"""Validation of Governor case packets, rulings and the recovery of settled cases."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.governor import decide_case, disposition, proposed_route, read_case, validate_packet
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore

CHECK = "nested-signal-exit"


def packet(**changes):
    base = dict(project="r", issue=1, action="act", measurement=hashlib.sha256(b"facts").hexdigest(),
                evidence="facts", options=["a", "b"], risk="low", category="implementation",
                criteria=["AC1"], nextActors=["developer"])
    return dict(base, **changes)


def conditional(**changes):
    spec = dict(check=CHECK, subject="a" * 64, branches={"pass": "keep", "fail": "fix"})
    return packet(options=["measure-" + CHECK, "keep", "fix"], conditional=dict(spec, **changes))


def ruling(case, **changes):
    base = dict(actor="codex-governor", model="gpt-6.2-astra", choice="a", indeterminate=False,
                criterion="AC1", nextActor="developer", closure="passes")
    return dict(case, **dict(base, **changes))


class PacketValidationTests(unittest.TestCase):
    def test_a_packet_must_name_its_action_evidence_fields_and_registered_conditional_choices(self):
        validate_packet(packet())
        validate_packet(conditional())
        bad_spec = (dict(check="other"), dict(subject="short"), dict(subject=5), dict(branches=[]),
                    dict(branches={"pass_": "x", "fail": "y"}), dict(branches={"pass": 1, "fail": "fix"}),
                    dict(branches={"pass": "keep", "fail": "keep"}), dict(extra=1))
        cases = [("category", [], "[]"), ("category", packet(category="other"), "other"),
                 ("category", packet(action=" "), "blank action"),
                 ("measurement", packet(evidence=""), "empty evidence"),
                 ("measurement", packet(measurement="0" * 64), "wrong digest"),
                 ("invalid governor packet field: criteria", packet(criteria=[]), "no criteria"),
                 ("invalid governor packet field: options", packet(options=["a", " "]), "blank option"),
                 ("invalid governor packet field: nextActors", packet(nextActors="dev"), "string actors"),
                 ("unknown or missing", dict(packet(), extra=1), "extra field"),
                 ("unknown or missing", {k: v for k, v in packet().items() if k != "project"}, "no project"),
                 ("registered conditional", dict(conditional(), conditional="x"), "not a mapping")]
        cases += [("registered conditional", conditional(**change), str(change)) for change in bad_spec]
        for message, case, label in cases:
            with self.subTest(label), self.assertRaisesRegex(Refused, message):
                validate_packet(case)


class RulingTests(unittest.TestCase):
    def test_a_ruling_must_match_its_packet_identity_options_and_conditional_choice(self):
        case = packet()
        self.assertEqual(proposed_route(case, ruling(case))["route"], "implement")
        refusals = (("governor packet mismatch: risk", ruling(case, risk="high")),
                    ("unapproved governor identity", dict(ruling(case), actor="x-governor")),
                    ("unapproved governor identity", dict(ruling(case), model="other")),
                    ("unknown option", ruling(case, choice="zzz")),
                    ("assigned criterion", ruling(case, criterion="AC9")),
                    ("assigned criterion", ruling(case, nextActor="nobody")),
                    ("assigned criterion", ruling(case, closure=" ")),
                    ("deciding evidence", ruling(case, decidingEvidence="absent")))
        for message, bad in refusals:
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                proposed_route(case, bad)
        spec = conditional()
        with self.assertRaisesRegex(Refused, "requires the registered check"):
            proposed_route(spec, ruling(spec, choice="keep"))
        self.assertEqual(proposed_route(spec, ruling(spec, choice="measure-" + CHECK))["route"], "measure")

    def test_unrated_risk_needs_cited_impact_and_unsettled_evidence_goes_to_the_owner(self):
        case = packet(risk="unknown")
        for extra, reason in ((dict(impact="low", impactEvidence="facts"), None),
                              (dict(impact="high", impactEvidence="facts"), "implementation risk high"),
                              (dict(impact="low", impactEvidence="absent"), "did not settle"),
                              (dict(impact="low", impactEvidence="  "), "did not settle")):
            with self.subTest(extra):
                result = proposed_route(case, ruling(case, **extra))
                if reason is None:
                    self.assertEqual(result["route"], "implement")
                else:
                    self.assertEqual((result["route"], reason in result["reason"]), ("owner", True))
        indeterminate = dict(ruling(packet()), indeterminate=True)
        self.assertEqual(proposed_route(packet(), indeterminate), dict(route="owner", action="act"))
        # a delivery-gate ruling that corrects in code stands at high impact and nothing else does
        gate = packet(risk="unknown", action="delivery-gate/x", options=["answer", "correct-within-approved-scope"])
        high = dict(impact="high", impactEvidence="facts")
        self.assertEqual(proposed_route(gate, ruling(gate, choice="correct-within-approved-scope", **high))["route"], "implement")
        self.assertEqual(proposed_route(gate, ruling(gate, choice="answer", **high))["route"], "owner")
        self.assertEqual(proposed_route(gate, ruling(gate, choice="correct-within-approved-scope", impact="critical",
                                                     impactEvidence="facts"))["route"], "implement")
        self.assertEqual(proposed_route(gate, ruling(gate, choice="answer", impact="critical", impactEvidence="facts"))["reason"],
                         "implementation risk critical")
        other = packet(risk="unknown", options=["a", "correct-within-approved-scope"])
        self.assertEqual(proposed_route(other, ruling(other, choice="correct-within-approved-scope", **high))["route"], "owner")
        self.assertEqual(proposed_route(gate, ruling(gate, choice="correct-within-approved-scope", impact="high",
                                                     impactEvidence="absent"))["route"], "owner")
        self.assertEqual(proposed_route(packet(category="product"), ruling(packet(category="product")))["route"],
                         "backlog-question")

    def test_registered_observations_must_complete_and_agree_with_the_signed_result(self):
        trust = Mock()
        case = conditional()
        base = ruling(case, choice="measure-" + CHECK)
        good = dict(check=CHECK, subject="a" * 64, result="pass",
                    runs=[dict(completed=True, status=0), dict(completed=True, status=0)])
        self.assertEqual(disposition(case, dict(base, observation=good), "sig", trust, "verified-executor")["choice"],
                         "keep")
        with self.assertRaisesRegex(Refused, "registered executor"):
            disposition(case, base, "sig", trust, "other")
        refusals = (("missing registered check", None), ("missing registered check", dict(good, check="x")),
                    ("invalid registered check executions", dict(good, runs="no")),
                    ("invalid registered check executions", dict(good, runs=[dict(completed=1, status=0)])),
                    ("invalid registered check executions", dict(good, runs=[dict(completed=True, status=True)])),
                    ("differs from observed", dict(good, result="fail")))
        for message, observation in refusals:
            with self.subTest(message, observation=observation), self.assertRaisesRegex(Refused, message):
                disposition(case, dict(base, observation=observation), "sig", trust, "verified-executor")
        other = dict(good, subject="b" * 64, result="indeterminate")
        self.assertEqual(disposition(case, dict(base, observation=other), "sig", trust, "verified-executor")["route"],
                         "owner")


class ReadCaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.evidence = Path(directory.name)
        self.store = MemoryStore()
        self.store.state["owner"] = {"machine": "m", "terminal": "t"}
        begin_task(self.store.state, 1, ["AC1"])
        self.trust = Mock()
        self.case = packet()
        self.run = lambda case: dict(ruling=ruling(case), signature="sig")

    def settle(self):
        decide_case(self.store, "m", 1, self.case, self.trust, self.evidence, self.run)
        digest, = self.store.state["governorCases"]
        return digest, self.store.state["actions"][self.store.state["governorCases"][digest]]

    def test_recovery_reports_open_failed_missing_and_foreign_cases_without_new_inference(self):
        digest, action = self.settle()
        verified = read_case(self.store.state, digest, self.evidence, self.trust)
        self.assertEqual((verified["issue"], verified["route"]), (1, "implement"))
        for bad in ("0" * 64, "XYZ"):
            with self.subTest(bad), self.assertRaisesRegex(Refused, "unknown project Governor case"):
                read_case(self.store.state, bad, self.evidence, self.trust)
        action.update(status="reserved")
        self.assertEqual(read_case(self.store.state, digest, self.evidence, self.trust)["route"], "await-evidence")
        action.update(status="settled", failure="governor-invocation", evidence=None, diagnostic=dict(kind="timeout"))
        failed = read_case(self.store.state, digest, self.evidence, self.trust)
        self.assertEqual((failed["route"], failed["diagnostic"]), ("owner", dict(kind="timeout")))
        del action["diagnostic"]
        self.assertNotIn("diagnostic", read_case(self.store.state, digest, self.evidence, self.trust))
        action.pop("failure")
        (self.evidence / digest).rename(self.evidence / "moved")
        with self.assertRaisesRegex(Refused, "missing settled Governor evidence"):
            read_case(self.store.state, digest, self.evidence, self.trust)
        (self.evidence / "moved").rename(self.evidence / digest)
        record = json.loads((self.evidence / digest).read_text())
        record["ruling"]["issue"] = 2
        raw = json.dumps(record).encode()
        (self.evidence / digest).write_bytes(raw)
        action["evidence"] = hashlib.sha256(raw).hexdigest()
        with self.assertRaisesRegex(Refused, "another case"):
            read_case(self.store.state, digest, self.evidence, self.trust)
