import unittest
from unittest.mock import patch

from kit.runtime.dispatch import BudgetExhausted,Refused,new_state,reserve
from kit.runtime.iteration_conflicts import iteration_packet,ordered_gaps,verified_conflicts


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
