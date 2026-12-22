"""What QA is handed to refresh a stale record, and what the process accepts back: the process's own measured packet, the
rows to update, and a refused refresh that changes any other row."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.qa_record import changed_rows
from kit.runtime.worker_receipts import Assessment, assess_qa

from qa_record_support import CLEAN,HEAD,STALE,completion
from test_worker_grants import CRITERIA


class MeasuredPacketTests(unittest.TestCase):
    def test_the_correction_carries_what_the_process_measured_so_qa_restates_facts_instead_of_guessing(self):
        with tempfile.TemporaryDirectory() as tmp:
            result,_,storage = completion(STALE,tmp,task=dict(securityReview=dict(verdict="pass",head=HEAD)))
            found = json.loads(read_plan(storage,result["digest"]))
        measured = found["measured"]
        self.assertEqual({key:measured[key] for key in ("head","mergeable","unresolvedThreads","security")},
                         dict(head=HEAD,mergeable="MERGEABLE",unresolvedThreads=0,security=dict(verdict="pass",head=HEAD)))
        self.assertEqual((measured["checks"]["rollup"],measured["checks"]["pending"]),("SUCCESS",[]))
        self.assertIn("change only those rows",found["qaInstruction"].lower())


class ChangedRowsTests(unittest.TestCase):
    def test_a_row_outside_the_named_ones_that_changed_appeared_or_vanished_is_reported(self):
        allowed = [("typecheck",1),("lint",1),("G1",1)]
        self.assertEqual(changed_rows(STALE,CLEAN,allowed),[])
        self.assertEqual(changed_rows(STALE,CLEAN,[("lint",1)]),["typecheck","G1"])
        self.assertEqual(changed_rows(STALE,CLEAN.replace("| G2 | PASS |","| G2 | FAIL |"),allowed),["G2"])
        self.assertEqual(changed_rows(STALE,CLEAN.replace("| G2 | PASS | Candidate checks freshly executed. |\n",""),allowed),["G2"])


class RefusedRefreshTests(unittest.TestCase):
    def settle(self,report):
        with tempfile.TemporaryDirectory() as directory:
            area = Path(directory)/"area"
            (area/"grant").mkdir(parents=True)
            (area/"outbox").mkdir()
            cfg = dict(witness=str(Path(directory)/"head"))
            finding = save_bytes(Path(directory)/"head.pr-evidence",canonical(dict(gate="qa-record",rows=["typecheck","lint","G1"],changeable=[["typecheck",1],["lint",1],["G1",1]],report=STALE)))
            state = dict(tasks={"7":dict(artifact="art",approvedPlan="p"*64,criteria=CRITERIA)},actions=dict(art=dict(head=HEAD)))
            action = dict(issue=7,stage="qa",inputHead=HEAD,plan="p"*64,gateEvidence=finding)
            raw = json.dumps(dict(issue=7,head=HEAD,plan="p"*64,report=report,criteria=[dict(criterion=CRITERIA[0],evidence="Observed.")])).encode()
            digest = hashlib.sha256(raw).hexdigest()
            (area/"outbox"/(digest+".assessment")).write_bytes(raw)
            return assess_qa(Assessment(cfg,area,state,action,digest,"approved"))==digest

    def test_a_refreshed_record_that_changes_only_the_named_rows_is_accepted(self):
        self.assertTrue(self.settle(CLEAN))

    def test_a_refreshed_record_that_changes_another_row_is_refused_with_the_row_named(self):
        with self.assertRaisesRegex(Refused,"G2"):
            self.settle(CLEAN.replace("| G2 | PASS |","| G2 | FAIL |"))


class DuplicateRowTests(unittest.TestCase):
    def test_a_change_to_the_earlier_of_two_rows_with_one_id_is_a_change_to_another_row(self):
        head = "| Row | Result |\n| --- | --- |\n"
        old = head+"| a | BLOCKED: pending publication |\n| b | PASS one |\n| b | FAIL two |\n"
        new = head+"| a | PASS |\n| b | PASS CHANGED |\n| b | FAIL two |\n"
        self.assertEqual(changed_rows(old,new,[("a",1)]),["b"])
        self.assertEqual(changed_rows(old,old.replace("| b | FAIL two |","| b | FAIL changed |"),[("a",1)]),["b"])
        self.assertEqual(changed_rows(old,new.replace("| b | PASS CHANGED |","| b | PASS one |"),[("a",1)]),[])
