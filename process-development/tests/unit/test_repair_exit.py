import tempfile
import unittest
from pathlib import Path

from kit.runtime.director import occupied_issues, retire, claim
from kit.runtime.dispatch import BudgetExhausted
from kit.runtime.refill import observe_release
from kit.runtime.review_repair import admit_repair
from test_effects import MemoryStore


class RepairExitTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.cfg = dict(machine="m", project="r", worktree=area.name, checkoutRoot=str(Path(area.name)/"workers"))
        self.store = MemoryStore()
        state = self.store.state
        self.rejection = dict(record="f"*64,drop=dict(pr=440,head="a"*40,reason="conflict",files=["model.md"]))
        state.update(owner=dict(machine="m",terminal="director"),migrationInventory={"413":dict(
            next="resume-existing-pr",pr=440,head="a"*40)},repairQueue=dict(epoch=1,routes=[
                dict(issue=413,next="verify-existing-pr",trainRejection=self.rejection)]))

    def test_confirmed_worker_exit_before_ack_releases_the_original_delivery(self):
        from kit.runtime.worker_receipts import action_area
        state = self.store.state
        action = admit_repair(state,413,self.rejection,1)
        action.update(status="launched", terminal="t2")
        receipt = action["id"]
        ack = action_area(self.cfg,receipt)/"outbox/ack.json"
        ack.parent.mkdir(parents=True)
        def observe(info):
            observe_release(self.cfg,self.store,receipt,lambda:True,read=lambda *_:info)
            return self.store.state["actions"][receipt]["status"]
        self.assertEqual(observe(None), "launched")
        self.assertEqual(observe(dict(address="t2",state="live")), "launched")
        self.assertEqual(observe(dict(address="t9",state="finished")), "launched")
        ack.touch()
        self.assertEqual(observe(dict(address="t2",state="finished")), "launched")
        ack.unlink()
        self.assertEqual(observe(dict(address="t2",state="finished")), "settled")
        self.assertEqual(self.store.state["actions"][receipt]["disposition"], "interrupted")

    def exit(self):
        action = admit_repair(self.store.state,413,self.rejection,1)
        action.update(status="acknowledged", terminal="worker")
        state=self.store.state
        state["directorLaunch"]=dict(machine="m",terminal="director",state="launched",id="a"*64)
        retire(state,"m","director","m",replace_local=True)
        state["directorLaunch"]=dict(machine="m",terminal="replacement",state="launched",id="b"*64)
        claim(state,"m","replacement")
        def read(receipt,parent,worktree):
            self.assertEqual((receipt,parent,worktree),(action["id"],"director",self.cfg["worktree"]))
            return dict(address="worker",state="finished")
        observe_release(self.cfg,self.store,action["id"],lambda:True,
                        read=read)
        return action["id"]

    def finished_worker_frees_capacity_without_granting_a_new_legacy_budget(self):
        self.exit()
        self.assertEqual(occupied_issues(self.store.state,set()),set())
        with self.assertRaises(BudgetExhausted):
            admit_repair(self.store.state,413,self.rejection,1)
        self.assertNotIn("413",self.store.state.get("tasks",{}))

    def remaining_original_budget_allows_one_successor_to_the_interrupted_worker(self):
        self.store.state["migrationInventory"]["413"]["registration"] = dict(historyBaseline=dict(remaining=dict(development=2)))
        previous = self.exit()
        second = admit_repair(self.store.state,413,self.rejection,1)
        self.assertNotEqual(second["id"],previous)
        self.assertEqual(second["ordinal"],5)
        self.assertEqual(admit_repair(self.store.state,413,self.rejection,1)["id"],second["id"])

    def new_conflict_on_the_delivered_head_uses_the_remaining_original_turn(self):
        state = self.store.state
        observed = state["migrationInventory"]["413"]
        observed["registration"] = dict(historyBaseline=dict(remaining=dict(development=2)))
        first = admit_repair(state,413,self.rejection,1)
        first.update(status="settled",disposition="approved",head="c"*40)
        observed["head"] = first["head"]
        rejection = dict(self.rejection, record="d"*64, drop=dict(self.rejection["drop"],head=first["head"]))
        state["repairQueue"]["routes"][0]["trainRejection"] = rejection
        second = admit_repair(state,413,rejection,1)
        self.assertEqual((second["inputHead"],second["ordinal"]),(first["head"],5))
        self.assertEqual(state["stages"]["413/development"],[first["id"],second["id"]])

    def test_a_finished_worker_frees_capacity_and_only_the_remaining_original_budget_admits_a_successor(self):
        scenarios = (self.finished_worker_frees_capacity_without_granting_a_new_legacy_budget,
                     self.remaining_original_budget_allows_one_successor_to_the_interrupted_worker,
                     self.new_conflict_on_the_delivered_head_uses_the_remaining_original_turn)
        for scenario in scenarios:
            with self.subTest(scenario=scenario.__name__):
                self.setUp()
                scenario()
