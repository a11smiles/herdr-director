from pathlib import Path
import unittest
from unittest.mock import Mock,patch

from kit.runtime import alerts
from kit.runtime.alerts import (apply_answer,apply_coaching_stop,apply_delivery_gate,apply_overdue_review,
                                apply_review_route,apply_task_recovery,question_is_stale,question_text,
                                recovery_question_stale,release_answered,supersede_question)
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from test_effects import MemoryStore


class QuestionLifecycleHelperTests(unittest.TestCase):
    def test_supersede_journals_release_or_reports_a_moved_journal(self):
        store=MemoryStore()
        rec=dict(state="pending")
        state=dict(questions={"q":rec})
        self.assertTrue(supersede_question(store,0,state,rec,reason="gone"))
        self.assertEqual(store.state["questions"]["q"],dict(state="superseded",released=True,reason="gone"))
        self.assertFalse(supersede_question(store,5,state,rec))

    def test_release_removes_only_the_recorded_terminal_and_journals_the_release(self):
        store=MemoryStore()
        cfg=dict(worktree="/w")
        run=Mock()
        for found,message in (("t1",None),(None,None),("other","terminal changed")):
            with self.subTest(found=found),patch.object(alerts,"find_launch",return_value=found):
                rec=dict(parent="p",terminal="t1")
                state=dict(questions={"q":rec})
                run.reset_mock()
                if message:
                    with self.assertRaisesRegex(Refused,message):
                        release_answered(cfg,store,0,state,rec,"q",run)
                    self.assertNotIn("released",rec)
                    continue
                self.assertIs(release_answered(cfg,store,store.tip,state,rec,"q",run),rec)
                self.assertTrue(rec["released"])
                self.assertEqual(run.call_count,1 if found else 0)
        with patch.object(alerts,"find_launch",return_value=None):
            self.assertIsNone(release_answered(cfg,store,99,dict(),dict(parent="p"),"q",run))

    def test_stale_questions_cover_recovery_tasks_and_overdue_reviews(self):
        state=dict(tasks={"7":dict(stage="development")},landedTasks={})
        rec=dict(issue=7)
        with patch("kit.runtime.task_recovery.assignment",return_value=dict(source="s1")):
            for label,change,action,expected in (
                    ("current",{},"task-recovery/s1",False),("moved",{},"task-recovery/s0",True),
                    ("landed",dict(landedTasks={"7":{}}),"task-recovery/s1",True),
                    ("done",dict(tasks={"7":dict(stage="done")}),"task-recovery/s1",True),
                    ("missing",dict(tasks={}),"task-recovery/s1",True)):
                with self.subTest(label):
                    live=dict(state,**change)
                    self.assertIs(recovery_question_stale(live,rec,dict(action=action)),expected)
                    self.assertIs(question_is_stale(live,rec,dict(action=action)),expected)
        with patch.object(alerts,"current_assignment",side_effect=lambda live,receipt:receipt=="r1"):
            self.assertFalse(question_is_stale(state,rec,dict(action="overdue-review/r1")))
            self.assertTrue(question_is_stale(state,rec,dict(action="overdue-review/r2")))
        self.assertFalse(question_is_stale(state,rec,dict(action="parent-capacity")))

    def test_question_text_inlines_short_evidence_and_points_to_long_evidence(self):
        details=dict(reason="Stopped",criteria=["Criterion 1.","Criterion 2."],evidence="short\nlines")
        title,text=question_text(dict(issue=9,details="d"*64),details,Path("/root"))
        self.assertEqual(title,"Implementation decision for #9")
        self.assertEqual(text,"Stopped. Which route satisfies the written criteria? Criterion 1. Criterion 2. Evidence: short lines")
        title,text=question_text(dict(issue=None,details="d"*64),dict(details,evidence="x"*1201),Path("/root"))
        self.assertEqual(title,"Project coaching review requires a decision")
        self.assertTrue(text.endswith("Full evidence and options are in /root/"+"d"*64))
        self.assertNotIn("xxxx",text)


