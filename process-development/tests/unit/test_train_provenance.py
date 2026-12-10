import unittest

from kit.runtime.dispatch import BudgetExhausted,Refused,acknowledge,new_state,settle
from kit.runtime.train_provenance import admit_provenance,provenance_cause,verify_provenance_assessment
from kit.runtime.train_report import corrected_body


class TrainReviewTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("o/r")
        self.packet = dict(pr=35,branch="train/fixture",head="a"*40,body="b"*64,
                           report=dict(exit=0,manual=[1]))
        self.job = dict(publication=dict(pr=35,head="a"*40,branch="train/fixture"),job="train-build",
                        next="assess-train-provenance",state="reserved",provenance="c"*64)
        self.state.update(epoch=1,jobs={"slot":self.job})

    def admit(self):
        return admit_provenance(self.state,35,"train-provenance",provenance_cause(self.packet),1,
                                slot="slot",evidence=self.job["provenance"],packet=self.packet)

    def test_changed_descriptions_consume_one_budget_for_the_actual_train_pr(self):
        for turn in range(5):
            self.packet["body"] = str(turn)*64
            action = self.admit()
            self.assertEqual(action["ordinal"],turn+1)
            self.assertIs(self.admit(),action)
            acknowledge(self.state,action["id"],1,"terminal")
            settle(self.state,action["id"],1,"approved")
        self.packet["body"] = "f"*64
        with self.assertRaises(BudgetExhausted):
            self.admit()
        self.assertEqual(list(self.state["stages"]),["35/train-provenance"])

    def test_each_unverifiable_claim_needs_a_hand_check_on_the_assigned_description(self):
        action = self.admit()
        assessment = {key:action[key] for key in ("pr","head","body","evidence")}
        assessment.update(manual=[dict(claim=1,outcome="found",source="The repository guide records the rule at line 9.")],
                          findings=[],candidates=[])
        verify_provenance_assessment(self.packet,action,assessment,"approved")
        assessment["summary"]="All measured claims verified."
        verify_provenance_assessment(self.packet,action,assessment,"approved")
        for change in (dict(manual=[]),dict(body="other"),dict(manual=[dict(claim=1,outcome="not-found",source="Issue checked.")]),
                       dict(candidates=[dict(id="unknown",result="supports")])):
            with self.assertRaises(Refused):
                verify_provenance_assessment(self.packet,action,dict(assessment,**change),"approved")
        self.packet["report"]["exit"]=2
        with self.assertRaises(Refused):
            verify_provenance_assessment(self.packet,action,assessment,"approved")
        assessment["findings"]=["Correct the included PR head in the description."]
        assessment["corrections"]=[dict(original="Referenced abc",replacement="Referenced def")]
        verify_provenance_assessment(self.packet,action,assessment,"revision-required")
        verify_provenance_assessment(self.packet,action,dict(assessment,exit=2),"revision-required")
        for invalid in (0,True,"2"):
            with self.assertRaisesRegex(Refused,"measured check"):
                verify_provenance_assessment(self.packet,action,dict(assessment,exit=invalid),"revision-required")
        self.packet["report"]["exit"]=0
        for change,text in ((dict(findings=[" "],corrections=assessment["corrections"]),"invalid train findings"),
                            (dict(corrections=[dict(original="same",replacement="same")]),"exact text edit pairs"),
                            (dict(findings=[]),"contradicts the findings")):
            with self.subTest(change=change),self.assertRaisesRegex(Refused,text):
                verify_provenance_assessment(self.packet,action,dict(assessment,**change),"revision-required")

    def test_correction_uses_disjoint_original_spans_and_preserves_the_record(self):
        record = '<!-- train-record v1\n{"base":"correct"}\n-->'
        body = "old head; old base\n"+record
        self.assertEqual(corrected_body(body,[dict(original="old base",replacement="old head"),
                                             dict(original="old head",replacement="now verified")]),
                         "now verified; old head\n"+record)
        for edits in ([dict(original="old",replacement="ambiguous")],
                      [dict(original="correct",replacement="wrong")],
                      [dict(original="old head",replacement="x"),dict(original="head;",replacement="y")]):
            with self.assertRaises(Refused):
                corrected_body(body,edits)
