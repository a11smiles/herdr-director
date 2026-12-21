"""The Governor's own turns running out never asks the owner: a bounded allowance, then the forward default."""
import json
import unittest
from unittest.mock import patch

from kit.runtime import stop_rulings
from kit.runtime.dispatch import BudgetExhausted
from test_effects import MemoryStore


def packet():
    return dict(project="r",issue=7,action="stop/task/a/0",category="implementation",criteria=["Do the thing."],
                options=[stop_rulings.RESUME_TURNS,stop_rulings.PRODUCT,stop_rulings.HOLD],evidence=json.dumps(dict(stop=dict(stage="qa",reason="x"))),
                measurement="m")


class Continuation(unittest.TestCase):
    def setUp(self):
        self.store=MemoryStore()
        self.store.state["tasks"]={"7":dict(stage="owner-decision",publication=dict(head="h1"))}
        self.cfg=dict(machine="m",governorEvidence="e")

    def decide(self,calls):
        _,state=self.store.read()
        def settle(*args,**kw):
            result=calls.pop(0)
            if isinstance(result,Exception):
                raise result
            return result
        with patch("kit.runtime.governor.decide_case",settle):
            return stop_rulings.decide(self.cfg,self.store,state,None,None,None,packet())

    def test_spent_governor_gets_a_further_allowance_then_rules(self):
        ruled=dict(route="implement",choice=stop_rulings.RESUME_TURNS,criterion="c",closure="do it")
        result=self.decide([BudgetExhausted("stage limit reached"),ruled])
        self.assertEqual(result,ruled)
        task=self.store.state["tasks"]["7"]
        self.assertEqual(task["ownerTurns"]["governor"],3)
        self.assertEqual(task["governorExtensions"][0]["head"],"h1")

    def test_with_no_allowance_left_the_process_takes_the_forward_default_and_never_asks_the_owner(self):
        self.store.state["tasks"]["7"]["governorExtensions"]=[dict(head="h1",at=2**40)]
        result=self.decide([BudgetExhausted("stage limit reached")])
        self.assertEqual((result["route"],result["choice"]),("implement",stop_rulings.RESUME_TURNS))
        self.assertEqual(result["criterion"],"Do the thing.")
        row=stop_rulings.ruling_row(packet(),result,1)
        self.assertEqual(row["choice"],stop_rulings.RESUME_TURNS)

    def test_a_new_head_gets_a_new_allowance(self):
        self.store.state["tasks"]["7"]["governorExtensions"]=[dict(head="h0",at=2**40)]
        ruled=dict(route="implement",choice=stop_rulings.RESUME_TURNS,criterion="c",closure="do it")
        self.assertEqual(self.decide([BudgetExhausted("x"),ruled]),ruled)
        self.assertEqual(self.store.state["tasks"]["7"]["ownerTurns"]["governor"],3)


if __name__=="__main__":
    unittest.main()