class AnswerRoutingTests(unittest.TestCase):
    def test_coaching_stop_answer_reaches_only_the_matching_owner_decision_job(self):
        state=dict(jobs={"a":dict(question="q",state="owner-decision",stopEvidence="e1"),
                         "b":dict(question="q",state="running",stopEvidence="e1"),
                         "c":dict(question="other",state="owner-decision",stopEvidence="e1"),
                         "d":dict(question="q",state="owner-decision",stopEvidence="e2")})
        rec=dict(issue=None,answer="stored")
        apply_coaching_stop(state,rec,"q",dict(action="coaching-stop/e1"))
        self.assertTrue(rec["applied"])
        self.assertEqual(state["jobs"]["a"],dict(question="q",state="owner-decision",stopEvidence="e1",
                                                  ownerAnswer="stored",responsible="product-owner"))
        for name in "bcd":
            self.assertNotIn("ownerAnswer",state["jobs"][name])
        for rec,action in ((dict(issue=3,answer="x"),"coaching-stop/e1"),(dict(issue=None,answer="x"),"other/e1")):
            apply_coaching_stop(state,rec,"q",dict(action=action))
            self.assertNotIn("applied",rec)

    def test_task_recovery_answer_either_returns_to_the_director_or_goes_to_the_owner(self):
        options=["Have the Director verify the recorded action.","I will verify the recorded action."]
        def setup(**task):
            return (dict(taskRecovery={"7":dict(source="s1",escalation=dict(state="sent"))},landedTasks={}),
                    dict(stage="development",**task),dict(issue=7,answer="stored"),
                    dict(action="task-recovery/s1",options=options))
        with patch("kit.runtime.task_recovery.assignment",return_value=dict(source="s1")):
            state,task,rec,details=setup()
            apply_task_recovery(state,rec,details,task,options[0],"qk")
            row=state["taskRecovery"]["7"]
            self.assertEqual((row["answer"],row["fallback"],"escalation" in row,"owner" in row,rec["applied"]),("stored","qk",False,False,True))
            state,task,rec,details=setup()
            apply_task_recovery(state,rec,details,task,options[1],"qk")
            self.assertEqual((state["taskRecovery"]["7"]["owner"],rec["applied"]),("product-owner",True))
            self.assertIn("escalation",state["taskRecovery"]["7"])
            for label,mutate in (("foreign answer",lambda s,t,r,d:None),("no row",lambda s,t,r,d:s.update(taskRecovery={})),
                                 ("landed",lambda s,t,r,d:s.update(landedTasks={"7":{}})),
                                 ("done",lambda s,t,r,d:t.update(stage="done")),
                                 ("other action",lambda s,t,r,d:d.update(action="task-recovery/s0")),
                                 ("not recovery",lambda s,t,r,d:d.update(action="x")),
                                 ("no task",lambda s,t,r,d:None)):
                with self.subTest(label):
                    state,task,rec,details=setup()
                    mutate(state,task,rec,details)
                    apply_task_recovery(state,rec,details,{} if label=="no task" else task,
                                        "other" if label=="foreign answer" else options[0],"qk")
                    self.assertNotIn("applied",rec)

    def test_overdue_review_answer_routes_correction_or_scope_review(self):
        options=["return","scope"]
        def setup(ordinal=1,stage="plan",answer_stage="development"):
            state=dict(reviewAssignments={"r":dict(candidate="c1")},actions={"r":dict(ordinal=ordinal)})
            task=dict(stage=answer_stage,reviewStop=dict(receipt="r",stage=stage))
            return state,task,dict(issue=7,answer="stored"),dict(action="overdue-review/r",options=options)
        with patch.object(alerts,"current_assignment",return_value=True),patch.object(alerts,"candidate",return_value="cand"):
            state,task,rec,details=setup()
            apply_overdue_review(state,rec,details,task,"return")
            self.assertEqual((task["stage"],task["reviewRoute"],task["adjudicatedCandidate"]),("plan","return-for-correction","cand"))
            self.assertEqual(state["reviewAssignments"]["r"],dict(candidate="c1",answer="stored",owner="director"))
            self.assertTrue(rec["applied"])
            for kwargs,answer in ((dict(),"scope"),(dict(ordinal=5),"return"),(dict(answer_stage="adjudicate-review-scope"),"return")):
                with self.subTest(kwargs=kwargs):
                    state,task,rec,details=setup(**kwargs)
                    apply_overdue_review(state,rec,details,task,answer)
                    self.assertEqual(task["stage"],"adjudicate-review-scope")
                    self.assertEqual(task["scopeReview"],dict(issue=7,stage="plan",receipt="r",predecessor="r",
                                                              candidate="c1",owner="director"))
            state,task,rec,details=setup()
            apply_overdue_review(state,rec,details,task,"unlisted")
            self.assertEqual((task["stage"],rec["applied"]),("development",True))
            state,task,rec,details=setup()
            apply_overdue_review(state,rec,dict(details,action="other"),task,"return")
            self.assertNotIn("applied",rec)
        with patch.object(alerts,"current_assignment",return_value=False):
            state,task,rec,details=setup()
            apply_overdue_review(state,rec,details,task,"return")
            self.assertNotIn("applied",rec)
            self.assertEqual(state["reviewAssignments"]["r"],dict(candidate="c1"))

    def test_delivery_gate_answer_remeasures_corrects_or_holds_only_for_the_gated_head(self):
        def setup(gate="metadata",exhausted=False,reason="x",stage="owner-decision"):
            decision=dict(digest="dg",head="h",gate=gate,exhausted=exhausted,reason=reason)
            return (dict(issue=7,answer="stored"),dict(action="delivery-gate/dg",options=["remeasure-published-metadata",
                    "correct-within-approved-scope","retain-delivery-hold","other"]),
                    dict(stage=stage,gateDecision=decision,publication=dict(head="h")))
        rows=[(dict(),"remeasure-published-metadata",dict(stage="verify-task-completion",metadataRemeasured="dg"),True),
              (dict(gate="build"),"correct-within-approved-scope",dict(stage="development",correction="dg",
                                                                        gateCorrection=dict(head="h",digest="dg")),True),
              (dict(),"retain-delivery-hold",dict(stage="owner-decision"),True),
              (dict(exhausted=True),"remeasure-published-metadata",dict(stage="owner-decision"),False),
              (dict(gate="build",reason="stage limit"),"correct-within-approved-scope",dict(stage="owner-decision"),False),
              (dict(gate="build"),"remeasure-published-metadata",dict(stage="owner-decision"),False),
              (dict(),"other",dict(stage="owner-decision"),False),(dict(stage="development"),"retain-delivery-hold",dict(stage="development"),False)]
        for kwargs,answer,expected,applied in rows:
            with self.subTest(kwargs=kwargs,answer=answer):
                rec,details,task=setup(**kwargs)
                apply_delivery_gate(rec,details,task,answer)
                self.assertEqual(rec.get("applied",False),applied)
                for key,value in expected.items():
                    self.assertEqual(task[key],value)
                self.assertEqual("gateDecision" in task,not (applied and answer!="retain-delivery-hold"))
        rec,details,task=setup()
        task["publication"]["head"]="moved"
        apply_delivery_gate(rec,details,task,"retain-delivery-hold")
        self.assertNotIn("applied",rec)
        rec,details,task=setup()
        apply_delivery_gate(rec,details,dict(stage="owner-decision"),"retain-delivery-hold")
        self.assertNotIn("applied",rec)

    def test_review_route_answer_requires_the_current_candidate_and_owner_route(self):
        def setup(route="owner",action="review/plan/r/cand"):
            return (dict(tasks={"7":{}}),dict(issue=7,answer="stored"),dict(action=action,options=["review-corrected-candidate","return-for-correction","x"]),
                    dict(stage="plan",reviewStop=dict(stage="plan",receipt="r"),reviewRoute=route,reviewRouteReason="why"))
        with patch.object(alerts,"candidate",return_value="cand"):
            state,rec,details,task=setup()
            apply_review_route(state,rec,details,task,"review-corrected-candidate")
            self.assertEqual((task["reviewRoute"],task["adjudicatedCandidate"],task["reviewPermit"],rec["applied"]),
                             ("review-corrected-candidate","cand",dict(candidate="cand",receipt="r"),True))
            self.assertNotIn("reviewRouteReason",task)
            state,rec,details,task=setup()
            apply_review_route(state,rec,details,task,"return-for-correction")
            self.assertEqual(task["reviewRoute"],"return-for-correction")
            self.assertNotIn("reviewPermit",task)
            for label,args in (("other route",dict(route="x")),("other receipt",dict(action="review/plan/q/cand"))):
                with self.subTest(label):
                    state,rec,details,task=setup(**args)
                    apply_review_route(state,rec,details,task,"return-for-correction")
                    self.assertNotIn("applied",rec)
            state,rec,details,task=setup()
            apply_review_route(state,rec,details,task,"x")
            self.assertNotIn("applied",rec)
            apply_review_route(state,rec,details,dict(task,stage="development"),"return-for-correction")
            apply_review_route(state,rec,details,{},"return-for-correction")
            self.assertNotIn("applied",rec)
        with patch.object(alerts,"candidate",return_value=None):
            state,rec,details,task=setup()
            apply_review_route(state,rec,details,task,"return-for-correction")
            self.assertNotIn("applied",rec)

    def test_apply_answer_dispatches_each_recorded_action_to_its_own_handler(self):
        names=("apply_coaching_stop","apply_task_recovery","apply_overdue_review","apply_delivery_gate","apply_review_route")
        with patch.multiple(alerts,**{name:Mock() for name in names}):
            state=dict(tasks={"7":dict(stage="x")})
            rec=dict(issue=7)
            apply_answer(state,rec,"q","details","ans")
            self.assertEqual(alerts.apply_coaching_stop.call_args.args,(state,rec,"q","details"))
            self.assertEqual(alerts.apply_task_recovery.call_args.args,(state,rec,"details",dict(stage="x"),"ans","q"))
            self.assertEqual(alerts.apply_review_route.call_args.args,(state,rec,"details",dict(stage="x"),"ans"))
            apply_answer(state,dict(issue=None),"q","details","ans")
            self.assertEqual(alerts.apply_delivery_gate.call_args.args[2],{})
