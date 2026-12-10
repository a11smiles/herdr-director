import unittest

from kit.runtime.dispatch import (BudgetExhausted,Refused,acknowledge,check_epoch,new_state,record_launch,reserve,
                                  settle,worker_task)


class DispatchReceiptTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("repo1")
        self.state["epoch"] = 3

    def reserved(self,issue=12,stage="plan",cause="c1"):
        return reserve(self.state,issue,stage,cause,3)

    def test_state_identity_epoch_and_repair_task_lookup_refuse_unproven_inputs(self):
        for project in ("",None,"  ",7):
            with self.subTest(project=project), self.assertRaises(Refused):
                new_state(project)
        for epoch in (0,"3",True,2,4):
            with self.subTest(epoch=epoch), self.assertRaises(Refused):
                check_epoch(self.state,epoch)
        check_epoch(self.state,3)
        with self.assertRaises(Refused):
            check_epoch(dict(self.state,retirement=dict(at=1)),3)
        registered = dict(stage="plan",active=None)
        self.state["tasks"] = {"12":registered}
        self.assertIs(worker_task(self.state,12,"r"),registered)
        self.state["actions"]["r"] = dict(repairPr=9,issue=13,epoch=3,status="acknowledged",criteria=["Do it."])
        self.assertEqual(worker_task(self.state,13,"r"),dict(active="r",stage="development",criteria=["Do it."]))
        for label,change in (("other issue",dict(issue=14)),("old epoch",dict(epoch=2)),
                             ("not acknowledged",dict(status="launched")),("no criteria",dict(criteria=[])),
                             ("not a repair",dict(repairPr=None))):
            with self.subTest(label):
                self.state["actions"]["r"] = dict(dict(repairPr=9,issue=13,epoch=3,status="acknowledged",
                                                       criteria=["Do it."]),**change)
                self.assertEqual(worker_task(self.state,13,"r"),{})
        self.assertEqual(worker_task(self.state,13,"missing"),{})

    def test_receipts_are_idempotent_for_their_own_terminal_and_refuse_conflicts(self):
        action = self.reserved()
        for terminal in ("",None,"  "):
            with self.subTest(terminal=terminal):
                for call in (record_launch,acknowledge):
                    with self.assertRaises(Refused):
                        call(self.state,action["id"],3,terminal)
        with self.assertRaises(Refused):
            record_launch(self.state,action["id"],2,"t1")
        record_launch(self.state,action["id"],3,"t1")
        record_launch(self.state,action["id"],3,"t1")
        with self.assertRaisesRegex(Refused,"conflicting launch"):
            record_launch(self.state,action["id"],3,"t2")
        with self.assertRaisesRegex(Refused,"differs from launch"):
            acknowledge(self.state,action["id"],3,"t2")
        with self.assertRaises(Refused):
            acknowledge(self.state,action["id"],2,"t1")
        acknowledge(self.state,action["id"],3,"t1")
        settle(self.state,action["id"],3,"approved")
        acknowledge(self.state,action["id"],3,"t1")
        with self.assertRaisesRegex(Refused,"conflicting delivery"):
            acknowledge(self.state,action["id"],3,"t2")
        with self.assertRaises(Refused):
            settle(self.state,action["id"],3,"bogus")
        settle(self.state,action["id"],3,"approved")
        with self.assertRaisesRegex(Refused,"missing acknowledgment"):
            settle(self.state,action["id"],3,"exhausted")

    def test_reservation_special_stages_enforce_their_identity_and_closed_history(self):
        key = "ab"*32
        for label,call in (
                ("landed",lambda:(self.state.update(landedTasks={"12":True}),reserve(self.state,12,"plan","c",3))),
                ("project stage",lambda:reserve(self.state,12,"coaching","c",3)),
                ("bad issue",lambda:reserve(self.state,0,"plan","c",3)),
                ("bad stage",lambda:reserve(self.state,12,"nothing","c",3)),
                ("empty cause",lambda:reserve(self.state,12,"plan","",3)),
                ("long cause",lambda:reserve(self.state,12,"plan","x"*257,3)),
                ("iteration identity on other stage",lambda:reserve(self.state,12,"plan","c",3,iteration_key=key)),
                ("iteration without proven head",lambda:reserve(self.state,12,"iteration-conflict-review","c",3,iteration_key=key)),
                ("iteration with short key",lambda:reserve(self.state,12,"iteration-conflict-review","c",3,
                                                           verified_delivery_head=True,iteration_key="ab")),
                ("iteration with non hex key",lambda:reserve(self.state,12,"iteration-conflict-review","c",3,
                                                             verified_delivery_head=True,iteration_key="z"*64))):
            with self.subTest(label), self.assertRaises(Refused):
                call()
        self.state.pop("landedTasks")
        landed = reserve(self.state,12,"iteration-conflict-review","c",3,verified_delivery_head=True,iteration_key=key)
        self.assertIn("iteration/"+key+"/iteration-conflict-review",self.state["stages"])
        self.assertIs(reserve(self.state,12,"iteration-conflict-review","c",3,verified_delivery_head=True,iteration_key=key),landed)

    def test_prior_native_review_and_backlog_filing_history_gate_new_reservations(self):
        self.state["actions"]["n"] = dict(id="n",status="reserved",stage="native-review",cause="x",epoch=3,issue=12)
        self.state["nativeReviewWorkers"] = {"12/plan":"n"}
        with self.assertRaisesRegex(Refused,"needs reconciliation"):
            self.reserved()
        self.state["actions"]["n"].update(status="settled",disposition="revision-required",ordinal=1)
        self.state["stages"]["12/plan"] = ["n"]
        self.assertEqual(self.reserved(cause="c2")["ordinal"],2)
        self.state["actions"]["n"].update(disposition="exhausted",ordinal=5)
        with self.assertRaisesRegex(Refused,"native review stopped|stage limit"):
            self.reserved(cause="c3")
        self.state["nativeReviewWorkers"] = {}
        self.state["incidentalFindings"] = {"f1":dict(issue=12,status="awaiting-architect")}
        first = reserve(self.state,12,"backlog-filing","f1",3)
        self.assertIs(reserve(self.state,12,"backlog-filing","f1",3),first)
        first.update(status="settled",disposition="interrupted")
        second = reserve(self.state,12,"backlog-filing","f1",3)
        self.assertNotEqual(second["id"],first["id"])
        second.update(status="settled",disposition="approved")
        self.assertEqual(reserve(self.state,12,"backlog-filing","f1",3),second)
        third_state = new_state("repo1")
        third_state.update(epoch=3,incidentalFindings={"f1":dict(issue=12,status="awaiting-architect")})
        approved = reserve(third_state,12,"backlog-filing","f1",3)
        approved.update(status="settled",disposition="approved")
        self.assertIs(reserve(third_state,12,"backlog-filing","f1",3),approved)
        with self.assertRaises(BudgetExhausted):
            for n in range(6):
                reserve(third_state,12,"plan",f"p{n}",3)["status"]
                third_state["actions"][third_state["stages"]["12/plan"][-1]].update(status="settled",disposition="revision-required")


if __name__ == "__main__":
    unittest.main()
