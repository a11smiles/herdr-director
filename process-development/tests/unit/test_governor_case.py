import hashlib
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.governor import decide_case
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore


class DurableCaseTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = {"machine": "m", "terminal": "t1"}
        begin_task(self.store.state, 1, ["AC1"])
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.evidence = Path(temp.name)
        self.packet = dict(project="r",issue=1,action="dispute",category="implementation",risk="medium",
            criteria=["AC1"],options=["left","right"],nextActors=["developer"],evidence="verified facts",
            measurement=hashlib.sha256(b"verified facts").hexdigest())
        self.run = Mock(side_effect=self.calculate)
        self.trust = Mock()

    def calculate(self,packet):
        ruling = dict(packet,actor="codex-governor",model="gpt-6.2-astra",indeterminate=False,
                      choice="left",criterion="AC1",nextActor="developer",closure="test passes")
        return {"ruling":ruling,"signature":"test signature"}

    def submit(self, **changes):
        return decide_case(self.store,"m",1,dict(self.packet,**changes),self.trust,self.evidence,self.run)

    def test_replay_after_clear_has_same_ruling_without_second_call(self):
        result = self.submit()
        self.assertEqual(result["choice"],"left")
        self.assertEqual(self.submit(),result)
        self.run.assert_called_once()
        self.assertNotIn("verified facts", str(self.store.state))
        self.assertEqual(len(self.store.state["stages"]["1/governor"]),1)

    def test_unknown_delivery_never_retries(self):
        self.run.side_effect = TimeoutError("no response")
        self.assertEqual(self.submit()["route"],"owner")
        self.assertEqual(self.submit()["route"],"owner")
        self.assertEqual(self.run.call_count,1)

    def test_recovery_reads_the_original_decision_after_clear_reconfiguration_or_a_failed_command_without_new_inference(self):
        from kit.runtime.governor import read_case
        with self.subTest("after clear: a tampered record is refused"):
            result=self.submit()
            digest,=self.store.state["governorCases"]
            self.assertEqual(read_case(self.store.state,digest,self.evidence,self.trust),dict(issue=1,**result))
            record=self.evidence/digest
            record.write_bytes(record.read_bytes()+b" ")
            with self.assertRaisesRegex(Refused,"differs"):
                read_case(self.store.state,digest,self.evidence,self.trust)
            self.run.assert_called_once()
        self.setUp()
        with self.subTest("after project reconfiguration: the original assignment is replayed"):
            target={"harness":"copilot","model":"selected"}
            record=self.calculate(self.packet)
            record["ruling"].update(actor="copilot-governor",model="selected")
            self.run.side_effect=None
            self.run.return_value=record
            args=(self.store,"m",1,self.packet,self.trust,self.evidence,self.run)
            result=decide_case(*args,target=target)
            self.assertEqual(result["choice"],"left")
            self.assertEqual(decide_case(*args),result)
            digest,=self.store.state["governorCases"]
            self.assertEqual(read_case(self.store.state,digest,self.evidence,self.trust),dict(issue=1,**result))
            self.run.assert_called_once()
        self.setUp()
        with self.subTest("a failed provider command resumes with its recorded exit and no ruling"):
            import subprocess
            self.run.side_effect=subprocess.CalledProcessError(23,["private-provider-arguments"],stderr="private-stderr")
            original=self.submit()
            self.assertEqual(original["diagnostic"],dict(kind="command-exit",code=23))
            self.assertEqual(original,self.submit())
            self.run.assert_called_once()
            digest,=self.store.state["governorCases"]
            result=read_case(self.store.state,digest,self.evidence,self.trust)
            self.assertEqual(result["diagnostic"],original["diagnostic"])
            self.assertNotIn("private-",str(self.store.state))
            self.assertFalse((self.evidence/digest).exists())

    def test_interrupted_executor_refers_once_after_its_live_reservation_ends(self):
        def interrupted(packet):
            self.assertEqual(self.submit()["route"],"await-evidence")
            raise KeyboardInterrupt
        self.run.side_effect = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.submit()
        result = self.submit()
        self.assertEqual(result["route"],"owner")
        self.assertEqual(self.submit(),result)
        self.run.assert_called_once()
        self.assertEqual(len(self.store.state["stages"]["1/governor"]),1)

    def test_missing_previously_settled_evidence_is_refused(self):
        self.submit()
        digest = next(iter(self.store.state["governorCases"]))
        (self.evidence/digest).unlink()
        with self.assertRaisesRegex(Refused,"missing settled"):
            self.submit()
        self.run.assert_called_once()

    def test_new_evidence_consumes_remaining_capacity_without_reset(self):
        self.submit()
        with self.assertRaises(Refused):
            self.submit(action="renamed dispute")
        for n in range(2,6):
            facts = str(n)
            self.submit(evidence=facts, measurement=hashlib.sha256(facts.encode()).hexdigest())
        with self.assertRaises(Refused):
            self.submit(evidence="6", measurement=hashlib.sha256(b"6").hexdigest())
        self.assertEqual(self.run.call_count,5)

    def test_unrated_dispute_uses_one_governor_turn_and_requires_cited_impact(self):
        def evaluate(packet):
            answer = self.calculate(packet)
            answer["ruling"].update(impact="low",impactEvidence="verified facts")
            return answer
        self.run.side_effect = evaluate
        result = self.submit(risk="unknown")
        self.assertEqual(result["route"],"implement")
        self.assertEqual(self.submit(risk="unknown"),result)
        self.run.assert_called_once()

    def test_unknown_impact_without_supporting_evidence_goes_to_owner(self):
        def evaluate(packet):
            answer = self.calculate(packet)
            answer["ruling"].update(impact="low",impactEvidence="absent claim")
            return answer
        self.run.side_effect = evaluate
        self.assertEqual(self.submit(risk="unknown")["route"],"owner")
        self.run.assert_called_once()
        with self.subTest("a risk rating the project does not define"):
            self.assertEqual(self.submit(risk="catastrophic",evidence="other",measurement=hashlib.sha256(b"other").hexdigest())["route"],"owner")
            self.run.assert_called_once()

    def test_product_question_bypasses_governor_but_critical_security_exception_requires_one_consultation(self):
        with self.assertRaises(Refused):
            self.submit(criteria=["AC2"])
        self.assertEqual(self.submit(category="product")["route"],"backlog-question")
        self.run.assert_not_called()
        overrides=dict(risk="critical",action="security-exception/3013",options=["keep required check","grant exception"])
        result=self.submit(**overrides)
        self.assertEqual(result["route"],"owner")
        self.assertNotIn("choice",result)
        self.assertEqual(self.submit(**overrides),result)
        self.run.assert_called_once()
        receipt,=self.store.state["governorCases"].values()
        self.assertTrue(self.store.state["actions"][receipt]["evidence"])
