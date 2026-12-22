"""The turns that carry a stale-record finding get it from the real workflow: the stage authorization puts the finding's
digest on the QA turn and on the architect's republish turn, which the brief destination reads as its correction."""
from unittest.mock import patch
import unittest

from kit.runtime import workflow as w

DIGEST = "d"*64
HEAD = "a"*40


class AuthorizedTurnTests(unittest.TestCase):
    def authorize(self,stage,finding=None):
        task = dict(stage=stage,active=None,completionCheck=finding or dict(next="refresh-qa-record",digest=DIGEST,head=HEAD),
                    rechecks=dict(qa=DIGEST,completion=DIGEST),qaRecordRaised=HEAD)
        state = dict(epoch=1,tasks={"7":task},stages={},actions={})
        with patch.object(w,"check_epoch"),patch.object(w,"current",return_value=task),patch.object(w,"stage_cause",return_value="c"),\
             patch.object(w,"failed_turn",return_value=(None,"c")),patch.object(w,"reserve",side_effect=lambda *a,**k:dict(id="x")),\
             patch.object(w,"consume_metadata_correction"):
            return w.authorize_stage(state,7,stage,1)

    def test_the_qa_turn_and_the_republish_turn_both_carry_the_finding(self):
        for stage in ("qa","completion"):
            with self.subTest(stage):
                self.assertEqual(self.authorize(stage).get("gateEvidence"),DIGEST)

    def test_a_provenance_finding_is_still_carried_by_the_qa_turn_only(self):
        finding = dict(next="correct-provenance-report",digest=DIGEST,head=HEAD)
        self.assertEqual(self.authorize("qa",finding).get("gateEvidence"),DIGEST)
        self.assertNotIn("gateEvidence",self.authorize("completion",finding))
