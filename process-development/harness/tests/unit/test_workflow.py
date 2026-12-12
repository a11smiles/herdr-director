import unittest

from kit.runtime.workflow import begin_task, authorize_stage, finish_stage, authorize_correction
from kit.runtime.dispatch import new_state,acknowledge,Refused
from kit.runtime.reviews import Correction


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.s=new_state("project");self.s["epoch"]=1
        begin_task(self.s,31,["AC-1"])
    def stage(self,stage,result="approved"):
        a=authorize_stage(self.s,31,stage,1)
        acknowledge(self.s,a["id"],1,"t1")
        finish_stage(self.s,31,a["id"],1,result)
        return a
    def test_initial_development_happens_once(self):
        self.stage("plan")
        a=authorize_stage(self.s,31,"development",1)
        self.assertEqual(authorize_stage(self.s,31,"development",1)["id"],a["id"])
        self.stage("development")
        with self.assertRaises(Refused):authorize_stage(self.s,31,"development",1)
        self.assertEqual(len(self.s["stages"]["31/development"]),1)
    def test_correction_requires_new_authority_evidence_and_budget(self):
        self.stage("plan");self.stage("development")
        c=Correction("AC-1","e"*40,"a"*64,"1","0")
        with self.assertRaises(Refused):authorize_correction(self.s,31,c,c.head,set(),1)
        a=authorize_correction(self.s,31,c,c.head,{c.identity()},1)
        self.assertEqual(a["ordinal"],2)
        acknowledge(self.s,a["id"],1,"t2")
        finish_stage(self.s,31,a["id"],1,"approved")
        with self.assertRaises(Refused):authorize_correction(self.s,31,c,c.head,{c.identity()},1)
    def test_fifth_rejection_closes_stage(self):
        for _ in range(5):self.stage("plan","revision-required")
        self.assertEqual(self.s["tasks"]["31"]["stage"],"owner-decision")
        with self.assertRaises(Refused):authorize_stage(self.s,31,"plan",1)

    def test_approved_downstream_reviews_reopen_once_for_a_verified_correction(self):
        for stage in ("plan", "development", "conformance", "qa"):
            self.stage(stage)
        correction = Correction("AC-1", "a"*40, "f"*64, "expected", "observed")
        action = authorize_correction(self.s,31,correction,correction.head,{correction.identity()},1)
        acknowledge(self.s,action["id"],1,"t2")
        finish_stage(self.s,31,action["id"],1,"approved")
        for stage in ("conformance","qa"):
            self.assertEqual(self.stage(stage)["ordinal"],2)
        self.assertEqual(self.s["tasks"]["31"]["stage"],"completion")
        self.assertEqual(self.s["tasks"]["31"]["rechecks"],{})
    def test_cannot_reset_task_or_skip_stage(self):
        self.stage("plan")
        begin_task(self.s,31,["AC-1"])
        self.assertEqual(self.s["tasks"]["31"]["stage"],"development")
        with self.assertRaises(Refused):begin_task(self.s,31,["different"])
        with self.assertRaises(Refused):authorize_stage(self.s,31,"qa",1)
