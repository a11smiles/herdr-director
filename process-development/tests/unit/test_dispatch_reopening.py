import unittest

from kit.runtime.dispatch import BudgetExhausted, Refused, new_state, reopens, reservation_task, stage_turns


class DispatchReopeningTests(unittest.TestCase):
    def setUp(self):
        self.state = new_state("repo1")
        self.state["epoch"] = 3
        self.flags = dict(backlog=False, approved_correction=False, new_governor_measurement=False,
                          verified_delivery_head=False, existing_qa=False, train_repair=False)

    def reopens(self, stage, cause, disposition="approved", previous=None, **flags):
        previous = dict(disposition=disposition, **(previous or {}))
        return reopens(self.state, 12, stage, cause, previous, **{**self.flags, **flags})

    def test_reopens_follows_each_approved_correction_and_review_rule(self):
        self.state["migrationInventory"] = {"12":dict(pr=1, head="h2")}
        self.state["tasks"] = {"12":{"scopeDecision":"d1","scopeDecisions":{"d1":{}}}}
        for label, args, flags, expected in (
                ("development correction", ("development","correction/1"), dict(approved_correction=True), True),
                ("correction not approved by the owner", ("development","correction/1"), {}, False),
                ("refinement after governor", ("refinement","governor/1"), dict(approved_correction=True), True),
                ("recheck of qa", ("qa","recheck/1"), dict(approved_correction=True), True),
                ("recheck of plan", ("plan","recheck/1"), dict(approved_correction=True), False),
                ("new governor measurement", ("governor","m"), dict(new_governor_measurement=True), True),
                ("backlog filing", ("backlog-filing","c"), dict(backlog=True), True),
                ("existing qa without an existing PR", ("qa","c"), dict(existing_qa=True), False),
                ("existing qa on a new head", ("qa","c"), dict(existing_qa="h2"), True),
                ("existing qa on the reviewed head", ("qa","c"), dict(existing_qa="h1"), False),
                ("existing qa without a head", ("qa","c"), dict(existing_qa=True), False),
                ("scope decision successor", ("plan","successor/d1"), {}, True),
                ("unknown scope decision", ("plan","successor/zz"), {}, False),
                ("verified review", ("security","c"), dict(verified_delivery_head=True), True),
                ("unverified review", ("security","c"), {}, False)):
            with self.subTest(label):
                previous = dict(existingPr=1, inputHead="h1") if label.startswith("existing qa ") and "without an" not in label else None
                self.assertIs(self.reopens(*args, previous=previous, **flags), expected)
        self.assertFalse(self.reopens("governor","m","revision-required",new_governor_measurement=True))
        self.assertTrue(self.reopens("governor","m","referred-to-owner",new_governor_measurement=True))

    def test_train_repair_reopens_only_for_a_new_head_on_the_observed_pr(self):
        self.state["migrationInventory"] = {"12":dict(pr=5, head="h2")}
        previous = dict(repairPr=5, head="h2", inputHead="h1")
        for label, change, expected in (("new head", {}, True),
                                        ("same input head", dict(inputHead="h2"), False),
                                        ("other pr", dict(repairPr=6), False),
                                        ("other recorded head", dict(head="h3"), False)):
            with self.subTest(label):
                self.assertIs(self.reopens("development","c",previous={**previous, **change}, train_repair=True), expected)

    def test_stage_turns_and_reservation_task_bound_a_reservation_by_its_frozen_history(self):
        self.state["nativeReviewCharges"] = {"12/plan":2}
        kw = dict(existing_qa=False, train_repair=False, repair_worker=None)
        for label, task, extra, expected in (
                ("fresh task", {}, {}, 3),
                ("frozen remaining", {"historyBaseline":{"remaining":{"plan":4}}}, {}, 2),
                ("frozen without the stage", {"historyBaseline":{"remaining":{}}}, {}, -2),
                ("existing pr without baseline keeps the full budget", {}, dict(existing_qa=True), 3),
                ("repair worker without baseline", {}, dict(repair_worker="w"), -1),
                ("invalid baseline value", {"historyBaseline":{"remaining":{"plan":True}}}, {}, True)):
            with self.subTest(label):
                self.assertEqual(stage_turns(self.state,"plan","12/plan",task,**{**kw, **extra}), expected)
        with self.assertRaises(BudgetExhausted):
            stage_turns(self.state,"plan","12/plan",{"scope_evidence":True},**kw)
        self.assertEqual(stage_turns(self.state,"plan","12/plan",{"scope_evidence":True,"historyBaseline":{"remaining":{"plan":5}}},**kw), 3)
        self.assertEqual(stage_turns(self.state,"plan","12/plan",{"historyBaseline":{"remaining":{"plan":"x"}}},**kw), "x")
        task = dict(historyBaseline={"remaining":{}})
        self.state["tasks"] = {"12":{"registered":True}}
        rk = dict(backlog=False, project_scope=False, existing_qa=False, train_repair=False, repair_worker=None)
        self.assertEqual(reservation_task(self.state,12,"plan",**rk), {"registered":True})
        self.assertEqual(reservation_task(self.state,12,"plan",**{**rk, "backlog":True}), {})
        self.state["tasks"] = {}
        self.state["migrationInventory"] = {"12":dict(registration=task)}
        with self.assertRaisesRegex(Refused, "original delivery history"):
            reservation_task(self.state,12,"plan",**rk)
        self.assertIs(reservation_task(self.state,12,"delivery-review",**rk), task)
        self.assertIs(reservation_task(self.state,12,"qa",**{**rk, "existing_qa":True}), task)
        self.assertEqual(reservation_task(self.state,12,"plan",**{**rk, "project_scope":True}), {})
