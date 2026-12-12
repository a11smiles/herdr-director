import unittest
from unittest.mock import patch

from kit.runtime.dispatch import BudgetExhausted,Refused,new_state,reserve
from kit.runtime.iteration_conflicts import iteration_packet,ordered_gaps,review_iteration,verified_conflicts


class IterationConflictTests(unittest.TestCase):
    def setUp(self):
        self.tasks=[dict(task=11,parent=2,criteria=[dict(text="Return the first value.")]),
                    dict(task=12,parent=3,criteria=[dict(text="Return the last value.")])]
        with patch("kit.runtime.iteration_conflicts.blocker_report",return_value=dict(relationships=[])):
            self.packet=iteration_packet(dict(slug="r"),dict(iteration="s1",project="board"),self.tasks,"a"*40)
        self.action=dict(issue=2,contextDigest=self.packet["digest"],inputHead=self.packet["revision"],planningSubject="anchor")

    def test_cross_parent_conflict_names_both_native_issues_and_requires_verbatim_criteria(self):
        conflict=dict(kind="contradiction",reason="Different values are returned when they differ.",
                      citations=[dict(issue=11,criterion=1,quote="first value"),dict(issue=12,criterion=1,quote="last value")])
        report=dict(digest=self.packet["digest"],conflicts=[conflict])
        gaps=verified_conflicts(self.packet,self.action,report,"approved")
        self.assertEqual([r["affected"] for r in gaps],[[11,12],[11,12]])
        conflict["citations"][1]["quote"]="discard the value"
        with self.assertRaisesRegex(Refused,"written criterion"):
            verified_conflicts(self.packet,self.action,report,"approved")

    def test_cycles_identify_overlapping_members_without_holding_an_independent_task(self):
        graph=[dict(number=n,prerequisites=p) for n,p in [(2,[3]),(3,[2,4]),(4,[3]),(8,[]),(9,[8]),(12,[12])]]
        self.assertEqual(sorted(g["issues"] for g in ordered_gaps(dict(tasks=graph))),[[2,3,4],[12]])
        # a graph made only of one cycle, reachable by several routes, leaves nothing to order afterwards
        only=[dict(number=n,prerequisites=p) for n,p in [(2,[3]),(3,[4,5]),(4,[2]),(5,[4])]]
        self.assertEqual([g["issues"] for g in ordered_gaps(dict(tasks=only))],[[2,3,4,5]])

    def test_a_signed_conflict_keeps_the_iteration_unready_until_the_assessment_reports_none(self):
        conflict=dict(kind="duplicate-owner",reason="Both Tasks deliver the same value.",
                      citations=[dict(issue=11,criterion=1,quote="first value"),dict(issue=12,criterion=1,quote="last value")])
        for name,assessment,ready,affected in (("a conflict",dict(receipt="r",conflicts=[conflict]),False,[[11,12],[11,12]]),
                                               ("none reported",dict(receipt="r",conflicts=[]),True,[]),
                                               ("still pending",dict(receipt="r"),False,None)):
            with self.subTest(name),patch("kit.runtime.iteration_conflicts.planning_review",return_value=dict(assessment)):
                result=review_iteration({},None,{},self.packet,lambda:True,lambda:(3,["t1"]))
                self.assertIs(result["ready"],ready)
                self.assertEqual([g["affected"] for g in result.get("gaps",[])] if affected is not None else None,affected)
                self.assertNotIn("conflicts",result)

    def test_iteration_keeps_one_five_turn_budget_when_native_anchors_change(self):
        state=new_state("r")
        state["epoch"]=1
        def start(anchor,key,i):
            return reserve(state,anchor,"iteration-conflict-review",f"iteration/{i}",1,verified_delivery_head=True,iteration_key=key)
        for i in range(5):
            row=start(i+1,self.packet["iterationKey"],i)
            self.assertEqual(row["ordinal"],i+1)
            row.update(status="settled",disposition="approved")
        with self.assertRaises(BudgetExhausted):
            start(90,self.packet["iterationKey"],5)
        self.assertEqual(start(1,"e"*64,0)["ordinal"],1)

    def test_a_packet_needs_distinct_tasks_and_a_signed_report_matching_the_assignment(self):
        with patch("kit.runtime.iteration_conflicts.blocker_report",return_value=dict(relationships=[])):
            for name,tasks in (("one task",self.tasks[:1]),("repeated task",[self.tasks[0],self.tasks[0]])):
                with self.subTest(name),self.assertRaisesRegex(Refused,"distinct active Tasks"):
                    iteration_packet(dict(slug="r"),dict(iteration="s1",project="board"),tasks,"a"*40)
        report=dict(digest=self.packet["digest"],conflicts=[])
        self.assertEqual(verified_conflicts(self.packet,self.action,report,"approved"),[])
        for name,args in (("rejected",(self.action,report,"rejected")),("not a mapping",(self.action,[],"approved")),
                          ("extra field",(self.action,dict(report,extra=1),"approved")),
                          ("other digest",(self.action,dict(report,digest="0"),"approved")),
                          ("other anchor",(dict(self.action,issue=3),report,"approved")),
                          ("other subject",(dict(self.action,planningSubject="task"),report,"approved")),
                          ("other context",(dict(self.action,contextDigest="0"),report,"approved")),
                          ("other head",(dict(self.action,inputHead="b"*40),report,"approved"))):
            with self.subTest(name),self.assertRaisesRegex(Refused,"differs from its signed assignment"):
                verified_conflicts(self.packet,*args)
        two=dict(self.packet,tasks=[dict(self.packet["tasks"][0],criteria=["Return the first value.","Return it twice."]),
                                    self.packet["tasks"][1]])
        same_task=dict(kind="contradiction",reason="The Task contradicts itself.",
                       citations=[dict(issue=11,criterion=1,quote="first value"),dict(issue=11,criterion=2,quote="twice")])
        with self.assertRaisesRegex(Refused,"distinct affected Tasks"):
            verified_conflicts(two,self.action,dict(digest=self.packet["digest"],conflicts=[same_task]),"approved")

    def test_a_native_prerequisite_cycle_is_resolved_before_any_reviewer_is_assigned(self):
        cyclic=dict(self.packet,tasks=[dict(self.packet["tasks"][0],prerequisites=[12]),
                                      dict(self.packet["tasks"][1],prerequisites=[11])])
        result=review_iteration({},None,{},cyclic,lambda:True,lambda:(3,["t1"]))
        self.assertEqual((result["ready"],result["next"],result["gaps"][0]["issues"]),(False,"resolve-native-cycle",[11,12]))
